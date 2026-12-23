"""Read-only views over the Agent Bridge queue database."""
import json
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

STATUSES = ("queued", "running", "waiting", "ok", "dead_letter", "cancelled", "skipped")
ACTIVE = ("queued", "running", "waiting")
# Mirrors bridge_queue.SAFE_RETRY_KINDS; the integration test checks they match.
SAFE_RETRY_KINDS = {"research", "review", "gmail_search", "gmail_read"}
STALE_SECS = 3600
TEXT_LIMIT = 20000

_SECRET_KEY = re.compile(r"(token|secret|passw|api[_-]?key|authorization|cookie|credential)", re.I)
_SECRET_TEXT = re.compile(
    r"(Bearer\s+[A-Za-z0-9._~+/=-]{12,}|\bsk-[A-Za-z0-9_-]{16,}|\bgh[pousr]_[A-Za-z0-9]{20,}"
    r"|\bAIza[A-Za-z0-9_-]{30,}|\bxai-[A-Za-z0-9]{20,})")


def redact(value):
    """Hide values that look like credentials before they reach a browser."""
    if isinstance(value, dict):
        return {k: "[redacted]" if _SECRET_KEY.search(str(k)) and isinstance(v, str) else redact(v)
                for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return _SECRET_TEXT.sub("[redacted]", value)
    return value


def _json(text):
    try:
        value = json.loads(text) if text else None
    except ValueError:
        return None
    return value


def retry_refusal(job):
    """Why this job may not be retried by hand, or None. Default deny.

    Whoever submits the job sets payload retryable and side_effect_free, both JSON true.
    See "Marking a job safe to retry" in console/README.md.
    """
    payload = job.get("payload")
    if not isinstance(payload, dict):
        payload = {}
    if job["status"] not in ("dead_letter", "cancelled"):
        return "only dead-letter or cancelled jobs can be retried"
    if job.get("parent_id") or job.get("chunk_count") is not None:
        return "chunked jobs must be resubmitted by the orchestrator"
    if job["kind"] not in SAFE_RETRY_KINDS:
        return f"kind '{job['kind']}' may have side effects (send, call, apply, edit)"
    if payload.get("retryable") is not True or payload.get("side_effect_free") is not True:
        return "payload is not marked both retryable and side_effect_free"
    return None


def dead_reason(result, error):
    """Stored reason, else the same rules as bridge_queue.classify for older rows."""
    if result.get("dead_letter_reason"):
        return result["dead_letter_reason"]
    if (error or "").startswith("lease expired"):
        return "lease_expired"
    err = result.get("stderr_tail") or ""
    blob = (err[-600:] + " " + (result.get("output") or "")[:300]).lower()
    if err.startswith("step timeout"):
        return "step_timeout"
    if err.startswith("total timeout"):
        return "total_timeout"
    for reason, needles in (("quota", ("hit your", "rate limit", "usage limit", "quota", "429")),
                            ("context_overflow", ("context size", "context length")),
                            ("auth_or_config", ("not configured", "key file not found",
                                                "unauthorized", "401", "403")),
                            ("spawn_error", ("could not start",)),
                            ("model_output", ("expected peg", "server_error"))):
        if any(n in blob for n in needles):
            return reason
    return "agent_error"


class Store:
    def __init__(self, path):
        self.path = Path(path).expanduser().resolve()

    def _connect(self):
        conn = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=5)
        conn.row_factory = sqlite3.Row
        return conn

    def _query(self, sql, args=()):
        with closing(self._connect()) as conn:
            return [dict(r) for r in conn.execute(sql, args)]

    def jobs(self, status=None, agent=None, search=None, limit=50, offset=0):
        where, args = [], []
        if status == "active":
            where.append("status IN ('queued','running','waiting')")
        elif status:
            where.append("status=?")
            args.append(status)
        if agent:
            where.append("agent=?")
            args.append(agent)
        if search:
            like = "%" + search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append("(id LIKE ? ESCAPE '\\' OR instruction LIKE ? ESCAPE '\\')")
            args += [like, like]
        clause = " WHERE " + " AND ".join(where) if where else ""
        total = self._query("SELECT COUNT(*) c FROM jobs" + clause, args)[0]["c"]
        rows = self._query(
            "SELECT id,agent,lane,kind,status,priority,attempts,max_attempts,parent_id,chunk_index,"
            "chunk_count,created_at,started_at,finished_at,heartbeat_at,lease_expires,"
            "substr(instruction,1,400) summary,substr(error,1,400) error FROM jobs"
            + clause + " ORDER BY created_at DESC LIMIT ? OFFSET ?", args + [limit, offset])
        for row in rows:
            row["summary"] = redact(row["summary"])[:160]
            row["error"] = redact(row["error"] or "")[:200]
        return {"total": total, "jobs": rows}

    def raw_job(self, jid):
        rows = self._query("SELECT * FROM jobs WHERE id=?", (jid,))
        if not rows:
            return None
        job = rows[0]
        job["payload"] = _json(job.pop("payload_json")) or {}
        job["result"] = _json(job.pop("result_json"))
        return job

    def job(self, jid):
        job = self.raw_job(jid)
        if not job:
            return None
        events = self._query(
            "SELECT event,detail,ts FROM events WHERE job_id=? ORDER BY id DESC LIMIT 100", (jid,))
        children = self._query(
            "SELECT id,status,chunk_index FROM jobs WHERE parent_id=? ORDER BY chunk_index", (jid,))
        refusal = retry_refusal(job)
        cancel_pending = job["status"] == "running" and any(e["event"] == "cancel_requested" for e in events)
        job.pop("idempotency_key", None)
        for key in ("instruction", "error"):
            job[key] = redact(job[key] or "")[:TEXT_LIMIT]
        job["payload"] = redact(job["payload"])
        result = redact(job["result"])
        if result is not None and len(json.dumps(result)) > TEXT_LIMIT:
            result = {"truncated": True, "preview": json.dumps(result, indent=1)[:TEXT_LIMIT]}
        job["result"] = result
        job["events"] = redact(events)
        job["children"] = children
        job["can_cancel"] = job["status"] in ACTIVE and not cancel_pending
        job["cancel_pending"] = cancel_pending
        job["can_retry"] = refusal is None
        job["retry_refusal"] = refusal
        return job

    def stale_parents(self, now=None):
        now = now or time.time()
        rows = self._query(
            "SELECT id,agent,lane,status,created_at,chunk_count FROM jobs WHERE parent_id IS NULL"
            " AND (status='waiting' OR (status='queued' AND chunk_count IS NOT NULL))"
            " AND created_at<? ORDER BY created_at LIMIT 200", (now - STALE_SECS,))
        for row in rows:
            kids = self._query("SELECT status,COUNT(*) c FROM jobs WHERE parent_id=? GROUP BY status",
                               (row["id"],))
            row["children"] = {k["status"]: k["c"] for k in kids}
            row["age_secs"] = round(now - row["created_at"])
        return rows

    def overview(self, now=None):
        now = now or time.time()
        counts = {s: 0 for s in STATUSES}
        for row in self._query("SELECT status,COUNT(*) c FROM jobs GROUP BY status"):
            counts[row["status"]] = row["c"]
        day = now - 86400
        events = {r["event"]: r["c"] for r in self._query(
            "SELECT event,COUNT(*) c FROM events WHERE ts>? GROUP BY event", (day,))}
        hours = [{"ok": 0, "failed": 0} for _ in range(24)]
        for row in self._query("SELECT status,finished_at FROM jobs WHERE finished_at>?"
                               " AND status IN ('ok','dead_letter')", (day,)):
            slot = min(23, max(0, int((row["finished_at"] - day) // 3600)))
            hours[slot]["ok" if row["status"] == "ok" else "failed"] += 1
        reasons = {}
        for row in self._query("SELECT result_json,error FROM jobs WHERE status='dead_letter'"):
            why = dead_reason(_json(row["result_json"]) or {}, row["error"])
            reasons[why] = reasons.get(why, 0) + 1
        oldest = self._query("SELECT MIN(created_at) t FROM jobs WHERE status='queued'")[0]["t"]
        expired = self._query("SELECT COUNT(*) c FROM jobs WHERE status='running' AND lease_expires<?",
                              (now,))[0]["c"]
        return {"counts": counts, "queue_depth": sum(counts[s] for s in ACTIVE),
                "oldest_queued_secs": round(now - oldest) if oldest else 0,
                "expired_leases": expired, "stale_parents": len(self.stale_parents(now)),
                "events_24h": events, "hours_24h": hours, "dead_letter_reasons": reasons}

    def agents(self, now=None):
        now = now or time.time()
        out = {}
        rows = self._query(
            "SELECT agent,status,COUNT(*) c,MAX(updated_at) last,"
            "AVG(CASE WHEN status='ok' THEN finished_at-started_at END) avg_secs,"
            "SUM(CASE WHEN updated_at>? THEN 1 ELSE 0 END) recent FROM jobs GROUP BY agent,status",
            (now - 86400,))
        for row in rows:
            a = out.setdefault(row["agent"], {
                "agent": row["agent"], **{s: 0 for s in STATUSES},
                "ok_24h": 0, "dead_letter_24h": 0, "last_activity": 0, "avg_ok_secs": None})
            a[row["status"]] = row["c"]
            a["last_activity"] = max(a["last_activity"], row["last"] or 0)
            if row["status"] in ("ok", "dead_letter"):
                a[row["status"] + "_24h"] = row["recent"]
            if row["avg_secs"] is not None:
                a["avg_ok_secs"] = round(row["avg_secs"], 1)
        return out
