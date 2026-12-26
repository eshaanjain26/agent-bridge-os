"""What the router's 24 hour outage limit counts.

It may only dead-letter a job after a day in which the router was really seeing
the provider fail. Time when nobody tried, another agent's outage, and an outage
that already ended do not count.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_hub  # noqa: E402
from hub.engine import LEASE_S, MAX_BACKOFF_S, MAX_OUTAGE_S  # noqa: E402
from test_stale_parent import StaleBase  # noqa: E402

DAY_AND_MORE = MAX_OUTAGE_S + 3600


class Base(test_hub.Base):
    def down(self, job_id, hours):
        """The router keeps trying a failing provider for this long."""
        for _ in range(int(hours * 3600 // MAX_BACKOFF_S)):
            self.now[0] += MAX_BACKOFF_S
            self.drain()

    def deferred(self, **extra):
        self.agent("a", "broken", **extra)
        job_id = self.engine.submit("a", "go")
        self.drain()
        self.assert_queued(job_id)
        return job_id

    def assert_queued(self, job_id, agent="a"):
        job = self.job(job_id)
        self.assertEqual((job["status"], job["agent"]), ("queued", agent), job["reason"])

    def assert_dead_of_outage(self, job_id):
        job = self.job(job_id)
        self.assertEqual(job["status"], "dead")
        self.assertIn("outage_too_long", job["reason"])


class TimeNobodyTriedTest(Base):
    def test_the_router_was_switched_off(self):
        job_id = self.deferred()
        self.now[0] += DAY_AND_MORE
        self.drain()                    # one blip on the way back up
        self.assert_queued(job_id)

    def test_the_time_seen_before_and_after_still_adds_up(self):
        job_id = self.deferred()
        self.down(job_id, 20)
        self.now[0] += 3 * MAX_OUTAGE_S
        self.drain()
        self.down(job_id, 2)
        self.assert_queued(job_id)
        self.down(job_id, 3)
        self.assert_dead_of_outage(job_id)

    def test_the_agent_was_switched_off(self):
        job_id = self.deferred()
        self.agent("a", "broken", enabled=False)
        self.now[0] += DAY_AND_MORE
        self.drain()
        self.agent("a", "broken", enabled=True)
        self.drain()
        self.assert_queued(job_id)

    def test_shutting_down_again_right_after_a_long_stop(self):
        job_id = self.deferred()
        self.now[0] += DAY_AND_MORE
        job = self.engine.queue.claim("a", "test")
        self.assertTrue(self.engine.queue.release(job_id, job["lease_token"], reason="hub_shutdown"))
        self.drain()
        self.assert_queued(job_id)

    def test_a_job_deferred_by_the_older_version(self):
        job_id = self.deferred()
        con = self.engine.queue._connect()
        con.execute("UPDATE jobs SET payload=json_remove(payload, '$.hub.retry_due') WHERE id=?",
                    (job_id,))
        con.close()
        self.now[0] += DAY_AND_MORE
        self.drain()
        self.assert_queued(job_id)

    def test_the_machine_died_mid_attempt(self):
        job_id = self.deferred()
        self.now[0] += MAX_BACKOFF_S
        self.assertIsNotNone(self.engine.queue.claim("a", "test", lease_s=LEASE_S))
        self.now[0] += DAY_AND_MORE
        self.engine.queue.reap()
        self.now[0] += MAX_BACKOFF_S
        self.drain()
        self.assert_queued(job_id)


class AnotherOutageTest(Base):
    def test_a_failover_starts_the_new_agent_afresh(self):
        self.agent("spare", "broken", enabled=False)
        job_id = self.deferred(fallbacks=["spare"])
        self.down(job_id, 23)
        self.agent("spare", "broken", enabled=True)
        self.down(job_id, 0.5)          # fails over, then the spare is down too
        self.down(job_id, 2)
        self.assert_queued(job_id, "spare")
        self.down(job_id, 23)
        self.assert_dead_of_outage(job_id)

    def test_an_answer_from_the_provider_ends_the_outage(self):
        job_id = self.deferred()
        self.down(job_id, 23)
        self.agent("a", "cut")          # reachable again, but this answer is cut off
        self.now[0] += MAX_BACKOFF_S
        self.drain()
        self.assertEqual(self.job(job_id)["attempts"], 1, self.job(job_id)["reason"])
        self.agent("a", "broken")
        self.down(job_id, 2)
        self.assert_queued(job_id)

    def test_broken_answers_between_outages_still_run_out_of_attempts(self):
        job_id = self.deferred()
        for _ in range(3):
            self.agent("a", "cut")
            self.now[0] += MAX_BACKOFF_S
            self.drain()
            self.agent("a", "broken")
            self.down(job_id, 1)
        self.assertEqual(self.job(job_id)["status"], "dead")


class StoredQueuedParentDisplayTest(StaleBase):
    """Intended: a row left by the older version is repaired by claim, not by reads."""

    def test_reading_leaves_it_queued_and_nothing_runs_it(self):
        parent, child = self.stale()
        self.q.get(parent)
        self.q.list(status="queued")
        self.q.metrics()
        self.q.reap()
        self.assertEqual(self.status(parent, child), ("queued", "queued"))
        self.assertIsNone(self.claim("parent"))
        self.assertEqual(self.status(parent), ("waiting",))

    def test_if_the_sub_job_finishes_first_it_simply_runs_once(self):
        parent, child = self.stale()
        self.finish("kid", child)
        self.assertEqual(self.status(parent), ("queued",))
        self.assert_runs_once(parent)


if __name__ == "__main__":
    unittest.main()
