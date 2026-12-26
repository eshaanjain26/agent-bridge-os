"""Rows stored as queued while a sub-job is still open, and what the outage timer counts.

Older code could leave a parent queued like that. No later change of state may
ever come for it, so claim itself has to refuse it.
"""
import os
import sqlite3
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_hub  # noqa: E402
from bridgeq.queue import Queue  # noqa: E402
from hub.engine import MAX_BACKOFF_S, MAX_OUTAGE_S  # noqa: E402
from test_parent_sub_job_retry import Base  # noqa: E402


class StaleBase(Base):
    def stored_queued(self, job_id):
        """Write the row the way the older code left it."""
        con = sqlite3.connect(str(self.q.path))
        with con:
            con.execute("UPDATE jobs SET status='queued',lease_token=NULL WHERE id=?", (job_id,))
        con.close()

    def stale(self, *kids, store=True, **spec):
        parent = self.q.submit(dict({"agent": "parent", "allow_spawn": True}, **spec))
        job = self.claim("parent")
        self.assertTrue(self.q.complete(parent, job["lease_token"], {},
                                        spawn=[{"agent": k} for k in kids or ("kid",)]))
        if store:
            self.stored_queued(parent)
        ids = [self.q.list(agent=k)[0]["id"] for k in kids or ("kid",)]
        return [parent] + ids

    def finish(self, agent, job_id):
        job = self.claim(agent)
        self.assertTrue(self.q.complete(job_id, job["lease_token"], {}))

    def assert_runs_once(self, parent):
        self.assertEqual(self.claim("parent")["id"], parent)
        self.assertIsNone(self.claim("parent", concurrency=5))


class StoredQueuedParentTest(StaleBase):
    def test_with_a_queued_sub_job(self):
        parent, child = self.stale()
        self.assertIsNone(self.claim("parent"))
        self.assertEqual(self.status(parent, child), ("waiting", "queued"))
        self.finish("kid", child)
        self.assert_runs_once(parent)

    def test_with_a_running_sub_job(self):
        parent, child = self.stale()
        token = self.claim("kid")["lease_token"]
        self.assertIsNone(self.claim("parent"))
        self.assertEqual(self.status(parent, child), ("waiting", "leased"))
        self.assertTrue(self.q.complete(child, token, {}))
        self.assert_runs_once(parent)

    def test_with_a_waiting_sub_job(self):
        parent = self.q.submit({"agent": "parent", "allow_spawn": True})
        job = self.claim("parent")
        self.assertTrue(self.q.complete(parent, job["lease_token"], {},
                                        spawn=[{"agent": "kid", "allow_spawn": True}]))
        child = self.q.list(agent="kid")[0]["id"]
        job = self.claim("kid")
        self.assertTrue(self.q.complete(child, job["lease_token"], {},
                                        spawn=[{"agent": "grandkid"}]))
        self.stored_queued(parent)
        self.assertIsNone(self.claim("parent"))
        self.assertEqual(self.status(parent, child), ("waiting", "waiting"))

    def test_a_dead_sub_job_does_not_hold_it_back(self):
        parent, child = self.stale()
        job = self.claim("kid")
        self.assertTrue(self.q.fail(child, job["lease_token"], "boom", retry=False))
        self.stored_queued(parent)
        self.assert_runs_once(parent)

    def test_a_dead_sub_job_beside_an_open_one_still_waits(self):
        parent, first, second = self.stale("one", "two")
        job = self.claim("one")
        self.assertTrue(self.q.fail(first, job["lease_token"], "boom", retry=False))
        self.assertIsNone(self.claim("parent"))
        self.assertEqual(self.status(parent, first, second), ("waiting", "dead", "queued"))
        self.finish("two", second)
        self.assert_runs_once(parent)

    def test_looking_again_after_a_restart_changes_nothing_else(self):
        parent, _ = self.stale()
        before = self.q.get(parent)
        for _ in range(3):
            self.q = Queue(self.q.path, clock=self.clock)
            self.assertIsNone(self.claim("parent"))
        after = self.q.get(parent)
        self.assertEqual(after.pop("status"), "waiting")
        before.pop("status")
        self.assertEqual(after, before)

    def test_unsafe_work_runs_only_once_after_its_sub_job(self):
        parent, child = self.stale(retry_safe=False)
        for _ in range(3):
            self.assertIsNone(self.claim("parent", concurrency=5))
        self.assertFalse(self.q.requeue(parent))
        self.finish("kid", child)
        self.assert_runs_once(parent)

    def test_several_of_them_do_not_hide_the_job_behind_them(self):
        # all built first: building one must not give claim a look at an earlier one
        parents = [self.stale("kid%d" % i, store=False, priority=5)[0] for i in range(3)]
        for parent in parents:
            self.stored_queued(parent)
        self.assertEqual(self.status(*parents), ("queued",) * 3)
        healthy = self.q.submit({"agent": "parent"})
        self.assertEqual(self.claim("parent")["id"], healthy)
        self.assertEqual(self.status(*parents), ("waiting",) * 3)

    def test_one_already_running_is_left_alone(self):
        parent, child, token = self.running_parent()
        self.assertIsNone(self.claim("parent", concurrency=5))
        self.assertTrue(self.q.heartbeat(parent, token))
        self.assertEqual(self.status(parent), ("leased",))


class OutageTimerTest(test_hub.Base):
    def outage_past_the_limit(self):
        for _ in range(MAX_OUTAGE_S // MAX_BACKOFF_S + 2):
            self.now[0] += MAX_BACKOFF_S
            self.drain()

    def deferred(self):
        self.agent("a", "broken")
        job_id = self.engine.submit("a", "go")
        self.drain()
        self.assertEqual(self.job(job_id)["status"], "queued")
        self.now[0] += 60
        return job_id

    def test_time_spent_waiting_for_a_sub_job_is_not_outage_time(self):
        job_id = self.deferred()
        q = self.engine.queue
        con = sqlite3.connect(str(q.path))
        with con:
            con.execute("UPDATE jobs SET allow_spawn=1 WHERE id=?", (job_id,))
        con.close()
        job = q.claim("a", "test")
        self.assertTrue(q.complete(job_id, job["lease_token"], {}, spawn=[{"agent": "kid"}]))
        self.now[0] += MAX_OUTAGE_S + 10
        job = q.claim("kid", "test")
        self.assertTrue(q.complete(job["id"], job["lease_token"], {}))
        self.drain()                    # one more outage, the first one since
        self.assertEqual(self.job(job_id)["status"], "queued", self.job(job_id)["reason"])
        self.outage_past_the_limit()    # the new window still ends
        self.assertEqual(self.job(job_id)["status"], "dead")

    def test_a_retry_by_hand_gets_a_new_window(self):
        job_id = self.deferred()
        self.outage_past_the_limit()
        self.assertEqual(self.job(job_id)["status"], "dead")
        self.now[0] += 3600
        self.assertTrue(self.engine.queue.requeue(job_id))
        self.drain()
        self.assertEqual(self.job(job_id)["status"], "queued", self.job(job_id)["reason"])


if __name__ == "__main__":
    unittest.main()
