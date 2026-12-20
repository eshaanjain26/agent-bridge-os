import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bridgeq.__main__ import main                    # noqa: E402
from bridgeq.ingress import Ingress                  # noqa: E402
from bridgeq.queue import Backpressure, Queue        # noqa: E402

ON = {"hermes_ingress": {"enabled": True}}


def task(task_id="t-1", kind="research", body="look", to="hermes"):
    return {"id": task_id, "to": to, "from": "orch", "subject": "s", "body": body,
            "payload": {"kind": kind}}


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


if __name__ == "__main__":
    unittest.main()
