"""The record of what every agent did: steps, attempts, scores, and reports on them.

Lives in the same SQLite file as the queue, so one file holds the whole history.
"""
import hashlib
import json
import re
import sqlite3
import statistics
import time
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY, at REAL NOT NULL, job_id TEXT, run_id TEXT, agent TEXT NOT NULL,
  source TEXT NOT NULL, session TEXT, kind TEXT NOT NULL, name TEXT, detail TEXT,
  input_tokens INTEGER, output_tokens INTEGER, ext_id TEXT UNIQUE);
CREATE INDEX IF NOT EXISTS events_job ON events(job_id, id);
CREATE INDEX IF NOT EXISTS events_run ON events(run_id, id);
CREATE INDEX IF NOT EXISTS events_session ON events(source, session, id);
CREATE INDEX IF NOT EXISTS events_at ON events(at);
CREATE TABLE IF NOT EXISTS attempts(
  id INTEGER PRIMARY KEY, job_id TEXT NOT NULL, run_id TEXT, agent TEXT NOT NULL,
  kind TEXT NOT NULL, queued_s REAL, started REAL NOT NULL, finished REAL,
  outcome TEXT, error TEXT, input_tokens INTEGER, output_tokens INTEGER,
  usage_source TEXT, cost_usd REAL);
CREATE INDEX IF NOT EXISTS attempts_job ON attempts(job_id);
CREATE INDEX IF NOT EXISTS attempts_run ON attempts(run_id);
CREATE INDEX IF NOT EXISTS jobs_created ON jobs(created_at);
CREATE INDEX IF NOT EXISTS attempts_agent ON attempts(agent, started);
CREATE TABLE IF NOT EXISTS scores(
  run_id TEXT NOT NULL, round INTEGER NOT NULL, agent TEXT NOT NULL, judge TEXT NOT NULL,
  verdict TEXT NOT NULL, score REAL, at REAL NOT NULL, PRIMARY KEY(run_id, round));
CREATE TABLE IF NOT EXISTS runs(
  id TEXT PRIMARY KEY, goal TEXT NOT NULL, orchestrator TEXT NOT NULL, workers TEXT NOT NULL,
  judge TEXT, max_rounds INTEGER NOT NULL, created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, created_at);
CREATE INDEX IF NOT EXISTS jobs_run ON jobs(json_extract(payload, '$.hub.run_id'));
CREATE INDEX IF NOT EXISTS jobs_thread ON jobs(json_extract(payload, '$.hub.thread'));
"""
# A person's own work: their jobs, everything in their team runs, and what they reported.
OWN_JOBS = "SELECT id FROM jobs WHERE json_extract(payload, '$.hub.owner')=?"
OWN_RUNS = ("SELECT json_extract(payload, '$.hub.run_id') FROM jobs"
            " WHERE json_extract(payload, '$.hub.owner')=?")
KEEP_DAYS = 30
MAX_DETAIL = 4000
MAX_ID = 100    # of a reporter's event id; a longer ext_id is one the hub made, see _own_key
MARK = 129      # characters _own_key adds to an id


def _own_key(ext_id, owner, source):
    """The ext_id of an event whose id someone else holds: the id, then a mark of whose it is.
    It is longer than MAX_ID, so no reporter can send it and take that place."""
    whose = ("%s\0%s" % (source, owner)).encode("utf-8", "surrogatepass")
    return "%s\x1f%s" % (ext_id, hashlib.sha512(whose).hexdigest())


def _storable(value):
    """Text with every lone surrogate made U+FFFD: JSON can spell one, the database cannot hold
    it. Anything that is not text is returned as it is."""
    return re.sub("[\ud800-\udfff]", "\ufffd", value) if isinstance(value, str) else value


class Trace:
    def __init__(self, path, clean=str, clock=time.time):
        self.path, self.clean, self.clock = str(path), clean, clock
        with self._db() as con:
            con.executescript(SCHEMA)
            if "owner" not in [r["name"] for r in con.execute("PRAGMA table_info(events)")]:
                con.execute("ALTER TABLE events ADD COLUMN owner TEXT")

    @contextmanager
    def _db(self):
        con = sqlite3.connect(self.path, timeout=30)
        con.row_factory = sqlite3.Row
        try:
            with con:
                yield con
        finally:
            con.close()

    def rows(self, sql, *args):
        with self._db() as con:
            return [dict(r) for r in con.execute(sql, args)]

    def run(self, sql, *args):
        with self._db() as con:
            return con.execute(sql, args).rowcount

    # ---- steps --------------------------------------------------------

    def event(self, agent, kind, name="", detail="", job_id=None, run_id=None, source="hub",
              session=None, input_tokens=None, output_tokens=None, ext_id=None, at=None,
              owner=""):
        """True if this owner and source already have ext_id with other content, so what was
        passed here is not stored. An id is each owner's own: one that someone else holds is
        stored all the same, and answered like a new one."""
        # secrets are removed before anything is written
        agent, session, kind, name, detail, ext_id = map(
            _storable, (agent, session, kind, name, detail, ext_id))
        content = (str(agent)[:60], session, str(kind)[:40], self.clean(str(name or ""))[:120],
                   self.clean(str(detail or ""))[:MAX_DETAIL], input_tokens, output_tokens)
        own = _own_key(ext_id, owner, source)
        row = (at or self.clock(), job_id, run_id, source, owner, *content)
        # one statement each, so two sends of an id at once still store it once
        insert = ("INSERT OR IGNORE INTO events(ext_id,at,job_id,run_id,source,owner,agent,session,"
                  "kind,name,detail,input_tokens,output_tokens) SELECT ?,?,?,?,?,?,?,?,?,?,?,?,?"
                  " WHERE NOT EXISTS(SELECT 1 FROM events WHERE %s)")
        if self.run(insert % "ext_id=?", ext_id, *row, own):
            return False
        # a row from before owners were recorded (NULL) may be this sender's, so it still counts
        if self.run(insert % "ext_id=? AND (owner IS NULL OR owner=? AND source=?)",
                    own, *row, ext_id, owner, source):
            return False
        held = self.rows("SELECT agent,session,kind,name,detail,input_tokens,output_tokens"
                         " FROM events WHERE ext_id IN (?,?) AND owner=? AND source=?",
                         ext_id, own, owner, source)
        return bool(held) and tuple(held[0].values()) != content

    def events(self, job_id=None, run_id=None, session=None, limit=500, owner=None):
        where, value = (("job_id", job_id) if job_id else ("run_id", run_id) if run_id
                        else ("session", session) if session else (None, None))
        clauses, args = ([where + "=?"], [value]) if where else ([], [])
        if owner:
            clauses.append("(owner=? OR job_id IN (%s) OR run_id IN (%s))" % (OWN_JOBS, OWN_RUNS))
            args += [owner] * 3
        sql = "SELECT * FROM events%s ORDER BY id DESC LIMIT ?" % (
            " WHERE " + " AND ".join(clauses) if clauses else "")
        found = self.rows(sql, *args, max(1, min(int(limit), 2000)))[::-1]
        for row in found:       # as its sender wrote it: the mark would say the id was taken
            if row["ext_id"] and len(row["ext_id"]) > MAX_ID:
                row["ext_id"] = row["ext_id"][:-MARK]
        return found

    def sessions(self, limit=50, owner=None):
        """Work reported by agents that run outside the hub."""
        return self.rows(
            "SELECT session, agent, MIN(at) started, MAX(at) last, COUNT(*) steps,"
            " SUM(kind='tool') tools, SUM(input_tokens) input_tokens,"
            " SUM(output_tokens) output_tokens FROM events WHERE source='external'%s"
            " GROUP BY session, agent ORDER BY last DESC LIMIT ?"
            % (" AND owner=?" if owner else ""), *([owner] if owner else []), limit)

    # ---- attempts -----------------------------------------------------

    def start(self, job_id, run_id, agent, kind, queued_s):
        with self._db() as con:
            return con.execute(
                "INSERT INTO attempts(job_id,run_id,agent,kind,queued_s,started)"
                " VALUES(?,?,?,?,?,?)",
                (job_id, run_id, agent, kind, queued_s, self.clock())).lastrowid

    def finish(self, attempt, outcome, error="", usage=(None, None, None), cost=None):
        self.run("UPDATE attempts SET finished=?,outcome=?,error=?,input_tokens=?,"
                 "output_tokens=?,usage_source=?,cost_usd=? WHERE id=?",
                 self.clock(), outcome, self.clean(error)[:800], usage[0], usage[1], usage[2],
                 cost, attempt)

    def close_orphans(self, older_than=600):
        """Attempts whose worker vanished (crash, restart) are marked, not left open."""
        self.run("UPDATE attempts SET finished=?,outcome='lost' WHERE finished IS NULL"
                 " AND started<?", self.clock(), self.clock() - older_than)

    def tokens_since(self, agent, since):
        return self.rows("SELECT COALESCE(SUM(input_tokens),0)+COALESCE(SUM(output_tokens),0) n"
                         " FROM attempts WHERE agent=? AND started>=?", agent, since)[0]["n"]

    def prune(self):
        cutoff = self.clock() - KEEP_DAYS * 86400
        self.run("DELETE FROM events WHERE at<?", cutoff)

    # ---- reports ------------------------------------------------------

    def attempts(self, since, owner=None):
        return self.rows(
            "SELECT job_id,agent,queued_s,finished-started AS took,started,outcome,error,"
            "input_tokens,output_tokens,usage_source,cost_usd FROM attempts"
            " WHERE started>=? AND outcome IS NOT NULL%s ORDER BY id"
            % (" AND job_id IN (%s)" % OWN_JOBS if owner else ""),
            since, *([owner] if owner else []))

    def metrics(self, days=7, owner=None):
        """Totals and a timeline: hours for up to two days, else days."""
        step = 3600 if days <= 2 else 86400
        now = self.clock()
        offset = time.localtime(now).tm_gmtoff      # bucket on local days and hours
        first = (int((now - days * 86400 + offset) // step) + 1) * step - offset
        count = int((now - first) // step) + 1
        buckets = [{"at": first + i * step, "ok": 0, "failed": 0, "input_tokens": 0,
                    "output_tokens": 0} for i in range(count)]
        rows = [r for r in self.attempts(first, owner) if r["outcome"] != "aborted"]
        for row in rows:
            bucket = buckets[min(count - 1, int((row["started"] - first) // step))]
            bucket["ok" if row["outcome"] == "ok" else "failed"] += 1
            bucket["input_tokens"] += row["input_tokens"] or 0
            bucket["output_tokens"] += row["output_tokens"] or 0
        ok = sum(r["outcome"] == "ok" for r in rows)
        took = sorted(r["took"] for r in rows if r["outcome"] == "ok")
        priced = [r["cost_usd"] for r in rows if r["cost_usd"] is not None]
        failures = [{k: r[k] for k in ("job_id", "agent", "started", "outcome", "error")}
                    for r in rows if r["outcome"] != "ok"][-20:][::-1]
        return {"days": days, "step_s": step, "buckets": buckets, "failures": failures,
                "totals": {
                    "attempts": len(rows), "succeeded": ok,
                    "success_rate": round(ok / len(rows), 3) if rows else None,
                    "run_p50": round(statistics.median(took), 2) if took else None,
                    "run_p95": round(took[int(.95 * (len(took) - 1))], 2) if took else None,
                    "input_tokens": sum(r["input_tokens"] or 0 for r in rows),
                    "output_tokens": sum(r["output_tokens"] or 0 for r in rows),
                    "cost_usd": round(sum(priced), 4) if priced else None,
                    "unpriced": len(rows) - len(priced),
                    "estimated": sum(r["usage_source"] == "estimate" for r in rows)}}

    def leaderboard(self, days=7, owner=None):
        since = self.clock() - days * 86400
        rows = self.attempts(since, owner)
        scores = {r["agent"]: r for r in self.rows(
            "SELECT agent, AVG(score) score, COUNT(*) judged,"
            " AVG(CASE verdict WHEN 'pass' THEN 1.0 WHEN 'revise' THEN 0.0 END) pass_rate"
            " FROM scores WHERE at>=?%s GROUP BY agent"
            % (" AND run_id IN (%s)" % OWN_RUNS if owner else ""),
            since, *([owner] if owner else []))}
        by_agent = {}
        for row in rows:
            if row["outcome"] != "aborted":     # cancelled by a person, not the agent's doing
                by_agent.setdefault(row["agent"], []).append(row)
        board = []
        for agent, items in by_agent.items():
            ok = [r for r in items if r["outcome"] == "ok"]
            took = sorted(r["took"] for r in ok)
            priced = [r["cost_usd"] for r in items if r["cost_usd"] is not None]
            judged = scores.get(agent, {})
            outcomes = {}
            for r in items:
                if r["outcome"] != "ok":
                    outcomes[r["outcome"]] = outcomes.get(r["outcome"], 0) + 1
            board.append({
                "agent": agent, "attempts": len(items), "succeeded": len(ok),
                "success_rate": round(len(ok) / len(items), 3), "failures": outcomes,
                "run_p50": round(statistics.median(took), 2) if took else None,
                "run_p95": round(took[int(.95 * (len(took) - 1))], 2) if took else None,
                "wait_p50": round(statistics.median(r["queued_s"] or 0 for r in items), 2),
                "input_tokens": sum(r["input_tokens"] or 0 for r in items),
                "output_tokens": sum(r["output_tokens"] or 0 for r in items),
                "estimated": sum(r["usage_source"] == "estimate" for r in items),
                "cost_usd": round(sum(priced), 4) if priced else None,
                "unpriced": len(items) - len(priced),
                "judge_score": round(judged["score"], 1) if judged.get("score") is not None else None,
                "pass_rate": round(judged["pass_rate"], 2) if judged.get("pass_rate") is not None else None,
                "judged": judged.get("judged", 0)})
        # best first: reliability, then the judge's opinion, then speed
        board.sort(key=lambda r: (-r["success_rate"], -(r["judge_score"] or -1),
                                  r["run_p50"] if r["run_p50"] is not None else 1e9))
        return board

    # ---- runs ---------------------------------------------------------

    def add_run(self, run_id, goal, orchestrator, workers, judge, max_rounds):
        self.run("INSERT INTO runs VALUES(?,?,?,?,?,?,?)", run_id, goal, orchestrator,
                 json.dumps(workers), judge, max_rounds, self.clock())

    def get_run(self, run_id):
        rows = self.rows("SELECT * FROM runs WHERE id=?", run_id)
        if not rows:
            return None
        rows[0]["workers"] = json.loads(rows[0]["workers"])
        return rows[0]
