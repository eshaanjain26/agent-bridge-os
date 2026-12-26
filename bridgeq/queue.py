"""SQLite-backed job queue: leases, checkpoints, retries, DLQ, cache, limits.

Job states: queued -> leased -> done | dead, plus waiting (parent of sub-jobs).
Every write made on behalf of a worker is fenced by its lease token, so a
worker that lost its lease cannot overwrite the newer attempt.
"""
import hashlib
import json
import re
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

MAX_UNIT_SECONDS = 299      # every unit of work stays under 5 minutes
DEFAULT_UNIT_SECONDS = 270

DEFAULT_LIMITS = {
    "max_queued_per_agent": 500,
    "max_queued_total": 2000,
    "max_depth": 2,             # sub-agent spawn depth
    "max_children": 8,          # per parent job
    "max_continuations": 20,    # per job; None = no limit while the checkpoint advances
    "backoff_seconds": 5,
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs(
  id TEXT PRIMARY KEY, batch_id TEXT, parent_id TEXT, depth INTEGER NOT NULL,
  agent TEXT NOT NULL, lane TEXT, title TEXT, payload TEXT NOT NULL,
  context TEXT NOT NULL, status TEXT NOT NULL, priority INTEGER NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL,
  continuations INTEGER NOT NULL DEFAULT 0, timeout_s REAL NOT NULL,
  retry_safe INTEGER NOT NULL, allow_spawn INTEGER NOT NULL,
  after_ids TEXT NOT NULL, cache_key TEXT, idem_key TEXT UNIQUE,
  checkpoint TEXT, progress TEXT, lease_token TEXT, lease_owner TEXT,
  lease_until REAL, not_before REAL NOT NULL DEFAULT 0, result TEXT,
  reason TEXT, cached INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL, started_at REAL, finished_at REAL);
CREATE INDEX IF NOT EXISTS jobs_pick ON jobs(agent, status, priority, created_at);
CREATE INDEX IF NOT EXISTS jobs_parent ON jobs(parent_id);
CREATE INDEX IF NOT EXISTS jobs_ready ON jobs(agent, status, priority DESC, created_at);
CREATE TABLE IF NOT EXISTS starts(agent TEXT, at REAL);
CREATE TABLE IF NOT EXISTS cooldown(agent TEXT PRIMARY KEY, until REAL);
CREATE TABLE IF NOT EXISTS cache(key TEXT PRIMARY KEY, result TEXT, created_at REAL);
CREATE TABLE IF NOT EXISTS override_marks(
  request_id TEXT PRIMARY KEY, job_id TEXT NOT NULL, applied INTEGER NOT NULL, at REAL NOT NULL);
"""


class Backpressure(Exception):
    """The queue is full; submit again later."""


class Unstorable(ValueError):
    """Refused: storing it would change which thing it names, or drop a value."""


def is_text(value):
    """False for text holding a lone surrogate, or argument bytes that are not UTF-8."""
    try:
        value.encode()
    except UnicodeError:
        return False
    return True


def _text(value):
    """Text with every lone surrogate made U+FFFD: JSON can spell one, the database cannot
    hold it. Anything that is not text is returned as it is."""
    return re.sub("[\ud800-\udfff]", "\ufffd", value) if isinstance(value, str) else value


def _distinct(pairs):
    if len(dict(pairs)) < len(pairs):
        raise Unstorable("two keys differ only in a lone surrogate")
    return dict(pairs)


def _dumps(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True)
    text = _text(raw)
    if text != raw:     # keys that were different may be the same now: never merge them
        json.loads(text, object_pairs_hook=_distinct)
    return text


def outcome_unknown(job):
    """True for a dead job that is not safe to rerun and may already have acted.
    `started_at` is used, not `attempts`: a yield gives the attempt back."""
    return job["status"] == "dead" and (
        (job["reason"] or "").startswith("not_retry_safe")
        or (not job["retry_safe"] and job["started_at"] is not None))


class Queue:
    def __init__(self, path, limits=None, clock=time.time):
        self.path = Path(path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.limits = dict(DEFAULT_LIMITS, **(limits or {}))
        self.clock = clock
        con = self._connect()
        try:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript(SCHEMA)
        finally:
            con.close()

    def _connect(self):
        con = sqlite3.connect(str(self.path), timeout=30, isolation_level=None)
        con.row_factory = sqlite3.Row
        return con

    @contextmanager
    def _tx(self):
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            yield con
            con.execute("COMMIT")
        except BaseException:
            if con.in_transaction:
                con.execute("ROLLBACK")
            raise
        finally:
            con.close()

    # ---- submit -------------------------------------------------------

    def submit(self, spec):
        return self.submit_batch([spec])[0]

    def submit_batch(self, specs):
        """All-or-nothing bulk insert. A spec may set "key" and list earlier
        keys (or existing job ids) in "after". Returns job ids in order."""
        batch_id = "b-" + uuid.uuid4().hex[:10]
        with self._tx() as con:
            keys = {}
            ids = []
            for spec in specs:
                job_id = self._insert(con, spec, batch_id, keys)
                if spec.get("key"):
                    keys[spec["key"]] = job_id
                ids.append(job_id)
            return ids

    def _insert(self, con, spec, batch_id, keys, parent=None):
        agent = spec.get("agent")
        if not agent or not isinstance(agent, str):
            raise ValueError("job needs an agent")
        idem = spec.get("idempotency_key")
        # Identifiers are matched exactly, so they are never rewritten as other text is.
        for name, value in (("agent", agent), ("lane", spec.get("lane")),
                            ("idempotency_key", idem)):
            if isinstance(value, str) and not is_text(value):
                raise Unstorable("%s is not valid text" % name)
        if idem:
            row = con.execute("SELECT id FROM jobs WHERE idem_key=?", (idem,)).fetchone()
            if row:
                return row["id"]

        after = []
        for ref in spec.get("after") or []:
            dep = keys.get(ref, ref)
            if isinstance(dep, str) and not is_text(dep):
                raise Unstorable("after is not valid text")
            row = con.execute("SELECT status FROM jobs WHERE id=?", (dep,)).fetchone()
            if not row:
                raise ValueError("unknown dependency: %s" % ref)
            if row["status"] == "dead":
                raise ValueError("dependency is dead-lettered: %s" % ref)
            after.append(dep)

        payload = spec.get("payload") or {}
        context = spec.get("context") or ""
        retry_safe = spec.get("retry_safe", True)
        # "false" is truthy: guessing here could run something twice
        if retry_safe not in (True, False, None):
            raise ValueError("retry_safe must be true or false")
        retry_safe = bool(retry_safe)
        cache_key = None
        # Caching is opt-in and never applies to work with side effects.
        if spec.get("cache") and retry_safe and not spec.get("allow_spawn") and not after:
            cache_key = hashlib.sha256(_dumps(
                [agent, spec.get("title"), payload, context,
                 spec.get("cache_version", "1")]).encode()).hexdigest()

        now = self.clock()
        status, result, cached, finished = "queued", None, 0, None
        if cache_key:
            hit = con.execute("SELECT result FROM cache WHERE key=?", (cache_key,)).fetchone()
            if hit:
                status, result, cached, finished = "done", hit["result"], 1, now

        if status == "queued":
            self._check_capacity(con, agent)

        job_id = "j-" + uuid.uuid4().hex[:12]
        timeout_s = min(float(spec.get("timeout_s", DEFAULT_UNIT_SECONDS)), MAX_UNIT_SECONDS)
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        con.execute(
            "INSERT INTO jobs(id,batch_id,parent_id,depth,agent,lane,title,payload,context,"
            "status,priority,max_attempts,timeout_s,retry_safe,allow_spawn,after_ids,"
            "cache_key,idem_key,result,cached,created_at,finished_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (job_id, batch_id, parent["id"] if parent else None,
             parent["depth"] + 1 if parent else 0, agent, spec.get("lane"),
             _text(spec.get("title") or ""), _dumps(payload), _text(context), status,
             int(spec.get("priority", 0)), int(spec.get("max_attempts", 3)),
             timeout_s, int(retry_safe), int(bool(spec.get("allow_spawn"))),
             _dumps(after), cache_key, idem, result, cached, now, finished))
        return job_id

    def _check_capacity(self, con, agent):
        sql = "SELECT COUNT(*) FROM jobs WHERE status IN ('queued','waiting')"
        if con.execute(sql).fetchone()[0] >= self.limits["max_queued_total"]:
            raise Backpressure("queue full (total)")
        if con.execute(sql + " AND agent=?", (agent,)).fetchone()[0] >= \
                self.limits["max_queued_per_agent"]:
            raise Backpressure("queue full for agent %s" % agent)

    # ---- claim / heartbeat --------------------------------------------

    def claim(self, agent, owner, lease_s=60, concurrency=1, per_minute=None):
        """Lease the next runnable job for an agent, or return None."""
        with self._tx() as con:
            self._reap(con)
            now = self.clock()
            row = con.execute("SELECT until FROM cooldown WHERE agent=?", (agent,)).fetchone()
            if row and row["until"] > now:
                return None
            running = con.execute(
                "SELECT COUNT(*) FROM jobs WHERE agent=? AND status='leased'",
                (agent,)).fetchone()[0]
            if running >= concurrency:
                return None
            con.execute("DELETE FROM starts WHERE at<?", (now - 60,))
            if per_minute and con.execute(
                    "SELECT COUNT(*) FROM starts WHERE agent=?",
                    (agent,)).fetchone()[0] >= per_minute:
                return None
            busy = {r["lane"] for r in con.execute(
                "SELECT lane FROM jobs WHERE status='leased' AND lane IS NOT NULL")}
            # read lazily: a long backlog must not be loaded on every claim
            candidates = con.execute(
                "SELECT * FROM jobs WHERE agent=? AND status='queued' AND not_before<=?"
                " ORDER BY priority DESC, created_at, rowid", (agent, now))
            for job in candidates:
                if job["lane"] is not None and job["lane"] in busy:
                    continue
                deps = json.loads(job["after_ids"])
                done = {}
                for dep in deps:
                    d = con.execute("SELECT status,result FROM jobs WHERE id=?",
                                    (dep,)).fetchone()
                    if d and d["status"] == "done":
                        done[dep] = json.loads(d["result"]) if d["result"] else None
                if len(done) != len(deps):
                    continue
                # Rows stored as queued with an open sub-job may never change state
                # again on their own, so they are caught here.
                if self._await_children(con, job["id"]):
                    continue
                token = uuid.uuid4().hex
                con.execute(
                    "UPDATE jobs SET status='leased',lease_token=?,lease_owner=?,"
                    "lease_until=?,started_at=COALESCE(started_at,?),attempts=attempts+1"
                    " WHERE id=?", (token, owner, now + lease_s, now, job["id"]))
                con.execute("INSERT INTO starts VALUES(?,?)", (agent, now))
                out = self._public(con.execute(
                    "SELECT * FROM jobs WHERE id=?", (job["id"],)).fetchone())
                out["lease_token"] = token
                out["dep_results"] = done
                out["child_results"] = self._children(con, job["id"])
                return out
            return None

    def heartbeat(self, job_id, token, lease_s=60, checkpoint=None, progress=None):
        """Renew a lease and optionally save progress. False = lease lost."""
        with self._tx() as con:
            if not self._owned(con, job_id, token):
                return False
            con.execute("UPDATE jobs SET lease_until=? WHERE id=?",
                        (self.clock() + lease_s, job_id))
            if checkpoint is not None:
                con.execute("UPDATE jobs SET checkpoint=? WHERE id=?",
                            (_dumps(checkpoint), job_id))
            if progress is not None:
                con.execute("UPDATE jobs SET progress=? WHERE id=?",
                            (_text(str(progress)[:500]), job_id))
            return True

    def _owned(self, con, job_id, token):
        return con.execute(
            "SELECT * FROM jobs WHERE id=? AND lease_token=? AND status='leased'",
            (job_id, token)).fetchone()

    def reap(self):
        with self._tx() as con:
            self._reap(con)

    def _reap(self, con):
        for job in con.execute("SELECT * FROM jobs WHERE status='leased' AND lease_until<?",
                               (self.clock(),)).fetchall():
            # The worker vanished. Unsafe work may already have acted: do not rerun.
            self._retry(con, job, "lease_expired", resumed=False)

    # ---- outcomes -----------------------------------------------------

    def complete(self, job_id, token, result, spawn=None):
        with self._tx() as con:
            job = self._owned(con, job_id, token)
            if not job:
                return False
            if spawn:
                return self._spawn(con, job, spawn, result)
            now = self.clock()
            con.execute(
                "UPDATE jobs SET status='done',result=?,finished_at=?,lease_token=NULL,"
                "reason=NULL WHERE id=?", (_dumps(result), now, job_id))
            if job["cache_key"]:
                con.execute("INSERT OR REPLACE INTO cache VALUES(?,?,?)",
                            (job["cache_key"], _dumps(result), now))
            self._finished(con, job_id)
            return True

    def _spawn(self, con, job, specs, result):
        problem = None
        if not job["allow_spawn"]:
            problem = "spawn_not_authorized"
        elif job["depth"] >= self.limits["max_depth"]:
            problem = "spawn_depth_exceeded"
        elif len(specs) > self.limits["max_children"]:
            problem = "spawn_too_many_children"
        elif con.execute("SELECT 1 FROM jobs WHERE parent_id=?", (job["id"],)).fetchone():
            problem = "spawn_already_used"
        if not problem:
            con.execute("SAVEPOINT spawn")
            try:
                keys = {}
                for spec in specs:
                    child = dict(spec)
                    child.pop("idempotency_key", None)
                    # A child never gets more rights than its parent.
                    child["retry_safe"] = bool(job["retry_safe"]) and child.get("retry_safe", True)
                    child.setdefault("agent", job["agent"])
                    child_id = self._insert(con, child, job["batch_id"], keys, parent=job)
                    if child.get("key"):
                        keys[child["key"]] = child_id
                con.execute("RELEASE spawn")
            except (ValueError, TypeError, AttributeError, Backpressure) as exc:
                con.execute("ROLLBACK TO spawn")
                con.execute("RELEASE spawn")
                problem = "spawn_rejected: %s" % exc
        if problem:
            self._kill(con, job["id"], problem)
            return False
        con.execute(
            "UPDATE jobs SET status='waiting',lease_token=NULL,result=?,"
            "attempts=attempts-1 WHERE id=?", (_dumps(result), job["id"]))
        self._wake_parent(con, job["id"])   # children may all be cache hits
        return True

    def _cap(self):
        limit = self.limits["max_continuations"]
        return DEFAULT_LIMITS["max_continuations"] if limit is None else limit

    def yield_(self, job_id, token, checkpoint=None, advanced=False):
        """The worker stops on purpose before its deadline and wants to resume."""
        with self._tx() as con:
            job = self._owned(con, job_id, token)
            if not job:
                return False
            if checkpoint is not None:
                con.execute("UPDATE jobs SET checkpoint=? WHERE id=?",
                            (_dumps(checkpoint), job_id))
            free = advanced and self.limits["max_continuations"] is None
            if not free and job["continuations"] >= self._cap():
                self._kill(con, job_id, "too_many_continuations")
                return False
            con.execute(
                "UPDATE jobs SET status='queued',lease_token=NULL,"
                "attempts=attempts-1,continuations=continuations+? WHERE id=?",
                (int(not free), job_id))
            self._await_children(con, job_id)
            return True

    def fail(self, job_id, token, reason, resumed=False, retry=True):
        """Record a failed attempt. resumed=True means the checkpoint advanced,
        so the attempt is not counted against max_attempts."""
        with self._tx() as con:
            job = self._owned(con, job_id, token)
            if not job:
                return False
            if not retry:
                self._kill(con, job_id, reason)
            else:
                self._retry(con, job, reason, resumed)
            return True

    def release(self, job_id, token, cooldown_s=0, reason=None):
        """Hand a job back without penalty (rate limited, or worker shutdown)."""
        with self._tx() as con:
            job = self._owned(con, job_id, token)
            if not job:
                return False
            if not job["retry_safe"]:
                self._kill(con, job_id, "not_retry_safe: %s" % (reason or "released"))
                return True
            if job["continuations"] >= self._cap():
                self._kill(con, job_id, "too_many_continuations: %s" % (reason or "released"))
                return True
            until = self.clock() + cooldown_s
            con.execute(
                "UPDATE jobs SET status='queued',lease_token=NULL,not_before=?,reason=?,"
                "attempts=attempts-1,continuations=continuations+? WHERE id=?",
                (until, _text(reason), 1 if cooldown_s else 0, job_id))
            self._await_children(con, job_id)
            if cooldown_s:
                con.execute("INSERT OR REPLACE INTO cooldown VALUES(?,?)",
                            (job["agent"], until))
            return True

    def _retry(self, con, job, reason, resumed):
        if not job["retry_safe"]:
            return self._kill(con, job["id"], "not_retry_safe: %s" % reason)
        free = resumed and self.limits["max_continuations"] is None
        resumed = free or (resumed and job["continuations"] < self._cap())
        if not resumed and job["attempts"] >= job["max_attempts"]:
            return self._kill(con, job["id"], reason)
        wait = 0 if resumed else self.limits["backoff_seconds"] * 2 ** max(job["attempts"] - 1, 0)
        con.execute(
            "UPDATE jobs SET status='queued',lease_token=NULL,not_before=?,reason=?,"
            "attempts=attempts-?,continuations=continuations+? WHERE id=?",
            (self.clock() + wait, _text(reason), int(resumed), int(resumed and not free), job["id"]))
        self._end_outage(con, job["id"])    # not an outage failure: any outage is over
        self._await_children(con, job["id"])

    def _kill(self, con, job_id, reason):
        con.execute("UPDATE jobs SET status='dead',reason=?,finished_at=?,lease_token=NULL"
                    " WHERE id=?", (_text(reason[:2000]), self.clock(), job_id))
        self._finished(con, job_id)

    def _finished(self, con, job_id):
        job = con.execute("SELECT status,parent_id FROM jobs WHERE id=?", (job_id,)).fetchone()
        if job["status"] == "dead":
            for dep in con.execute(
                    "SELECT id FROM jobs WHERE status='queued' AND after_ids LIKE ?",
                    ('%"' + job_id + '"%',)).fetchall():
                self._kill(con, dep["id"], "dependency_failed: %s" % job_id)
        if job["parent_id"]:
            self._wake_parent(con, job["parent_id"])

    def _wake_parent(self, con, parent_id):
        open_children = con.execute(
            "SELECT COUNT(*) FROM jobs WHERE parent_id=? AND status NOT IN ('done','dead')",
            (parent_id,)).fetchone()[0]
        if not open_children:
            if con.execute("UPDATE jobs SET status='queued' WHERE id=? AND status='waiting'",
                           (parent_id,)).rowcount:
                self._end_outage(con, parent_id)    # waiting was not outage time

    def _await_children(self, con, job_id):
        """A queued job with an unfinished sub-job waits for it instead. A leased
        one is left alone: its attempt may finish, and this is applied if it
        comes back to the queue. True if the job was put to waiting."""
        return con.execute(
            "UPDATE jobs SET status='waiting' WHERE id=? AND status='queued' AND EXISTS"
            " (SELECT 1 FROM jobs AS child WHERE child.parent_id=jobs.id"
            " AND child.status NOT IN ('done','dead'))", (job_id,)).rowcount == 1

    def _end_outage(self, con, job_id):
        """Forget when the router first deferred this job, so that the next outage
        is timed from its own start."""
        payload = json.loads(con.execute(
            "SELECT payload FROM jobs WHERE id=?", (job_id,)).fetchone()["payload"])
        hub = payload.get("hub") if isinstance(payload, dict) else None
        if isinstance(hub, dict) and hub.pop("first_deferred", None) is not None:
            hub.pop("retry_due", None)
            con.execute("UPDATE jobs SET payload=? WHERE id=?", (_dumps(payload), job_id))

    def _children(self, con, job_id):
        return [{"id": r["id"], "title": r["title"], "status": r["status"],
                 "result": json.loads(r["result"]) if r["result"] else None,
                 "reason": r["reason"]}
                for r in con.execute(
                    "SELECT * FROM jobs WHERE parent_id=? ORDER BY rowid", (job_id,))]

    # ---- operator and router controls ---------------------------------

    def owned(self, job_id, token):
        """The leased job with its dependency and child results, or None."""
        with self._tx() as con:
            row = self._owned(con, job_id, token)
            if not row:
                return None
            out = self._public(row)
            out["dep_results"] = {}
            for dep in out["after_ids"]:
                d = con.execute("SELECT result FROM jobs WHERE id=?", (dep,)).fetchone()
                out["dep_results"][dep] = json.loads(d["result"]) if d and d["result"] else None
            out["child_results"] = self._children(con, job_id)
            return out

    def has_ready(self, agent):
        """Cheap read-only check so idle pollers do not take the write lock."""
        con = self._connect()
        try:
            return con.execute(
                "SELECT 1 FROM jobs WHERE agent=? AND status='queued' AND not_before<=? LIMIT 1",
                (agent, self.clock())).fetchone() is not None
        finally:
            con.close()

    def cooldown(self, agent, seconds):
        """Circuit breaker: no new claims for this agent for a while."""
        with self._tx() as con:
            con.execute("INSERT OR REPLACE INTO cooldown VALUES(?,?)",
                        (agent, self.clock() + seconds))

    def cooldowns(self):
        con = self._connect()
        try:
            return {r["agent"]: r["until"] for r in con.execute(
                "SELECT agent,until FROM cooldown WHERE until>?", (self.clock(),))}
        finally:
            con.close()

    def defer(self, job_id, token, delay, payload, reason):
        """Hand a job back because the provider is down. Costs no attempt and no
        continuation; the caller decides when an outage has lasted too long."""
        with self._tx() as con:
            job = self._owned(con, job_id, token)
            if not job:
                return False
            if not job["retry_safe"]:
                self._kill(con, job_id, "not_retry_safe: %s" % reason)
                return True
            con.execute(
                "UPDATE jobs SET status='queued',lease_token=NULL,not_before=?,reason=?,"
                "attempts=attempts-1,payload=? WHERE id=?",
                (self.clock() + delay, _text(reason[:2000]), _dumps(payload), job_id))
            self._await_children(con, job_id)
            return True

    def reassign(self, job_id, token, agent, payload, reason):
        """Fail over a leased job to another agent with fresh attempts."""
        with self._tx() as con:
            job = self._owned(con, job_id, token)
            if not job or not job["retry_safe"]:
                return False
            if agent != job["agent"]:       # note when the earlier agent lost it
                released = (payload or {}).get("_released")
                released = dict(released) if isinstance(released, dict) else {}
                released[job["agent"]] = self.clock()
                payload = dict(payload or {}, _released=released)
            con.execute(
                "UPDATE jobs SET status='queued',agent=?,payload=?,reason=?,lease_token=NULL,"
                "attempts=0,not_before=0,cache_key=NULL WHERE id=?",
                (agent, _dumps(payload), _text(reason[:2000]), job_id))
            self._await_children(con, job_id)
            return True

    def move_waiting(self, agent, targets, reason, limit=500):
        """Move hub jobs that have not started from one agent to others, in turn.
        Returns (job id, new agent) pairs."""
        moved = []
        with self._tx() as con:
            rows = con.execute(
                "SELECT id,payload FROM jobs WHERE agent=? AND status='queued' AND attempts=0"
                " AND retry_safe=1 ORDER BY priority DESC,created_at LIMIT ?",
                (agent, limit)).fetchall()
            for row in rows:
                payload = json.loads(row["payload"])
                hub = payload.get("hub") if isinstance(payload, dict) else None
                if hub is None:
                    continue
                tried = set(hub.get("tried", [])) | {agent}
                options = [t for t in targets if t not in tried]
                if not options:
                    continue
                target = options[len(moved) % len(options)]
                payload["hub"] = dict(hub, tried=sorted(tried), deferrals=0)
                con.execute(
                    "UPDATE jobs SET agent=?,payload=?,reason=?,not_before=0,cache_key=NULL"
                    " WHERE id=?", (target, _dumps(payload), reason[:2000], row["id"]))
                moved.append((row["id"], target))
        return moved

    def set_priority(self, job_id, priority):
        with self._tx() as con:
            return con.execute(
                "UPDATE jobs SET priority=? WHERE id=? AND status IN ('queued','waiting')",
                (int(priority), job_id)).rowcount == 1

    def cancel(self, job_id):
        """Stop an unfinished job and its unfinished sub-jobs. A running worker loses
        its lease and kills its process."""
        with self._tx() as con:
            if not con.execute("SELECT 1 FROM jobs WHERE id=? AND status IN "
                               "('queued','waiting','leased')", (job_id,)).fetchone():
                return False
            stack = [job_id]
            while stack:
                current = stack.pop()
                stack += [r["id"] for r in con.execute(
                    "SELECT id FROM jobs WHERE parent_id=?", (current,))]
                row = con.execute("SELECT status FROM jobs WHERE id=?", (current,)).fetchone()
                if row and row["status"] in ("queued", "leased", "waiting"):
                    self._kill(con, current, "canceled")
            return True

    def list(self, status=None, agent=None, limit=100, offset=0, where=None, value=None,
             owner=None):
        """Jobs, newest first; queued ones in the order they will run. `where` is
        a fixed column expression chosen by code, never by a request."""
        clauses, args = [], []
        for column, wanted in (("status", status), ("agent", agent), (where, value)):
            if column and wanted:
                clauses.append("%s=?" % column)
                args.append(wanted)
        if owner:
            clauses.append("json_extract(payload, '$.hub.owner')=?")
            args.append(owner)
        order = "priority DESC, created_at, rowid" if status == "queued" else \
            "created_at DESC, rowid DESC"
        con = self._connect()
        try:
            rows = con.execute(
                "SELECT * FROM jobs%s ORDER BY %s LIMIT ? OFFSET ?"
                % (" WHERE " + " AND ".join(clauses) if clauses else "", order),
                args + [max(1, min(int(limit), 500)), max(0, int(offset))]).fetchall()
            return [self._public(r) for r in rows]
        finally:
            con.close()

    # ---- DLQ / inspection ---------------------------------------------

    def state_hash(self, job):
        """What a person saw when they confirmed an override. `job` is from get()."""
        return hashlib.sha256(_dumps([job[k] for k in (
            "id", "agent", "title", "payload", "context", "after_ids", "retry_safe",
            "attempts", "reason", "started_at", "finished_at")]).encode()).hexdigest()

    def unknown_cancelled(self):
        """Every job cancelled after it may have acted, however old."""
        con = self._connect()
        try:
            return [self._public(r) for r in con.execute(
                "SELECT * FROM jobs WHERE status='dead' AND reason='canceled' AND retry_safe=0"
                " AND started_at IS NOT NULL")]
        finally:
            con.close()

    def _mark(self, con, request_id):
        return con.execute("SELECT applied FROM override_marks WHERE request_id=?",
                           (request_id,)).fetchone()

    def settle_override(self, request_id, job_id):
        """Did that override requeue the job? If not, it is now barred from doing so.
        None when the job is gone, so nothing can be shown either way."""
        with self._tx() as con:
            mark = self._mark(con, request_id)
            if mark:
                return bool(mark["applied"])
            if not con.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone():
                return None
            con.execute("INSERT INTO override_marks VALUES(?,?,0,?)",
                        (request_id, job_id, self.clock()))
            return False

    def requeue(self, job_id, override=None, request_id=None):
        """Revive a dead job, plus anything that died only because of it.

        A job with an unknown outcome is refused unless `override` is the
        state_hash of the job as it is now. A cancelled one is always refused.
        `request_id` is recorded in the same transaction, see settle_override.
        Returns how many jobs were revived, or False if refused."""
        with self._tx() as con:
            if request_id and self._mark(con, request_id):
                return False
            row = con.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not row:
                return False
            job = self._public(row)
            if outcome_unknown(job):
                if job["reason"] == "canceled" or override != self.state_hash(job):
                    return False
            elif override is not None:
                return False
            for dep in job["after_ids"]:
                if con.execute("SELECT 1 FROM jobs WHERE id=? AND status='dead'",
                               (dep,)).fetchone():
                    return False    # requeue the failed dependency instead
            cur = con.execute(
                "UPDATE jobs SET status='queued',attempts=0,continuations=0,reason=NULL,"
                "not_before=0,finished_at=NULL WHERE id=? AND status='dead'", (job_id,))
            if not cur.rowcount:
                return False
            if request_id:
                con.execute("INSERT INTO override_marks VALUES(?,?,1,?)",
                            (request_id, job_id, self.clock()))
            revived, stack = [job_id], [job_id]
            while stack:
                reason = "dependency_failed: %s" % stack.pop()
                for r in con.execute("SELECT id FROM jobs WHERE reason=?", (reason,)).fetchall():
                    if con.execute(
                            "UPDATE jobs SET status='queued',reason=NULL,finished_at=NULL"
                            " WHERE id=? AND (retry_safe=1 OR started_at IS NULL)",
                            (r["id"],)).rowcount:
                        revived.append(r["id"])
                    stack.append(r["id"])
            # A parent with an unfinished sub-job waits for it, whichever of the two
            # was revived, and in whichever order.
            for revived_id in revived:
                self._end_outage(con, revived_id)
                self._await_children(con, revived_id)
                self._await_children(con, con.execute(
                    "SELECT parent_id FROM jobs WHERE id=?", (revived_id,)).fetchone()[0])
            return len(revived)

    def _public(self, row):
        job = dict(row)
        for key in ("payload", "after_ids", "checkpoint", "result"):
            job[key] = json.loads(job[key]) if job[key] else None
        job.pop("lease_token", None)
        return job

    def get(self, job_id):
        con = self._connect()
        try:
            row = con.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            return self._public(row) if row else None
        finally:
            con.close()

    def metrics(self):
        self.reap()
        now = self.clock()
        con = self._connect()
        try:
            depth = {}
            for r in con.execute("SELECT agent,status,COUNT(*) n FROM jobs GROUP BY 1,2"):
                depth.setdefault(r["agent"], {})[r["status"]] = r["n"]
            rows = con.execute(
                "SELECT created_at,started_at,finished_at FROM jobs WHERE status='done'"
                " AND cached=0 AND finished_at>?", (now - 3600,)).fetchall()
            dead = [dict(r) for r in con.execute(
                "SELECT id,agent,title,reason,finished_at FROM jobs WHERE status='dead'"
                " ORDER BY finished_at DESC LIMIT 50")]
            hits = con.execute("SELECT COUNT(*) FROM jobs WHERE cached=1").fetchone()[0]
        finally:
            con.close()

        def pct(values, p):
            values = sorted(values)
            return round(values[int(p * (len(values) - 1))], 2) if values else None

        waits = [r["started_at"] - r["created_at"] for r in rows]
        runs = [r["finished_at"] - r["started_at"] for r in rows]
        return {
            "depth": depth,
            "throughput": {"done_5m": sum(r["finished_at"] > now - 300 for r in rows),
                           "done_1h": len(rows)},
            "latency_s": {"wait_p50": pct(waits, .5), "wait_p95": pct(waits, .95),
                          "run_p50": pct(runs, .5), "run_p95": pct(runs, .95)},
            "cache_hits": hits,
            "dead_letter": dead,
        }


def chunk(spec, items, seconds_per_item, unit_seconds=240, parallel=False):
    """Split a task over a list into units estimated to fit under unit_seconds.

    The estimate is the caller's. Sequential chunks are chained with "after";
    parallel chunks are independent.
    """
    if seconds_per_item <= 0 or not 0 < unit_seconds <= MAX_UNIT_SECONDS:
        raise ValueError("seconds_per_item must be > 0 and unit_seconds in (0, 299]")
    if seconds_per_item > unit_seconds:
        raise ValueError("one item is longer than a unit; split the items first")
    size = int(unit_seconds // seconds_per_item)
    base = spec.get("key") or "c-" + uuid.uuid4().hex[:8]
    total = -(-len(items) // size)
    out = []
    for i in range(total):
        unit = dict(spec)
        unit["key"] = "%s-%d" % (base, i + 1)
        unit["title"] = "%s [%d/%d]" % (spec.get("title", ""), i + 1, total)
        unit["payload"] = dict(spec.get("payload") or {}, items=items[i * size:(i + 1) * size])
        if spec.get("idempotency_key"):
            unit["idempotency_key"] = "%s-%d" % (spec["idempotency_key"], i + 1)
        if not parallel and out:
            unit["after"] = list(spec.get("after") or []) + [out[-1]["key"]]
        out.append(unit)
    return out
