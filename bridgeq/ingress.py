"""Thin Hermes ingress into bridgeq, off unless the config turns it on:

    {"hermes_ingress": {"enabled": true}}

The upstream task id is the idempotency key, so a resubmitted task returns the
existing job. The worker commits the result to the queue database before
deliver() can see it, and a task is marked acked only after the upstream ack
succeeded. Delivery is therefore at least once: the ack must tolerate repeats.
"""
import json
from pathlib import Path

from .queue import Queue

AGENT = "hermes"
# Only these task kinds are rerun automatically. Anything else (sends, posts,
# unknown kinds) has side effects and is never taken by this adapter.
SAFE_KINDS = {"dev", "research", "draft", "review", "analysis"}
FINAL = ("done", "dead")

SCHEMA = """
CREATE TABLE IF NOT EXISTS ingress(
  task_id TEXT PRIMARY KEY, job_id TEXT NOT NULL,
  acked_at REAL, acked_finished_at REAL)
"""


def from_message(message):
    """Turn an agentbus message file (dict) into a job spec."""
    payload = message.get("payload") or {}
    return {"agent": message["to"], "title": message.get("subject") or "",
            "payload": {"body": message.get("body"), "data": payload,
                        "from": message.get("from"), "message_id": message["id"]},
            "idempotency_key": "msg:" + message["id"],
            "retry_safe": payload.get("kind") in SAFE_KINDS}


def eligible(message):
    """A Hermes task with an id and a side-effect free kind."""
    payload = message.get("payload")
    kind = payload.get("kind") if isinstance(payload, dict) else None
    return (message.get("to") == AGENT
            and isinstance(message.get("id"), str) and bool(message["id"])
            and isinstance(kind, str) and kind in SAFE_KINDS)


class Ingress:
    def __init__(self, config, db_path, limits=None):
        settings = config.get("hermes_ingress") or {}
        self.enabled = settings.get("enabled") is True    # "true" or 1 stay off
        self.db_path = Path(db_path).expanduser()
        self.limits = limits or config.get("limits")
        self._queue = None

    def _open(self):
        if self._queue is None:
            self._queue = Queue(self.db_path, self.limits)
            with self._queue._tx() as con:
                con.execute(SCHEMA)
        return self._queue

    def submit(self, message):
        """Queue an eligible task once.

        None means "not taken": the caller keeps its current path. Otherwise
        bridgeq owns the task, whatever its status, and the caller must not
        run it. Backpressure is raised: do not ack, submit again later.
        """
        if not self.enabled or not eligible(message):
            return None
        queue = self._open()
        task_id, spec = message["id"], from_message(message)
        # One transaction, so a job can never exist without its ingress row.
        with queue._tx() as con:
            row = con.execute("SELECT job_id FROM ingress WHERE task_id=?",
                              (task_id,)).fetchone()
            if row:
                job_id, created = row["job_id"], False
            else:
                known = con.execute("SELECT id FROM jobs WHERE idem_key=?",
                                    (spec["idempotency_key"],)).fetchone()
                job_id = queue._insert(con, spec, "ingress", {})
                created = known is None
                con.execute("INSERT INTO ingress(task_id,job_id) VALUES(?,?)",
                            (task_id, job_id))
            record = self._records(con, "i.task_id=?", (task_id,))[0]
            stored = json.loads(con.execute(
                "SELECT payload FROM jobs WHERE id=?", (job_id,)).fetchone()[0])
        # True = same id, different content. The new content is NOT queued.
        record["payload_changed"] = stored != spec["payload"]
        record["created"] = created
        return record

    def _records(self, con, where="1", args=()):
        out = []
        for r in con.execute(
                "SELECT i.task_id,i.job_id,i.acked_at,i.acked_finished_at,j.status,"
                "j.result,j.reason,j.finished_at FROM ingress i"
                " LEFT JOIN jobs j ON j.id=i.job_id WHERE %s ORDER BY j.rowid" % where,
                args):
            final = r["status"] in FINAL
            done = r["status"] == "done"
            out.append({
                "task_id": r["task_id"], "job_id": r["job_id"], "status": r["status"],
                # Only a final result: a waiting parent holds an interim one.
                "result": json.loads(r["result"]) if done and r["result"] else None,
                "reason": r["reason"], "finished_at": r["finished_at"],
                # A requeued job that finishes again has to be acked again.
                "acked": final and r["acked_at"] is not None
                         and r["acked_finished_at"] == r["finished_at"]})
        return out

    def get(self, task_id):
        if not self.db_path.exists():
            return None
        queue = self._open()
        with queue._tx() as con:
            found = self._records(con, "i.task_id=?", (task_id,))
        return found[0] if found else None

    def reconcile(self):
        """Unacked tasks. Works with the flag off, to drain after a rollback."""
        out = {"completed": [], "failed": [], "open": []}
        if not self.db_path.exists():
            return out
        queue = self._open()
        queue.reap()
        with queue._tx() as con:
            for record in self._records(con):
                if not record["acked"]:
                    key = {"done": "completed", "dead": "failed"}.get(record["status"], "open")
                    out[key].append(record)
        return out

    def mark_acked(self, task_id, finished_at=None):
        """Call only after upstream accepted the result. False = nothing final."""
        record = self.get(task_id)
        if not record or record["status"] not in FINAL:
            return False
        if finished_at is None:
            finished_at = record["finished_at"]
        queue = self._open()
        with queue._tx() as con:
            con.execute("UPDATE ingress SET acked_at=?,acked_finished_at=? WHERE task_id=?",
                        (queue.clock(), finished_at, task_id))
        return True

    def deliver(self, task_id, send_ack):
        """Ack one finished task upstream, from the stored result.

        send_ack(record) must raise or return False if upstream did not accept;
        the task then stays listed by reconcile(). Returns True once acked.
        Flag off: does nothing. Do not run two deliverers at once.
        """
        if not self.enabled:
            return False
        record = self.get(task_id)
        if not record or record["status"] not in FINAL:
            return False
        if record["acked"]:
            return True
        if send_ack(record) is False:
            return False
        return self.mark_acked(task_id, record["finished_at"])
