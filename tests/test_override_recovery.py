"""A server that dies mid-override settles it from what the queue actually did."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_unsafe_tasks import Unsafe  # noqa: E402


class Crash(Unsafe):
    def dead(self):
        job_id = self.dead_job(retry_safe=False)
        return job_id, self.item(job_id)

    def crash_after(self, target, name, item):
        """The requeue is committed, then the server dies before recording it."""
        real = getattr(target, name)

        def run(*args, **kwargs):
            real(*args, **kwargs)
            raise OSError()

        with mock.patch.object(target, name, side_effect=run):
            self.assertEqual(self.override(item)[0], 500)

    def crash_before(self, target, name, item):
        with mock.patch.object(target, name, side_effect=OSError()):
            self.assertEqual(self.override(item)[0], 500)

    def events(self, job_id):
        log = self.call("/api/ledger?job=" + job_id)[1]
        self.assertTrue(log["intact"])
        return [(e["type"], e["payload"].get("recovered", False)) for e in log["events"]
                if e["type"].startswith("decision.override")]

    def state(self, item):
        return self.call("/api/needs/" + item["id"])[1]["state"]


class JobTest(Crash):
    def test_requeue_that_happened_is_recorded_once(self):
        job_id, item = self.dead()
        self.crash_after(self.hub.queue, "requeue", item)
        self.waiting()
        self.waiting()
        self.assertEqual(self.state(item), "answered")
        self.assertEqual(self.events(job_id), [("decision.override_started", False),
                                               ("decision.override", True)])
        status, again = self.override(item)
        self.assertEqual((status, again["duplicate"]), (200, True))
        self.assertEqual(self.hub.queue.get(job_id)["status"], "queued")

    def test_it_ran_even_if_the_job_has_since_failed_again(self):
        job_id, item = self.dead()
        self.crash_after(self.hub.queue, "requeue", item)
        job = self.hub.queue.claim("xa", "test")
        self.hub.queue.fail(job_id, job["lease_token"], "boom", retry=False)
        new = self.item(job_id)
        self.assertNotEqual(new["id"], item["id"])
        self.assertEqual(self.state(item), "answered")
        self.assertEqual(self.events(job_id)[-1], ("decision.override", True))
        self.assertIn("override", new["actions"])

    def test_requeue_that_never_happened_reopens_the_item(self):
        job_id, item = self.dead()
        self.crash_before(self.hub.queue, "requeue", item)
        again = self.item(job_id)
        self.assertEqual((again["id"], again["state"]), (item["id"], "pending"))
        self.assertIn("override", again["actions"])
        self.assertEqual(self.events(job_id)[-1], ("decision.override_failed", True))
        self.assertEqual(self.hub.queue.get(job_id)["status"], "dead")
        self.assertEqual(self.override(item)[0], 409)               # that request is spent
        self.assertEqual(self.override(item, "req-2")[0], 200)
        self.assertEqual(self.hub.queue.get(job_id)["status"], "queued")

    def test_a_late_requeue_is_refused_once_settled(self):
        job_id, item = self.dead()
        self.crash_before(self.hub.queue, "requeue", item)
        self.waiting()
        self.assertFalse(self.hub.queue.requeue(job_id, override=item["job_hash"],
                                                request_id="req-1"))
        self.assertEqual(self.hub.queue.get(job_id)["status"], "dead")

    def test_the_next_override_settles_first_without_a_page_load(self):
        job_id, item = self.dead()
        self.crash_before(self.hub.queue, "requeue", item)
        self.assertEqual(self.override(item, "req-2")[0], 200)
        self.assertEqual(self.hub.queue.get(job_id)["status"], "queued")

    def test_unverifiable_stays_closed(self):
        job_id, item = self.dead()
        self.crash_before(self.hub.queue, "requeue", item)
        with mock.patch.object(self.hub.queue, "settle_override", side_effect=OSError()):
            _, data = self.call("/api/needs")
            self.assertTrue(data["problems"])
            self.assertEqual(self.override(item, "req-2")[0], 409)
        with mock.patch.object(self.hub.queue, "settle_override", return_value=None):
            self.assertEqual(self.override(item, "req-2")[0], 409)
        self.assertEqual(self.hub.queue.get(job_id)["status"], "dead")

    def test_missing_job_cannot_be_verified(self):
        job_id, item = self.dead()
        self.crash_before(self.hub.queue, "requeue", item)
        with self.hub.queue._tx() as con:
            con.execute("DELETE FROM jobs WHERE id=?", (job_id,))
        self.assertIsNone(self.hub.queue.settle_override("req-1", job_id))


class TaskTest(Crash):
    def timed_out(self):
        task_id = self.make()
        self.start(task_id)
        self.expire()
        return task_id, self.item(task_id)

    def test_requeue_that_happened_is_recorded(self):
        task_id, item = self.timed_out()
        self.crash_after(self.tasks, "override", item)
        self.waiting()
        self.assertEqual(self.state(item), "answered")
        self.assertEqual(self.events(task_id)[-1], ("decision.override", True))
        self.assertEqual(self.task(task_id)["status"], "queued")

    def test_requeue_that_never_happened_reopens_the_item(self):
        task_id, item = self.timed_out()
        self.crash_before(self.tasks, "override", item)
        self.assertIn("override", self.item(task_id)["actions"])
        self.assertFalse(self.tasks.override(task_id, item["job_hash"], "req-1"))
        self.assertEqual(self.task(task_id)["status"], "failed")
        self.assertEqual(self.override(item, "req-2")[0], 200)


if __name__ == "__main__":
    unittest.main()
