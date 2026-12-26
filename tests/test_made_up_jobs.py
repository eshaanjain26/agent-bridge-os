"""Nothing can be asked, approved or used for a job that does not exist, and a
worker reports activity only as its own agent."""
import contextlib
import io
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hub import report  # noqa: E402
from test_agent_binding import BindingBase  # noqa: E402
from test_needs_api import ACTION  # noqa: E402


class MadeUpJobTest(BindingBase):
    def setUp(self):
        super().setUp()
        self.claude = self.bound("w1", "claude")

    def test_cannot_ask_about_a_job_that_does_not_exist(self):
        for token in (self.claude, self.token):
            for kind in ("approval", "question"):
                status, reply = self.ask(token, kind=kind, job_id="no-such-job")
                self.assertEqual(status, 400, reply)
        self.assertEqual(self.call("/api/needs")[1]["waiting"], [])

    def stored(self, job_id="no-such-job"):
        """Requests already on file for a job that is not there."""
        needs = self.server.inbox.needs
        approval = needs.request_approval(job_id, "claude", "Go?", ACTION, "a", actor="w1")
        question = needs.ask(job_id, "claude", "Which?", "q", actor="w1")
        return approval, question

    def state(self, item):
        return self.call("/api/needs/" + item["id"])[1]["state"]

    def test_stored_requests_cannot_be_approved_or_answered(self):
        approval, question = self.stored()
        status, reply = self.call("/api/needs/%s/approve" % approval["id"],
                                  {"action_hash": approval["action_hash"]})
        self.assertEqual(status, 409, reply)
        status, reply = self.call("/api/needs/%s/answer" % question["id"], {"answer": "yes"})
        self.assertEqual(status, 409, reply)
        self.assertEqual((self.state(approval), self.state(question)), ("cancelled", "cancelled"))

    def test_an_approval_already_given_cannot_be_used(self):
        approval, _ = self.stored()
        self.server.inbox.needs.decide(approval["id"], "approve", "owner",
                                       seen_hash=approval["action_hash"])
        status, reply = self.call("/api/needs/%s/authorize" % approval["id"],
                                  {"job_id": "no-such-job", "agent": "claude", "action": ACTION},
                                  self.claude)
        self.assertEqual(status, 409, reply)
        self.assertEqual(self.state(approval), "cancelled")

    def test_a_listing_clears_them(self):
        approval, question = self.stored()
        self.assertEqual(self.call("/api/needs")[1]["waiting"], [])
        self.assertEqual((self.state(approval), self.state(question)), ("cancelled", "cancelled"))


class TraceBindingTest(BindingBase):
    def setUp(self):
        super().setUp()
        self.claude = self.bound("w1", "claude")

    def event(self, agent, **extra):
        return dict({"agent": agent, "session": "s1", "kind": "error", "detail": "x"}, **extra)

    def recorded(self):
        return [r["agent"] for r in self.hub.trace.events(session="s1")]

    def test_a_worker_cannot_report_as_another_agent(self):
        mine = self.event("claude")
        for body in (self.event("codex"), {"events": [mine, self.event("codex")]},
                     {"events": [self.event(["claude"])]}, {"events": [{"session": "s1"}]}):
            status, reply = self.call("/api/hub/trace", body, self.claude)
            self.assertEqual(status, 403, (body, reply))
        self.assertEqual(self.recorded(), [])       # a mixed batch writes nothing
        self.assertEqual(self.call("/api/hub/trace", mine, self.claude)[0], 200)
        self.assertEqual(self.recorded(), ["claude"])

    def test_the_owner_may_report_for_any_agent(self):
        body = {"events": [self.event("claude"), self.event("codex")]}
        self.assertEqual(self.call("/api/hub/trace", body)[0], 200)

    def test_another_agents_spooled_events_do_not_block_a_worker(self):
        spool = os.path.join(self.tmp.name, "spool.jsonl")
        report.keep(self.event("codex", id="c1"), spool)
        report.keep(self.event("claude", id="a1"), spool)
        report.deliver(self.event("claude", id="a2"), self.base, self.claude, spool)
        self.assertEqual(self.recorded(), ["claude", "claude"])
        with open(spool, encoding="utf-8") as handle:
            self.assertEqual([json.loads(line)["id"] for line in handle], ["c1"])

    def test_report_helper_drops_an_event_refused_for_another_agents_name(self):
        codex = self.bound("w2", "codex")
        spool = os.path.join(self.tmp.name, "spool.jsonl")
        with contextlib.redirect_stderr(io.StringIO()) as said:
            report.deliver(self.event("claude", id="a1"), self.base, codex, spool)
        self.assertIn("report refused", said.getvalue())
        self.assertFalse(os.path.exists(spool))
        self.assertEqual(self.recorded(), [])

    def test_a_refused_name_leaves_waiting_events_for_their_own_token(self):
        codex = self.bound("w2", "codex")
        spool = os.path.join(self.tmp.name, "spool.jsonl")
        report.keep(self.event("claude", id="a1"), spool)
        with contextlib.redirect_stderr(io.StringIO()):
            report.deliver(self.event("claude", id="a2"), self.base, codex, spool)
        with open(spool, encoding="utf-8") as handle:
            self.assertEqual([json.loads(line)["id"] for line in handle], ["a1"])
        report.deliver(self.event("claude", id="a3"), self.base, self.claude, spool)
        self.assertEqual(self.recorded(), ["claude", "claude"])
        self.assertFalse(os.path.exists(spool))


if __name__ == "__main__":
    unittest.main()
