"""How much one failed try can add to the 24 hour outage limit.

Intended: a try adds the wait asked for before it, plus how late it was, and
lateness counts for at most one full backoff and one attempt. So the limit can
be reached late in wall clock time, but never by one stop or one refusal alone.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from hub import adapters  # noqa: E402
from hub.engine import MAX_BACKOFF_S, MAX_OUTAGE_S  # noqa: E402
from test_outage_window import Base  # noqa: E402

HOUR = 3600


class Bounds(Base):
    def setUp(self):
        super().setUp()
        self.now[0] = float(int(self.now[0]))   # whole seconds, so sums are exact
        self.agent("a", "broken")
        self.job_id = self.engine.submit("a", "go")
        self.late = MAX_BACKOFF_S + self.job(self.job_id)["timeout_s"]

    def refuse(self, retry_after):
        """One real try that the provider turns away, asking for this wait."""
        job = self.engine.queue.claim("a", "test")
        self.assertIsNotNone(job, self.job(self.job_id))
        attempt = self.engine._begin(job)
        self.engine.handle_error(job, job["lease_token"],
                                 adapters.AgentError("unavailable", "down", retry_after),
                                 attempt, self.engine.config.agents()["a"])

    def counted(self):
        return self.now[0] - self.job(self.job_id)["payload"]["hub"]["first_deferred"]


class SparseRetriesTest(Bounds):
    def test_a_job_tried_rarely_dies_well_after_a_day_of_wall_clock(self):
        self.refuse(MAX_BACKOFF_S)
        start = self.now[0]
        each = MAX_BACKOFF_S + self.late
        tries = int(MAX_OUTAGE_S // each) + 1
        for _ in range(tries - 1):
            self.now[0] += 2 * HOUR
            self.refuse(MAX_BACKOFF_S)
        self.assertEqual(self.counted(), (tries - 1) * each)
        self.assert_queued(self.job_id)
        self.now[0] += 2 * HOUR
        self.refuse(MAX_BACKOFF_S)
        self.assert_dead_of_outage(self.job_id)
        self.assertGreater(self.now[0] - start, 3 * MAX_OUTAGE_S)

    def test_jobs_behind_in_a_long_queue_keep_their_own_day(self):
        ids = [self.job_id]
        for _ in range(2):
            self.now[0] += 1
            ids.append(self.engine.submit("a", "go"))
        self.drain()
        self.down(ids[0], 25)
        self.assert_dead_of_outage(ids[0])
        for job_id in ids[1:]:
            self.assert_queued(job_id)
        self.down(ids[0], 50)                   # the queue does empty in the end
        for job_id in ids:
            self.assert_dead_of_outage(job_id)


class ShortStopTest(Bounds):
    def test_a_short_stop_counts_in_full(self):
        self.refuse(7)
        self.now[0] += 7 + self.late
        self.refuse(7)
        self.assertEqual(self.counted(), 7 + self.late)

    def test_a_longer_stop_counts_no_more_than_that(self):
        self.refuse(7)
        self.now[0] += 2 * MAX_OUTAGE_S
        self.refuse(7)
        self.assertEqual(self.counted(), 7 + self.late)
        self.assert_queued(self.job_id)


class LongRetryAfterTest(Bounds):
    def test_the_wait_the_provider_asked_for_counts_in_full(self):
        self.refuse(HOUR)
        for _ in range(MAX_OUTAGE_S // HOUR):
            self.now[0] += HOUR
            self.refuse(HOUR)
        self.assertEqual(self.counted(), MAX_OUTAGE_S)
        self.assert_queued(self.job_id)
        self.now[0] += HOUR
        self.refuse(HOUR)
        self.assert_dead_of_outage(self.job_id)

    def test_a_stop_on_top_of_a_long_wait_is_still_capped(self):
        self.refuse(HOUR)
        self.now[0] += 2 * MAX_OUTAGE_S
        self.refuse(HOUR)
        self.assertEqual(self.counted(), HOUR + self.late)
        self.assert_queued(self.job_id)

    def test_a_provider_cannot_ask_for_more_than_an_hour(self):
        self.assertEqual(adapters._retry_after({"Retry-After": str(MAX_OUTAGE_S)}), HOUR)


if __name__ == "__main__":
    unittest.main()
