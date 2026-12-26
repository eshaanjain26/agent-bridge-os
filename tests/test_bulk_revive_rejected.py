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
        # "requeued" counts the two that came back along with their dependency.
        self.assertEqual(reply, {"requeued": 4, "blocked": 2})

    def chain(self):
        """A rejected job, one that needs it, and one that needs that one."""
        root = self.submit("root")
        child = self.submit("child", after=[root])
        grandchild = self.submit("grandchild", after=[child])
        self.reject("root", root)
        return root, child, grandchild

    def assert_revived(self, root, child, grandchild):
        self.assertEqual(self.state(root), ("queued", None, 0, GOOD))
        for job_id in (child, grandchild):
            self.assertEqual(self.state(job_id), ("queued", None, 0, None))

    def test_bulk_counts_a_whole_chain_once_each(self):
        ids = self.chain()
        self.assertEqual(self.bulk(), {"requeued": 3, "blocked": 0})
        self.assert_revived(*ids)
        self.assertEqual(self.bulk(), {"requeued": 0, "blocked": 0})

    # The single-job retries reply with the job or the item, never with a count.

    def test_queue_page_retry_revives_the_dependents(self):
        root, child, grandchild = self.chain()
        status, reply = self.call("/api/hub/jobs/%s/requeue" % root, {})
        self.assertEqual((status, reply["id"], reply["status"]), (200, root, "queued"), reply)
        self.assertNotIn("requeued", reply)
        self.assert_revived(root, child, grandchild)

    def test_needs_you_retry_revives_the_dependents(self):
        root, child, grandchild = self.chain()
        item = next(i for i in self.waiting() if i["job_id"] == root)
        status, reply = self.call("/api/needs/%s/retry" % item["id"], {})
        self.assertEqual((status, reply["state"]), (200, "answered"), reply)
        self.assertNotIn("requeued", reply)
        self.assert_revived(root, child, grandchild)

    def test_needs_you_override_revives_the_dependents(self):
        job_id = self.submit("u", retry_safe=False)
        after = self.submit("after-u", after=[job_id])
        self.reject("u", job_id)
        item = next(i for i in self.waiting() if i["job_id"] == job_id)
        status, reply = self.call("/api/needs/%s/override" % item["id"], {
            "confirm": True, "reason": "checked, it did not run", "request_id": "req-1",
            "job_hash": item["job_hash"]})
        self.assertEqual((status, reply["state"]), (200, "answered"), reply)
        self.assertNotIn("requeued", reply)
        self.assertEqual(self.state(job_id), ("queued", None, 0, GOOD))
        self.assertEqual(self.state(after), ("queued", None, 0, None))

    def family(self):
        """A parent and its sub-job, both dead. The parent ran again after the sub-job failed."""
        queue = self.hub.queue
        parent = self.submit("parent", allow_spawn=True)
        job = queue.claim("parent", "test")
        self.assertTrue(queue.complete(parent, job["lease_token"], {},
                                       spawn=[{"agent": "kid", "title": "kid"}]))
        child = queue.list(agent="kid")[0]["id"]
        self.reject("kid", child)
        self.reject("parent", parent)
        return parent, child

    def assert_parent_waits(self, parent, child):
        queue = self.hub.queue
        self.assertEqual((queue.get(parent)["status"], queue.get(child)["status"]),
                         ("waiting", "queued"))
        self.assertIsNone(queue.claim("parent", "test"))
        job = queue.claim("kid", "test")
        self.assertTrue(queue.complete(child, job["lease_token"], {}))
        self.assertEqual(queue.claim("parent", "test")["id"], parent)

    def test_bulk_counts_a_revived_parent_that_waits_for_its_sub_job(self):
        parent, child = self.family()
        # Waiting is still back in the queue: both left the dead letter list.
        self.assertEqual(self.bulk(), {"requeued": 2, "blocked": 0})
        self.assert_parent_waits(parent, child)

    def test_a_parent_retried_after_its_sub_job_still_waits_for_it(self):
        parent, child = self.family()
        for job_id in (child, parent):
            status, reply = self.call("/api/hub/jobs/%s/requeue" % job_id, {})
            self.assertEqual(status, 200, reply)
        self.assert_parent_waits(parent, child)

    def test_bulk_retry_by_agent_sub_job_first_still_makes_the_parent_wait(self):
        parent, child = self.family()
        for agent in ("kid", "parent"):
            self.assertEqual(self.bulk(agent=agent), {"requeued": 1, "blocked": 0})
        self.assert_parent_waits(parent, child)

    def test_a_queued_parent_is_not_counted_when_its_sub_job_comes_back(self):
        queue = self.hub.queue
        parent = self.submit("parent", allow_spawn=True)
        job = queue.claim("parent", "test")
        self.assertTrue(queue.complete(parent, job["lease_token"], {},
                                       spawn=[{"agent": "kid", "title": "kid"}]))
        child = queue.list(agent="kid")[0]["id"]
        self.reject("kid", child)
        self.assertEqual(queue.get(parent)["status"], "queued")
        self.assertEqual(self.bulk(), {"requeued": 1, "blocked": 0})
        self.assert_parent_waits(parent, child)

    def test_a_revived_dependent_makes_its_own_parent_wait(self):
        queue = self.hub.queue
        root = self.submit("root")
        parent = self.submit("parent", allow_spawn=True)
        job = queue.claim("parent", "test")
        self.assertTrue(queue.complete(parent, job["lease_token"], {},
                                       spawn=[{"agent": "kid", "title": "kid", "after": [root]}]))
        child = queue.list(agent="kid")[0]["id"]
        self.reject("root", root)       # the sub-job dies with it, so the parent wakes
        self.assertEqual(queue.get(parent)["status"], "queued")

        self.assertEqual(self.bulk(), {"requeued": 2, "blocked": 0})

        self.assertEqual(queue.get(parent)["status"], "waiting")
        self.assertIsNone(queue.claim("parent", "test"))
        for name, job_id in (("root", root), ("kid", child)):
            job = queue.claim(name, "test")
            self.assertTrue(queue.complete(job_id, job["lease_token"], {}))
        self.assertEqual(queue.claim("parent", "test")["id"], parent)

    def test_bulk_retry_for_one_agent_counts_dependents_of_other_agents(self):
        mine = self.submit("mine")
        theirs = self.submit("theirs", after=[mine])
        unrelated = self.submit("unrelated")
        self.reject("mine", mine)
        self.reject("unrelated", unrelated)

        # The filter picks which failures to retry. What died with them comes back too.
        self.assertEqual(self.bulk(agent="mine"), {"requeued": 2, "blocked": 0})

        self.assertEqual(self.state(theirs), ("queued", None, 0, None))
        self.assertEqual(self.state(unrelated), ("dead", REJECTED, 1, GOOD))

    def test_bulk_retry_for_one_agent_leaves_the_others(self):
        mine, other = self.submit("mine"), self.submit("other")
        self.reject("mine", mine)
        self.reject("other", other)

        self.assertEqual(self.bulk(agent="mine"), {"requeued": 1, "blocked": 0})

        self.assertEqual(self.state(mine), ("queued", None, 0, GOOD))
        self.assertEqual(self.state(other), ("dead", REJECTED, 1, GOOD))


if __name__ == "__main__":
    unittest.main()
