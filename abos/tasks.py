"""Task lifecycle: queued -> leased -> done | failed, with lease failover.

A task that is not retry safe and has started is never queued again on its own.
If it ends any way but `complete`, its outcome is unknown until a person looks.
"""
import hashlib
import json
import time
import uuid

from . import validate
from .vault import storable

ACTIVE = ("queued", "leased")


class TaskError(ValueError):
    pass


def _assign(task, agent):
    """Change who holds a task, and note when the earlier agent lost it."""
    if agent != task["agent"]:
        task.setdefault("released", {})[task["agent"]] = time.time()
        task["agent"] = agent


def may_have_acted(task):
    return not task.get("retry_safe", True) and bool(task.get("started"))


def check_editable(task):
    """Editing a running task queues it again, which some tasks must never do."""
    if task["status"] == "leased" and may_have_acted(task):
        raise TaskError("This task is running and is not safe to start again. "
                        "Abort it, or send an update instead.")


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def state_hash(task):
    """What a person saw when they confirmed an override."""
    return hashlib.sha256(json.dumps([task.get(k) for k in (
        "id", "agent", "title", "brief", "updates", "retry_safe", "attempts", "status",
        "outcome_unknown", "finished")], sort_keys=True).encode()).hexdigest()


def _event(task, kind, agent="", detail="", now=None):
    task["events"].append({"span": uuid.uuid4().hex[:8], "ts": now or time.time(),
                           "kind": kind, "agent": agent, "detail": detail})


def _int(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise TaskError("%s must be a whole number from %d to %d." % (name, low, high))
    return value


def _limit(name, value, cfg):
    """A per-task override, or the agent's configured limit, within validate.LIMITS."""
    _, low, high = validate.LIMITS[name]
    return _int(cfg["limits"][name] if value is None else value, name, low, high)


class Tasks:
    def __init__(self, store):
        self.store = store

    def create(self, title, agent, fallbacks=None, lease_seconds=None, max_attempts=None, demo=False,
               brief="", retry_safe=True):
        return self.create_once(None, "", title, agent, fallbacks, lease_seconds, max_attempts,
                                demo, brief, retry_safe)[0]

    def create_once(self, key, actor, title, agent, fallbacks=None, lease_seconds=None,
                    max_attempts=None, demo=False, brief="", retry_safe=True):
        """(task, created). The same person sending the same idempotency key again gets the
        first task back as it is now; a different request under that key is refused."""
        if key is not None and (not isinstance(key, str) or not key.strip() or len(key) > 120):
            raise TaskError("idempotency_key must be text of 1 to 120 characters.")
        if not isinstance(retry_safe, bool):
            raise TaskError("retry_safe must be true or false.")
        title = storable(str(title or "")).strip()[:200]
        if not title:
            raise TaskError("Title is required.")
        if not validate.is_agent(agent):
            raise TaskError("Unknown agent.")
        brief = storable(str(brief or "")).strip()[:4000]
        sent = None
        if key is not None:
            # hashes of what was sent, so a later config change is not a different request
            sent = {"key": _digest([actor or "", key]),
                    "body": _digest([title, agent, fallbacks, lease_seconds, max_attempts, demo,
                                     brief, retry_safe])}
        with self.store.lock:
            if sent:
                for task in self.store.tasks().values():
                    if task.get("request", {}).get("key") == sent["key"]:
                        if task["request"]["body"] != sent["body"]:
                            raise TaskError("That idempotency key was used for a different request.")
                        return task, False
            cfg = self.store.config()["agents"][agent]
            chain = fallbacks if fallbacks is not None else cfg["fallbacks"]
            # A task may list its own agent; _next_agent never picks a tried one.
            problem = validate.chain_problem(chain)
            if problem:
                raise TaskError(problem)
            task_id = "task-" + uuid.uuid4().hex[:12]
            task = {"id": task_id, "trace": uuid.uuid4().hex, "title": title, "agent": agent,
                    "requested_agent": agent, "fallbacks": chain, "status": "queued",
                    "retry_safe": retry_safe,
                    "attempts": 0, "tried": [], "created": time.time(), "lease": None,
                    "usage": {"source": "unavailable"}, "model": "", "demo": bool(demo),
                    "lease_seconds": _limit("lease_seconds", lease_seconds, cfg),
                    "max_attempts": _limit("max_attempts", max_attempts, cfg),
                    "events": [], "brief": brief}
            if sent:
                task["request"] = sent
            _event(task, "created", agent)
            tasks = self.store.tasks()
            tasks[task_id] = task
            self.store.save_tasks(tasks)
            self.store.audit("task.created", task=task_id, agent=agent)
            return task, True

    def claim(self, agent, task_id=None, demo=False, now=None):
        """Lease the oldest queued task for an agent. Returns None if nothing is claimable."""
        if not validate.is_agent(agent):
            raise TaskError("Unknown agent.")
        now = now or time.time()
        with self.store.lock:
            self.sweep(now)
            cfg = self.store.config()["agents"][agent]
            tasks = self.store.tasks()
            if not demo:
                if not cfg["enabled"]:
                    raise TaskError("Agent is disabled.")
                busy = sum(1 for t in tasks.values()
                           if t["status"] == "leased" and t["agent"] == agent and not t["demo"])
                if busy >= cfg["limits"]["max_concurrent"]:
                    raise TaskError("Agent is at its concurrency limit.")
                budget = cfg["limits"]["daily_token_budget"]
                if budget and tokens_today(tasks, agent, now) >= budget:
                    raise TaskError("Agent has used its daily token budget.")
            queue = sorted((t for t in tasks.values()
                            if t["status"] == "queued" and t["agent"] == agent and t["demo"] == demo
                            and (task_id is None or t["id"] == task_id)),
                           key=lambda t: t["created"])
            if not queue:
                return None
            task = queue[0]
            task["status"] = "leased"
            task["started"] = True
            task["attempts"] += 1
            if agent not in task["tried"]:
                task["tried"].append(agent)
            task["lease"] = {"id": uuid.uuid4().hex, "agent": agent,
                             "expires": now + task["lease_seconds"]}
            _event(task, "leased", agent, "attempt %d" % task["attempts"], now)
            self.store.save_tasks(tasks)
            self.store.audit("task.leased", task=task["id"], agent=agent)
            return task

    def _held(self, tasks, task_id, lease_id):
        task = tasks.get(task_id)
        if not task:
            raise TaskError("Unknown task.")
        if task["status"] != "leased" or task["lease"]["id"] != lease_id:
            raise TaskError("Lease is not current. Stop work on this task.")
        return task

    def heartbeat(self, task_id, lease_id):
        with self.store.lock:
            self.sweep()
            tasks = self.store.tasks()
            task = self._held(tasks, task_id, lease_id)
            task["lease"]["expires"] = time.time() + task["lease_seconds"]
            self.store.save_tasks(tasks)
            return task

    def complete(self, task_id, lease_id, usage=None, model=""):
        with self.store.lock:
            self.sweep()
            tasks = self.store.tasks()
            task = self._held(tasks, task_id, lease_id)
            task["usage"] = normalise_usage(usage)
            task["model"] = storable(str(model or ""))[:80]
            task["status"] = "done"
            task["finished"] = time.time()
            _event(task, "completed", task["agent"], "usage: " + task["usage"]["source"])
            task["lease"] = None
            self.store.save_tasks(tasks)
            self.store.audit("task.completed", task=task_id, agent=task["agent"])
            return task

    def fail(self, task_id, lease_id, error=""):
        with self.store.lock:
            self.sweep()
            tasks = self.store.tasks()
            task = self._held(tasks, task_id, lease_id)
            _event(task, "error", task["agent"], storable(str(error))[:300])
            self._requeue(task, time.time())
            self.store.save_tasks(tasks)
            return task

    # operator commands, see command.py
    def _open(self, tasks, task_id):
        task = tasks.get(task_id)
        if not task or task["status"] not in ACTIVE:
            raise TaskError("Task is not open.")
        return task

    def abort(self, task_id):
        """Final: no retry or failover. A worker holding the lease is refused from now on."""
        with self.store.lock:
            self.sweep()
            tasks = self.store.tasks()
            task = self._open(tasks, task_id)
            task["status"] = "aborted"
            task["finished"] = time.time()
            task["lease"] = None
            _event(task, "aborted", task["agent"], "by command")
            if may_have_acted(task):
                self._unknown(task, "cancelled after it started")
            self.store.save_tasks(tasks)
            self.store.audit("task.aborted", task=task_id, agent=task["agent"])
            return task

    def modify(self, task_id, title=None, brief=None, agent=None):
        """Change what is to be done. A running attempt is stopped and not counted."""
        with self.store.lock:
            self.sweep()
            tasks = self.store.tasks()
            task = self._open(tasks, task_id)
            check_editable(task)
            changed = []
            if title is not None:
                title = storable(str(title)).strip()[:200]
                if not title:
                    raise TaskError("Title is required.")
                task["title"], changed = title, changed + ["title"]
            if brief is not None:
                task["brief"], changed = storable(str(brief)).strip()[:4000], changed + ["brief"]
            if agent is not None:
                if not validate.is_agent(agent):
                    raise TaskError("Unknown agent.")
                if not self.store.config()["agents"][agent]["enabled"]:
                    raise TaskError("Agent is disabled.")
                _assign(task, agent)
                changed += ["agent"]
            if not changed:
                raise TaskError("Nothing to change.")
            if task["status"] == "leased":
                task["status"], task["lease"] = "queued", None
                task["attempts"] -= 1
            _event(task, "modified", task["agent"], "changed: " + ", ".join(changed))
            self.store.save_tasks(tasks)
            self.store.audit("task.modified", task=task_id, agent=task["agent"])
            return task

    def add_update(self, task_id, note):
        """Extra instruction that does not interrupt. Workers see it on claim and heartbeat."""
        with self.store.lock:
            self.sweep()
            tasks = self.store.tasks()
            task = self._open(tasks, task_id)
            note = storable(str(note or "")).strip()[:600]
            if not note:
                raise TaskError("Update text is required.")
            task["updates"] = (task.get("updates", []) + [{"ts": time.time(), "text": note}])[-20:]
            _event(task, "update", task["agent"], note[:300])
            self.store.save_tasks(tasks)
            return task

    def retry(self, task_id):
        """Put a failed task back in the queue with a fresh set of attempts."""
        with self.store.lock:
            tasks = self.store.tasks()
            task = tasks.get(task_id)
            if not task:
                raise TaskError("Unknown task.")
            if task["status"] != "failed":
                raise TaskError("Only failed tasks can be retried.")
            if task.get("outcome_unknown") or may_have_acted(task):
                raise TaskError("The outcome of this task is unknown: it may already have acted. "
                                "Retry is off. Check what happened, then see Needs you.")
            task.update(status="queued", attempts=0, tried=[], lease=None)
            _assign(task, task["requested_agent"])
            task.pop("finished", None)
            _event(task, "requeued", task["agent"], "manual retry")
            self.store.save_tasks(tasks)
            self.store.audit("task.requeued", task=task_id, agent=task["agent"])
            return task

    def override(self, task_id, job_hash, request_id):
        """Queue an unknown-outcome task again for the same agent, if it is still as
        it was seen. The request id is saved in the same write."""
        with self.store.lock:
            tasks = self.store.tasks()
            task = tasks.get(task_id)
            if not task or task["status"] != "failed" or not task.get("outcome_unknown") \
                    or state_hash(task) != job_hash \
                    or request_id in task.get("override_requests", {}):
                return False
            task.update(status="queued", attempts=0, tried=[], lease=None, outcome_unknown=False)
            task.pop("finished", None)
            task.setdefault("override_requests", {})[request_id] = True
            _event(task, "requeued", task["agent"], "override")
            self.store.save_tasks(tasks)
            self.store.audit("task.requeued", task=task_id, agent=task["agent"])
            return True

    def settle_override(self, task_id, request_id):
        """Did that override requeue the task? If not, it is now barred from doing so.
        None when the task is gone."""
        with self.store.lock:
            tasks = self.store.tasks()
            task = tasks.get(task_id)
            if not task:
                return None
            seen = task.setdefault("override_requests", {})
            if request_id not in seen:
                seen[request_id] = False
                self.store.save_tasks(tasks)
            return seen[request_id]

    def _unknown(self, task, why):
        task["outcome_unknown"] = True
        _event(task, "unknown", task["agent"], why + "; it may already have acted")
        self.store.audit("task.unknown", task=task["id"], agent=task["agent"], why=why)

    def _next_agent(self, task, config):
        for agent in task["fallbacks"]:
            if agent not in task["tried"] and (task["demo"] or config["agents"][agent]["enabled"]):
                return agent
        return None

    def _move(self, task, agent, now):
        _event(task, "failover", agent, "from " + task["agent"], now)
        self.store.audit("task.failover", task=task["id"], agent=agent, source=task["agent"])
        _assign(task, agent)

    def _requeue(self, task, now):
        task["lease"] = None
        if may_have_acted(task):
            task["status"] = "failed"
            task["finished"] = now
            self._unknown(task, "the attempt did not finish")
            return
        if task["attempts"] >= task["max_attempts"]:
            task["status"] = "failed"
            task["finished"] = now
            _event(task, "failed", task["agent"], "attempt limit reached", now)
            self.store.audit("task.failed", task=task["id"], agent=task["agent"])
            return
        task["status"] = "queued"
        agent = self._next_agent(task, self.store.config())
        if agent:
            self._move(task, agent, now)
        else:
            _event(task, "retry", task["agent"], "no unused fallback", now)
            self.store.audit("task.retry", task=task["id"], agent=task["agent"])

    def sweep(self, now=None, only=None):
        """Expire dead leases and move work away from disabled agents.

        Pass `only` (a task id) to limit the sweep. The demo needs that because
        it uses a clock set in the future.
        """
        now = now or time.time()
        with self.store.lock:
            tasks = self.store.tasks()
            config = self.store.config()
            changed = False
            for task in tasks.values():
                if only is not None and task["id"] != only:
                    continue
                if task["status"] == "leased" and task["lease"]["expires"] <= now:
                    _event(task, "timeout", task["agent"], "lease expired", now)
                    self.store.audit("task.timeout", task=task["id"], agent=task["agent"])
                    self._requeue(task, now)
                    changed = True
                elif (task["status"] == "queued" and not task["demo"]
                      and not may_have_acted(task)
                      and not config["agents"][task["agent"]]["enabled"]):
                    agent = self._next_agent(task, config)
                    if agent:
                        self._move(task, agent, now)
                        changed = True
            if changed:
                self.store.save_tasks(tasks)
            return changed

    def clear_demo(self):
        with self.store.lock:
            tasks = self.store.tasks()
            kept = {k: v for k, v in tasks.items() if not v["demo"]}
            self.store.save_tasks(kept)
            self.store.audit("demo.cleared", count=len(tasks) - len(kept))

    def demo(self):
        """Scripted failover: codex times out, claude finishes. Flagged as demo, not real usage."""
        with self.store.lock:
            task = self.create("Demo: lease failover", "codex", ["claude"], 30, 3, demo=True)
            start = time.time()
            self.claim("codex", task["id"], demo=True, now=start)
            self.sweep(start + 31, only=task["id"])
            leased = self.claim("claude", task["id"], demo=True)
            return self.complete(task["id"], leased["lease"]["id"],
                                 {"input_chars": 4000, "output_chars": 1200})


def normalise_usage(usage):
    """measured = vendor token counts; estimate = characters / 4; otherwise unavailable."""
    if not usage:
        return {"source": "unavailable"}
    if not isinstance(usage, dict):
        raise TaskError("usage must be an object.")
    if "input_tokens" in usage or "output_tokens" in usage:
        source = "estimate" if usage.get("source") == "estimate" else "measured"
        keys, divisor = ("input_tokens", "output_tokens"), 1
    elif "input_chars" in usage or "output_chars" in usage:
        source, keys, divisor = "estimate", ("input_chars", "output_chars"), 4
    else:
        return {"source": "unavailable"}
    values = [_int(usage.get(k, 0), k, 0, 10 ** 10) // divisor for k in keys]
    return {"source": source, "input_tokens": values[0], "output_tokens": values[1]}


def total_tokens(task):
    usage = task["usage"]
    return usage.get("input_tokens", 0) + usage.get("output_tokens", 0)


def tokens_today(tasks, agent, now):
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    return sum(total_tokens(t) for t in tasks.values()
               if not t["demo"] and t["agent"] == agent and t.get("finished")
               and time.strftime("%Y-%m-%d", time.localtime(t["finished"])) == day)
