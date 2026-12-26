"""Routes under /api/needs and /api/ledger, and what feeds them.

The server applies its host, origin, header and role guards before calling in.
On top of those, anything that lets work happen (answer, approve, retry,
override) needs a signed-in person, even on a loopback install with no users or token.
"""
import re
import threading
import time
from urllib.parse import parse_qs

from bridgeq.queue import outcome_unknown
from hub import api as hub_api
from hub.engine import meta

from . import tasks as task_rules
from .ledger import MARKERS, RESERVED, Conflict, LedgerError, check_agent
from .needs import NeedsError
from .vault import storable

SCAN = 500              # more dead jobs than this and the snapshot is incomplete
COOLDOWN_WORTH_ASKING = 60
# decisions this build cannot carry out, with the reason shown to the person
NOT_WIRED = {"reassign": "Reassign is not wired: the queue can only move a running job.",
             "pause": "Pause is not wired: the queue has no paused state."}


class Forbidden(Exception):
    pass


class NotWired(Exception):
    pass


def _item(kind, key, job_id, agent, title, detail):
    return {"kind": kind, "source_key": key, "job_id": job_id, "agent": agent,
            "title": title, "detail": detail}


class Inbox:
    def __init__(self, needs, engine, tasks):
        self.needs, self.ledger, self.engine, self.tasks = needs, needs.ledger, engine, tasks
        # held while reading the queue and while deciding, so a refresh cannot close
        # an item between a retry and the record of it
        self.lock = threading.RLock()

    def _exists(self, job_id):
        return bool(self.engine.queue.get(job_id) or job_id in self.tasks.store.tasks())

    def _ended(self, job_id):
        """The job succeeded, failed, was cancelled or does not exist, so nothing it
        asked for may run."""
        job = self.engine.queue.get(job_id)
        task = self.tasks.store.tasks().get(job_id)
        if not job and not task:
            return True
        return bool(job and job["status"] in ("done", "dead")
                    or task and task["status"] in ("done", "aborted", "failed"))

    def _lost(self, job_id):
        """A test for items asked by an agent that has since lost this job, or None.
        Getting the job back does not revive what was asked before it was lost."""
        task = self.tasks.store.tasks().get(job_id)
        job = None if task else self.engine.queue.get(job_id)
        if task:
            holder, released = task["agent"], task.get("released")
        elif job and isinstance(job["payload"], dict):
            holder, released = job["agent"], job["payload"].get("_released")
        else:
            return None
        if not isinstance(released, dict) or not released:
            return None

        def lost(item):
            at = released.get(item["agent"])
            return isinstance(at, (int, float)) \
                and (item["agent"] != holder or item["created"] <= at)
        return lost

    def void_ended(self, job_ids=None):
        """Cancel the unused approvals and questions of ended jobs, and those of agents
        that lost a job. Dead leases are expired first, so a job nobody has swept yet
        counts as ended or moved."""
        self.engine.queue.reap()
        self.tasks.sweep()
        for job_id in self.needs.open_jobs() if job_ids is None else job_ids:
            if self._ended(job_id):
                self.needs.cancel_job(job_id)
            else:
                lost = self._lost(job_id)
                if lost:
                    self.needs.cancel_job(job_id, only=lost)

    # ---- sources ------------------------------------------------------

    def _hub_dead(self):
        jobs = self.engine.queue.list("dead", limit=SCAN)
        found = []
        for job in [j for j in jobs if j["reason"] != "canceled"] \
                + self.engine.queue.unknown_cancelled():
            reason = job["reason"] or ""
            unknown = outcome_unknown(job)
            if reason == "canceled":
                detail = "Cancelled after it started. It may or may not have acted. " \
                         "It cannot be run again from here."
            else:
                detail = ("It may or may not have acted. Check before doing it again. " if unknown
                          else "") + "Reason: " + (reason or "not recorded")
            found.append(_item(
                "unknown_outcome" if unknown else "dead_letter",
                "dead:%s:%s" % (job["id"], job["finished_at"]), job["id"], job["agent"],
                job["title"] or job["id"], detail))
        return found, len(jobs) < SCAN

    def _task_dead(self):
        found = []
        for task in self.tasks.store.tasks().values():
            unknown = bool(task.get("outcome_unknown"))
            if task["demo"] or not (task["status"] == "failed"
                                    or task["status"] == "aborted" and unknown):
                continue
            if task["status"] == "aborted":
                detail = "Cancelled after it started. It may or may not have acted. " \
                         "It cannot be run again from here."
            elif unknown:
                detail = "It may or may not have acted. Check before doing it again. " \
                         "The attempt did not finish."
            else:
                detail = "Failed after %d attempts." % task["attempts"]
            found.append(_item(
                "unknown_outcome" if unknown else "dead_letter",
                "dead:%s:%s" % (task["id"], task.get("finished")), task["id"],
                task["agent"], task["title"], detail))
        return found, True

    def _quota(self):
        found = []
        now = self.engine.clock()
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        cooling = self.engine.queue.cooldowns()
        for row in hub_api.agent_rows(self.engine):
            name, waiting = row["name"], row["queued"]
            if not waiting:
                continue
            if row["status"] == "budget reached":
                key, why = "budget:%s:%s" % (name, day), "Daily token budget is used up."
            elif cooling.get(name, 0) - now > COOLDOWN_WORTH_ASKING:
                key = "cooldown:%s:%d" % (name, cooling[name])
                why = "Provider limit or outage. Cooling down."
            else:
                continue
            found.append(_item("quota_block", key, "agent:" + name, name,
                               name + " is blocked", "%s %d job(s) waiting." % (why, waiting)))
        config, tasks = self.tasks.store.config(), self.tasks.store.tasks()
        for name, cfg in config["agents"].items():
            budget = cfg["limits"]["daily_token_budget"]
            waiting = sum(t["status"] == "queued" and t["agent"] == name and not t["demo"]
                          for t in tasks.values())
            if waiting and budget and task_rules.tokens_today(tasks, name, now) >= budget:
                found.append(_item("quota_block", "task-budget:%s:%s" % (name, day),
                                   "agent:" + name, name, name + " is blocked",
                                   "Daily token budget is used up. %d task(s) waiting." % waiting))
        return found, True

    def _outcome(self, item, request_id):
        if item["source"] == "tasks":
            return self.tasks.settle_override(item["job_id"], request_id)
        return self.engine.queue.settle_override(request_id, item["job_id"])

    def refresh(self):
        """Returns the sources that could not be read. Their items are left as they are."""
        problems = []
        with self.lock:
            # first, so a requeue that did happen is not filed as superseded
            try:
                if self.needs.reconcile(self._outcome):
                    problems.append("An interrupted override could not be checked against the "
                                    "queue. It stays closed.")
            except Exception as error:
                problems.append("Could not check interrupted overrides (%s)."
                                % type(error).__name__)
            try:
                self.void_ended()
            except Exception as error:
                problems.append("Could not check for cancelled jobs (%s)." % type(error).__name__)
            for name, read in (("hub", self._hub_dead), ("tasks", self._task_dead),
                               ("quota", self._quota)):
                try:
                    revision = self.ledger.head()       # before reading, never after
                    found, complete = read()
                    self.needs.sync(name, found, revision, complete)
                except Exception as error:
                    problems.append("Could not read %s (%s)." % (name, type(error).__name__))
        return problems

    # ---- reading ------------------------------------------------------

    def _overridable(self, item):
        """(job_hash, what would run) if this unknown outcome may still be run again."""
        if item["kind"] != "unknown_outcome" or item["source"] not in ("hub", "tasks") \
                or item["state"] not in ("pending", "answered") \
                or self.needs.overridden(item["id"]):
            return None
        if item["source"] == "tasks":
            task = self.tasks.store.tasks().get(item["job_id"])
            if not task or task["status"] != "failed" or not task.get("outcome_unknown") \
                    or item["source_key"] != "dead:%s:%s" % (task["id"], task.get("finished")):
                return None
            notes = [task["title"], task.get("brief", "")] \
                + [u["text"] for u in task.get("updates", [])]
            return task_rules.state_hash(task), "\n".join(n for n in notes if n)
        job = self.engine.queue.get(item["job_id"])
        if not job or job["reason"] == "canceled" or not outcome_unknown(job) \
                or item["source_key"] != "dead:%s:%s" % (job["id"], job["finished_at"]):
            return None
        payload = job["payload"] if isinstance(job["payload"], dict) else {}
        return self.engine.queue.state_hash(job), str(payload.get("prompt") or "")

    def _decorate(self, item):
        item["actions"] = self._actions(item)
        runnable = self._overridable(item)
        if runnable:
            item["actions"].append("override")
            item["job_hash"] = runnable[0]
            item["job_prompt"] = self.ledger.clean(runnable[1])[:4000]
        return item

    def _actions(self, item):
        """What the person can really do with this item here."""
        if item["state"] != "pending":
            revocable = item["state"] == "approved" and item["consumed_at"] is None
            return ["cancel"] if revocable else []
        kind = item["kind"]
        if kind == "approval":
            return ["approve", "deny", "cancel"]
        if kind in ("question", "unknown_outcome"):
            return ["answer", "cancel"]
        if kind == "dead_letter":
            return ["retry", "cancel"]
        return ["cancel"]

    def get(self, path, query, actor, role):
        args = {k: v[0] for k, v in parse_qs(query).items()}
        if path == "/api/ledger":
            return self.transcript(args.get("job", ""), args.get("after", "0"))
        if path == "/api/needs":
            problems = self.refresh()
            head = self.ledger.head()       # lets the page ignore an older reply
            waiting, closed = self.needs.list()
            for item in waiting + closed:
                self._decorate(item)
            return {"waiting": waiting, "closed": closed, "problems": problems, "head": head,
                    "signed_in": bool(actor), "may_decide": role in ("operator", "admin"),
                    "not_wired": sorted(NOT_WIRED)}
        match = re.match(r"^/api/needs/([\w-]+)$", path)
        if match:
            return self._decorate(self.needs.get(match.group(1)))
        raise NeedsError("Not found.")

    def transcript(self, job_id, after="0"):
        if not job_id or not str(after).isdigit():
            raise LedgerError("Give a job, and after as a whole number.")
        clean = self.ledger.clean
        traced = self.engine.trace.events(job_id=job_id)
        task = self.tasks.store.tasks().get(job_id)
        # history outlives the job, so any record of it counts
        if not (self._exists(job_id) or traced or self.ledger.events(job_id, limit=1)):
            raise NeedsError("Unknown job.")
        steps = [{"id": "hub-%d" % s["id"], "at": s["at"], "type": s["kind"], "agent": s["agent"],
                  "text": clean(("%s %s" % (s["name"] or "", s["detail"] or "")).strip())}
                 for s in traced]
        for event in (task or {}).get("events", []):
            steps.append({"id": "task-" + event["span"], "at": event["ts"], "type": event["kind"],
                          "agent": event["agent"], "text": clean(event["detail"])})
        return {"job_id": job_id, "head": self.ledger.head(), "intact": self.ledger.intact(),
                "events": self.ledger.events(job_id, int(after)), "steps": steps}

    # ---- writing ------------------------------------------------------

    def _own_events_only(self, event_id, who, agent):
        """A worker may only remove what it wrote itself, as the agent it still is."""
        if not isinstance(event_id, str):
            return                      # the ledger refuses it
        rows = self.ledger.db.rows("SELECT actor,agent FROM events WHERE event_id=?", event_id)
        if rows and (rows[0]["actor"] != self.ledger.clean(who)[:60]
                     or rows[0]["agent"] not in ("", agent)):
            raise Forbidden("This token may only supersede events it wrote.")

    def post(self, path, body, actor, agent=None):
        """Returns (status, reply). `agent` is set for workers only."""
        who = actor or "local"
        # ids and text alike; an action is left as sent, and needs.py refuses a surrogate in it
        body = {k: storable(v) for k, v in body.items()}
        if path == "/api/ledger":
            kind = body.get("type")
            if isinstance(kind, str) and kind.startswith(RESERVED):
                raise Forbidden("That event type is written by the inbox only.")
            if agent is not None and body.get("supersedes") is not None:
                self._own_events_only(body["supersedes"], who, agent)
            # a marker is checked against its target instead, so history stays removable
            # after its job is gone. A malformed id is refused by the ledger.
            job_id = body.get("job_id")
            if kind not in MARKERS and isinstance(job_id, str) and job_id \
                    and not self._exists(job_id):
                raise NeedsError("Unknown job.")
            check_agent(body.get("agent"))
            event = self.ledger.append(
                body.get("job_id"), kind, who, body.get("agent", ""), body.get("payload"),
                body.get("event_id"), body.get("occurred_at"), body.get("supersedes"))
            return (200 if event.get("duplicate") else 201), event
        if path == "/api/needs":
            job_id = body.get("job_id")
            if not isinstance(job_id, str) or not re.match(r"^[\w.:-]{1,80}$", job_id):
                raise NeedsError("job_id is required.")
            if not self._exists(job_id):
                raise NeedsError("Unknown job.")
            check_agent(body.get("agent"))      # before needs.py trims it into another name
            common = (job_id, body.get("agent"), body.get("title"))
            extra = {"detail": body.get("detail", ""), "expires_in": body.get("expires_in"),
                     "actor": who}
            key = body.get("idempotency_key")
            if body.get("kind") == "question":
                item = self.needs.ask(*common, key, **extra)
            elif body.get("kind") == "approval":
                item = self.needs.request_approval(*common, body.get("action"), key, **extra)
            else:
                raise NeedsError("kind must be question or approval.")
            return (200 if item["duplicate"] else 201), item
        match = re.match(r"^/api/needs/([\w-]+)/(\w+)$", path)
        if not match:
            raise NeedsError("Not found.")
        item_id, decision = match.groups()
        if decision == "authorize":
            # checked here, not only on refresh: nobody may have looked since the cancel
            self.void_ended([self.needs.get(item_id)["job_id"]])
            return 200, self.needs.authorize(item_id, body.get("job_id"), body.get("agent"),
                                             body.get("action"), who)
        if decision in NOT_WIRED:
            raise NotWired(NOT_WIRED[decision])
        if decision in ("answer", "approve", "retry", "override") and not actor:
            raise Forbidden("This needs a sign-in. Set ABOS_TOKEN or add a user, then try again.")
        with self.lock:
            if decision in ("approve", "answer"):
                item = self.needs.get(item_id)
                if item["source"] == "api":
                    self.void_ended([item["job_id"]])
            elif decision in ("retry", "override"):
                self.void_ended()
            if decision == "approve" and self.needs.get(item_id)["requested_by"] == actor:
                raise Forbidden("You cannot approve a request made with your own token. "
                                "Give the agent its own worker user.")
            if decision == "retry":
                return 200, self._retry(item_id, actor)
            if decision == "override":
                return 200, self._override(item_id, body, actor)
            return 200, self.needs.decide(item_id, decision, who, body.get("answer"),
                                          body.get("action_hash"))

    def _override(self, item_id, body, actor):
        if body.get("confirm") is not True:
            raise NeedsError("Confirm that you want this to run again.")
        job_hash, request_id = body.get("job_hash"), str(body.get("request_id") or "").strip()

        def run(item):
            if item["source"] == "tasks":
                task = self.tasks.store.tasks().get(item["job_id"])
                return bool(task) \
                    and item["source_key"] == "dead:%s:%s" % (task["id"], task.get("finished")) \
                    and self.tasks.override(task["id"], job_hash, request_id)
            job = self.engine.queue.get(item["job_id"])
            if not job or item["source"] != "hub" \
                    or item["source_key"] != "dead:%s:%s" % (job["id"], job["finished_at"]):
                return False
            if not self.engine.queue.requeue(job["id"], override=job_hash,
                                             request_id=request_id):
                return False
            self.engine.trace.event(job["agent"], "requeue", "", "override by " + actor, job["id"],
                                    meta(job).get("run_id"))
            self.engine.wake.set()
            return True

        self.needs.reconcile(self._outcome)        # the caller holds self.lock
        return self.needs.override(item_id, actor, body.get("reason"), body.get("request_id"),
                                   job_hash, run)

    def _retry(self, item_id, actor):
        item = self.needs.get(item_id)
        if item["state"] == "answered" and item["kind"] == "dead_letter":
            return dict(item, duplicate=True)       # never queue it twice
        if item["kind"] != "dead_letter" or item["state"] != "pending":
            raise Conflict("Only a pending dead letter can be retried.")
        job_id = item["job_id"]
        if item["source"] == "tasks":
            task = self.tasks.store.tasks().get(job_id)
            if not task or task["status"] != "failed" \
                    or item["source_key"] != "dead:%s:%s" % (job_id, task.get("finished")):
                raise Conflict("The task changed. Reload.")
            self.tasks.retry(job_id)
        else:
            job = self.engine.queue.get(job_id)
            if not job or job["status"] != "dead" or not job["retry_safe"] \
                    or item["source_key"] != "dead:%s:%s" % (job_id, job["finished_at"]):
                raise Conflict("The job changed or is not safe to run again.")
            if not self.engine.queue.requeue(job_id):
                raise Conflict("The queue refused. A job it depends on may have failed.")
            self.engine.trace.event(job["agent"], "requeue", "", "by " + actor, job_id,
                                    meta(job).get("run_id"))
            self.engine.wake.set()
        return self.needs.decide(item_id, "retry", actor, "retried")
