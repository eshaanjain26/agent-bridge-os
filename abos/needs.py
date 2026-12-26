"""Needs-you items: everything waiting on a person.

Kinds: question, approval, quota_block, dead_letter, unknown_outcome.
States: pending, answered, approved, denied, expired, cancelled, superseded.

An approval is bound to one job, one agent, the hash of one exact action, an
expiry and a policy version. It can be used once, through `authorize`, and
anything that does not match exactly is refused. Every state change is written
to the ledger in the same transaction.
"""
import uuid

from .ledger import Conflict, LedgerError, canonical, digest, scrub
from .vault import storable

POLICY_VERSION = "approval-v1"
KINDS = ("question", "approval", "quota_block", "dead_letter", "unknown_outcome")
STATES = ("pending", "answered", "approved", "denied", "expired", "cancelled", "superseded")
# lower is more urgent: work that may already have acted comes first
PRIORITY = {"unknown_outcome": 0, "approval": 1, "question": 2, "dead_letter": 3, "quota_block": 4}
DECISIONS = {"answer": "answered", "approve": "approved", "deny": "denied", "cancel": "cancelled",
             "retry": "answered"}
TTL_MIN, TTL_MAX, APPROVAL_TTL = 30, 7 * 86400, 3600
MAX_ACTION = 8 * 1024
MAX_PENDING_PER_AGENT = 100

SCHEMA = """
CREATE TABLE IF NOT EXISTS items(
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, state TEXT NOT NULL, priority INTEGER NOT NULL,
  job_id TEXT NOT NULL, agent TEXT NOT NULL, title TEXT NOT NULL, detail TEXT NOT NULL,
  source TEXT NOT NULL, source_key TEXT, idem_key TEXT, request_hash TEXT, requested_by TEXT,
  action TEXT, action_hash TEXT, policy_version TEXT, expires_at REAL,
  answer TEXT, decided_by TEXT, decided_at REAL, consumed_at REAL, superseded_by TEXT,
  created REAL NOT NULL, updated REAL NOT NULL, created_seq INTEGER NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS items_idem ON items(agent, idem_key);
CREATE INDEX IF NOT EXISTS items_state ON items(state, priority);
CREATE INDEX IF NOT EXISTS items_source ON items(source, source_key);
CREATE TABLE IF NOT EXISTS synced(source TEXT PRIMARY KEY, revision INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS overrides(
  request_id TEXT PRIMARY KEY, item_id TEXT NOT NULL, request_hash TEXT NOT NULL,
  status TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL, created REAL NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS overrides_once ON overrides(item_id) WHERE status!='failed';
"""


class NeedsError(LedgerError):
    pass


class Unknown(NeedsError):
    pass


class Refused(NeedsError):
    """The action must not run."""


class Full(NeedsError):
    pass


def action_hash(action):
    return digest(action)


def _text(value, name, limit, required=False):
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise NeedsError("%s must be text." % name)
    value = value.strip()
    if required and not value:
        raise NeedsError("%s is required." % name)
    if len(value) > limit:
        raise NeedsError("%s is longer than %d characters." % (name, limit))
    return value


class Needs:
    def __init__(self, ledger, audit=None):
        """`audit` is Store.audit, or anything that takes (action, **fields)."""
        self.ledger, self.db, self.clock = ledger, ledger.db, ledger.clock
        self.audit = audit or (lambda action, **fields: None)
        con = self.db.connect()
        try:
            con.executescript(SCHEMA)
        finally:
            con.close()

    # ---- internals ----------------------------------------------------

    def _log(self, con, item, kind, actor, **extra):
        payload = dict({"item": item["id"], "kind": item["kind"]}, **extra)
        if item["action_hash"]:
            payload.update(action_hash=item["action_hash"],
                           policy_version=item["policy_version"], expires_at=item["expires_at"])
        return self.ledger.append(item["job_id"], kind, actor, item["agent"], payload, con=con)

    def _insert(self, con, fields, actor):
        now = self.clock()
        item = dict.fromkeys(("source_key", "idem_key", "request_hash", "requested_by",
                              "action", "action_hash",
                              "policy_version", "expires_at", "answer", "decided_by",
                              "decided_at", "consumed_at", "superseded_by"))
        item.update(fields, id="ny-" + uuid.uuid4().hex[:16], state="pending",
                    priority=PRIORITY[fields["kind"]], created=now, updated=now)
        event = self._log(con, item, "needs.created" if item["kind"] != "approval"
                          else "decision.approval_requested", actor, title=item["title"])
        item["created_seq"] = event["seq"]
        columns = sorted(item)
        con.execute("INSERT INTO items(%s) VALUES(%s)"
                    % (",".join(columns), ",".join("?" * len(columns))),
                    [item[c] for c in columns])
        return item

    def _set(self, con, item, state, event, actor, **changes):
        changes.update(state=state, updated=self.clock())
        item.update(changes)
        con.execute("UPDATE items SET %s WHERE id=?" % ",".join(c + "=?" for c in changes),
                    list(changes.values()) + [item["id"]])
        self._log(con, item, event, actor, state=state)

    def _load(self, con, item_id):
        row = con.execute("SELECT * FROM items WHERE id=?", (str(item_id),)).fetchone()
        if not row:
            raise Unknown("Unknown item.")
        return dict(row)

    def _expire(self, con):
        now = self.clock()
        for row in con.execute(
                "SELECT * FROM items WHERE expires_at<=? AND (state='pending' OR "
                "(state='approved' AND consumed_at IS NULL))", (now,)).fetchall():
            self._set(con, dict(row), "expired", "decision.expired", "system")

    def expire(self):
        with self.db.tx() as con:
            self._expire(con)

    def _view(self, item, **extra):
        out = {k: item[k] for k in
               ("id", "kind", "state", "priority", "job_id", "agent", "title", "detail", "source",
                "action_hash", "policy_version", "expires_at", "answer", "decided_by",
                "decided_at", "consumed_at", "superseded_by", "requested_by", "source_key",
                "created", "updated")}
        out["action"] = item["action"]
        out.update(extra)
        return out

    # ---- requests from agents -----------------------------------------

    def _request(self, kind, job_id, agent, title, detail, idempotency_key, expires_in,
                 actor, action=None):
        clean = self.ledger.clean
        agent = _text(agent, "agent", 60, True)
        key = _text(idempotency_key, "idempotency_key", 120, True)
        title = clean(_text(title, "title", 200, True))
        detail = clean(_text(detail, "detail", 4000))
        hashed, text = None, None
        if kind == "approval":
            if not isinstance(action, dict) or not action:
                raise NeedsError("action must be a non-empty object.")
            text = canonical(action)
            if len(text) > MAX_ACTION:
                raise NeedsError("action is too large.")
            # not rewritten: authorize must match the action exactly as it was asked
            if storable(text) != text:
                raise NeedsError("action holds a lone surrogate. Send plain text.")
            # the approver must see exactly what is hashed, so secrets cannot be hidden in it
            if scrub(action, clean) != action:
                raise NeedsError("action appears to contain a secret. Refer to it by name.")
            hashed = action_hash(action)
            expires_in = APPROVAL_TTL if expires_in is None else expires_in
        if expires_in is not None and (isinstance(expires_in, bool)
                                       or not isinstance(expires_in, (int, float))
                                       or not TTL_MIN <= expires_in <= TTL_MAX):
            raise NeedsError("expires_in must be %d to %d seconds." % (TTL_MIN, TTL_MAX))
        request = digest([kind, job_id, hashed or [title, detail]])
        replaced = []
        with self.db.tx() as con:
            self._expire(con)
            old = con.execute("SELECT * FROM items WHERE agent=? AND idem_key=?",
                              (agent, key)).fetchone()
            if old:
                if old["request_hash"] != request:
                    raise Conflict("That idempotency key was used for a different request.")
                return self._view(dict(old), duplicate=True)
            if con.execute("SELECT COUNT(*) FROM items WHERE state='pending' AND agent=? AND "
                           "source='api'", (agent,)).fetchone()[0] >= MAX_PENDING_PER_AGENT:
                raise Full("This agent already has too many pending items.")
            if kind == "approval":
                # one live approval per job and agent: a changed action voids the old one
                replaced = [dict(r) for r in con.execute(
                    "SELECT * FROM items WHERE kind='approval' AND job_id=? AND agent=? AND "
                    "consumed_at IS NULL AND state IN ('pending','approved')",
                    (job_id, agent))]
            item = self._insert(con, {
                "kind": kind, "job_id": job_id, "agent": agent, "title": title, "detail": detail,
                "source": "api", "idem_key": key, "request_hash": request, "action": text,
                "requested_by": actor,
                "action_hash": hashed, "policy_version": POLICY_VERSION if hashed else None,
                "expires_at": None if expires_in is None else self.clock() + expires_in}, actor)
            for other in replaced:
                self._set(con, other, "superseded", "decision.superseded", actor,
                          superseded_by=item["id"])
        self.audit("needs.requested", item=item["id"], kind=kind, task=job_id, agent=agent,
                   by=actor, action_hash=hashed or "")
        return self._view(item, duplicate=False)

    def ask(self, job_id, agent, title, idempotency_key, detail="", expires_in=None, actor="local"):
        return self._request("question", job_id, agent, title, detail, idempotency_key,
                             expires_in, actor)

    def request_approval(self, job_id, agent, title, action, idempotency_key, detail="",
                         expires_in=None, actor="local"):
        return self._request("approval", job_id, agent, title, detail, idempotency_key,
                             expires_in, actor, action)

    # ---- decisions by a person ----------------------------------------

    def decide(self, item_id, decision, actor, answer=None, seen_hash=None):
        """Repeating a decision returns the item with duplicate=True and records
        nothing. A different decision on a closed item is a conflict."""
        if decision not in DECISIONS:
            raise NeedsError("Unknown decision.")
        answer = self.ledger.clean(_text(answer, "answer", 4000, decision == "answer")) or None
        problem, duplicate = None, False
        with self.db.tx() as con:
            self._expire(con)
            item = self._load(con, item_id)
            state, kind = item["state"], item["kind"]
            target = DECISIONS[decision]
            if decision in ("approve", "deny") and kind != "approval":
                raise NeedsError("Only approvals can be approved or denied.")
            if decision == "answer" and kind not in ("question", "unknown_outcome"):
                raise NeedsError("This item does not take an answer.")
            if decision == "approve" and seen_hash != item["action_hash"]:
                problem = Conflict("The action shown is not the action on file. Reload.")
            elif state == target and (answer is None or answer == item["answer"]):
                duplicate = True
            elif state == "expired":
                problem = Refused("This item expired. Nothing will run.")
            elif not (state == "pending" or (decision == "cancel" and state == "approved"
                                             and item["consumed_at"] is None)):
                problem = Conflict("This item is already %s." % state)
            else:
                self._set(con, item, target, "decision." + target, actor, answer=answer,
                          decided_by=actor, decided_at=self.clock())
        if problem:
            raise problem
        if not duplicate:
            self.audit("needs." + target, item=item["id"], task=item["job_id"],
                       agent=item["agent"], by=actor, action_hash=item["action_hash"] or "")
        return self._view(item, duplicate=duplicate)

    def authorize(self, item_id, job_id, agent, action, actor="local"):
        """Call this immediately before acting. Returns only if the exact action
        is approved, unexpired and unused, and marks it used."""
        reason = None
        with self.db.tx() as con:
            self._expire(con)
            item = self._load(con, item_id)
            if item["kind"] != "approval":
                reason = "This item is not an approval."
            elif (item["job_id"], item["agent"]) != (job_id, agent):
                reason = "The approval belongs to a different job or agent."
            elif not isinstance(action, dict) or action_hash(action) != item["action_hash"]:
                reason = "The action changed after it was requested."
                if item["state"] in ("pending", "approved") and item["consumed_at"] is None:
                    self._set(con, item, "superseded", "decision.invalidated", actor)
            elif item["policy_version"] != POLICY_VERSION:
                reason = "The approval policy changed."
            elif item["state"] != "approved":
                reason = "The approval is %s." % item["state"]
            elif item["consumed_at"] is not None:
                reason = "The approval was already used."
            if reason:
                self._log(con, item, "decision.refused", actor, reason=reason)
            else:
                self._set(con, item, "approved", "decision.consumed", actor,
                          consumed_at=self.clock())
        self.audit("needs.refused" if reason else "needs.consumed", item=item["id"],
                   task=job_id, agent=agent, by=actor)
        if reason:
            raise Refused(reason)
        return self._view(item)

    # ---- running an unknown outcome again -----------------------------

    def override(self, item_id, actor, reason, request_id, job_hash, run):
        """Run an unknown-outcome job again, at most once per item. `run` puts it
        back in the queue and returns False if it could not. The claim is
        committed first, so a crash in between leaves the item closed until
        `reconcile` learns from the queue what happened."""
        reason = self.ledger.clean(_text(reason, "reason", 1000, True))
        request_id = _text(request_id, "request_id", 120, True)
        job_hash = _text(job_hash, "job_hash", 64, True)
        request = digest([item_id, actor, reason, job_hash])
        extra = {"reason": reason, "request_id": request_id}
        with self.db.tx() as con:
            self._expire(con)
            item = self._load(con, item_id)
            old = con.execute("SELECT * FROM overrides WHERE request_id=?",
                              (request_id,)).fetchone()
            if old:
                if old["request_hash"] != request:
                    raise Conflict("That request id was used for a different override.")
                if old["status"] == "done":
                    return self._view(item, duplicate=True)
                if old["status"] == "failed":
                    raise Conflict("That override was refused. Reload before trying again.")
            if con.execute("SELECT 1 FROM overrides WHERE item_id=? AND status!='failed'",
                           (item_id,)).fetchone():
                raise Conflict("An override was already used or interrupted for this item. "
                               "Check the queue.")
            if item["kind"] != "unknown_outcome" or item["state"] not in ("pending", "answered"):
                raise Conflict("Only an open unknown outcome can be run again.")
            con.execute("INSERT INTO overrides VALUES(?,?,?,?,?,?,?)",
                        (request_id, item_id, request, "started", actor, reason, self.clock()))
            self._log(con, item, "decision.override_started", actor, job_hash=job_hash, **extra)
        ran = run(item)
        item = self._settle(item_id, ran, actor, dict(extra, job_hash=job_hash))
        if not ran:
            raise Conflict("The queue refused: the job changed or cannot run. Reload.")
        return self._view(item, duplicate=False)

    def _settle(self, item_id, ran, actor, extra):
        """Record how a started override ended. Does nothing if already recorded."""
        with self.db.tx() as con:
            item = self._load(con, item_id)
            first = con.execute(
                "UPDATE overrides SET status=? WHERE request_id=? AND status='started'",
                ("done" if ran else "failed", extra["request_id"])).rowcount
            if not first:
                return item
            if ran:
                changes = {"state": "answered", "decided_by": actor,
                           "decided_at": self.clock(), "updated": self.clock()}
                item.update(changes)
                con.execute("UPDATE items SET %s WHERE id=?"
                            % ",".join(c + "=?" for c in changes),
                            list(changes.values()) + [item_id])
            self._log(con, item, "decision.override" if ran else "decision.override_failed",
                      actor, **extra)
        self.audit("needs.override" if ran else "needs.override_failed", item=item["id"],
                   task=item["job_id"], agent=item["agent"], by=actor,
                   **{k: v for k, v in extra.items() if k != "job_hash"})
        return item

    def reconcile(self, outcome):
        """Settle overrides that were interrupted. `outcome(item, request_id)` asks
        the queue: True it ran, False it did not and now cannot, None cannot tell.
        Returns how many are still unsettled. Call only while no override is running."""
        unsettled = 0
        for row in self.db.rows("SELECT * FROM overrides WHERE status='started'"):
            try:
                with self.db.tx() as con:
                    item = self._load(con, row["item_id"])
                ran = outcome(item, row["request_id"])
                if ran is None:
                    unsettled += 1
                    continue
                self._settle(item["id"], ran, row["actor"],
                             {"reason": row["reason"], "request_id": row["request_id"],
                              "recovered": True})
            except Exception:       # stays closed: better than running it twice
                unsettled += 1
        return unsettled

    def overridden(self, item_id):
        return bool(self.db.rows(
            "SELECT 1 FROM overrides WHERE item_id=? AND status!='failed'", item_id))

    # ---- items derived from queue and task state ----------------------

    def sync(self, source, found, revision, complete):
        """Merge one snapshot of `source`. `revision` is the ledger head read
        before the snapshot was taken. An item is only removed (superseded) when
        the snapshot is complete, not older than one already applied, and the
        item existed before the snapshot was taken."""
        clean = self.ledger.clean
        with self.db.tx() as con:
            row = con.execute("SELECT revision FROM synced WHERE source=?", (source,)).fetchone()
            stale = bool(row) and revision < row["revision"]
            keys = set()
            for entry in found:
                keys.add(entry["source_key"])
                # a superseded item may come back; one a person closed stays closed
                sql = "SELECT 1 FROM items WHERE source=? AND source_key=?"
                if not stale:
                    sql += " AND state!='superseded'"
                if con.execute(sql, (source, entry["source_key"])).fetchone():
                    continue
                self._insert(con, {
                    "kind": entry["kind"], "job_id": entry["job_id"], "agent": entry["agent"],
                    "title": clean(entry["title"])[:200], "detail": clean(entry["detail"])[:4000],
                    "source": source, "source_key": entry["source_key"]}, "system")
            if stale:
                return
            if complete:
                for old in con.execute(
                        "SELECT * FROM items WHERE source=? AND state='pending' AND "
                        "created_seq<=?", (source, revision)).fetchall():
                    if old["source_key"] not in keys:
                        self._set(con, dict(old), "superseded", "needs.superseded", "system")
            con.execute("INSERT OR REPLACE INTO synced VALUES(?,?)", (source, revision))

    def open_jobs(self):
        """Jobs with a question or approval that could still take effect."""
        return [r["job_id"] for r in self.db.rows(
            "SELECT DISTINCT job_id FROM items WHERE source='api' AND consumed_at IS NULL "
            "AND state IN ('pending','approved')")]

    def cancel_job(self, job_id, actor="system", only=None):
        """The job ended, or changed hands: what it asked for may not run.
        `only` picks the items, by row; without it all of them go."""
        with self.db.tx() as con:
            for row in con.execute(
                    "SELECT * FROM items WHERE job_id=? AND source='api' AND consumed_at IS NULL "
                    "AND state IN ('pending','approved')", (job_id,)).fetchall():
                if only is None or only(row):
                    self._set(con, dict(row), "cancelled", "decision.cancelled", actor)

    # ---- reading ------------------------------------------------------

    def get(self, item_id):
        with self.db.tx() as con:
            self._expire(con)
            return self._view(self._load(con, item_id))

    def list(self, closed_limit=30):
        """Pending first, most urgent first; then the most recently closed."""
        with self.db.tx() as con:
            self._expire(con)
            waiting = [dict(r) for r in con.execute(
                "SELECT * FROM items WHERE state='pending' ORDER BY priority, "
                "COALESCE(expires_at, 1e18), created LIMIT 500")]
            closed = [dict(r) for r in con.execute(
                "SELECT * FROM items WHERE state!='pending' ORDER BY updated DESC LIMIT ?",
                (closed_limit,))]
        return ([self._view(i) for i in waiting], [self._view(i) for i in closed])
