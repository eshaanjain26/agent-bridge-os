"""/api/tasks retry safety, and cancelled work that had already started."""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_needs_api import Base  # noqa: E402

from abos import server  # noqa: E402

REASON = "Checked the target system, nothing was written."


class Unsafe(Base):
    def setUp(self):
        super().setUp()
        for name in ("claude", "codex"):
            server.update_agent(self.server.store, name, {"enabled": True})

    def make(self, retry_safe=False, **extra):
        body = dict({"title": "send it", "agent": "claude", "fallbacks": ["codex"],
                     "lease_seconds": 30, "retry_safe": retry_safe}, **extra)
        status, task = self.call("/api/tasks", body)
        self.assertEqual(status, 201, task)
        return task["id"]

    def task(self, task_id):
        return self.tasks.store.tasks()[task_id]

    def start(self, task_id):
        return self.tasks.claim(self.task(task_id)["agent"], task_id)["lease"]["id"]

    def expire(self):
        self.tasks.sweep(time.time() + 3600)

    def item(self, job_id):
        return [i for i in self.waiting() if i["job_id"] == job_id][0]

    def override(self, item, request_id="req-1", **extra):
        body = dict({"confirm": True, "reason": REASON, "request_id": request_id,
                     "job_hash": item.get("job_hash")}, **extra)
        return self.call("/api/needs/%s/override" % item["id"], body)

    def assert_stuck(self, task_id, status="failed"):
        """Nothing ordinary puts it back in the queue."""
        self.assertEqual(self.task(task_id)["status"], status)
        self.assertTrue(self.task(task_id)["outcome_unknown"])
        self.assertEqual(self.call("/api/tasks/%s/retry" % task_id, {})[0], 409)
        self.expire()
        self.assertEqual(self.task(task_id)["status"], status)
        for agent in ("claude", "codex"):
            self.assertIsNone(self.tasks.claim(agent, task_id))
        item = self.item(task_id)
        self.assertEqual(item["kind"], "unknown_outcome")
        self.assertNotIn("retry", item["actions"])
        self.assertEqual(self.call("/api/needs/%s/retry" % item["id"], {})[0], 409)
        return item


class TaskFlagTest(Unsafe):
    def test_flag_defaults_to_safe_and_must_be_a_boolean(self):
        status, task = self.call("/api/tasks", {"title": "t", "agent": "claude"})
        self.assertEqual((status, task["retry_safe"]), (201, True))
        for value in ("false", 0, None):
            status, reply = self.call("/api/tasks",
                                      {"title": "t", "agent": "claude", "retry_safe": value})
            self.assertEqual(status, 409, (value, reply))

    def test_safe_task_still_fails_over_on_timeout(self):
        task_id = self.make(retry_safe=True)
        self.start(task_id)
        self.expire()
        self.assertEqual((self.task(task_id)["status"], self.task(task_id)["agent"]),
                         ("queued", "codex"))

    def test_timeout_after_start_is_unknown(self):
        task_id = self.make()
        lease = self.start(task_id)
        self.expire()
        self.assertEqual(self.task(task_id)["agent"], "claude")
        self.assert_stuck(task_id)
        status, _ = self.call("/api/tasks/%s/complete" % task_id, {"lease_id": lease})
        self.assertEqual(status, 409)

    def test_reported_failure_after_start_is_unknown(self):
        task_id = self.make()
        lease = self.start(task_id)
        self.assertEqual(self.call("/api/tasks/%s/fail" % task_id,
                                   {"lease_id": lease, "error": "boom"})[0], 200)
        self.assert_stuck(task_id)

    def test_running_unsafe_task_cannot_be_requeued_by_modify(self):
        task_id = self.make()
        self.start(task_id)
        for change in ({"title": "other"}, {"brief": "other"}, {"agent": "codex"}):
            with self.assertRaises(ValueError, msg=change):
                self.tasks.modify(task_id, **change)
        self.assertEqual(self.task(task_id)["status"], "leased")

    def test_never_started_unsafe_task_may_move_and_be_aborted(self):
        task_id = self.make()
        server.update_agent(self.server.store, "claude", {"enabled": False})
        self.tasks.sweep()
        self.assertEqual(self.task(task_id)["agent"], "codex")
        self.tasks.abort(task_id)
        self.assertFalse(self.task(task_id).get("outcome_unknown"))
        self.assertEqual(self.waiting(), [])


class CancelledTest(Unsafe):
    def test_aborting_a_started_unsafe_task_leaves_an_item(self):
        task_id = self.make()
        self.start(task_id)
        self.tasks.abort(task_id)
        item = self.assert_stuck(task_id, "aborted")
        self.assertIn("Cancelled", item["detail"])
        self.assertNotIn("override", item["actions"])
        self.assertEqual(self.override(item, job_hash="x")[0], 409)
        self.assertEqual(self.task(task_id)["status"], "aborted")

    def test_cancelling_a_started_unsafe_job_leaves_an_item(self):
        job_id = self.hub.queue.submit({"agent": "x", "title": "t", "retry_safe": False})
        self.hub.queue.claim("x", "test")
        self.hub.queue.cancel(job_id)
        item = self.item(job_id)
        self.assertEqual((item["kind"], item["actions"]), ("unknown_outcome", ["answer", "cancel"]))
        self.assertIn("Cancelled", item["detail"])
        self.assertEqual(self.override(item, job_hash="x")[0], 409)
        self.assertFalse(self.hub.queue.requeue(job_id))
        # dismissing it is final; the next refresh does not bring it back
        self.assertEqual(self.call("/api/needs/%s/cancel" % item["id"], {})[0], 200)
        self.assertEqual(self.waiting(), [])

    def test_old_cancelled_job_is_not_crowded_out_by_newer_failures(self):
        job_id = self.hub.queue.submit({"agent": "x", "title": "old", "retry_safe": False})
        self.hub.queue.claim("x", "test")
        self.hub.queue.cancel(job_id)
        self.dead_job()
        with unittest.mock.patch("abos.needs_api.SCAN", 1):
            self.assertIn(job_id, [i["job_id"] for i in self.waiting()])


class TaskOverrideTest(Unsafe):
    def timed_out(self):
        task_id = self.make()
        self.start(task_id)
        self.expire()
        return task_id

    def test_override_runs_it_once_on_the_same_agent(self):
        task_id = self.timed_out()
        item = self.item(task_id)
        self.assertIn("override", item["actions"])
        self.assertEqual(self.override(item, confirm=False)[0], 400)
        status, done = self.override(item)
        self.assertEqual((status, done["state"]), (200, "answered"), done)
        task = self.task(task_id)
        self.assertEqual((task["status"], task["agent"], task["outcome_unknown"]),
                         ("queued", "claude", False))
        self.start(task_id)
        self.expire()
        self.assertEqual(self.override(item)[1]["duplicate"], True)
        self.assertEqual(self.override(item, "req-2")[0], 409)
        self.assert_stuck(task_id)
        self.assertNotEqual(self.item(task_id)["id"], item["id"])

    def test_changed_task_invalidates_the_confirmation(self):
        task_id = self.timed_out()
        item = self.item(task_id)
        with self.tasks.store.lock:
            tasks = self.tasks.store.tasks()
            tasks[task_id]["brief"] = "something else"
            self.tasks.store.save_tasks(tasks)
        self.assertEqual(self.override(item)[0], 409)
        self.assertEqual(self.task(task_id)["status"], "failed")

    def test_overridden_task_is_still_not_failed_over(self):
        task_id = self.timed_out()
        self.assertEqual(self.override(self.item(task_id))[0], 200)
        server.update_agent(self.server.store, "claude", {"enabled": False})
        self.tasks.sweep()
        self.assertEqual(self.task(task_id)["agent"], "claude")


class ApprovalAfterEndTest(Unsafe):
    """An approval belongs to the attempt that asked. When that attempt ends badly
    it is void, even if nobody opened the inbox and the job is revived."""

    def approved(self, job_id):
        bot = self.user("bot", "worker")
        _, item = self.ask(bot, job_id=job_id)
        path = "/api/needs/%s/" % item["id"]
        return bot, path, item

    def use(self, job_id, bot, path):
        return self.call(path + "authorize", {"job_id": job_id, "agent": "claude",
                                              "action": {"type": "shell",
                                                         "command": "make release"}}, bot)

    def approve(self, path, item):
        return self.call(path + "approve", {"action_hash": item["action_hash"]})

    def test_dead_job_cannot_use_or_receive_an_approval(self):
        job_id = self.hub.queue.submit({"agent": "x", "title": "t", "retry_safe": False})
        bot, path, item = self.approved(job_id)
        self.assertEqual(self.approve(path, item)[0], 200)
        self.hub.queue.claim("x", "test", lease_s=-1)      # expired, not yet reaped
        self.assertEqual(self.use(job_id, bot, path)[0], 409)

        other = self.hub.queue.submit({"agent": "y", "title": "t"})
        _, pending = self.ask(bot, key="k2", job_id=other)
        job = self.hub.queue.claim("y", "test")
        self.hub.queue.fail(other, job["lease_token"], "boom", retry=False)
        self.assertEqual(self.approve("/api/needs/%s/" % pending["id"], pending)[0], 409)

    def test_timed_out_task_cannot_use_an_approval(self):
        task_id = self.make()
        bot, path, item = self.approved(task_id)
        self.assertEqual(self.approve(path, item)[0], 200)
        self.start(task_id)
        with self.tasks.store.lock:
            tasks = self.tasks.store.tasks()
            tasks[task_id]["lease"]["expires"] = 0
            self.tasks.store.save_tasks(tasks)
        self.assertEqual(self.use(task_id, bot, path)[0], 409)

    def test_cancel_then_retry_does_not_revive_the_approval(self):
        job_id = self.hub.queue.submit({"agent": "x", "title": "t"})
        bot, path, item = self.approved(job_id)
        self.assertEqual(self.approve(path, item)[0], 200)
        self.hub.queue.cancel(job_id)
        self.assertEqual(self.call("/api/hub/jobs/%s/requeue" % job_id, {})[0], 200)
        self.assertEqual(self.use(job_id, bot, path)[0], 409)


if __name__ == "__main__":
    unittest.main()
