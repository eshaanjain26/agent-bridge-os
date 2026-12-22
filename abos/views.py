"""Read models for the API: agents, health, metrics, mesh, external bridge."""
import json
import os
import time

from . import __version__, leaderboard as board, providers, queue_rows
from .tasks import ACTIVE, tokens_today, total_tokens

ERROR_KINDS = ("error", "timeout", "retry", "failover", "failed")
ROTATE_AFTER_DAYS = 90  # a reminder only; nothing is rotated or blocked automatically


def agents(store):
    config, secrets, tasks = store.config(), store.secrets(), store.tasks()
    now = time.time()
    rows = []
    for spec in providers.AGENTS:
        cfg = config["agents"][spec["id"]]
        secret = secrets.get(spec["id"])
        cli = providers.detect_cli(spec["id"])
        busy = [t["id"] for t in tasks.values()
                if t["status"] == "leased" and t["agent"] == spec["id"]]
        ready = bool(cli or secret)
        if not cfg["enabled"]:
            status = "disabled"
        elif busy:
            status = "busy"
        else:
            status = "idle" if ready else "not set up"
        rows.append({
            "id": spec["id"], "name": spec["name"], "vendor": spec["vendor"],
            "install": spec["install"], "signin": spec["signin"], "docs": spec["docs"],
            "cli_path": cli, "cli_found": bool(cli),
            "key_set": bool(secret),
            "key_masked": providers.mask(secret["key"]) if secret else "",
            "key_updated": secret["updated"] if secret else None,
            "key_age_days": int((now - secret["updated"]) // 86400) if secret else None,
            "key_rotate_due": bool(secret) and now - secret["updated"] > ROTATE_AFTER_DAYS * 86400,
            "can_validate": bool(spec["validate"]),
            "enabled": cfg["enabled"], "model": cfg["model"], "fallbacks": cfg["fallbacks"],
            "limits": cfg["limits"], "ready": ready, "status": status, "active_tasks": busy,
            "tokens_today": tokens_today(tasks, spec["id"], now)})
    return rows


def health(store):
    rows = agents(store)
    tasks = [t for t in store.tasks().values() if not t["demo"]]
    counts = {s: sum(1 for t in tasks if t["status"] == s)
              for s in ("queued", "leased", "done", "failed", "aborted")}
    not_ready = [a["id"] for a in rows if a["enabled"] and not a["ready"]]
    intact = store.audit_intact()
    problems = store.config_problems()
    degraded = bool(not_ready or counts["failed"] or problems or not intact)
    return {"status": "degraded" if degraded else "ok", "version": __version__,
            "agents": {"total": len(rows), "enabled": sum(a["enabled"] for a in rows),
                       "ready": sum(a["enabled"] and a["ready"] for a in rows),
                       "not_ready": not_ready},
            "tasks": counts, "audit_intact": intact,
            "config_problems": problems}


def metrics(store):
    config = store.config()
    everything = list(store.tasks().values())
    real = [t for t in everything if not t["demo"]]
    usage = {s: {"tasks": 0, "tokens": 0} for s in ("measured", "estimate", "unavailable")}
    split = {}
    for task in real:
        bucket = usage[task["usage"]["source"]]
        bucket["tasks"] += 1
        bucket["tokens"] += total_tokens(task)
        vendor = providers.BY_ID[task["agent"]]["vendor"]
        model = task["model"] or config["agents"][task["agent"]]["model"] or "unspecified"
        row = split.setdefault((vendor, model), {"vendor": vendor, "model": model,
                                                  "tasks": 0, "tokens": 0, "reported": 0})
        row["reported"] += task["usage"]["source"] != "unavailable"
        row["tasks"] += 1
        row["tokens"] += total_tokens(task)
    events = {kind: 0 for kind in ERROR_KINDS}
    recent = []
    for task in everything:
        for event in task["events"]:
            if event["kind"] in events:
                if not task["demo"]:
                    events[event["kind"]] += 1
                recent.append(dict(event, task=task["id"], demo=task["demo"]))
    recent.sort(key=lambda e: e["ts"], reverse=True)
    return {"usage": usage, "split": sorted(split.values(), key=lambda r: -r["tasks"]),
            "events": events, "recent_events": recent[:25],
            "open_tasks": sum(1 for t in real if t["status"] in ACTIVE)}


def mesh(store):
    rows = agents(store)
    edges = []
    for task in store.tasks().values():
        for event in task["events"]:
            if event["kind"] == "failover":
                source = event["detail"].replace("from ", "")
                edges.append({"from": source, "to": event["agent"], "task": task["id"],
                              "ts": event["ts"], "demo": task["demo"]})
    edges.sort(key=lambda e: e["ts"], reverse=True)
    keep = ("id", "name", "vendor", "status", "enabled", "ready", "fallbacks", "active_tasks")
    return {"nodes": [{k: a[k] for k in keep} for a in rows], "failovers": edges[:20]}


def leaderboard():
    """Per-agent metrics from the queue named by ABOS_QUEUE_DB. Off when unset."""
    path = os.environ.get("ABOS_QUEUE_DB", "")
    out = {"configured": bool(path), "error": "", "agents": {}}
    if path:
        try:
            out["agents"] = board.leaderboard(queue_rows.read_rows(path))
        except ValueError as error:
            out["error"] = str(error)
    return out


def external(store, limit=200):
    """Read-only, metadata-only view of another bridge's job files. Off unless configured."""
    folder = store.config()["bridge_jobs_dir"]
    if not folder:
        return {"configured": False, "jobs": []}
    try:
        with os.scandir(folder) as entries:
            files = [(e.stat().st_mtime, e.path) for e in entries
                     if e.name.endswith(".json") and e.is_file(follow_symlinks=False)]
    except OSError:
        return {"configured": True, "error": "Folder cannot be read.", "jobs": []}
    jobs, skipped = [], 0
    for mtime, path in sorted(files, reverse=True)[:limit]:
        try:
            if os.path.getsize(path) > 1_000_000:
                raise ValueError("too large")
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
            row = {k: str(data.get(k, ""))[:80] for k in ("id", "agent", "kind", "status")}
        except (OSError, ValueError, AttributeError):
            skipped += 1
            continue
        row["modified"] = mtime
        jobs.append(row)
    return {"configured": True, "jobs": jobs, "skipped": skipped}
