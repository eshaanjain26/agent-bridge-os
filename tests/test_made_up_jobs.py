"""Nothing can be asked, approved or used for a job that does not exist, and a
worker reports activity only as its own agent."""
import contextlib
import io
import json
import os
import sys
import threading
import unittest
from unittest import mock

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
        report.keep(self.event("codex", id="c1"), spool, self.claude)
        report.keep(self.event("claude", id="a1"), spool, self.claude)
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
        report.keep(self.event("claude", id="a1"), spool, self.claude)
        with contextlib.redirect_stderr(io.StringIO()):
            report.deliver(self.event("claude", id="a2"), self.base, codex, spool)
        with open(spool, encoding="utf-8") as handle:
            self.assertEqual([json.loads(line)["id"] for line in handle], ["a1"])
        report.deliver(self.event("claude", id="a3"), self.base, self.claude, spool)
        self.assertEqual(self.recorded(), ["claude", "claude"])
        self.assertFalse(os.path.exists(spool))


class SpoolBindingTest(BindingBase):
    """A waiting event is sent only by the token it was kept under."""
    DOWN = "http://127.0.0.1:9"

    def setUp(self):
        super().setUp()
        self.claude = self.bound("w1", "claude")
        self.codex = self.bound("w2", "codex")
        self.spool = os.path.join(self.tmp.name, "spool.jsonl")

    def event(self, ident, agent="claude"):
        return {"agent": agent, "session": "s1", "kind": "note", "detail": ident, "id": ident}

    def recorded(self):
        return sorted(r["detail"] for r in self.hub.trace.events(session="s1"))

    def waiting(self, path=None):
        with open(path or self.spool, encoding="utf-8") as handle:
            return [json.loads(line)["id"] for line in handle]

    def test_a_mismatched_offline_event_is_not_sent_by_a_later_sender(self):
        # a codex token left on the default --agent claude while the hub is down
        report.deliver(self.event("bad"), self.DOWN, self.codex, self.spool)
        for n, token in enumerate((self.claude, self.token)):       # claude, then owner
            report.deliver(self.event("ok%d" % n), self.base, token, self.spool)
        self.assertEqual(self.recorded(), ["ok0", "ok1"])
        self.assertEqual(self.waiting(), ["bad"])

    def test_the_same_token_delivers_what_it_kept(self):
        for token in (self.claude, self.token):
            ident = "a" if token == self.claude else "o"
            report.deliver(self.event(ident + "1"), self.DOWN, token, self.spool)
            report.deliver(self.event(ident + "2"), self.base, token, self.spool)
            self.assertFalse(os.path.exists(self.spool))
        self.assertEqual(self.recorded(), ["a1", "a2", "o1", "o2"])

    def test_the_token_is_not_written_and_the_mark_is_not_sent(self):
        report.deliver(self.event("a1"), self.DOWN, self.claude, self.spool)
        with open(self.spool, encoding="utf-8") as handle:
            text = handle.read()
        self.assertNotIn(self.claude, text)
        sent = []
        with mock.patch.object(report, "send", lambda events, *_: sent.extend(events)):
            report.deliver(self.event("a2"), self.base, self.claude, self.spool)
        self.assertEqual([e["id"] for e in sent], ["a1", "a2"])
        self.assertFalse([e for e in sent if "binding" in e])

    def test_entries_with_no_mark_are_set_aside_and_never_sent(self):
        with open(self.spool, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(self.event("old")) + "\n")
        report.deliver(self.event("down"), self.DOWN, self.claude, self.spool)
        self.assertEqual(self.waiting(), ["old", "down"])       # nothing moves while down
        with contextlib.redirect_stderr(io.StringIO()) as said:
            report.deliver(self.event("up"), self.base, self.claude, self.spool)
        self.assertIn("set aside 1", said.getvalue())
        self.assertEqual(self.recorded(), ["down", "up"])
        self.assertFalse(os.path.exists(self.spool))
        aside = self.spool + ".unbound"
        self.assertEqual(self.waiting(aside), ["old"])
        self.assertEqual(os.stat(aside).st_mode & 0o777, 0o600)

    def unmarked_then_delivered(self):
        """Leave one unmarked entry waiting, send a new event, return what was printed."""
        with open(self.spool, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(self.event("old")) + "\n")
        with contextlib.redirect_stderr(io.StringIO()) as said:
            report.deliver(self.event("up"), self.base, self.claude, self.spool)
        self.assertEqual(self.recorded(), ["up"])
        return said.getvalue()

    def test_a_linked_set_aside_file_is_not_followed_and_nothing_is_lost(self):
        target = os.path.join(self.tmp.name, "target")
        for exists in (False, True):
            if exists:
                with open(target, "w", encoding="utf-8") as handle:
                    handle.write("mine\n")
                os.chmod(target, 0o644)
            if not os.path.islink(self.spool + ".unbound"):
                os.symlink(target, self.spool + ".unbound")
            self.assertIn("could not set aside 1", self.unmarked_then_delivered())
            self.assertEqual(self.waiting(), ["old"])
            self.assertEqual(os.path.exists(target), exists)
        with open(target, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "mine\n")
        self.assertEqual(os.stat(target).st_mode & 0o777, 0o644)

    def test_a_pipe_as_the_set_aside_file_does_not_stall(self):
        os.mkfifo(self.spool + ".unbound")
        self.assertIn("could not set aside 1", self.unmarked_then_delivered())
        self.assertEqual(self.waiting(), ["old"])

    def test_an_existing_set_aside_file_is_made_private(self):
        aside = self.spool + ".unbound"
        with open(aside, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(self.event("older")) + "\n")
        os.chmod(aside, 0o644)
        self.assertIn("set aside 1", self.unmarked_then_delivered())
        self.assertEqual(os.stat(aside).st_mode & 0o777, 0o600)
        self.assertEqual(self.waiting(aside), ["older", "old"])

    def test_a_full_set_aside_file_stops_growing_and_says_so(self):
        aside = self.spool + ".unbound"
        with open(aside, "w", encoding="utf-8") as handle:
            handle.write("x" * 300)
        with mock.patch.object(report, "MAX_SPOOL", 200):
            said = self.unmarked_then_delivered()
        self.assertIn("could not set aside 1", said)
        self.assertIn("it is full", said)
        self.assertEqual(os.path.getsize(aside), 300)
        self.assertEqual(self.waiting(), ["old"])

    def test_an_event_kept_while_another_is_sending_survives(self):
        report.keep(self.event("a1"), self.spool, self.claude)

        def send(events, *_):       # a second reporter finds the hub down mid-send
            other = threading.Thread(target=report.keep, args=(
                self.event("late"), self.spool, self.claude))
            other.start()
            other.join(5)
            self.assertFalse(other.is_alive())      # the lock is not held while sending

        with mock.patch.object(report, "send", send):
            report.deliver(self.event("a2"), self.base, self.claude, self.spool)
        self.assertEqual(self.waiting(), ["late"])

    def test_overlapping_senders_store_once_and_do_not_send_again(self):
        report.keep(self.event("a1"), self.spool, self.claude)
        with open(self.spool, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(self.event("unmarked")) + "\n")
        real, sent = report.send, []
        both = threading.Barrier(2)     # both have read the spool before either rewrites it

        def send(events, url, token):
            sent.append([e["id"] for e in events])
            both.wait(5)
            real(events, url, token)

        with mock.patch.object(report, "send", send), \
                contextlib.redirect_stderr(io.StringIO()):
            senders = [threading.Thread(target=report.deliver, args=(
                self.event(i), self.base, self.claude, self.spool)) for i in ("b1", "b2")]
            for sender in senders:
                sender.start()
            for sender in senders:
                sender.join(10)
        # both may transmit the waiting event; the hub stores its id once
        self.assertEqual(sorted(sent), [["a1", "b1"], ["a1", "b2"]])
        self.assertEqual(self.recorded(), ["a1", "b1", "b2"])
        self.assertFalse(os.path.exists(self.spool))
        self.assertEqual(self.waiting(self.spool + ".unbound"), ["unmarked"])
        with mock.patch.object(report, "send", lambda events, *_: sent.append(
                [e["id"] for e in events])):
            report.deliver(self.event("c"), self.base, self.claude, self.spool)
        self.assertEqual(sent[-1], ["c"])

    def test_events_kept_during_many_sends_are_all_accounted_for(self):
        report.keep(self.event("first"), self.spool, self.claude)
        sent = []
        with mock.patch.object(report, "send", lambda events, *_: sent.extend(
                e["id"] for e in events)):
            def add():
                for n in range(150):
                    report.keep(self.event("k%d" % n), self.spool, self.claude)

            def drain():
                for n in range(150):
                    report.deliver(self.event("d%d" % n), self.base, self.claude, self.spool)

            threads = [threading.Thread(target=add), threading.Thread(target=drain)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(60)
        left = self.waiting() if os.path.exists(self.spool) else []
        expected = {"first"} | {"%s%d" % (p, n) for p in "kd" for n in range(150)}
        self.assertEqual(set(sent) | set(left), expected)
        self.assertEqual(len(sent), len(set(sent)))

    def test_a_held_or_linked_lock_loses_nothing(self):
        report.keep(self.event("a1"), self.spool, self.claude)
        self.assertEqual(os.stat(self.spool + ".lock").st_mode & 0o777, 0o600)
        with mock.patch.object(report, "LOCK_WAIT", 0.05), report._locked(self.spool) as held, \
                contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertTrue(held)
            report.deliver(self.event("a2"), self.base, self.claude, self.spool)
            report.keep(self.event("a3"), self.spool, self.claude)
        self.assertIn("is locked", said.getvalue())
        self.assertEqual(self.waiting(), ["a1", "a3"])
        os.unlink(self.spool + ".lock")
        target = os.path.join(self.tmp.name, "target")
        os.symlink(target, self.spool + ".lock")
        report.keep(self.event("a4"), self.spool, self.claude)
        self.assertEqual(self.waiting(), ["a1", "a3", "a4"])
        self.assertFalse(os.path.exists(target))

    def test_an_event_dropped_at_the_spool_cap_is_announced(self):
        report.keep(self.event("stale"), self.spool, self.codex)
        with mock.patch.object(report, "MAX_SPOOL", 10), \
                contextlib.redirect_stderr(io.StringIO()) as said:
            report.deliver(self.event("new"), self.DOWN, self.claude, self.spool)
        self.assertIn("NOT kept", said.getvalue())
        self.assertEqual(self.waiting(), ["stale"])

    def test_a_linked_spool_is_not_read_written_or_chmodded(self):
        target = os.path.join(self.tmp.name, "target")
        os.symlink(target, self.spool)
        # a line that would be sent, and one that would force a rewrite of the file
        mine = "".join(
            json.dumps(dict(self.event(i), binding=report.binding(self.event(i), t))) + "\n"
            for i, t in (("mine", self.claude), ("theirs", self.codex)))
        for exists in (False, True):
            if exists:
                with open(target, "w", encoding="utf-8") as handle:
                    handle.write(mine)
                os.chmod(target, 0o644)
            for url in (self.DOWN, self.base):
                with contextlib.redirect_stderr(io.StringIO()) as said:
                    report.deliver(self.event("e%d" % exists), url, self.claude, self.spool)
                self.assertIn("were not read", said.getvalue())
                self.assertEqual("NOT kept" in said.getvalue(), url == self.DOWN)
            self.assertTrue(os.path.islink(self.spool))
            self.assertEqual(os.path.exists(target), exists)
        with open(target, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), mine)
        self.assertEqual(os.stat(target).st_mode & 0o777, 0o644)
        self.assertNotIn("mine", self.recorded())

    def test_a_pipe_as_the_spool_does_not_stall(self):
        os.mkfifo(self.spool)
        for url in (self.DOWN, self.base):
            with contextlib.redirect_stderr(io.StringIO()) as said:
                report.deliver(self.event("e"), url, self.claude, self.spool)
            self.assertIn("were not read", said.getvalue())
        self.assertEqual(self.recorded(), ["e"])

    def test_an_existing_spool_is_made_private(self):
        def mode():
            return os.stat(self.spool).st_mode & 0o777

        report.keep(self.event("theirs"), self.spool, self.codex)
        os.chmod(self.spool, 0o644)
        report.keep(self.event("a1"), self.spool, self.claude)                  # append
        self.assertEqual(mode(), 0o600)
        os.chmod(self.spool, 0o644)
        report.deliver(self.event("a2"), self.base, self.claude, self.spool)    # read, rewrite
        self.assertEqual(mode(), 0o600)
        self.assertEqual(self.waiting(), ["theirs"])


if __name__ == "__main__":
    unittest.main()
