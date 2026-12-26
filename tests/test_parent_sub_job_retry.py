"""A sub-job is retried while its parent is already running again.

The running attempt is left alone and may finish. If the parent goes back in the
queue instead, it waits for the sub-job like any other parent.
"""
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bridgeq.queue import Queue  # noqa: E402


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        self.clock = Clock()
        self.q = Queue(os.path.join(tmp, "q.sqlite3"), clock=self.clock)

    def claim(self, agent, **kw):
        return self.q.claim(agent, "test", **kw)

    def status(self, *ids):
        return tuple(self.q.get(i)["status"] for i in ids)

    def running_parent(self, **spec):
        """Parent claimed again after its sub-job died, then the sub-job retried."""
        parent = self.q.submit(dict({"agent": "parent", "allow_spawn": True}, **spec))
        job = self.claim("parent")
        self.assertTrue(self.q.complete(parent, job["lease_token"], {},
                                        spawn=[{"agent": "kid"}]))
        child = self.q.list(agent="kid")[0]["id"]
        job = self.claim("kid")
        self.assertTrue(self.q.fail(child, job["lease_token"], "boom", retry=False))
        token = self.claim("parent")["lease_token"]
        dead = self.q.get(child)
        # A not retry safe sub-job may have acted: a person has to override.
        override = None if dead["retry_safe"] else self.q.state_hash(dead)
        self.assertEqual(self.q.requeue(child, override=override), 1)
        self.assertEqual(self.status(parent, child), ("leased", "queued"))
        return parent, child, token

    def finish_child_then_parent(self, parent, child):
        self.clock.now += 10000     # past any backoff or deferral
        self.assertIsNone(self.claim("parent"))
        self.assertIsNone(self.claim("other"))
        job = self.claim("kid")
        self.assertTrue(self.q.complete(child, job["lease_token"], {}))
        job = self.claim("parent") or self.claim("other")
        self.assertEqual(job["id"], parent)
        self.assertEqual([c["status"] for c in job["child_results"]], ["done"])


class ParentGoesBackToTheQueueTest(Base):
    def assert_waits(self, parent, child):
        self.assertEqual(self.status(parent, child), ("waiting", "queued"))
        self.finish_child_then_parent(parent, child)

    def test_after_a_failed_attempt(self):
        parent, child, token = self.running_parent()
        self.assertTrue(self.q.fail(parent, token, "boom"))
        self.assert_waits(parent, child)

    def test_after_a_lost_lease(self):
        parent, child, _ = self.running_parent()
        self.clock.now += 61
        self.q.reap()
        self.assert_waits(parent, child)

    def test_after_a_yield(self):
        parent, child, token = self.running_parent()
        self.assertTrue(self.q.yield_(parent, token, checkpoint={"step": 1}))
        self.assert_waits(parent, child)
        self.assertEqual(self.q.get(parent)["checkpoint"], {"step": 1})

    def test_after_a_release(self):
        parent, child, token = self.running_parent()
        self.assertTrue(self.q.release(parent, token, reason="worker_shutdown"))
        self.assert_waits(parent, child)

    def test_after_a_deferral(self):
        parent, child, token = self.running_parent()
        self.assertTrue(self.q.defer(parent, token, 30, {}, "rate limited"))
        self.assert_waits(parent, child)

    def test_after_a_failover(self):
        parent, child, token = self.running_parent()
        self.assertTrue(self.q.reassign(parent, token, "other", {}, "down"))
        self.assert_waits(parent, child)

    def test_a_backoff_still_applies_once_the_sub_job_is_done(self):
        parent, child, token = self.running_parent()
        self.assertTrue(self.q.defer(parent, token, 30, {}, "rate limited"))
        job = self.claim("kid")
        self.assertTrue(self.q.complete(child, job["lease_token"], {}))
        self.assertEqual(self.status(parent), ("queued",))
        self.assertIsNone(self.claim("parent"))
        self.clock.now += 31
        self.assertEqual(self.claim("parent")["id"], parent)


class RunningParentIsLeftAloneTest(Base):
    def test_it_keeps_its_lease(self):
        parent, _, token = self.running_parent()
        self.assertTrue(self.q.heartbeat(parent, token))
        self.assertEqual(self.status(parent), ("leased",))

    def test_it_may_finish_before_the_sub_job(self):
        # It was handed the failed sub-job and answered for it. Throwing that away
        # could run work twice, so the retried sub-job just runs on its own.
        parent, child, token = self.running_parent(retry_safe=False)
        self.assertTrue(self.q.complete(parent, token, {"ok": 1}))
        self.assertEqual(self.status(parent, child), ("done", "queued"))
        job = self.claim("kid")
        self.assertTrue(self.q.complete(child, job["lease_token"], {}))
        self.assertEqual(self.status(parent, child), ("done", "done"))
        self.assertEqual(self.q.get(parent)["result"], {"ok": 1})

    def test_an_unsafe_parent_that_fails_is_still_dead_lettered(self):
        parent, child, token = self.running_parent(retry_safe=False)
        self.assertTrue(self.q.fail(parent, token, "boom"))
        self.assertEqual(self.status(parent, child), ("dead", "queued"))

    def test_a_parent_out_of_attempts_is_still_dead_lettered(self):
        parent, child, token = self.running_parent(max_attempts=1)
        self.assertTrue(self.q.fail(parent, token, "boom"))
        self.assertEqual(self.status(parent, child), ("dead", "queued"))


class SubJobWithAnotherDeadDependencyTest(Base):
    def test_the_parent_waits_until_that_dependency_is_retried_too(self):
        first, second = [self.q.submit({"agent": a}) for a in ("first", "second")]
        parent = self.q.submit({"agent": "parent", "allow_spawn": True})
        job = self.claim("parent")
        self.assertTrue(self.q.complete(parent, job["lease_token"], {},
                                        spawn=[{"agent": "kid", "after": [first, second]}]))
        child = self.q.list(agent="kid")[0]["id"]
        for agent, job_id in (("first", first), ("second", second)):
            job = self.claim(agent)
            self.assertTrue(self.q.fail(job_id, job["lease_token"], "boom", retry=False))

        self.assertEqual(self.q.requeue(first), 2)
        job = self.claim("first")
        self.assertTrue(self.q.complete(first, job["lease_token"], {}))
        # Stuck, but in plain sight: the other dependency is still dead-lettered.
        self.assertIsNone(self.claim("kid"))
        self.assertEqual(self.status(parent, child, second), ("waiting", "queued", "dead"))

        self.assertEqual(self.q.requeue(second), 1)
        for agent, job_id in (("second", second), ("kid", child)):
            job = self.claim(agent)
            self.assertTrue(self.q.complete(job_id, job["lease_token"], {}))
        self.assertEqual(self.claim("parent")["id"], parent)


if __name__ == "__main__":
    unittest.main()
