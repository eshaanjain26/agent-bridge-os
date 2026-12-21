import io
import json
import threading
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bridgeq.__main__ import main                    # noqa: E402
from bridgeq.ingress import Ingress, from_message, is_older_key    # noqa: E402
from bridgeq.queue import Backpressure, Queue        # noqa: E402

ON = {"hermes_ingress": {"enabled": True}}


def task(task_id="t-1", kind="research", body="look", to="hermes", type="task"):
    return {"id": task_id, "to": to, "from": "orch", "subject": "s", "body": body,
            "type": type, "payload": {"kind": kind}}


def real(kind="gmail_search", type="task", extra=None):
    """Shape of a live agentbus record for Hermes (fake values)."""
    payload = {"kind": kind}
    payload.update(extra or {})
    return {"id": "msg-0123456789ab", "from": "muse", "to": "hermes", "type": type,
            "subject": "find mail", "body": "search for X", "payload": payload,
            "reply_to": None, "status": "unread", "created_at": "2026-12-20T00:00:00Z"}


class IngressTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.db = self.tmp / "q.db"
        self.ingress = Ingress(ON, self.db)
        self.q = Queue(self.tmp / "q.db")

    def run_job(self, result="ok"):
        job = self.q.claim("hermes", "w", concurrency=10)
        self.assertTrue(self.q.complete(job["id"], job["lease_token"], result))

    def test_flag_off_is_a_no_op(self):
        db = self.tmp / "off.db"
        for config in ({}, {"hermes_ingress": {"enabled": "true"}}):
            off = Ingress(config, db)
            self.assertIsNone(off.submit(task()))
            self.assertFalse(off.deliver("t-1", self.fail))
            self.assertEqual(off.reconcile(), {"completed": [], "failed": [], "open": []})
        (self.tmp / "m.json").write_text(json.dumps(task()))
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["--db", str(db), "ingress", "submit",
                                   str(self.tmp / "m.json")]), 0)
        self.assertEqual(out.getvalue().strip(), "null")
        self.assertFalse(db.exists())

    def test_side_effect_and_foreign_tasks_are_not_taken(self):
        for message in (task(kind="send"), task(kind=None), task(kind=["dev"]),
                        task(to="claude"), task(task_id=""), {"id": "x", "to": "hermes"}):
            self.assertIsNone(self.ingress.submit(message))
        self.assertIsNone(self.q.claim("hermes", "w"))

    def test_duplicate_submit_returns_the_job_and_never_reruns(self):
        first = self.ingress.submit(task())
        again = self.ingress.submit(task())
        self.assertEqual((first["created"], again["created"]), (True, False))
        self.assertEqual(first["job_id"], again["job_id"])
        self.run_job("answer")
        done = Ingress(ON, self.db).submit(task(body="different"))
        self.assertEqual((done["job_id"], done["status"], done["result"]),
                         (first["job_id"], "done", "answer"))
        self.assertTrue(done["payload_changed"])
        self.assertIsNone(self.q.claim("hermes", "w"))

    def test_job_already_enqueued_by_from_msg_is_adopted(self):
        (self.tmp / "m.json").write_text(json.dumps(task()))
        out = io.StringIO()
        with redirect_stdout(out):
            main(["--db", str(self.db), "from-msg", str(self.tmp / "m.json")])
        record = self.ingress.submit(task())
        self.assertEqual([record["job_id"]], json.loads(out.getvalue()))
        self.assertFalse(record["created"])

    def test_result_is_stored_before_ack(self):
        self.ingress.submit(task())
        self.assertFalse(self.ingress.deliver("t-1", self.fail))    # not finished
        self.assertFalse(self.ingress.mark_acked("t-1"))
        self.run_job({"text": "answer"})
        seen = []

        def ack(record):
            # A separate connection sees the committed result, not yet acked.
            other = Ingress(ON, self.db).get("t-1")
            seen.append((record["result"], other["result"], other["acked"]))

        self.assertTrue(self.ingress.deliver("t-1", ack))
        self.assertTrue(self.ingress.deliver("t-1", ack))
        self.assertEqual(seen, [({"text": "answer"}, {"text": "answer"}, False)])
        self.assertEqual(self.ingress.reconcile()["completed"], [])

    def test_failed_ack_stays_listed(self):
        self.ingress.submit(task())
        self.run_job()

        def boom(record):
            raise OSError("upstream down")

        with self.assertRaises(OSError):
            self.ingress.deliver("t-1", boom)
        self.assertFalse(self.ingress.deliver("t-1", lambda r: False))
        # Rolled back: the listing still shows what is owed upstream.
        listed = Ingress({}, self.db).reconcile()["completed"]
        self.assertEqual([(r["task_id"], r["result"]) for r in listed], [("t-1", "ok")])

    def test_dead_task_is_listed_and_requeued_result_needs_a_new_ack(self):
        job_id = self.ingress.submit(task())["job_id"]
        self.assertEqual(self.ingress.reconcile()["open"][0]["task_id"], "t-1")
        job = self.q.claim("hermes", "w")
        self.q.fail(job_id, job["lease_token"], "broke", retry=False)
        self.assertEqual(self.ingress.reconcile()["failed"][0]["reason"], "broke")
        self.assertTrue(self.ingress.mark_acked("t-1"))
        self.assertEqual(self.ingress.reconcile()["failed"], [])
        self.q.requeue(job_id)
        self.run_job("second")
        self.assertEqual(self.ingress.reconcile()["completed"][0]["result"], "second")

    def test_full_queue_takes_nothing(self):
        full = Ingress(ON, self.db, {"max_queued_total": 0})
        with self.assertRaises(Backpressure):
            full.submit(task())
        self.assertIsNone(full.get("t-1"))

    # ---- real shape, races, retries ------------------------------------

    def test_real_agentbus_shape_eligibility(self):
        self.assertIsNotNone(self.ingress.submit(real("gmail_search")))
        self.assertIsNotNone(Ingress(ON, self.db).submit(
            dict(real("gmail_read"), id="msg-aaaaaaaaaaaa")))
        for message in (real("gmail_send"), real("gmail_draft"),
                        real("instruction"),                       # free text, not safe
                        real("instruction", extra={"retry_safe": "yes"}),
                        real("gmail_search", type="message"),      # chat, not a task
                        real("gmail_search", type="deliverable")):
            self.assertIsNone(self.ingress.submit(dict(message, id="msg-bbbbbbbbbbbb")))
        opted = self.ingress.submit(real("instruction", extra={"retry_safe": True}))
        self.assertIsNotNone(opted)
        self.assertTrue(from_message(real("gmail_read"))["retry_safe"])
        self.assertFalse(from_message(real("instruction"))["retry_safe"])
        self.assertEqual(from_message(real())["idempotency_key"], "msg:msg-0123456789ab")

    def test_changed_content_is_flagged_not_queued(self):
        first = self.ingress.submit(real())
        self.assertFalse(first["payload_changed"])
        changed = self.ingress.submit(dict(real(), body="different"))
        self.assertEqual((changed["job_id"], changed["created"], changed["payload_changed"]),
                         (first["job_id"], False, True))
        job = self.q.claim("hermes", "w")
        self.assertEqual(job["payload"]["body"], "search for X")
        self.assertIsNone(self.q.claim("hermes", "w"))

    def test_concurrent_delivery_sends_once(self):
        self.ingress.submit(task())
        self.run_job("r")
        sent, started, release = [], threading.Event(), threading.Event()

        def slow(record):
            sent.append(record["ack_key"])
            started.set()
            self.assertTrue(release.wait(10))

        results = []
        first = threading.Thread(target=lambda: results.append(
            Ingress(ON, self.db).deliver("t-1", slow)))
        first.start()
        self.assertTrue(started.wait(10))
        second = Ingress(ON, self.db).deliver("t-1", slow)    # claimed elsewhere
        release.set()
        first.join(10)
        self.assertFalse(second)
        self.assertEqual(results, [True])
        self.assertEqual(len(sent), 1)
        self.assertTrue(Ingress(ON, self.db).deliver("t-1", self.fail))   # already acked

    def test_send_slower_than_the_claim_ttl_is_not_taken_over(self):
        self.ingress.submit(task())
        self.run_job()
        sent, others = [], []

        def slow(record):
            sent.append(record["ack_key"])
            time.sleep(1.5)                                   # well past the TTL
            others.append(Ingress(ON, self.db).deliver("t-1", sent.append))

        with mock.patch("bridgeq.ingress.CLAIM_TTL_S", 0.6):
            self.assertTrue(self.ingress.deliver("t-1", slow))
        self.assertEqual(others, [False])
        self.assertEqual(len(sent), 1)

    def test_hung_send_times_out_and_is_retried_with_the_same_key(self):
        self.ingress.submit(task())
        self.run_job()
        release, returned, sent = threading.Event(), threading.Event(), []
        self.addCleanup(release.set)

        def hung(record):
            sent.append(record["ack_key"])
            release.wait(10)
            returned.set()

        with mock.patch("bridgeq.ingress.SEND_TIMEOUT_S", 0.5), \
                mock.patch("bridgeq.ingress.CLAIM_TTL_S", 0.3):
            self.assertFalse(self.ingress.deliver("t-1", hung))
            self.assertFalse(returned.is_set())                       # gave up first
            self.assertFalse(self.ingress.get("t-1")["acked"])
            time.sleep(0.6)                                           # renewal stopped
            self.assertTrue(self.ingress.deliver("t-1", lambda r: sent.append(r["ack_key"])))
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0], sent[1])
        release.set()                                                 # late return
        self.assertTrue(returned.wait(5))
        self.assertTrue(self.ingress.get("t-1")["acked"])

    def test_failed_send_clears_the_claim(self):
        self.ingress.submit(task())
        self.run_job()

        def boom(record):
            raise OSError("down")

        with self.assertRaises(OSError):
            self.ingress.deliver("t-1", boom)
        self.assertFalse(self.ingress.deliver("t-1", lambda r: False))
        sent = []
        self.assertTrue(self.ingress.deliver("t-1", lambda r: sent.append(r)))
        self.assertEqual(len(sent), 1)

    def test_crash_after_upstream_accept_retries_with_same_key(self):
        self.ingress.submit(task())
        self.run_job()
        upstream = set()                       # idempotent upstream, keyed by ack_key
        record = self.ingress._claim("t-1")    # deliverer claims, sends, then dies
        upstream.add(record["ack_key"])
        later = Ingress(ON, self.db)
        self.assertFalse(later.deliver("t-1", self.fail))            # claim still fresh
        with later._queue._tx() as con:                              # claim expires
            con.execute("UPDATE ingress SET claim_at=claim_at-1000")
        self.assertTrue(later.deliver("t-1", lambda r: upstream.add(r["ack_key"])))
        self.assertEqual(len(upstream), 1)
        self.assertEqual(later.reconcile()["completed"], [])

    def test_ack_not_recorded_if_job_finished_again_mid_delivery(self):
        job_id = self.ingress.submit(task())["job_id"]
        job = self.q.claim("hermes", "w")
        self.q.fail(job_id, job["lease_token"], "broke", retry=False)

        def requeue_and_finish(record):
            self.q.requeue(job_id)
            self.run_job("second")

        self.assertFalse(self.ingress.deliver("t-1", requeue_and_finish))
        owed = self.ingress.reconcile()["completed"]
        self.assertEqual([(r["task_id"], r["result"]) for r in owed], [("t-1", "second")])
        self.assertFalse(self.ingress.mark_acked("t-1", finished_at=1.0))
        sent = []
        self.assertTrue(self.ingress.deliver("t-1", lambda r: sent.append(r["result"])))
        self.assertEqual(sent, ["second"])

    # ---- receiver contract (docs/INGRESS-CUTOVER.md) --------------------

    def test_only_false_from_send_ack_means_not_accepted(self):
        for i, (returned, acked) in enumerate(
                ((None, True), (True, True), (0, True), ("", True), (False, False))):
            with self.subTest(returned=returned):
                task_id = "t-%d" % i
                self.ingress.submit(task(task_id))
                self.run_job()
                self.assertIs(self.ingress.deliver(task_id, lambda r: returned), acked)
                self.assertIs(self.ingress.get(task_id)["acked"], acked)

    def test_equal_ack_key_is_not_older(self):
        self.ingress.submit(task())
        self.run_job()
        key = self.ingress.get("t-1")["ack_key"]
        # The receiver has to drop repeats with its own equality check.
        self.assertFalse(is_older_key(key, key))
        self.assertFalse(is_older_key("t-1:2.0", "t-1:2.00"))    # compared as numbers

    # ---- re-finish while a claim is active ------------------------------

    def fail_job(self):
        job_id = self.ingress.submit(task())["job_id"]
        job = self.q.claim("hermes", "w")
        self.q.fail(job_id, job["lease_token"], "broke", retry=False)
        return job_id

    def test_refinish_during_active_claim_acks_each_finish_once(self):
        job_id, sent, inner = self.fail_job(), [], []

        def first(record):
            sent.append(record["ack_key"])
            self.q.requeue(job_id)
            self.run_job("second")
            # The claim on the old finish is still fresh: it must not block this one.
            inner.append(Ingress(ON, self.db).deliver(
                "t-1", lambda r: sent.append(r["ack_key"])))

        self.assertFalse(self.ingress.deliver("t-1", first))    # old finish, not recorded
        self.assertEqual(inner, [True])
        self.assertEqual(len(set(sent)), 2)
        self.assertTrue(self.ingress.get("t-1")["acked"])
        self.assertEqual(self.ingress.reconcile()["completed"], [])
        self.assertTrue(self.ingress.deliver("t-1", self.fail))    # no third send

    def test_old_send_failing_keeps_the_claim_on_the_new_finish(self):
        job_id, inner = self.fail_job(), []

        def old(record):
            self.q.requeue(job_id)
            self.run_job("second")
            self.newer = Ingress(ON, self.db)._claim("t-1")    # still sending
            raise OSError("down")

        with self.assertRaises(OSError):
            self.ingress.deliver("t-1", old)
        self.assertIsNotNone(self.newer)
        self.assertFalse(self.ingress.deliver("t-1", self.fail))

    def test_expired_deliverer_failing_keeps_the_newer_claim(self):
        self.ingress.submit(task())
        self.run_job()

        def stalled(record):
            with self.ingress._queue._tx() as con:                  # outlives the TTL
                con.execute("UPDATE ingress SET claim_at=claim_at-1000")
            self.assertIsNotNone(Ingress(ON, self.db)._claim("t-1"))    # takes over
            return False

        self.assertFalse(self.ingress.deliver("t-1", stalled))
        self.assertFalse(self.ingress.deliver("t-1", self.fail))    # no third sender

    def test_ack_key_is_stable_per_finish_and_new_for_each_finish(self):
        job_id = self.fail_job()
        old = self.ingress.get("t-1")["ack_key"]
        self.assertEqual(Ingress(ON, self.db).reconcile()["failed"][0]["ack_key"], old)
        self.q.requeue(job_id)
        self.run_job("second")
        self.assertNotEqual(self.ingress.get("t-1")["ack_key"], old)

    def test_cli_ack_of_a_superseded_finish_is_refused(self):
        job_id = self.fail_job()
        old = self.ingress.get("t-1")["finished_at"]
        self.q.requeue(job_id)
        self.run_job("second")
        ack = ["--db", str(self.db), "ingress", "ack", "t-1", "--finished-at"]
        self.assertEqual(main(ack + [repr(old)]), 1)
        self.assertEqual(len(self.ingress.reconcile()["completed"]), 1)    # still owed
        self.assertEqual(main(ack + [repr(self.ingress.get("t-1")["finished_at"])]), 0)
        self.assertEqual(self.ingress.reconcile()["completed"], [])

    # ---- older result arriving last -------------------------------------

    def test_older_result_arriving_last_is_ignored(self):
        job_id, upstream = self.fail_job(), {}

        def accept(record):
            if not is_older_key(record["ack_key"], upstream.get("key")):
                upstream.update(key=record["ack_key"], status=record["status"])

        def slow_old(record):
            self.q.requeue(job_id)
            self.run_job("second")
            self.assertTrue(Ingress(ON, self.db).deliver("t-1", accept))
            accept(record)                                   # old one lands last

        self.assertFalse(self.ingress.deliver("t-1", slow_old))
        self.assertEqual(upstream["status"], "done")
        self.assertTrue(self.ingress.get("t-1")["acked"])
        self.assertTrue(is_older_key("a:b:1.0", "a:b:2.0"))
        self.assertFalse(is_older_key("a:b:2.0", "a:b:2.0"))
        self.assertFalse(is_older_key("a:1.0", "b:2.0"))

    def finish_after_clock_rollback(self, job_id):
        self.q.requeue(job_id)
        self.q.clock = lambda: 1.0
        self.run_job("second")
        self.q.clock = time.time

    def test_newer_finish_after_clock_rollback_is_sent_in_order(self):
        job_id, sent = self.fail_job(), []
        self.assertTrue(self.ingress.deliver("t-1", lambda r: sent.append(r["ack_key"])))
        self.finish_after_clock_rollback(job_id)
        self.assertTrue(self.ingress.deliver("t-1", lambda r: sent.append(r["ack_key"])))
        self.assertTrue(is_older_key(sent[0], sent[1]))
        again = Ingress(ON, self.db).get("t-1")
        self.assertEqual((again["ack_key"], again["acked"]), (sent[1], True))

    def test_clock_rollback_after_an_unconfirmed_send(self):
        job_id, sent = self.fail_job(), []

        def lost_reply(record):                  # upstream may have it: we cannot tell
            sent.append(record["ack_key"])
            raise OSError("timeout")

        with self.assertRaises(OSError):
            self.ingress.deliver("t-1", lost_reply)
        self.finish_after_clock_rollback(job_id)
        newer = self.ingress.reconcile()["completed"][0]
        self.assertTrue(is_older_key(sent[0], newer["ack_key"]))
        self.assertTrue(self.ingress.mark_acked("t-1", finished_at=newer["finished_at"]))

    def test_refinish_at_the_same_timestamp_gets_a_new_later_key(self):
        self.q.clock = lambda: 1000.0                        # both finishes, one time
        job_id, sent = self.fail_job(), []
        self.assertTrue(self.ingress.deliver("t-1", lambda r: sent.append(r["ack_key"])))
        self.q.requeue(job_id)
        self.run_job("second")
        record = self.ingress.get("t-1")
        self.assertFalse(record["acked"])
        self.assertTrue(is_older_key(sent[0], record["ack_key"]))
        self.assertTrue(self.ingress.deliver("t-1", lambda r: sent.append(r["ack_key"])))
        self.assertEqual(sent[1], record["ack_key"])
        # Reading again must not move an already delivered finish.
        again = self.ingress.get("t-1")
        self.assertEqual((again["ack_key"], again["acked"]), (sent[1], True))

    def test_flag_off_reconcile_and_ack_drain(self):
        self.ingress.submit(task("a"))
        self.ingress.submit(task("b"))
        self.run_job("ra")
        off = Ingress({}, self.db)
        listed = off.reconcile()
        self.assertEqual([r["task_id"] for r in listed["completed"]], ["a"])
        self.assertEqual([r["task_id"] for r in listed["open"]], ["b"])
        self.assertFalse(off.deliver("a", self.fail))             # deliver stays off
        self.assertTrue(off.mark_acked("a"))                      # manual drain works
        self.assertFalse(off.mark_acked("b"))                     # not final yet
        self.assertEqual(off.reconcile()["completed"], [])
        self.assertIsNone(off.submit(task("c")))


if __name__ == "__main__":
    unittest.main()
