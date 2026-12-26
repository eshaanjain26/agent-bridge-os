"""A lone surrogate (half of a \\ud800-style pair) is valid JSON and cannot be stored as it is."""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_needs_api import Base  # noqa: E402
from hub import adapters  # noqa: E402

HALF, KEPT = "a\ud800", "a\ufffd"


class SurrogateTest(Base):
    def setUp(self):
        super().setUp()
        self.add("r1")

    def add(self, name, preset="remote"):
        status, reply = self.call("/api/hub/agents/" + name, {"preset": preset})
        self.assertEqual(status, 200, reply)

    def post(self, path, body):
        return self.call("/api/hub/" + path, body)

    def claim(self, worker="w", **job):
        status, reply = self.post("jobs", dict({"agent": "r1", "prompt": "p"}, **job))
        self.assertEqual(status, 201, reply)
        status, reply = self.post("worker/claim", {"agent": "r1", "worker": worker})
        self.assertEqual(status, 200, reply)
        job = reply["job"]
        return job, {"id": job["id"], "lease_token": job["lease_token"], "attempt": job["attempt"]}

    def outcomes(self):
        return [(r["outcome"], r["error"]) for r in
                self.hub.trace.rows("SELECT outcome,error FROM attempts ORDER BY id")]

    def test_submitted_text_is_stored(self):
        for route, body in (("chat", {"agent": "r1", "text": HALF}),
                            ("jobs", {"agent": "r1", "prompt": HALF}),
                            ("jobs", {"agent": "r1", "prompt": "p", "title": HALF})):
            status, reply = self.post(route, body)
            self.assertEqual(status, 201, (route, reply))
        self.assertEqual([(j["title"], j["payload"]["prompt"])
                          for j in reversed(self.hub.queue.list())],
                         [(KEPT, KEPT), (KEPT, KEPT), (KEPT, "p")])
        status, reply = self.post("runs", {"goal": HALF, "orchestrator": "r1", "workers": ["r1"],
                                           "judge": "r1"})
        self.assertEqual(status, 201, reply)
        self.assertEqual(self.hub.trace.get_run(reply["id"])["goal"], KEPT)

    def test_a_finished_answer_is_kept(self):
        job, ident = self.claim(worker=HALF, retry_safe=False)
        self.assertEqual(self.post("worker/finish", dict(ident, text=HALF)), (200, {"ok": True}))
        stored = self.hub.queue.get(job["id"])
        self.assertEqual((stored["status"], stored["result"]["text"]), ("done", KEPT))
        self.assertEqual(self.outcomes(), [("ok", "")])
        # not a secret, so it is not reported as one removed
        self.assertNotIn("security", [e["kind"] for e in self.hub.trace.events()])

    def test_a_reported_failure_is_kept(self):
        job, ident = self.claim()
        error = {"kind": "fatal", "detail": HALF}
        self.assertEqual(self.post("worker/finish", dict(ident, error=error)), (200, {"ok": True}))
        self.assertEqual(self.hub.queue.get(job["id"])["status"], "dead")
        self.assertEqual(self.outcomes(), [("fatal", KEPT)])

    def test_a_verdict_that_spells_one_in_its_own_json_is_kept(self):
        self.add("j1")
        status, reply = self.post("runs", {"goal": "g", "orchestrator": "r1", "workers": ["r1"],
                                           "judge": "j1", "max_rounds": 0})
        self.assertEqual(status, 201, reply)
        for agent, text in (("r1", "answer"), ("j1", json.dumps(
                {"verdict": "pass", "score": 9, "feedback": HALF}))):
            job = self.post("worker/claim", {"agent": agent})[1]["job"]
            body = {"id": job["id"], "lease_token": job["lease_token"],
                    "attempt": job["attempt"], "text": text}
            self.assertEqual(self.post("worker/finish", body), (200, {"ok": True}))
        self.assertEqual(self.hub.queue.get(job["id"])["result"]["feedback"], KEPT)

    def test_a_reply_to_the_hubs_own_agent_is_kept(self):
        self.add("d1", "demo")
        with mock.patch.object(adapters, "run",
                               lambda *a, **k: adapters.Reply(HALF, 1, 1, source="measured")):
            job_id = self.hub.submit("d1", "p")
            self.hub.tick(spawn=False)
        self.assertEqual(self.hub.queue.get(job_id)["result"]["text"], KEPT)

    def test_an_unknown_id_or_agent_is_answered_as_unknown(self):
        job, ident = self.claim()
        for key in ("id", "lease_token"):
            for action in ("heartbeat", "finish"):
                self.assertEqual(self.post("worker/" + action, dict(ident, text="x", **{key: HALF})),
                                 (200, {"ok": False}), (action, key))
        self.assertEqual(self.post("requeue-dead", {"agent": HALF}),
                         (200, {"requeued": 0, "blocked": 0}))
        self.assertEqual(self.hub.queue.get(job["id"])["status"], "leased")

    def test_agent_settings_are_stored(self):
        status, reply = self.post("agents/r1", {"model": HALF, "specialty": HALF})
        self.assertEqual(status, 200, reply)
        agent = self.hub.config.agents()["r1"]
        self.assertEqual((agent["model"], agent["specialty"]), (KEPT, KEPT))


if __name__ == "__main__":
    unittest.main()
