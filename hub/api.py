"""HTTP routes under /api/hub/. The server applies its guards before calling in."""
import re
import shutil
from urllib.parse import parse_qs

from bridgeq.queue import outcome_unknown

from . import adapters, prompts
from .config import PRESETS, ConfigError, takes_key
from .engine import HubError, meta
from .trace import MAX_ID, OWN_JOBS, OWN_RUNS, storable

PREFIX = "/api/hub/"
MAX_BODY = 1024 * 1024
STATES = ("queued", "leased", "waiting", "done", "dead")


class NotFound(HubError):
    pass


class Blocked(HubError):
    """Refused because the job may already have acted."""


def _int(args, name, default):
    try:
        return int(args.get(name, default))
    except (TypeError, ValueError):
        raise HubError("%s must be a whole number." % name)


def view(engine, job, full=False):
    hub = meta(job)
    payload = job["payload"] if isinstance(job["payload"], dict) else {}
    out = {k: job[k] for k in ("id", "agent", "title", "status", "priority", "attempts",
                               "max_attempts", "reason", "created_at", "started_at",
                               "finished_at", "parent_id", "lane")}
    out.update(kind=hub.get("kind", "task"), run_id=hub.get("run_id"),
               thread=hub.get("thread"), retry_safe=bool(job["retry_safe"]),
               outcome_unknown=outcome_unknown(job),
               waiting_until=job["not_before"] or None, partial=engine.partial.get(job["id"]))
    out["title"] = engine.clean(out["title"] or "")
    if full:
        result = job["result"]
        out.update(prompt=engine.clean(payload.get("prompt") or ""), after=job["after_ids"],
                   answer=prompts.answer_text(result),
                   verdict={k: result.get(k) for k in ("verdict", "score", "feedback")}
                   if isinstance(result, dict) and "verdict" in result else None)
    return out


def agent_rows(engine, viewer=None):
    configured, _ = engine.config.load()
    now = engine.clock()
    counts = {}
    mine_sql = " WHERE json_extract(payload, '$.hub.owner')=?" if viewer else ""
    for row in engine.trace.rows(
            "SELECT agent,status,COUNT(*) n,MIN(created_at) oldest FROM jobs%s GROUP BY 1,2"
            % mine_sql, *([viewer] if viewer else [])):
        counts.setdefault(row["agent"], {})[row["status"]] = (row["n"], row["oldest"])
    errors = {r["agent"]: r for r in engine.trace.rows(
        "SELECT agent,name,detail,MAX(at) at FROM events WHERE kind='error' AND at>?%s GROUP BY agent"
        % (" AND job_id IN (%s)" % OWN_JOBS if viewer else ""),
        now - 3600, *([viewer] if viewer else []))}
    cooling = engine.queue.cooldowns()
    today = engine.trace.attempts(now - 86400, viewer)
    rows = []
    for name, a in configured.items():
        mine = counts.get(name, {})
        cli = ""
        if a["type"] == "cli":
            cli = shutil.which(a["cmd"][0]) or ""
        needs_key = bool(a["key_agent"] or a["key_env"])
        has_key = bool(engine.key(a))
        queued = mine.get("queued", (0, None))
        running = mine.get("leased", (0, None))[0]
        seen = engine.seen.get(name)
        if not a["enabled"]:
            status = "disabled"
        elif a["type"] == "cli" and not cli:
            status = "cli missing"
        elif needs_key and not has_key:
            status = "needs key"
        elif engine.over_budget(name, a):
            status = "budget reached"
        elif name in cooling:
            status = "cooling down"
        elif running:
            status = "busy"
        elif a["type"] == "remote" and (not seen or now - seen > 60):
            status = "offline"
        else:
            status = "idle"
        rows.append({
            "name": name, "preset": a["preset"], "type": a["type"], "status": status,
            "model": a["model"], "specialty": a["specialty"], "enabled": a["enabled"],
            "fallbacks": a["fallbacks"], "concurrency": a["concurrency"],
            "per_minute": a["per_minute"], "daily_token_budget": a["daily_token_budget"],
            "timeout_s": a["timeout_s"], "price_in": a["price_in"], "price_out": a["price_out"],
            "base_url": "" if viewer else a["base_url"], "key_needed": needs_key, "key_set": has_key,
            "running": running, "queued": queued[0],
            "waiting": mine.get("waiting", (0, None))[0], "dead": mine.get("dead", (0, None))[0],
            "done": mine.get("done", (0, None))[0],
            "oldest_queued_s": round(now - queued[1]) if queued[1] else None,
            "cooldown_s": round(cooling[name] - now) if name in cooling else 0,
            "tokens_today": sum((r["input_tokens"] or 0) + (r["output_tokens"] or 0)
                                for r in today if r["agent"] == name),
            "last_error": errors.get(name, {}).get("detail", "")[:200]})
    return rows


def bottlenecks(agents, board):
    """Plain sentences about what is slowing the team down, worst first."""
    stats = {r["agent"]: r for r in board}
    medians = sorted(r["run_p50"] for r in board if r["run_p50"] is not None)
    typical = medians[len(medians) // 2] if medians else None
    found = []
    for a in agents:
        name, waiting = a["name"], a["queued"]
        if waiting and a["status"] in ("disabled", "cli missing", "needs key", "offline",
                                       "budget reached"):
            found.append((3, name, "%d job(s) are stuck: the agent is %s." % (waiting, a["status"])))
        elif a["status"] == "cooling down":
            found.append((2, name, "Provider limit or outage. Retrying in %ds." % a["cooldown_s"]))
        elif waiting > 3 * a["concurrency"] and (a["oldest_queued_s"] or 0) > 60:
            found.append((2, name, "Backlog of %d jobs, oldest %ds. Raise concurrency or add a "
                                   "worker." % (waiting, a["oldest_queued_s"])))
        row = stats.get(name)
        if row and row["attempts"] >= 3 and row["success_rate"] < 0.7:
            found.append((3, name, "Only %d%% of attempts succeed." % (row["success_rate"] * 100)))
        if row and typical and row["run_p50"] and row["succeeded"] >= 3 and \
                row["run_p50"] > 2 * typical and row["run_p50"] > 10:
            found.append((1, name, "Slow: median %.0fs, team median %.0fs." % (row["run_p50"], typical)))
        if row and row["judged"] >= 2 and (row["judge_score"] or 10) < 6:
            found.append((2, name, "The judge scores its work %.1f out of 10." % row["judge_score"]))
    return [{"agent": agent, "severity": s, "text": text}
            for s, agent, text in sorted(found, key=lambda f: -f[0])]


def run_view(engine, run_id):
    run = engine.trace.get_run(run_id)
    if not run:
        raise NotFound("Unknown run.")
    jobs = engine.queue.list(limit=500, where="json_extract(payload, '$.hub.run_id')", value=run_id)
    jobs.reverse()      # oldest first
    attempts = engine.trace.rows("SELECT * FROM attempts WHERE run_id=? ORDER BY id", run_id)
    work = sorted((j for j in jobs if meta(j).get("kind") in ("plan", "revise")),
                  key=lambda j: meta(j).get("round", 0))
    answered = [j for j in work if j["status"] == "done"]
    if any(j["status"] in ("queued", "leased", "waiting") for j in jobs):
        status = "running"
    elif work and work[-1]["status"] == "done":
        status = "done"
    else:
        status = "failed"
    priced = [a["cost_usd"] for a in attempts if a["cost_usd"] is not None]
    ends = [a["finished"] for a in attempts if a["finished"]]
    run.update(
        status=status, goal=engine.clean(run["goal"]),
        answer=prompts.answer_text(answered[-1]["result"]) if answered else "",
        summary={
            "agents": sorted({a["agent"] for a in attempts}), "jobs": len(jobs),
            "attempts": len(attempts),
            "failed_jobs": sum(j["status"] == "dead" for j in jobs),
            "tokens": sum((a["input_tokens"] or 0) + (a["output_tokens"] or 0) for a in attempts),
            "cost_usd": round(sum(priced), 4) if priced else None,
            "unpriced": sum(a["outcome"] == "ok" and a["cost_usd"] is None for a in attempts),
            "seconds": round(max(ends) - run["created"], 1) if ends else None})
    return run, jobs, attempts


def _own(job, viewer):
    """Members get "unknown" for other people's work, so ids reveal nothing."""
    return bool(job) and (not viewer or meta(job).get("owner") == viewer)


def get(engine, path, query, viewer=None):
    args = {k: v[0] for k, v in parse_qs(query).items()}
    route = path[len(PREFIX):]
    if route == "state":
        agents = agent_rows(engine, viewer)
        counts = dict.fromkeys(STATES, 0)
        for row in engine.trace.rows(
                "SELECT status,COUNT(*) n FROM jobs%s GROUP BY 1"
                % (" WHERE json_extract(payload, '$.hub.owner')=?" if viewer else ""),
                *([viewer] if viewer else [])):
            counts[row["status"]] = row["n"]
        return {"agents": agents, "counts": counts, "presets": list(PRESETS),
                "keyed": [p for p in PRESETS if takes_key(p)],
                "problems": [] if viewer else engine.config.load()[1],
                "bottlenecks": bottlenecks(agents, engine.trace.leaderboard(owner=viewer))}
    if route == "jobs":
        status = args.get("status", "")
        if status and status not in STATES:
            raise HubError("Unknown status.")
        rows = engine.queue.list(status, args.get("agent"), _int(args, "limit", 100),
                                 _int(args, "offset", 0), owner=viewer)
        return [view(engine, j) for j in rows]
    if route == "leaderboard":
        days = max(1, min(_int(args, "days", 7), 30))
        board = engine.trace.leaderboard(days, viewer)
        return {"days": days, "rows": board,
                "bottlenecks": bottlenecks(agent_rows(engine, viewer), board)}
    if route == "metrics":
        return engine.trace.metrics(max(1, min(_int(args, "days", 7), 30)), viewer)
    if route == "runs":
        rows = engine.trace.rows(
            "SELECT id FROM runs%s ORDER BY created DESC LIMIT 30"
            % (" WHERE id IN (%s)" % OWN_RUNS if viewer else ""), *([viewer] if viewer else []))
        out = []
        for row in rows:
            run = run_view(engine, row["id"])[0]
            out.append({k: run[k] for k in ("id", "goal", "status", "orchestrator", "workers",
                                            "judge", "created", "summary")})
        return out
    if route == "sessions":
        return engine.trace.sessions(owner=viewer)
    if route == "activity":
        return engine.trace.events(session=args.get("session"), limit=_int(args, "limit", 100),
                                   owner=viewer)
    match = re.match(r"^runs/([\w-]+)$", route)
    if match:
        run, jobs, attempts = run_view(engine, match.group(1))
        if viewer and not any(_own(j, viewer) for j in jobs):
            raise NotFound("Unknown run.")
        return {"run": run, "jobs": [view(engine, j, True) for j in jobs], "attempts": attempts,
                "events": engine.trace.events(run_id=run["id"]),
                "scores": engine.trace.rows("SELECT * FROM scores WHERE run_id=? ORDER BY round",
                                            run["id"])}
    match = re.match(r"^jobs/([\w-]+)$", route)
    if match:
        job = engine.queue.get(match.group(1))
        if not _own(job, viewer):
            raise NotFound("Unknown job.")
        return {"job": view(engine, job, True), "events": engine.trace.events(job_id=job["id"]),
                "attempts": engine.trace.rows("SELECT * FROM attempts WHERE job_id=? ORDER BY id",
                                              job["id"])}
    match = re.match(r"^chat/([a-z0-9-]+)$", route)
    if match:
        rows = engine.queue.list(limit=50, where="json_extract(payload, '$.hub.thread')",
                                 value=engine.thread(match.group(1), viewer or args.get("owner", "")))
        return [view(engine, j, True) for j in reversed(rows)]
    match = re.match(r"^agents/([a-z0-9-]+)/models$", route)
    if match:
        agent = engine.agent(match.group(1))
        if agent["type"] not in ("openai", "anthropic"):
            return []
        try:
            return adapters.list_models(agent, engine.key(agent))
        except adapters.AgentError as error:
            raise HubError(engine.clean(error.detail))
    raise NotFound("Not found.")


def _trace(engine, body, owner=""):
    """Steps reported by agents that run outside the hub (hooks, scripts)."""
    events = body.get("events", [body])
    if not isinstance(events, list) or len(events) > 200:
        raise HubError("Send up to 200 events.")
    changed = []        # ids already held with other content: the first copy stays
    for event in events:
        if not isinstance(event, dict) or not event.get("agent") or not event.get("session"):
            raise HubError("Each event needs agent and session.")
        tokens = {}
        for name in ("input_tokens", "output_tokens"):
            value = event.get(name)
            if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 10 ** 9:
                tokens[name] = value
        at = event.get("at")
        now = engine.clock()
        ext_id = str(event["id"])[:MAX_ID] if event.get("id") else None
        if engine.trace.event(
                event["agent"], event.get("kind") or "note", event.get("name"),
                event.get("detail"), source="external", session=str(event["session"])[:100],
                owner=owner, ext_id=ext_id,
                at=at if isinstance(at, (int, float)) and now - 30 * 86400 < at <= now + 60
                else None, **tokens):
            changed.append(ext_id)
    return dict({"accepted": len(events)}, **({"changed": changed} if changed else {}))


def post(engine, path, body, actor="", viewer=None):
    """Returns (status, reply)."""
    route = path[len(PREFIX):]
    if route == "chat":
        return 201, {"id": engine.chat(body.get("agent"), body.get("text"), actor)}
    if route == "jobs":
        priority = body.get("priority", 0)
        if isinstance(priority, bool) or not isinstance(priority, int) or not -100 <= priority <= 100:
            raise HubError("priority must be -100 to 100.")
        if not isinstance(body.get("retry_safe", True), bool):
            raise HubError("retry_safe must be true or false.")
        return 201, {"id": engine.submit(body.get("agent"), body.get("prompt"),
                                         body.get("title"), priority,
                                         body.get("retry_safe", True), actor)}
    if route == "runs":
        return 201, {"id": engine.start_run(
            body.get("goal"), body.get("orchestrator"), body.get("workers"),
            body.get("judge") or None, body.get("max_rounds", 1),
            owner=actor)}
    if route == "trace":
        return 200, _trace(engine, body, actor)
    if route == "requeue-dead":
        dead = engine.queue.list("dead", storable(body.get("agent")), 500, owner=viewer)
        ids = [j["id"] for j in dead if j["reason"] != "canceled"]
        count = sum(engine.queue.requeue(i) for i in reversed(ids))
        engine.wake.set()
        blocked = sum(outcome_unknown(j) for j in map(engine.queue.get, ids))
        return 200, {"requeued": count, "blocked": blocked}
    match = re.match(r"^jobs/([\w-]+)/(priority|cancel|requeue)$", route)
    if match:
        job_id, action = match.groups()
        if not _own(engine.queue.get(job_id), viewer):
            raise NotFound("Unknown job.")
        if action == "priority":
            value = body.get("priority")
            if isinstance(value, bool) or not isinstance(value, int) or not -100 <= value <= 100:
                raise HubError("priority must be -100 to 100.")
            done = engine.queue.set_priority(job_id, value)
        elif action == "cancel":
            done = engine.queue.cancel(job_id)
        else:
            done = engine.queue.requeue(job_id)
            if not done and outcome_unknown(engine.queue.get(job_id)):
                raise Blocked("The outcome of this job is unknown: it may already have acted. "
                              "Retry is off. Check what happened, then see Needs you.")
        if not done:
            raise HubError("That job cannot be changed now.")
        job = engine.queue.get(job_id)
        engine.trace.event(job["agent"], action, "", "by you", job_id, meta(job).get("run_id"))
        engine.wake.set()
        return 200, view(engine, job)
    match = re.match(r"^agents/([a-z0-9-]+)(/delete)?$", route)
    if match:
        name, delete = match.groups()
        try:
            if delete:
                if not engine.config.delete(name):
                    raise NotFound("Unknown agent.")
                return 200, {"deleted": True}
            agent = engine.config.update(name, {k: storable(v) for k, v in body.items()})
        except ConfigError as error:
            raise HubError(str(error))
        engine.wake.set()
        return 200, {"name": agent["name"], "preset": agent["preset"]}
    match = re.match(r"^worker/(claim|heartbeat|finish)$", route)
    if match:
        return 200, _worker(engine, match.group(1), body)
    raise NotFound("Not found.")


def _worker(engine, action, body):
    if action == "claim":
        return {"job": engine.remote_claim(str(body.get("agent")), body.get("worker") or "remote")}
    job_id, token = (storable(str(body.get(key))) for key in ("id", "lease_token"))
    if action == "heartbeat":
        steps = body.get("steps")
        return {"ok": engine.remote_heartbeat(job_id, token,
                                              steps if isinstance(steps, list) else None,
                                              body.get("text"))}
    attempt = body.get("attempt")
    error = body.get("error")
    if error:
        if not isinstance(error, dict) or error.get("kind") not in (
                "rate_limited", "unavailable", "fatal", "failed", "aborted"):
            raise HubError("Unknown error kind.")
        retry_after = error.get("retry_after")
        return {"ok": engine.remote_finish(job_id, token, attempt, error=adapters.AgentError(
            error["kind"], error.get("detail") or "",
            retry_after if isinstance(retry_after, int) and 0 < retry_after <= 3600 else None))}
    text = body.get("text")
    if not isinstance(text, str) or not text:
        raise HubError("finish needs text or error.")
    numbers = [body.get(k) for k in ("input_tokens", "output_tokens")]
    ok = all(isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= 10 ** 9 for n in numbers)
    source = "estimate" if body.get("usage_source") == "estimate" else "measured"
    reply = adapters.Reply(text[:adapters.MAX_OUTPUT], *(numbers if ok else (None, None)),
                           source=source)
    return {"ok": engine.remote_finish(job_id, token, attempt, reply=reply)}
