"""Append-only job event ledger (SQLite, standard library only).

Every row gets a sequence number from the database, a unique event id, a hash
of its payload and a hash chained to the row before it. Rows are never changed
or removed: a correction is a new "superseded" event, a removal is a new
"tombstone" event. The database refuses UPDATE and DELETE.

`ts` is when the ledger recorded the event. `occurred_at` is when the producer
says it happened, so late and out-of-order reports still read in order.
"""
import hashlib
import json
import os
import re
import sqlite3
import time
import unicodedata
import uuid
from contextlib import contextmanager

from .vault import redact, storable

MAX_PAYLOAD = 16 * 1024
MARKERS = ("tombstone", "superseded")
RESERVED = ("needs.", "decision.")      # written by the needs-you inbox only
_NAME = re.compile(r"^[\w.:-]{1,80}$")
# access tokens issued by rbac.Users, which the shared redactor does not know about
_OWN_TOKEN = re.compile(r"\babos_[A-Za-z0-9_-]{16,}")

SCHEMA = """
CREATE TABLE IF NOT EXISTS events(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL UNIQUE,
  job_id TEXT NOT NULL, agent TEXT NOT NULL, type TEXT NOT NULL, actor TEXT NOT NULL,
  ts REAL NOT NULL, occurred_at REAL NOT NULL, supersedes TEXT,
  payload TEXT NOT NULL, payload_hash TEXT NOT NULL, prev_hash TEXT NOT NULL,
  hash TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS events_job ON events(job_id, seq);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
  BEGIN SELECT RAISE(ABORT, 'the ledger is append only'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
  BEGIN SELECT RAISE(ABORT, 'the ledger is append only'); END;
"""
_HASHED = ("event_id", "job_id", "agent", "type", "actor", "ts", "occurred_at", "supersedes",
           "payload_hash", "prev_hash")


class LedgerError(ValueError):
    pass


class Conflict(LedgerError):
    """The same id or key was reused for something different."""


def check_agent(agent):
    """An agent named by a caller: visible text with nothing around it, or none. Checked
    where a request comes in, not in append, so rows filed before this can still be closed."""
    if agent is None or agent == "":
        return
    if not isinstance(agent, str) or agent != agent.strip() or any(
            unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in agent):
        raise LedgerError("agent must be plain text, with no line breaks, hidden characters "
                          "or surrounding spaces.")


def canonical(value):
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                          allow_nan=False)
    except (TypeError, ValueError):
        raise LedgerError("Value must be plain JSON.")


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8", "surrogatepass")).hexdigest()


def scrub(value, clean, depth=0):
    """Remove secrets from every string, keys included, before anything is stored."""
    if depth > 8:
        raise LedgerError("Value is nested too deeply.")
    if isinstance(value, str):
        return clean(value)
    if isinstance(value, dict):
        out = {}
        if len({storable(str(k)) for k in value}) < len(value):
            raise LedgerError("Two keys differ only by a lone surrogate.")
        for key, item in value.items():
            key = str(key)
            # "token": "abc" is only recognisable as a secret with its name beside it
            pair = storable("%s=%s" % (key, item))      # a surrogate is not a secret
            if isinstance(item, str) and clean(pair) != pair:
                item = "[redacted]"
            out[clean(key)] = scrub(item, clean, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [scrub(item, clean, depth + 1) for item in value]
    return value


class Database:
    """One SQLite file, short transactions. Shared by the ledger and needs-you items."""

    def __init__(self, path, schema):
        self.path = path
        os.makedirs(os.path.dirname(path) or ".", mode=0o700, exist_ok=True)
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))
        con = self.connect()
        try:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript(schema)
        finally:
            con.close()

    def connect(self):
        con = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        con.row_factory = sqlite3.Row
        return con

    @contextmanager
    def tx(self):
        con = self.connect()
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

    def rows(self, sql, *args):
        con = self.connect()
        try:
            return [dict(row) for row in con.execute(sql, args)]
        finally:
            con.close()


class Ledger:
    def __init__(self, path, clean=redact, clock=time.time):
        self.db = Database(path, SCHEMA)
        self.clean = lambda text: _OWN_TOKEN.sub("[redacted]", clean(text))
        self.clock = clock

    def append(self, job_id, type, actor, agent="", payload=None, event_id=None,
               occurred_at=None, supersedes=None, con=None):
        """Returns the stored event. Repeating an event id with the same content
        returns the first row; with different content it is refused. Pass `con`
        to write inside the caller's transaction."""
        if con is None:
            with self.db.tx() as con:
                return self.append(job_id, type, actor, agent, payload, event_id, occurred_at,
                                   supersedes, con)
        for label, value in (("job_id", job_id), ("type", type)):
            if not isinstance(value, str) or not _NAME.fullmatch(value):
                raise LedgerError("%s must be 1-80 letters, digits or . : _ -" % label)
        if event_id is not None and (not isinstance(event_id, str) or not _NAME.fullmatch(event_id)):
            raise LedgerError("event_id must be 1-80 letters, digits or . : _ -")
        payload = {} if payload is None else payload
        if not isinstance(payload, dict):
            raise LedgerError("payload must be an object.")
        payload = scrub(payload, self.clean)
        text = canonical(payload)
        if len(text) > MAX_PAYLOAD:
            raise LedgerError("payload is too large.")
        now = self.clock()
        if occurred_at is not None:
            if isinstance(occurred_at, bool) or not isinstance(occurred_at, (int, float)) \
                    or not 0 < occurred_at <= now + 60:
                raise LedgerError("occurred_at must be a past timestamp.")
        agent = self.clean(str(agent or ""))[:60]
        actor = self.clean(str(actor or ""))[:60] or "local"
        payload_hash = digest(payload)
        if event_id:
            old = con.execute("SELECT * FROM events WHERE event_id=?", (event_id,)).fetchone()
            if old:
                same = (old["job_id"], old["type"], old["agent"], old["actor"],
                        old["payload_hash"], old["supersedes"]) == (
                            job_id, type, agent, actor, payload_hash, supersedes)
                if not same:
                    raise Conflict("That event id was already used for a different event.")
                return dict(_public(old), duplicate=True)
        if type in MARKERS and not supersedes:
            raise LedgerError("A %s event must name the event it supersedes." % type)
        if supersedes is not None:
            if type not in MARKERS:
                raise LedgerError("Only tombstone and superseded events can supersede.")
            target = con.execute("SELECT job_id,type FROM events WHERE event_id=?",
                                 (supersedes,)).fetchone()
            if not target or target["job_id"] != job_id:
                raise LedgerError("The superseded event is not part of this job.")
            if target["type"] in MARKERS:
                raise LedgerError("A marker cannot be superseded.")
            if target["type"].startswith(RESERVED):
                raise LedgerError("Decision history cannot be superseded.")
        last = con.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        row = {"event_id": event_id or "ev-" + uuid.uuid4().hex, "job_id": job_id,
               "agent": agent, "type": type, "actor": actor, "ts": float(now),
               "occurred_at": float(now if occurred_at is None else occurred_at),
               "supersedes": supersedes, "payload_hash": payload_hash,
               "prev_hash": last["hash"] if last else ""}
        row["hash"] = digest([row[k] for k in _HASHED])
        row["payload"] = text
        columns = sorted(row)
        cursor = con.execute(
            "INSERT INTO events(%s) VALUES(%s)" % (",".join(columns), ",".join("?" * len(columns))),
            [row[k] for k in columns])
        return _public(dict(row, seq=cursor.lastrowid))

    def head(self):
        rows = self.db.rows("SELECT MAX(seq) n FROM events")
        return rows[0]["n"] or 0

    def events(self, job_id, after=0, limit=1000):
        """In ledger order. Superseded rows stay, flagged, so history can be read."""
        limit = max(1, min(int(limit), 2000))
        rows = self.db.rows("SELECT * FROM events WHERE job_id=? AND seq>? ORDER BY seq LIMIT ?",
                            job_id, int(after), limit)
        gone = {r["supersedes"]: r["type"] for r in self.db.rows(
            "SELECT supersedes,type FROM events WHERE job_id=? AND supersedes IS NOT NULL", job_id)}
        out = []
        for row in rows:
            event = _public(row)
            event["removed_by"] = gone.get(event["event_id"])
            out.append(event)
        return out

    def intact(self):
        prev = ""
        for row in self.db.rows("SELECT * FROM events ORDER BY seq"):
            try:
                payload = digest(json.loads(row["payload"]))
            except ValueError:
                return False
            if (row["prev_hash"] != prev or payload != row["payload_hash"]
                    or digest([row[k] for k in _HASHED]) != row["hash"]):
                return False
            prev = row["hash"]
        return True


def _public(row):
    event = dict(row)
    event["payload"] = json.loads(event["payload"])
    return event
