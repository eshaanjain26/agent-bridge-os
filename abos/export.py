"""Export the audit log with a manifest that records whether the chain verified."""
import csv
import hashlib
import io
import json
import os
import time

COLUMNS = ("ts", "action", "agent", "task", "result", "prev", "hash")


def _cell(value):
    text = value if isinstance(value, str) else json.dumps(value)
    # Stop spreadsheet programs from running a cell as a formula.
    return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def _write_new(path, data):
    """Create a private file; never overwrite an existing one."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)


def export_audit(store, out, fmt="jsonl", since=0.0):
    """Writes `out` and `out`.manifest.json. Returns the manifest."""
    if fmt not in ("jsonl", "csv"):
        raise ValueError("format must be jsonl or csv")
    with store.lock:
        every = store.audit_rows()
        intact = store.audit_intact()
    rows = [r for r in every if r.get("ts", 0) >= since]
    if fmt == "jsonl":
        text = "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows)
    else:
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(COLUMNS + ("other",))
        for row in rows:
            other = {k: v for k, v in row.items() if k not in COLUMNS}
            writer.writerow([_cell(row.get(k, "")) for k in COLUMNS] +
                            [_cell(other) if other else ""])
        text = buffer.getvalue()
    data = text.encode("utf-8")
    manifest = {"exported_at": time.time(), "format": fmt, "rows": len(rows),
                "total_rows": len(every), "since": since, "chain_intact": intact,
                "head_hash": every[-1].get("hash", "") if every else "",
                "sha256": hashlib.sha256(data).hexdigest()}
    if os.path.exists(out + ".manifest.json"):
        raise FileExistsError(out + ".manifest.json")
    _write_new(out, data)
    _write_new(out + ".manifest.json", json.dumps(manifest, indent=2).encode("utf-8"))
    return manifest
