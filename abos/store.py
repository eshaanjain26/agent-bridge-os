"""File storage. One server process owns the data directory."""
import hashlib
import json
import os
import threading
import time

from . import validate

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

class Store:
    def __init__(self, data_dir=None):
        self.dir = data_dir or os.environ.get("ABOS_DATA_DIR") or os.path.join(ROOT, "data")
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        os.chmod(self.dir, 0o700)
        self.lock = threading.RLock()
        self._verified = None  # audit file stamp already checked and found intact
        self._last_hash = self._read_last_hash()
        self.on_tasks = None  # called after every task save, see server.make_server

    def path(self, name):
        return os.path.join(self.dir, name)

    def _read(self, name, default):
        try:
            with open(self.path(name), encoding="utf-8") as handle:
                return json.load(handle)
        except FileNotFoundError:
            return default

    def _write(self, name, value):
        tmp = self.path(name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            json.dump(value, handle, indent=2, sort_keys=True)
            # Without this a power cut can leave an empty file behind the rename.
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, self.path(name))

    # config: always returns a complete, valid config; see validate.clean_config
    def _load_config(self):
        try:
            return validate.clean_config(self._read("config.json", {}))
        except ValueError:
            config, _ = validate.clean_config({})
            return config, ["config.json is not valid JSON. Defaults are in use."]

    def config(self):
        with self.lock:
            return self._load_config()[0]

    def config_problems(self):
        with self.lock:
            return self._load_config()[1]

    def save_config(self, config):
        with self.lock:
            # Saving over a broken file would destroy a hand edit, so keep a copy first.
            if self.config_problems():
                os.replace(self.path("config.json"), self.path("config.json.bak"))
                self.audit("config.backed_up")
            self._write("config.json", config)

    # secrets
    def secrets(self):
        with self.lock:
            return self._read("secrets.json", {})

    def set_secret(self, agent_id, key):
        with self.lock:
            data = self.secrets()
            if key is None:
                data.pop(agent_id, None)
            else:
                data[agent_id] = {"key": key, "updated": time.time()}
            self._write("secrets.json", data)

    # tasks
    def tasks(self):
        with self.lock:
            try:
                data = self._read("tasks.json", {})
                if not isinstance(data, dict):
                    raise ValueError("not an object")
                return data
            except ValueError:
                # Keep the damaged file for recovery and keep serving.
                aside = "tasks.json.corrupt-%d" % int(time.time() * 1000)
                os.replace(self.path("tasks.json"), self.path(aside))
                self.audit("tasks.quarantined", file=aside)
                return {}

    def save_tasks(self, tasks):
        with self.lock:
            self._write("tasks.json", tasks)
            if self.on_tasks:
                self.on_tasks(tasks)

    # audit log: append only, each row chained to the previous one by hash
    def _read_last_hash(self):
        rows = self.audit_rows()
        return rows[-1]["hash"] if rows else ""

    def audit_rows(self):
        rows = []
        try:
            with self.lock, open(self.path("audit.jsonl"), encoding="utf-8") as handle:
                for line in handle:
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        rows.append({"ts": 0, "action": "unreadable-row", "hash": ""})
        except FileNotFoundError:
            pass
        return rows

    def audit(self, action, **fields):
        """Never pass key material in fields."""
        with self.lock:
            row = {"ts": time.time(), "action": action, "prev": self._last_hash}
            row.update(fields)
            row["hash"] = _digest(row)
            line = json.dumps(row, sort_keys=True) + "\n"
            before = self._audit_stamp()
            if before and not self._ends_with_newline():
                line = "\n" + line  # a crash left half a row; do not glue onto it
            fd = os.open(self.path("audit.jsonl"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as handle:
                handle.write(line)
            self._last_hash = row["hash"]
            # our own append keeps an already verified log verified
            if before is not None and before == self._verified:
                self._verified = self._audit_stamp()

    def _audit_stamp(self):
        try:
            info = os.stat(self.path("audit.jsonl"))
        except FileNotFoundError:
            return None
        return info.st_ino, info.st_size, info.st_mtime_ns

    def _ends_with_newline(self):
        with open(self.path("audit.jsonl"), "rb") as handle:
            if not handle.seek(0, os.SEEK_END):
                return True
            handle.seek(-1, os.SEEK_END)
            return handle.read(1) == b"\n"

    def audit_intact(self):
        """Verify the hash chain. Cached until the file changes under us, because
        health is polled every few seconds and the log only grows."""
        with self.lock:
            stamp = self._audit_stamp()
            if stamp is not None and stamp == self._verified:
                return True
            intact = self._verify_chain()
            self._verified = stamp if intact else None
            return intact

    def _verify_chain(self):
        prev = ""
        for row in self.audit_rows():
            body = dict(row)
            digest = body.pop("hash", "")
            if body.get("prev") != prev or _digest(body) != digest:
                return False
            prev = digest
        return True


def _digest(row):
    return hashlib.sha256(json.dumps(row, sort_keys=True).encode("utf-8")).hexdigest()
