"""An agent that loses a job keeps nothing usable from it, and a worker cannot
remove another writer's ledger events."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from abos import server  # noqa: E402
import test_needs_api  # noqa: E402
from test_agent_binding import BindingBase  # noqa: E402
from test_needs_api import ACTION  # noqa: E402


class HandoffBase(BindingBase):
    waiting = test_needs_api.Base.waiting

    def setUp(self):
        super().setUp()
        self.tokens = {"claude": self.bound("w1", "claude"), "codex": self.bound("w2", "codex")}

    def request(self, agent, job_id, key, kind="approval"):
        status, item = self.ask(self.tokens[agent], key=key, kind=kind, job_id=job_id,
                                agent=agent)
        self.assertEqual(status, 201, item)
        return item

    def held(self, agent, job_id, key="k"):
        """One approved and unused approval, one pending approval's worth of question."""
        approval = self.request(agent, job_id, key + "-a")
        self.approve(approval)
        return approval, self.request(agent, job_id, key + "-q", "question")

    def use(self, agent, item):
        return self.call("/api/needs/%s/authorize" % item["id"],
                         {"job_id": item["job_id"], "agent": agent, "action": ACTION},
                         self.tokens[agent])[0]

    def state(self, item):
        return self.call("/api/needs/" + item["id"])[1]["state"]

    def assert_void(self, agent, approval, question):
        # authorize and answer come first: neither may depend on a listing having run
        self.assertEqual(self.use(agent, approval), 409)
        status, reply = self.call("/api/needs/%s/answer" % question["id"], {"answer": "yes"})
        self.assertEqual(status, 409, reply)
        self.assertEqual((self.state(approval), self.state(question)), ("cancelled", "cancelled"))


class TaskHandoffTest(HandoffBase):
    def setUp(self):
        super().setUp()
        for name in ("claude", "codex"):
            server.update_agent(self.server.store, name, {"enabled": True})

    def leased(self, retry_safe=True):
        task = self.tasks.create("t", "claude", ["codex"], retry_safe=retry_safe)
        return task["id"], self.tasks.claim("claude")["lease"]["id"]

    def reassign(self, job_id, agent):
        self.tasks.modify(job_id, agent=agent)

    def test_failed_attempt_fails_over(self):
        job_id, lease = self.leased()
        approval, question = self.held("claude", job_id)
        self.assertEqual(self.tasks.fail(job_id, lease)["agent"], "codex")
        self.assert_void("claude", approval, question)
        self.assertEqual(self.use("codex", self.held("codex", job_id, "n")[0]), 200)

    def test_dead_lease_fails_over_and_nobody_has_swept(self):
        job_id, _ = self.leased()
        approval, question = self.held("claude", job_id)
        with self.tasks.store.lock:
            tasks = self.tasks.store.tasks()
            tasks[job_id]["lease"]["expires"] = 1
            self.tasks.store.save_tasks(tasks)
        self.assert_void("claude", approval, question)

    def test_disabled_agent_loses_a_queued_task(self):
        task = self.tasks.create("t", "claude", ["codex"])
        approval, question = self.held("claude", task["id"])
        server.update_agent(self.server.store, "claude", {"enabled": False})
        self.assert_void("claude", approval, question)

    def test_reassigned_by_command(self):
        job_id, _ = self.leased()
        approval, question = self.held("claude", job_id)
        self.reassign(job_id, "codex")
        self.assert_void("claude", approval, question)

    def test_pending_approval_cannot_be_approved_after_reassign(self):
        job_id, _ = self.leased()
        pending = self.request("claude", job_id, "p")
        self.reassign(job_id, "codex")
        status, reply = self.call("/api/needs/%s/approve" % pending["id"],
                                  {"action_hash": pending["action_hash"]})
        self.assertEqual(status, 409, reply)

    def test_getting_the_job_back_does_not_revive_old_requests(self):
        job_id, _ = self.leased()
        approval, question = self.held("claude", job_id)
        self.reassign(job_id, "codex")
        self.reassign(job_id, "claude")     # nothing looked in between
        self.assert_void("claude", approval, question)
        self.assertEqual(self.use("claude", self.held("claude", job_id, "n")[0]), 200)

    def test_asking_after_losing_the_job_gets_nothing_usable(self):
        job_id, _ = self.leased()
        self.reassign(job_id, "codex")
        late = self.request("claude", job_id, "late")
        status, reply = self.call("/api/needs/%s/approve" % late["id"],
                                  {"action_hash": late["action_hash"]})
        self.assertEqual(status, 409, reply)

    def test_an_agent_that_never_held_the_job_is_left_alone(self):
        job_id, _ = self.leased()
        other = self.request("codex", job_id, "review")
        self.approve(other)
        self.assertEqual(self.use("codex", other), 200)

    def test_same_agent_retry_and_rename_keep_requests(self):
        task = self.tasks.create("t", "claude", [])
        lease = self.tasks.claim("claude")["lease"]["id"]
        approval, _ = self.held("claude", task["id"])
        self.tasks.fail(task["id"], lease)
        self.tasks.modify(task["id"], title="renamed", agent="claude")
        self.assertEqual(self.use("claude", approval), 200)


class HubHandoffTest(HandoffBase):
    def moved_job(self):
        job_id = self.hub.queue.submit({"agent": "claude", "title": "t", "retry_safe": True})
        job = self.hub.queue.claim("claude", "test")
        approval, question = self.held("claude", job_id)
        self.assertTrue(self.hub.queue.reassign(
            job_id, job["lease_token"], "codex", job["payload"], "outage"))
        return job_id, approval, question

    def test_failover_voids_the_earlier_agent_only(self):
        job_id, approval, question = self.moved_job()
        fresh = self.held("codex", job_id, "n")[0]
        self.assert_void("claude", approval, question)
        self.assertEqual(self.use("codex", fresh), 200)

    def test_a_listing_clears_them(self):
        _, approval, question = self.moved_job()
        self.assertNotIn(question["id"], [i["id"] for i in self.waiting()])
        self.assertEqual(self.state(approval), "cancelled")


class LedgerOwnershipTest(HandoffBase):
    def setUp(self):
        super().setUp()
        self.seed_job()

    def post(self, token=None, **event):
        return self.call("/api/ledger", dict({"job_id": "job-1", "type": "checkpoint"}, **event),
                         token)

    def removed_by(self, event_id):
        events = self.call("/api/ledger?job=job-1")[1]["events"]
        return next(e for e in events if e["event_id"] == event_id)["removed_by"]

    def test_worker_cannot_remove_another_writers_event(self):
        mine, theirs = self.tokens["claude"], self.tokens["codex"]
        self.assertEqual(self.post(mine, event_id="w1-ev", agent="claude")[0], 201)
        self.assertEqual(self.post(event_id="owner-ev", agent="codex")[0], 201)
        for target in ("w1-ev", "owner-ev"):
            for kind in ("superseded", "tombstone"):
                for extra in ({}, {"agent": "codex"}, {"agent": ""}):
                    status, reply = self.post(theirs, type=kind, supersedes=target, **extra)
                    self.assertEqual(status, 403, (target, kind, extra, reply))
            self.assertIsNone(self.removed_by(target))

    def test_own_events_and_the_owner_still_work(self):
        mine = self.tokens["claude"]
        for event_id in ("a", "b"):
            self.assertEqual(self.post(mine, event_id=event_id)[0], 201)
        self.assertEqual(self.post(mine, type="superseded", supersedes="a")[0], 201)
        self.assertEqual(self.post(type="tombstone", supersedes="b")[0], 201)
        self.assertEqual((self.removed_by("a"), self.removed_by("b")),
                         ("superseded", "tombstone"))

    def test_a_reused_user_name_bound_elsewhere_cannot_remove_old_events(self):
        self.assertEqual(self.post(self.tokens["claude"], event_id="a", agent="claude")[0], 201)
        from abos import rbac
        rbac.Users(self.tmp.name).remove("w1")
        reused = self.bound("w1", "codex")
        self.assertEqual(self.post(reused, type="tombstone", supersedes="a")[0], 403)


if __name__ == "__main__":
    unittest.main()
