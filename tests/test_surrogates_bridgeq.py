"""Lone surrogates in the bridgeq queue, its workers, the Hermes ingress and the CLI."""
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from abos import a2a                         # noqa: E402
from bridgeq import worker                   # noqa: E402
from bridgeq.__main__ import main            # noqa: E402
from bridgeq.ingress import Ingress          # noqa: E402
from bridgeq.queue import Queue              # noqa: E402

HALF, KEPT = "a\ud800", "a\ufffd"


class SurrogateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.db = self.tmp / "q.db"
        self.q = Queue(self.db, {"backoff_seconds": 0, "max_continuations": None})

    def cli(self, *args):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = main(["--db", str(self.db)] + list(args))
        return code, out.getvalue()

    def agent(self, code):
        path = self.tmp / "agent.py"
        path.write_text(code, encoding="utf-8")
        return {"cmd": [sys.executable, str(path)]}

    def run_agent(self, code, **spec):
        job_id = self.q.submit(dict({"agent": "a"}, **spec))
        worker.run_one(self.q, "a", self.agent(code))
        return self.q.get(job_id)

    def test_submit_keeps_the_job_and_its_batch(self):
        specs = self.tmp / "jobs.json"
        specs.write_text(json.dumps([{"agent": "a", "title": HALF, "context": HALF, "cache": True,
                                      "payload": {HALF: HALF}}, {"agent": "a"}]))
        code, out = self.cli("submit", str(specs))
        self.assertEqual(code, 0)
        job = self.q.get(json.loads(out)[0])
        self.assertEqual((job["title"], job["context"], job["payload"]),
                         (KEPT, KEPT, {KEPT: KEPT}))

    def test_a_worker_answer_is_kept(self):
        for retry_safe in (True, False):
            job = self.run_agent("import json\nprint(json.dumps({'result': 'a\\ud800'}))",
                                 retry_safe=retry_safe)
            self.assertEqual((job["status"], job["result"], job["reason"]), ("done", KEPT, None))

    def test_the_same_checkpoint_again_is_not_progress(self):
        code = ("import json, os\n"
                "json.dump({'progress': 'a\\ud800'}, open(os.environ['BRIDGEQ_CHECKPOINT'], 'w'))\n"
                "print(json.dumps({'continue': True}))")
        job = self.run_agent(code)
        self.assertEqual((job["status"], job["checkpoint"], job["continuations"]),
                         ("queued", {"progress": KEPT}, 0))
        worker.run_one(self.q, "a", self.agent(code))
        self.assertEqual(self.q.get(job["id"])["continuations"], 1)

    def test_a_sub_job_with_a_surrogate_is_spawned(self):
        job = self.run_agent("import json\nprint(json.dumps({'result': None, "
                             "'spawn': [{'title': 'a\\ud800'}]}))", allow_spawn=True)
        self.assertEqual(job["status"], "waiting", job["reason"])

    def test_progress_and_a_failure_reason_are_stored(self):
        job_id = self.q.submit({"agent": "a", "max_attempts": 1})
        token = self.q.claim("a", "w")["lease_token"]
        self.assertTrue(self.q.heartbeat(job_id, token, progress=HALF))
        self.assertEqual(self.q.get(job_id)["progress"], KEPT)
        self.assertTrue(self.q.fail(job_id, token, HALF))
        self.assertEqual(self.q.get(job_id)["reason"], KEPT)
        self.assertEqual(self.cli("status")[0], 0)

    def test_a_hermes_task_is_queued_and_not_reported_changed(self):
        ingress = Ingress({"hermes_ingress": {"enabled": True}}, self.db)
        message = {"id": "msg-1", "to": "hermes", "type": "task", "subject": HALF, "body": HALF,
                   "payload": {"kind": "research"}}
        self.assertTrue(ingress.submit(message)["created"])
        again = ingress.submit(message)
        self.assertEqual((again["created"], again["payload_changed"]), (False, False))

    def test_an_argument_that_is_not_text_is_refused(self):
        bad = "j-\udcff"       # how a byte that is not UTF-8 arrives in argv
        config = self.tmp / "config.json"
        config.write_text("{}")
        self.assertEqual(self.cli("show", bad), (1, ""))
        self.assertEqual(self.cli("requeue", bad), (1, ""))
        self.assertEqual(self.cli("--config", str(config), "ingress", "ack", bad), (1, ""))

    # ---- identifiers are refused, never rewritten ------------------------

    def rows(self, table="jobs"):
        con = sqlite3.connect(str(self.db))
        try:
            return con.execute("SELECT COUNT(*) FROM %s" % table).fetchone()[0]
        finally:
            con.close()

    def refused(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--db", str(self.db)] + list(args))
        self.assertEqual((code, out.getvalue()), (1, ""))
        self.assertEqual(len(err.getvalue().splitlines()), 1, err.getvalue())
        return err.getvalue()

    def write(self, name, value):
        path = self.tmp / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return str(path)

    def test_submit_refuses_an_identifier_that_is_not_text(self):
        for name, spec in (("agent", {"agent": HALF}),
                           ("lane", {"agent": "a", "lane": HALF}),
                           ("idempotency_key", {"agent": "a", "idempotency_key": HALF}),
                           ("after", {"agent": "a", "after": [HALF]})):
            batch = self.write("jobs.json", [{"agent": "a"}, spec])
            self.assertIn(name, self.refused("submit", batch))
            self.assertEqual(self.rows(), 0, name)

    def test_from_msg_refuses_an_identifier_that_is_not_text(self):
        for name, message in (("agent", {"id": "msg-1", "to": HALF}),
                              ("idempotency_key", {"id": HALF, "to": "a"})):
            self.assertIn(name, self.refused("from-msg", self.write("msg.json", message)))
            self.assertEqual(self.rows(), 0, name)

    def test_hermes_does_not_take_a_task_whose_id_is_not_text(self):
        ingress = Ingress({"hermes_ingress": {"enabled": True}}, self.db)
        message = {"id": HALF, "to": "hermes", "type": "task", "payload": {"kind": "research"}}
        self.assertIsNone(ingress.submit(message))
        self.assertEqual(self.rows(), 0)

    def test_a_sub_job_with_an_identifier_that_is_not_text_is_refused(self):
        job = self.run_agent("import json\nprint(json.dumps({'result': None, "
                             "'spawn': [{}, {'lane': 'a\\ud800'}]}))", allow_spawn=True)
        self.assertEqual(job["status"], "dead")
        self.assertIn("lane is not valid text", job["reason"])
        self.assertEqual(self.rows(), 1)

    def test_a2a_names_a_message_id_that_is_not_text(self):
        params = {"message": {"messageId": HALF, "parts": [{"kind": "text", "text": "hi"}]}}
        with self.assertRaises(a2a.RpcError) as caught:
            a2a.dispatch(self.q, ["a"], "u", "admin", "message/send", params)
        self.assertEqual(caught.exception.code, -32602)
        self.assertEqual(self.rows(), 0)

    # ---- keys that would merge are refused, as the ledger does ------------

    CLASH = {"a\ud800": 1, "a\udc00": 2}

    def test_submit_refuses_keys_that_differ_only_in_a_surrogate(self):
        for clash in (self.CLASH, {HALF: 1, KEPT: 2}, [{"deep": self.CLASH}]):
            batch = self.write("jobs.json", [{"agent": "a"}, {"agent": "a", "payload": clash}])
            self.assertIn("keys", self.refused("submit", batch))
            self.assertEqual(self.rows(), 0)

    def test_a_worker_answer_with_clashing_keys_is_not_merged(self):
        code = "import json\nprint(json.dumps({'result': %a}))" % self.CLASH
        job = self.run_agent(code, retry_safe=False)
        self.assertEqual((job["status"], job["result"]), ("dead", None))
        self.assertIn("keys", job["reason"])
        self.assertNotIn("ud800", job["reason"])

    def test_a_checkpoint_with_clashing_keys_is_not_merged(self):
        code = ("import json, os\n"
                "json.dump(%a, open(os.environ['BRIDGEQ_CHECKPOINT'], 'w'))\n"
                "print(json.dumps({'continue': True}))") % self.CLASH
        job = self.run_agent(code, retry_safe=False)
        self.assertEqual((job["status"], job["checkpoint"]), ("dead", None))
        self.assertIn("keys", job["reason"])

    def test_hermes_refuses_clashing_keys(self):
        ingress = Ingress({"hermes_ingress": {"enabled": True}}, self.db)
        message = {"id": "msg-1", "to": "hermes", "type": "task",
                   "payload": dict(self.CLASH, kind="research")}
        config = self.write("config.json", {"hermes_ingress": {"enabled": True}})
        self.assertIn("keys", self.refused("--config", config, "ingress", "submit",
                                           self.write("msg.json", message)))
        self.assertEqual((self.rows(), self.rows("ingress")), (0, 0))
        # a task already queued: the new content differs and is not queued
        ingress.submit(dict(message, payload={"kind": "research"}))
        again = ingress.submit(message)
        self.assertEqual((again["created"], again["payload_changed"]), (False, True))


if __name__ == "__main__":
    unittest.main()
