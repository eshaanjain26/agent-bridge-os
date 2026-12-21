"""Per-agent leaderboard metrics from job row dicts. Pure, no I/O.

Every metric is {"value": n|None, "label": "measured"|"unavailable", "note": str}.
Nothing is estimated and there is no composite score.

Row fields used (live queue.sqlite3): agent, status, error, started_at, finished_at.
There is no reason column. Live statuses: ok, dead_letter, running.
- assigned: every row for the agent (measured).
- completed: status == "ok".
- dead_letter: status == "dead_letter".
- timed_out: measured (count of rows whose error text contains "timeout") only if
  at least one such row exists; otherwise unavailable. No status means timed out.
- blocked: always unavailable; the queue has no blocked state.
- avg_duration_s: mean of finished_at - started_at over ok rows with both
  timestamps and finished_at >= started_at. Unavailable if there are none.
"""

METRICS = ("assigned", "completed", "blocked", "timed_out", "dead_letter", "avg_duration_s")


def _m(value, note=""):
    return {"value": value, "label": "measured", "note": note}


def _na(note):
    return {"value": None, "label": "unavailable", "note": note}


def _is_timeout(row):
    return "timeout" in str(row.get("error") or "").lower()


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def agent_metrics(rows):
    rows = list(rows)
    durations = [r["finished_at"] - r["started_at"] for r in rows
                 if r.get("status") == "ok" and _num(r.get("started_at"))
                 and _num(r.get("finished_at")) and r["finished_at"] >= r["started_at"]]
    timeouts = sum(1 for r in rows if _is_timeout(r))
    out = {
        "assigned": _m(len(rows)),
        "completed": _m(sum(1 for r in rows if r.get("status") == "ok")),
        "dead_letter": _m(sum(1 for r in rows if r.get("status") == "dead_letter")),
        "blocked": _na("queue has no blocked state"),
    }
    out["timed_out"] = (_m(timeouts) if timeouts
                        else _na("no row error text contains 'timeout'"))
    out["avg_duration_s"] = (_m(sum(durations) / len(durations), "n=%d" % len(durations))
                             if durations else _na("no ok row with start and finish times"))
    return out


def leaderboard(rows):
    """Return {agent: metrics}, agents sorted by name. No ranking or score."""
    by_agent = {}
    for r in rows:
        agent = r.get("agent")
        if agent:
            by_agent.setdefault(agent, []).append(r)
    return {a: agent_metrics(by_agent[a]) for a in sorted(by_agent)}
