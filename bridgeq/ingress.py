"""Thin Hermes ingress into bridgeq, off unless the config turns it on:

    {"hermes_ingress": {"enabled": true}}

The upstream task id is the idempotency key, so a resubmitted task returns the
existing job. The worker commits the result to the queue database before
deliver() can see it, and a task is marked acked only after the upstream ack
succeeded. Delivery is therefore at least once: the ack must tolerate repeats.
"""
import json
import threading
from contextlib import contextmanager
from pathlib import Path

from .queue import Queue, Unstorable, _dumps, is_text

AGENT = "hermes"
# Real agentbus Hermes records (read from bin/agentbus.py and the message files,
# structure only): id "msg-<12 hex>", to, from, type message|task|deliverable,
# subject, body, payload {"kind": ...}, reply_to, status. The Hermes bridge
# accepts kinds gmail_search, gmail_read, gmail_send, gmail_draft, instruction.
# A task is only taken when type is "task" and the kind has no side effects.
# "instruction" is free text and can send, so it needs payload.retry_safe=true.
SAFE_KINDS = {"gmail_search", "gmail_read",
              "dev", "research", "draft", "review", "analysis"}   # last five: orchestrator kinds
FINAL = ("done", "dead")
CLAIM_TTL_S = 300      # a claim not renewed for this long is a crashed deliverer
SEND_TIMEOUT_S = 600   # longest deliver() waits for send_ack before giving up

SCHEMA = """
CREATE TABLE IF NOT EXISTS ingress(
  task_id TEXT PRIMARY KEY, job_id TEXT NOT NULL,
  acked_at REAL, acked_finished_at REAL,
  claim_finished_at REAL, claim_at REAL, accepted_finished_at REAL,
  sent_finished_at REAL)
"""

# A finish after a requeue (finished_at was NULL) is always newer than any finish
# handed to upstream, even on an equal or earlier clock reading. Only visible at
# write time: later, an equal time looks like the same finish.
HIGH = ("(SELECT MAX(COALESCE(sent_finished_at,0),COALESCE(claim_finished_at,0),"
        "COALESCE(acked_finished_at,0),COALESCE(accepted_finished_at,0))"
        " FROM ingress WHERE job_id=NEW.id)")
TRIGGER = """
CREATE TRIGGER IF NOT EXISTS ingress_finish_order AFTER UPDATE OF finished_at ON jobs
WHEN OLD.finished_at IS NULL AND NEW.finished_at <= %s
BEGIN UPDATE jobs SET finished_at=%s+1e-6 WHERE id=NEW.id; END
""" % (HIGH, HIGH)


def _safe(payload):
    if not isinstance(payload, dict):
        return False
    kind = payload.get("kind")
    if isinstance(kind, str) and kind in SAFE_KINDS:
        return True
    return kind == "instruction" and payload.get("retry_safe") is True


def is_older_key(ack_key, accepted_key):
    """For upstream: True if ack_key is an earlier finish of the same task than
    accepted_key, so its result must be ignored. A repeat of the same key is not older."""
    if accepted_key is None:
        return False
    task_id, finished_at = ack_key.rsplit(":", 1)
    accepted_id, accepted_at = accepted_key.rsplit(":", 1)
    return task_id == accepted_id and float(finished_at) < float(accepted_at)


def from_message(message):
    """Turn an agentbus message file (dict) into a job spec."""
    payload = message.get("payload") or {}
    return {"agent": message["to"], "title": message.get("subject") or "",
            "payload": {"body": message.get("body"), "data": payload,
                        "from": message.get("from"), "type": message.get("type"),
                        "message_id": message["id"]},
            "idempotency_key": "msg:" + message["id"],
            "retry_safe": _safe(payload)}


def eligible(message):
    """A Hermes task record (type "task") with an id and a side-effect free kind."""
    return (message.get("to") == AGENT and message.get("type") == "task"
            and isinstance(message.get("id"), str) and bool(message["id"])
            and is_text(message["id"])
            and _safe(message.get("payload")))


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
                cols = {r["name"] for r in con.execute("PRAGMA table_info(ingress)")}
                for col in ("claim_finished_at", "claim_at", "accepted_finished_at",
                            "sent_finished_at"):
                    if col not in cols:
                        con.execute("ALTER TABLE ingress ADD COLUMN %s REAL" % col)
                con.execute(TRIGGER)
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
        try:
            record["payload_changed"] = stored != json.loads(_dumps(spec["payload"]))
        except Unstorable:      # cannot be stored, so it is not what was
            record["payload_changed"] = True
        record["created"] = created
        return record

    def _records(self, con, where="1", args=()):
        self._keep_order(con, where, args)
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
                "ack_key": "%s:%r" % (r["task_id"], r["finished_at"]),
                "acked": final and r["acked_at"] is not None
                         and r["acked_finished_at"] == r["finished_at"]})
        return out

    def _keep_order(self, con, where, args):
        """Keep finish times increasing when the wall clock steps back.

        The job row only holds the latest finish, so one dated before a finish
        already handed to upstream is still the newer one. Upstream orders by
        the time in ack_key, so move it just past that finish.
        """
        for r in con.execute(
                "SELECT i.job_id,j.finished_at,i.sent_finished_at,i.claim_finished_at,"
                "i.acked_finished_at,i.accepted_finished_at FROM ingress i"
                " JOIN jobs j ON j.id=i.job_id WHERE j.status IN ('done','dead')"
                " AND %s" % where, args).fetchall():
            high = max((t for t in tuple(r)[2:] if t is not None), default=None)
            if high is not None and r["finished_at"] < high:
                con.execute("UPDATE jobs SET finished_at=? WHERE id=?",
                            (high + 1e-6, r["job_id"]))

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
        """Call only after upstream accepted the result. False = nothing final,
        or the job finished again since finished_at (it is still owed)."""
        self._open()
        with self._queue._tx() as con:
            return self._ack(con, task_id, finished_at)

    def _ack(self, con, task_id, finished_at):
        found = self._records(con, "i.task_id=?", (task_id,))
        if not found or found[0]["status"] not in FINAL:
            return False
        row = found[0]
        if finished_at is not None and row["finished_at"] != finished_at:
            return False
        con.execute("UPDATE ingress SET acked_at=?,acked_finished_at=?,"
                    "claim_finished_at=NULL,claim_at=NULL WHERE task_id=?",
                    (self._queue.clock(), row["finished_at"], task_id))
        return True

    def _claim(self, task_id):
        """Atomically take the right to deliver this finish. None = not ours."""
        queue = self._open()
        with queue._tx() as con:
            found = self._records(con, "i.task_id=?", (task_id,))
            if not found or found[0]["status"] not in FINAL:
                return None
            record = found[0]
            if record["acked"]:
                return "acked"
            row = con.execute("SELECT claim_finished_at,claim_at FROM ingress"
                              " WHERE task_id=?", (task_id,)).fetchone()
            now = queue.clock()
            if (row["claim_finished_at"] == record["finished_at"]
                    and row["claim_at"] is not None and now - row["claim_at"] < CLAIM_TTL_S):
                return None
            # sent_finished_at is never cleared: a failed send may still have landed.
            con.execute("UPDATE ingress SET claim_finished_at=?,claim_at=?,sent_finished_at=?"
                        " WHERE task_id=?",
                        (record["finished_at"], now, record["finished_at"], task_id))
            record["claim_at"] = now
            return record

    def _release(self, task_id, finished_at, claim_at):
        """Drop our own claim only, never one another deliverer took since."""
        with self._queue._tx() as con:
            con.execute("UPDATE ingress SET claim_finished_at=NULL,claim_at=NULL"
                        " WHERE task_id=? AND claim_finished_at IS ? AND claim_at IS ?",
                        (task_id, finished_at, claim_at))

    @contextmanager
    def _renewing(self, task_id, finished_at, claim):
        """Keep our claim fresh while a send runs. claim[0] follows claim_at."""
        stop = threading.Event()

        def beat():
            while not stop.wait(CLAIM_TTL_S / 3):
                try:
                    with self._queue._tx() as con:
                        now = self._queue.clock()
                        held = con.execute(
                            "UPDATE ingress SET claim_at=? WHERE task_id=? AND"
                            " claim_finished_at IS ? AND claim_at IS ?",
                            (now, task_id, finished_at, claim[0])).rowcount
                except Exception:        # database busy: try again next beat
                    continue
                if not held:             # acked, or taken over
                    return
                claim[0] = now

        thread = threading.Thread(target=beat, daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join()

    def _send(self, record, send_ack):
        """send_ack(record) on its own thread. None = still running at the timeout."""
        done, out = threading.Event(), []

        def run():
            try:
                out.append((send_ack(record) is not False, None))
            except BaseException as error:
                out.append((False, error))
            finally:
                done.set()

        # A thread cannot be killed: a hung one is left behind, its answer ignored.
        threading.Thread(target=run, daemon=True).start()
        if not done.wait(SEND_TIMEOUT_S):
            return None
        accepted, error = out[0]
        if error is not None:
            raise error
        return accepted

    def deliver(self, task_id, send_ack):
        """Ack one finished task upstream, from the stored result.

        send_ack(record) must raise or return False if upstream did not accept;
        the task then stays listed by reconcile(). It must be idempotent: after a
        crash between upstream accept and our commit it runs again for the same
        record["ack_key"] ("<task_id>:<finished_at>"), so upstream must treat
        repeats of that key as one. A new finish gets a new key and does not wait
        for a claim on an older one. Returns True once acked. Flag off: does nothing.
        Safe with several deliverers: one claims the finish, the others get
        False without sending. The claim is renewed while send_ack runs, so a slow
        send is not taken over; a claim left by a crash expires after CLAIM_TTL_S.
        send_ack runs on its own thread. After SEND_TIMEOUT_S deliver() returns
        False and stops renewing; the claim expires CLAIM_TTL_S after its last
        renewal and the same ack_key is then sent again. The hung call is not
        cancelled and may still reach upstream, so send_ack should have its own
        shorter network timeout.
        If the job finished again meanwhile, this ack is not recorded (False).
        A new finish gets a later time than any already sent, even if the wall
        clock stepped back. A send in flight cannot be recalled, so upstream
        must drop a key
        for which is_older_key(key, last_accepted_key) is true.
        """
        if not self.enabled:
            return False
        record = self._claim(task_id) if self.db_path.exists() else None
        if record is None:
            return False
        if record == "acked":
            return True
        claim, finished_at = [record.pop("claim_at")], record["finished_at"]
        try:
            with self._renewing(task_id, finished_at, claim):
                accepted = self._send(dict(record), send_ack)
        except BaseException:
            self._release(task_id, finished_at, claim[0])
            raise
        if accepted is None:     # may still land, so let the claim expire on its own
            return False
        if not accepted:
            self._release(task_id, finished_at, claim[0])
            return False
        with self._queue._tx() as con:
            # Upstream has it, even if the job finished again: remember the newest.
            con.execute("UPDATE ingress SET accepted_finished_at="
                        "MAX(COALESCE(accepted_finished_at,0),?) WHERE task_id=?",
                        (finished_at, task_id))
            return self._ack(con, task_id, finished_at)
