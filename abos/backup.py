"""Back up and restore the data directory as a checksummed zip.

API keys (secrets.json and copies named after it) are left out. Including them
takes two separate flags, because the zip is not encrypted. SQLite files are copied
with SQLite's backup API, so a running queue gives a consistent copy. Restore
only writes into a new or empty folder.
"""
import hashlib
import json
import os
import sqlite3
import tempfile
import time
import zipfile

MANIFEST = "manifest.json"
SKIP_SUFFIXES = (".log", ".tmp", ".lock", "-wal", "-shm", "-journal")


def _files(root, prefix=""):
    for folder, dirs, names in os.walk(root):
        dirs.sort()
        for name in sorted(names):
            path = os.path.join(folder, name)
            if not os.path.islink(path) and os.path.isfile(path):
                yield prefix + os.path.relpath(path, root).replace(os.sep, "/"), path


def _read(path):
    if not path.endswith(".db"):
        with open(path, "rb") as handle:
            return handle.read()
    with tempfile.TemporaryDirectory() as tmp:
        copy = os.path.join(tmp, "copy.db")
        source, target = sqlite3.connect(path), sqlite3.connect(copy)
        try:
            source.backup(target)
        finally:
            source.close()
            target.close()
        with open(copy, "rb") as handle:
            return handle.read()


def create(data_dir, out, include_secrets=False, vault_dir=None, accept_plaintext_secrets=False):
    if include_secrets and not accept_plaintext_secrets:
        raise ValueError("including secrets writes API keys unencrypted into the zip; "
                         "also pass --accept-plaintext-secrets if you mean it")
    data_dir = os.path.realpath(data_dir)
    if not os.path.isdir(data_dir):
        raise ValueError("no data folder at %s" % data_dir)
    real_out = os.path.realpath(out)
    if real_out.startswith(data_dir + os.sep):
        raise ValueError("write the backup outside the data folder")
    entries = list(_files(data_dir))
    # A vault configured outside the data folder is included under its own prefix.
    if vault_dir and os.path.isdir(vault_dir):
        vault = os.path.realpath(vault_dir)
        if vault != data_dir and not vault.startswith(data_dir + os.sep):
            entries += list(_files(vault, "vault-external/"))
    checksums = {}
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle, zipfile.ZipFile(handle, "w",
                                                            zipfile.ZIP_DEFLATED) as archive:
            for name, path in entries:
                base = os.path.basename(name)
                if base.endswith(SKIP_SUFFIXES) or (
                        base.lower().startswith("secrets.json") and not include_secrets):
                    continue
                data = _read(path)
                checksums[name] = hashlib.sha256(data).hexdigest()
                archive.writestr(name, data)
            archive.writestr(MANIFEST, json.dumps(
                {"created_at": time.time(), "includes_secrets": include_secrets,
                 "files": checksums}, indent=2))
    except BaseException:
        os.unlink(out)     # a partial backup must not look like a good one
        raise
    return {"path": out, "files": len(checksums), "includes_secrets": include_secrets}


def _safe(name):
    parts = name.split("/")
    return not (name.startswith("/") or "\\" in name or ":" in parts[0]
                or any(p in ("", ".", "..") for p in parts))


def verify(path):
    """Returns (manifest, problems). Restore refuses if there are problems."""
    problems = []
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        if MANIFEST not in names:
            return None, ["no manifest"]
        manifest = json.loads(archive.read(MANIFEST))
        listed = manifest.get("files", {})
        for name in names:
            if name != MANIFEST and name not in listed:
                problems.append("unlisted file: %s" % name)
        if len(names) != len(set(names)):
            problems.append("duplicate entries")
        for name, digest in listed.items():
            if not _safe(name):
                problems.append("unsafe path: %s" % name)
            elif name not in names:
                problems.append("missing: %s" % name)
            elif hashlib.sha256(archive.read(name)).hexdigest() != digest:
                problems.append("checksum mismatch: %s" % name)
    return manifest, problems


def restore(path, target):
    manifest, problems = verify(path)
    if problems:
        raise ValueError("backup failed verification: %s" % "; ".join(problems[:5]))
    if os.path.exists(target) and (not os.path.isdir(target) or os.listdir(target)):
        raise ValueError("restore needs a new or empty folder")
    os.makedirs(target, mode=0o700, exist_ok=True)
    with zipfile.ZipFile(path) as archive:
        for name in manifest["files"]:
            out = os.path.join(target, *name.split("/"))
            os.makedirs(os.path.dirname(out), mode=0o700, exist_ok=True)
            fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(archive.read(name))
    return {"path": target, "files": len(manifest["files"])}
