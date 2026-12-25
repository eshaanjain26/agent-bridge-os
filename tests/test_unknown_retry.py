"""A job that may already have acted is never run again by an ordinary retry."""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_needs_api import OWNER, Base  # noqa: E402

REASON = "Checked the target system, nothing was written."


class Unknown(Base):
    def status(self, job_id):
        return self.hub.queue.get(job_id)["status"]

    def item(self, job_id):
        return [i for i in self.waiting() if i["job_id"] == job_id][0]

    def body(self, item, **extra):
        return dict({"confirm": True, "reason": REASON, "request_id": "req-1",
                     "job_hash": item.get("job_hash")}, **extra)

    def override(self, item, token=None, **extra):
        return self.call("/api/needs/%s/override" % item["id"], self.body(item, **extra), token)

    def timed_out(self, key="t"):
        job_id = self.hub.queue.submit({"agent": "x" + key, "title": "slow", "retry_safe": False})
        self.hub.queue.claim("x" + key, "test", lease_s=-1)
        self.hub.queue.reap()
        return job_id

    def log(self, job_id):
        return self.call("/api/ledger?job=" + job_id)[1]


class BlockedTest(Unknown):
    def test_single_and_bulk_retry_are_blocked_on_the_server(self):
        unsafe = self.dead_job(retry_safe=False)
        safe = self.dead_job(key="b")
        status, reply = self.call("/api/hub/jobs/%s/requeue" % unsafe, {})
        self.assertEqual(status, 409, reply)
        self.assertIn("unknown", reply["error"])
        self.assertEqual(self.status(unsafe), "dead")
        status, reply = self.call("/api/hub/requeue-dead", {})
        self.assertEqual((status, reply), (200, {"requeued": 1, "blocked": 1}))
        self.assertEqual((self.status(unsafe), self.status(safe)), ("dead", "queued"))
        self.assertFalse(self.hub.queue.requeue(unsafe))        # the CLI uses this too
        self.assertIsNone(self.hub.queue.claim("xa", "test"))

    def test_extra_fields_on_ordinary_retry_change_nothing(self):
        unsafe = self.dead_job(retry_safe=False)
        item = self.item(unsafe)
        for path in ("/api/hub/jobs/%s/requeue" % unsafe, "/api/needs/%s/retry" % item["id"],
                     "/api/hub/requeue-dead"):
            self.call(path, dict(self.body(item), force=True, override=item["job_hash"]))
            self.assertEqual(self.status(unsafe), "dead", path)

    def test_known_failed_job_is_still_retryable(self):
        safe = self.dead_job()
        self.assertEqual(self.call("/api/hub/jobs/%s/requeue" % safe, {})[0], 200)
        self.assertEqual(self.status(safe), "queued")

    def test_unsafe_job_that_never_started_is_still_retryable(self):
        job_id = self.hub.queue.submit({"agent": "x", "title": "t", "retry_safe": False})
        self.hub.queue.cancel(job_id)
        self.assertEqual(self.call("/api/hub/jobs/%s/requeue" % job_id, {})[0], 200)

    def test_yielded_then_cancelled_job_is_unknown(self):
        job_id = self.hub.queue.submit({"agent": "x", "title": "t", "retry_safe": False})
        job = self.hub.queue.claim("x", "test")
        self.hub.queue.yield_(job_id, job["lease_token"])        # attempts goes back to 0
        self.hub.queue.cancel(job_id)
        self.assertEqual(self.call("/api/hub/jobs/%s/requeue" % job_id, {})[0], 409)
        self.assertEqual(self.status(job_id), "dead")

    def test_job_view_says_the_outcome_is_unknown(self):
        unsafe, safe = self.dead_job(retry_safe=False), self.dead_job(key="b")
        rows = {r["id"]: r for r in self.call("/api/hub/jobs")[1]}
        self.assertEqual((rows[unsafe]["outcome_unknown"], rows[safe]["outcome_unknown"]),
                         (True, False))

    def test_timeout_never_runs_it(self):
        job_id = self.timed_out()
        self.call("/api/hub/requeue-dead", {})
        self.hub.queue.reap()
        self.assertEqual(self.status(job_id), "dead")
        self.assertIsNone(self.hub.queue.claim("xt", "test"))


class OverrideTest(Unknown):
    def test_override_runs_once_and_is_recorded(self):
        job_id = self.dead_job(retry_safe=False)
        item = self.item(job_id)
        self.assertIn("override", item["actions"])
        status, done = self.override(item)
        self.assertEqual(status, 200, done)
        self.assertEqual((done["state"], done["duplicate"]), ("answered", False))
        self.assertEqual(self.status(job_id), "queued")
        events = [e for e in self.log(job_id)["events"] if e["type"].startswith("decision.override")]
        self.assertEqual([e["type"] for e in events],
                         ["decision.override_started", "decision.override"])
        for event in events:
            self.assertEqual((event["actor"], event["payload"]["reason"],
                              event["payload"]["request_id"]), ("owner", REASON, "req-1"))
        self.assertTrue(self.log(job_id)["intact"])
        rows = [r for r in self.server.store.audit_rows() if r["action"] == "needs.override"]
        self.assertEqual([(r["by"], r["reason"], r["request_id"]) for r in rows],
                         [("owner", REASON, "req-1")])

        # it fails again: the same request must not run it a second time
        job = self.hub.queue.claim("xa", "test")
        self.hub.queue.fail(job_id, job["lease_token"], "boom", retry=False)
        status, again = self.override(item)
        self.assertEqual((status, again["duplicate"]), (200, True))
        self.assertEqual(self.status(job_id), "dead")
        self.assertEqual(self.override(item, request_id="req-2")[0], 409)
        self.assertEqual(self.override(item, reason="other")[0], 409)
        self.assertEqual(self.status(job_id), "dead")
        # the new failure is a new item, and its ordinary retry is blocked again
        self.assertNotEqual(self.item(job_id)["id"], item["id"])
        self.assertEqual(self.call("/api/hub/jobs/%s/requeue" % job_id, {})[0], 409)

    def test_request_id_cannot_be_reused_for_another_job(self):
        first, second = self.dead_job(retry_safe=False), self.dead_job(retry_safe=False, key="b")
        self.assertEqual(self.override(self.item(first))[0], 200)
        self.assertEqual(self.override(self.item(second))[0], 409)
        self.assertEqual(self.status(second), "dead")

    def test_it_must_be_confirmed_and_explained(self):
        job_id = self.dead_job(retry_safe=False)
        item = self.item(job_id)
        for extra in ({"confirm": False}, {"confirm": "true"}, {"confirm": None},
                      {"reason": "  "}, {"request_id": ""}, {"job_hash": ""}):
            status, reply = self.override(item, **extra)
            self.assertIn(status, (400, 409), (extra, reply))
        self.assertEqual(self.status(job_id), "dead")
        self.assertEqual(self.override(item)[0], 200)

    def test_changed_job_invalidates_the_confirmation(self):
        job_id = self.dead_job(retry_safe=False)
        item = self.item(job_id)
        for column, value in (("payload", '{"prompt": "something else"}'), ("agent", "other"),
                              ("title", "renamed")):
            before = self.hub.queue.get(job_id)
            with self.hub.queue._tx() as con:
                con.execute("UPDATE jobs SET %s=? WHERE id=?" % column, (value, job_id))
            status, reply = self.override(item)
            self.assertEqual(status, 409, (column, reply))
            self.assertEqual(self.status(job_id), "dead")
            old = before[column]
            with self.hub.queue._tx() as con:
                con.execute("UPDATE jobs SET %s=? WHERE id=?" % column,
                            (json.dumps(old) if column == "payload" else old, job_id))

    def test_stale_item_from_an_earlier_failure_is_refused(self):
        job_id = self.dead_job(retry_safe=False)
        item = self.item(job_id)
        self.assertEqual(self.override(item)[0], 200)
        job = self.hub.queue.claim("xa", "test")
        self.hub.queue.fail(job_id, job["lease_token"], "boom", retry=False)
        new = self.item(job_id)
        self.assertEqual(self.override(new, request_id="r2", job_hash=item["job_hash"])[0], 409)
        self.assertEqual(self.status(job_id), "dead")

    def test_dismissed_or_cancelled_is_never_run(self):
        dismissed = self.dead_job(retry_safe=False)
        item = self.item(dismissed)
        self.assertEqual(self.call("/api/needs/%s/cancel" % item["id"], {})[0], 200)
        self.assertEqual(self.override(item)[0], 409)
        self.assertEqual(self.status(dismissed), "dead")
        cancelled = self.hub.queue.submit({"agent": "xc", "title": "t", "retry_safe": False})
        self.hub.queue.claim("xc", "test")
        self.hub.queue.cancel(cancelled)
        left = self.item(cancelled)                  # visible, but never runnable
        self.assertEqual((left["kind"], left["actions"]), ("unknown_outcome", ["answer", "cancel"]))
        self.assertFalse(self.hub.queue.requeue(cancelled))
        state = self.hub.queue.state_hash(self.hub.queue.get(cancelled))
        self.assertFalse(self.hub.queue.requeue(cancelled, override=state))
        self.assertEqual(self.status(cancelled), "dead")

    def test_recording_what_you_found_does_not_run_it_but_allows_override(self):
        job_id = self.dead_job(retry_safe=False)
        item = self.item(job_id)
        self.assertEqual(self.call("/api/needs/%s/answer" % item["id"],
                                   {"answer": "not sent"})[0], 200)
        self.assertEqual(self.status(job_id), "dead")
        self.assertEqual(self.call("/api/needs/" + item["id"])[1]["actions"], ["override"])
        self.assertEqual(self.override(item)[0], 200)
        self.assertEqual(self.status(job_id), "queued")

    def test_known_failure_has_no_override(self):
        job_id = self.dead_job()
        item = self.item(job_id)
        self.assertNotIn("override", item["actions"])
        self.assertEqual(self.override(item, job_hash="x")[0], 409)
        self.assertEqual(self.status(job_id), "dead")

    def test_queue_refusal_is_not_reported_as_success(self):
        job_id = self.dead_job(retry_safe=False)
        item = self.item(job_id)
        with mock.patch.object(self.hub.queue, "requeue", return_value=False):
            for _ in range(2):
                status, reply = self.override(item)
                self.assertEqual(status, 409, reply)
        self.assertEqual(self.call("/api/needs/" + item["id"])[1]["state"], "pending")
        types = [e["type"] for e in self.log(job_id)["events"]]
        self.assertIn("decision.override_failed", types)
        self.assertNotIn("decision.override", types)
        self.assertEqual(self.override(item, request_id="req-2")[0], 200)

    def test_interrupted_override_stays_closed(self):
        job_id = self.dead_job(retry_safe=False)
        item = self.item(job_id)
        with mock.patch.object(self.hub.queue, "requeue", side_effect=OSError()):
            self.assertEqual(self.override(item)[0], 500)
        for request_id in ("req-1", "req-2"):
            self.assertEqual(self.override(item, request_id=request_id)[0], 409)
        self.assertEqual(self.status(job_id), "dead")

    def test_who_may_override(self):
        job_id = self.dead_job(retry_safe=False)
        item = self.item(job_id)
        for role in ("worker", "viewer", "member"):
            self.assertEqual(self.override(item, self.user(role + "1", role))[0], 403, role)
        self.assertEqual(self.override(item, "wrong-token")[0], 401)
        self.assertEqual(self.override(item, "")[0], 401)
        self.assertEqual(self.status(job_id), "dead")
        self.assertEqual(self.override(item, OWNER)[0], 200)


class OpenLoopbackOverrideTest(Unknown):
    token = ""

    def test_no_override_without_sign_in(self):
        job_id = self.dead_job(retry_safe=False)
        item = self.item(job_id)
        status, reply = self.override(item)
        self.assertEqual(status, 403, reply)
        self.assertEqual(self.status(job_id), "dead")
        self.assertEqual(self.call("/api/hub/jobs/%s/requeue" % job_id, {})[0], 409)


if __name__ == "__main__":
    unittest.main()
