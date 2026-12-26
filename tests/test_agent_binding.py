"""A worker token acts for one agent only, and a finished job cannot use old approvals."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from abos import rbac, server  # noqa: E402
import test_needs_api  # noqa: E402
from test_needs_api import ACTION  # noqa: E402


class BindingBase(unittest.TestCase):
    token = test_needs_api.OWNER
    setUp = test_needs_api.Base.setUp
    tearDown = test_needs_api.Base.tearDown
    call = test_needs_api.Base.call
    ask = test_needs_api.Base.ask
    seed_job = test_needs_api.Base.seed_job

    def bound(self, name, agent=None, role="worker"):
        users = rbac.Users(self.tmp.name)
        if not users.list():
            users.add("root", "admin")
        return users.add(name, role, *([] if agent is None else [agent]))

    def approve(self, item):
        status, reply = self.call("/api/needs/%s/approve" % item["id"],
                                  {"action_hash": item["action_hash"]})
        self.assertEqual(status, 200, reply)


class TaskBindingTest(BindingBase):
    def setUp(self):
        super().setUp()
        for name in ("claude", "codex"):
            server.update_agent(self.server.store, name, {"enabled": True})
        self.claude = self.bound("w1", "claude")
        self.codex = self.bound("w2", "codex")

    def test_cannot_claim_for_another_agent(self):
        task = self.tasks.create("t", "claude")
        for body in ({"agent": "claude"}, {}, {"agent": ["claude"]}):
            status, reply = self.call("/api/claim", body, self.codex)
            self.assertEqual(status, 403, reply)
        self.assertEqual(self.tasks.store.tasks()[task["id"]]["status"], "queued")
        status, reply = self.call("/api/claim", {"agent": "claude"}, self.claude)
        self.assertEqual((status, reply["task"]["id"]), (200, task["id"]))

    def test_cannot_ack_or_finish_another_agents_task_even_with_its_lease(self):
        task = self.tasks.create("t", "claude")
        lease = self.tasks.claim("claude")["lease"]["id"]
        before = self.tasks.store.tasks()[task["id"]]
        for action in ("heartbeat", "checkpoint", "complete", "fail"):
            status, reply = self.call("/api/tasks/%s/%s" % (task["id"], action),
                                      {"lease_id": lease, "summary": "x"}, self.codex)
            self.assertEqual(status, 403, (action, reply))
        self.assertEqual(self.tasks.store.tasks()[task["id"]], before)
        for action in ("heartbeat", "checkpoint", "complete"):
            status, reply = self.call("/api/tasks/%s/%s" % (task["id"], action),
                                      {"lease_id": lease, "summary": "x"}, self.claude)
            self.assertEqual(status, 200, (action, reply))

    def test_a_worker_with_no_agent_named_is_its_own_user_name(self):
        own, other = self.bound("claude"), self.bound("bot")
        self.tasks.create("t", "claude")
        self.assertEqual(self.call("/api/claim", {"agent": "claude"}, other)[0], 403)
        self.assertEqual(self.call("/api/claim", {"agent": "claude"}, own)[0], 200)

    def test_only_workers_are_bound_and_bad_bindings_are_refused(self):
        users = rbac.Users(self.tmp.name)
        for role, agent in (("operator", "claude"), ("worker", "two words"), ("worker", "")):
            with self.assertRaises(ValueError):
                users.add("nobody", role, agent)
        self.tasks.create("t", "claude")
        self.assertEqual(self.call("/api/claim", {"agent": "claude"})[0], 200)   # the owner


class NeedsBindingTest(BindingBase):
    def setUp(self):
        super().setUp()
        self.claude = self.bound("w1", "claude")
        self.codex = self.bound("w2", "codex")

    def test_cannot_ask_as_another_agent(self):
        for kind in ("approval", "question"):
            status, reply = self.ask(self.codex, kind=kind)
            self.assertEqual(status, 403, reply)
        self.assertEqual(self.call("/api/needs")[1]["waiting"], [])

    def test_cannot_use_another_agents_approval(self):
        _, item = self.ask(self.claude)
        self.approve(item)
        path = "/api/needs/%s/authorize" % item["id"]
        use = {"job_id": "job-1", "agent": "claude", "action": ACTION}
        for body in (use, dict(use, agent="codex"), dict(use, action={"type": "other"},
                                                         agent="codex")):
            self.assertIn(self.call(path, body, self.codex)[0], (403, 409))
        self.assertEqual(self.call(path, use, self.claude)[0], 200)

    def test_cannot_write_ledger_events_as_another_agent(self):
        post = {"job_id": "job-1", "type": "checkpoint", "event_id": "e1", "agent": "claude"}
        self.seed_job()
        self.assertEqual(self.call("/api/ledger", post, self.codex)[0], 403)
        self.assertEqual(self.call("/api/ledger", post, self.claude)[0], 201)


class HubBindingTest(BindingBase):
    def setUp(self):
        super().setUp()
        self.claude = self.bound("w1", "far")
        self.codex = self.bound("w2", "other")
        for name in ("far", "other"):
            self.assertEqual(self.call("/api/hub/agents/" + name, {"preset": "remote"})[0], 200)
        self.job = self.call("/api/hub/jobs", {"agent": "far", "prompt": "p"})[1]["id"]

    def test_remote_worker_routes_are_bound(self):
        claim = "/api/hub/worker/claim"
        self.assertEqual(self.call(claim, {"agent": "far"}, self.codex)[0], 403)
        self.assertEqual(self.hub.queue.get(self.job)["status"], "queued")
        status, reply = self.call(claim, {"agent": "far"}, self.claude)
        self.assertEqual(status, 200, reply)
        held = reply["job"]
        done = {"id": held["id"], "lease_token": held["lease_token"],
                "attempt": held["attempt"], "text": "ok"}
        for route in ("heartbeat", "finish"):
            status, reply = self.call("/api/hub/worker/" + route, done, self.codex)
            self.assertEqual(status, 403, (route, reply))
        self.assertEqual(self.hub.queue.get(self.job)["status"], "leased")
        for route in ("heartbeat", "finish"):
            self.assertEqual(self.call("/api/hub/worker/" + route, done, self.claude),
                             (200, {"ok": True}))
        self.assertEqual(self.hub.queue.get(self.job)["status"], "done")


class SuccessVoidsTest(BindingBase):
    """Success ends a job just as cancel and failure do."""

    def finished_hub_job(self):
        job_id = self.hub.queue.submit({"agent": "x", "title": "t"})
        job = self.hub.queue.claim("x", "test")
        return job_id, lambda: self.hub.queue.complete(job_id, job["lease_token"], "ok")

    def finished_task(self):
        server.update_agent(self.server.store, "claude", {"enabled": True})
        task = self.tasks.create("t", "claude")
        lease = self.tasks.claim("claude")["lease"]["id"]
        return task["id"], lambda: self.tasks.complete(task["id"], lease)

    def check(self, job_id, finish):
        bot = self.bound("claude")
        _, unused = self.ask(bot, job_id=job_id)
        _, waiting = self.ask(bot, key="k2", job_id=job_id, agent="claude", kind="question")
        self.approve(unused)
        finish()
        status, reply = self.call("/api/needs/%s/authorize" % unused["id"],
                                  {"job_id": job_id, "agent": "claude", "action": ACTION}, bot)
        self.assertEqual(status, 409, reply)
        status, reply = self.call("/api/needs/%s/answer" % waiting["id"], {"answer": "yes"})
        self.assertEqual(status, 409, reply)
        for item in (unused, waiting):
            self.assertEqual(self.call("/api/needs/" + item["id"])[1]["state"], "cancelled")

    def test_hub_job(self):
        self.check(*self.finished_hub_job())

    def test_task(self):
        self.check(*self.finished_task())

    def test_approving_after_success_is_refused_and_a_listing_clears_it(self):
        job_id, finish = self.finished_hub_job()
        bot = self.bound("claude")
        _, first = self.ask(bot, job_id=job_id)
        _, second = self.ask(bot, job_id=job_id, key="k2", kind="question")
        finish()
        status, reply = self.call("/api/needs/%s/approve" % first["id"],
                                  {"action_hash": first["action_hash"]})
        self.assertEqual(status, 409, reply)
        self.assertEqual(self.call("/api/needs")[1]["waiting"], [])
        self.assertEqual(self.call("/api/needs/" + second["id"])[1]["state"], "cancelled")


if __name__ == "__main__":
    unittest.main()
