"""The record of what every agent did: steps, attempts, scores, and reports on them.

Lives in the same SQLite file as the queue, so one file holds the whole history.
"""
import json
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
KEEP_DAYS = 30
MAX_DETAIL = 4000


class Trace:
    def __init__(self, path, clean=str, clock=time.time):
        self.path, self.clean, self.clock = str(path), clean, clock
        with self._db() as con:
            con.executescript(SCHEMA)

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
              session=None, input_tokens=None, output_tokens=None, ext_id=None, at=None):
        # secrets are removed before anything is written
        self.run("INSERT OR IGNORE INTO events(at,job_id,run_id,agent,source,session,kind,name,"
                 "detail,input_tokens,output_tokens,ext_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                 at or self.clock(), job_id, run_id, str(agent)[:60], source, session,
                 str(kind)[:40], self.clean(str(name or ""))[:120],
                 self.clean(str(detail or ""))[:MAX_DETAIL], input_tokens, output_tokens, ext_id)

    def events(self, job_id=None, run_id=None, session=None, limit=500):
        where, value = (("job_id", job_id) if job_id else ("run_id", run_id) if run_id
                        else ("session", session) if session else (None, None))
        sql = "SELECT * FROM events%s ORDER BY id DESC LIMIT ?" % (
            " WHERE %s=?" % where if where else "")
        args = ([value] if where else []) + [max(1, min(int(limit), 2000))]
        return self.rows(sql, *args)[::-1]

    def sessions(self, limit=50):
        """Work reported by agents that run outside the hub."""
        return self.rows(
            "SELECT session, agent, MIN(at) started, MAX(at) last, COUNT(*) steps,"
            " SUM(kind='tool') tools, SUM(input_tokens) input_tokens,"
            " SUM(output_tokens) output_tokens FROM events WHERE source='external'"
            " GROUP BY session, agent ORDER BY last DESC LIMIT ?", limit)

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

    def leaderboard(self, days=7):
        since = self.clock() - days * 86400
        rows = self.rows("SELECT agent,queued_s,finished-started AS took,outcome,input_tokens,"
                         "output_tokens,usage_source,cost_usd FROM attempts"
                         " WHERE started>=? AND outcome IS NOT NULL", since)
        scores = {r["agent"]: r for r in self.rows(
            "SELECT agent, AVG(score) score, COUNT(*) judged,"
            " AVG(CASE verdict WHEN 'pass' THEN 1.0 WHEN 'revise' THEN 0.0 END) pass_rate"
            " FROM scores WHERE at>=? GROUP BY agent", since)}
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
