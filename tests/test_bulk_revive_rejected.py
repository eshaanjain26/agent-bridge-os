"""What "Retry all failed" does with jobs whose checkpoint was rejected.

Pins current behaviour, not a decision: whether bulk retry should skip or confirm
these jobs is still open. See "Rejected checkpoints" in docs/BRIDGEQ.md.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_needs_api import Base  # noqa: E402

# What the worker records, see the BadCheckpoint handler in bridgeq/worker.py.
REJECTED = "checkpoint_rejected: two keys differ only in a lone surrogate"
GOOD = {"step": 1}


class BulkReviveRejectedTest(Base):
    def submit(self, name, **spec):
        return self.hub.queue.submit(dict({"agent": name, "title": name}, **spec))

    def reject(self, name, job_id):
        """One good checkpoint, then a later attempt ends on a rejected one."""
        queue = self.hub.queue
        job = queue.claim(name, "test")
        self.assertTrue(queue.yield_(job_id, job["lease_token"], checkpoint=GOOD))
        job = queue.claim(name, "test")
        self.assertTrue(queue.fail(job_id, job["lease_token"], REJECTED, retry=False))

    def state(self, job_id):
        job = self.hub.queue.get(job_id)
        return job["status"], job["reason"], job["attempts"], job["checkpoint"]

    def bulk(self, **body):
        status, reply = self.call("/api/hub/requeue-dead", body)
        self.assertEqual(status, 200, reply)
        return reply

    def test_a_retry_safe_one_restarts_from_the_last_good_checkpoint(self):
        job_id = self.submit("s")
        self.reject("s", job_id)
        before = self.hub.queue.get(job_id)
        self.assertEqual((before["attempts"], before["continuations"]), (1, 1))

        self.assertEqual(self.bulk(), {"requeued": 1, "blocked": 0})

        job = self.hub.queue.get(job_id)
        self.assertEqual(self.state(job_id), ("queued", None, 0, GOOD))
        self.assertEqual((job["continuations"], job["not_before"], job["finished_at"]),
                         (0, 0, None))
        claimed = self.hub.queue.claim("s", "test")
        self.assertEqual((claimed["id"], claimed["checkpoint"], claimed["attempts"]),
                         (job_id, GOOD, 1))

    def test_a_not_retry_safe_one_is_left_as_it_was(self):
        job_id = self.submit("u", retry_safe=False)
        self.reject("u", job_id)
        before = self.hub.queue.get(job_id)

        for _ in range(2):
            self.assertEqual(self.bulk(), {"requeued": 0, "blocked": 1})

        self.assertEqual(self.hub.queue.get(job_id), before)
        self.assertEqual(self.state(job_id), ("dead", REJECTED, 1, GOOD))
        self.assertIsNone(self.hub.queue.claim("u", "test"))

    def test_mixed_batch(self):
        queue = self.hub.queue
        safe = self.submit("safe")
        unsafe = self.submit("unsafe", retry_safe=False)
        after_safe = self.submit("after-safe", after=[safe])
        after_unsafe = self.submit("after-unsafe", after=[unsafe])
        after_both = self.submit("after-both", after=[safe, unsafe])
        self.reject("safe", safe)           # first, so after_both is filed under it
        self.reject("unsafe", unsafe)
        plain = self.dead_job(key="plain")
        lost = self.submit("lost", retry_safe=False)
        queue.claim("lost", "test", lease_s=-1)
        queue.reap()
        canceled = self.submit("canceled")
        queue.cancel(canceled)
        untouched = {i: queue.get(i) for i in (unsafe, after_unsafe, lost, canceled)}

        reply = self.bulk()

        self.assertEqual(self.state(safe), ("queued", None, 0, GOOD))
        self.assertEqual(self.state(plain), ("queued", None, 0, None))
        for job_id in (after_safe, after_both):
            self.assertEqual(self.state(job_id), ("queued", None, 0, None))
        for job_id, job in untouched.items():
            self.assertEqual(queue.get(job_id), job)
        # Queued again, but it cannot start while the other job it needs is dead.
        self.assertIsNone(queue.claim("after-both", "test"))
        # "requeued" leaves out the two that came back along with their dependency.
        self.assertEqual(reply, {"requeued": 2, "blocked": 2})

    def test_bulk_retry_for_one_agent_leaves_the_others(self):
        mine, other = self.submit("mine"), self.submit("other")
        self.reject("mine", mine)
        self.reject("other", other)

        self.assertEqual(self.bulk(agent="mine"), {"requeued": 1, "blocked": 0})

        self.assertEqual(self.state(mine), ("queued", None, 0, GOOD))
        self.assertEqual(self.state(other), ("dead", REJECTED, 1, GOOD))


if __name__ == "__main__":
    unittest.main()
