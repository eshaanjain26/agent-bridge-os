"""Lone surrogates in the bridgeq queue, its workers, the Hermes ingress and the CLI."""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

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


if __name__ == "__main__":
    unittest.main()
