"""Nothing can be asked, approved or used for a job that does not exist, and a
worker reports activity only as its own agent."""
import contextlib
import http.client
import io
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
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

    def raw_line(self, ident, token, **extra):
        """A marked line with its text written as is, not as \\u escapes."""
        event = dict(self.event(ident), detail="a\u2028b\u2029c", **extra)
        event["binding"] = report.binding(event, token)
        return json.dumps(event, ensure_ascii=False).encode()

    def sent_by(self, ident, token):
        sent = []
        with mock.patch.object(report, "send", lambda events, *_: sent.extend(events)):
            report.deliver(self.event(ident), self.base, token, self.spool)
        return sent

    def test_raw_line_separators_in_text_survive_a_rewrite_and_are_sent_once(self):
        theirs = self.raw_line("theirs", self.codex) + b"\n"
        with open(self.spool, "wb") as handle:
            handle.write(self.raw_line("mine", self.claude) + b"\n" + theirs)

        sent = self.sent_by("up1", self.claude)
        self.assertEqual([e["id"] for e in sent], ["mine", "up1"])
        self.assertEqual(sent[0]["detail"], "a\u2028b\u2029c")
        self.assertEqual(self.contents(), theirs)       # not sent, left byte for byte

        self.assertEqual([e["id"] for e in self.sent_by("up2", self.claude)], ["up2"])
        sent = self.sent_by("up3", self.codex)
        self.assertEqual([e["id"] for e in sent], ["theirs", "up3"])
        self.assertEqual(sent[0]["detail"], "a\u2028b\u2029c")
        self.assertFalse(os.path.exists(self.spool))

    def test_raw_line_separators_in_an_event_with_no_id_do_not_stop_it_being_sent(self):
        with open(self.spool, "wb") as handle:
            handle.write(self.raw_line(None, self.claude) + b"\n")
        sent = self.sent_by("up", self.claude)
        self.assertEqual([e["detail"] for e in sent], ["a\u2028b\u2029c", "up"])
        self.assertTrue(sent[0]["id"])
        self.assertFalse(os.path.exists(self.spool))

    def test_raw_line_separators_in_an_unmarked_line_are_set_aside_whole(self):
        line = json.dumps(dict(self.event("old"), detail="a\u2028b\u2029c"),
                          ensure_ascii=False).encode() + b"\n"
        with open(self.spool, "wb") as handle:
            handle.write(line)
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.sent_by("up", self.claude)
        self.assertIn("set aside 1", said.getvalue())
        with open(self.spool + ".unbound", "rb") as handle:
            self.assertEqual(handle.read(), line)

    def test_crlf_lines_are_sent_or_kept_with_their_endings(self):
        theirs = self.raw_line("theirs", self.codex) + b"\r\n"
        with open(self.spool, "wb") as handle:
            handle.write(self.raw_line("mine", self.claude) + b"\r\n" + b"\xff\r\n" + theirs)
        self.assertEqual([e["id"] for e in self.sent_by("up", self.claude)], ["mine", "up"])
        self.assertEqual(self.contents(), theirs)

    def test_bytes_that_are_not_utf8_do_not_lose_the_next_event(self):
        def marked(ident):
            event = self.event(ident)
            event["binding"] = report.binding(event, self.claude)
            return json.dumps(event).encode()

        before = b"\n".join([
            marked("a1"),
            b"\xff\xfe",
            marked("in").replace(b'"note"', b'"no\xffte"'),
            json.dumps(self.event("nomark")).encode().replace(b'"note"', b'"\x80"'),
            marked("a2"),
            marked("torn")[:20] + b"\xc3",      # half a character, no newline
        ])
        with open(self.spool, "wb") as handle:
            handle.write(before)

        # hub down: the new event is appended and what was there is untouched
        report.deliver(self.event("down"), self.DOWN, self.claude, self.spool)
        kept = self.contents()
        self.assertTrue(kept.startswith(before + b"\n"))
        self.assertEqual(json.loads(kept[len(before):])["id"], "down")

        sent = []
        with mock.patch.object(report, "send", lambda events, *_: sent.extend(events)):
            report.deliver(self.event("up"), self.base, self.claude, self.spool)
        self.assertEqual([e["id"] for e in sent], ["a1", "a2", "down", "up"])
        self.assertFalse(os.path.exists(self.spool))
        self.assertFalse(os.path.exists(self.spool + ".unbound"))
        lines = before.split(b"\n")
        with open(self.spool + ".unreadable", "rb") as handle:
            self.assertEqual(handle.read(), b"".join(lines[i] + b"\n" for i in (1, 2, 3, 5)))

    def unreadable_lines(self):
        """Fill the spool with a good line among ones that cannot be read; return those."""
        good = dict(self.event("good"), binding=report.binding(self.event("good"), self.claude))
        bad = [b"\xff\xfe", b'{"id": "torn', b"[1, 2]", b'"text"', b'{"id":\x0c"ff"}',
               json.dumps(self.event("cr")).encode() + b"\r{}\r"]
        with open(self.spool, "wb") as handle:
            handle.write(b"\n".join(bad[:3] + [json.dumps(good).encode(), b"", b"\r"] + bad[3:])
                         + b"\n")
        return b"".join(line + b"\n" for line in bad)

    def test_unreadable_lines_are_set_aside_once_and_counted(self):
        bad = self.unreadable_lines()
        with contextlib.redirect_stderr(io.StringIO()) as said:
            sent = self.sent_by("up1", self.claude)
        self.assertEqual([e["id"] for e in sent], ["good", "up1"])
        self.assertIn("set aside 6 unreadable", said.getvalue())
        self.assertFalse(os.path.exists(self.spool))
        aside = self.spool + ".unreadable"
        self.assertEqual(os.stat(aside).st_mode & 0o777, 0o600)
        self.assertEqual([e["id"] for e in self.sent_by("up2", self.claude)], ["up2"])
        with open(aside, "rb") as handle:
            self.assertEqual(handle.read(), bad)

    def no_agent_or_session(self):
        """A marked line lacking a session and one an agent, as a hand repair can leave them."""
        lines = []
        for ident, key, value in (("a", "session", None), ("b", "agent", "")):
            event = dict(self.event(ident), binding=report.binding(self.event(ident), self.claude))
            event[key] = value
            if value is None:
                del event[key]
            lines.append(json.dumps(event).encode() + b"\n")
        with open(self.spool, "wb") as handle:
            handle.write(b"".join(lines))
        # and one kept with no token, which only a sender with none may move
        owned = dict(self.event("c"), session="", binding=report.binding(self.event("c"), ""))
        return lines, json.dumps(owned).encode() + b"\n"

    def test_a_line_with_no_agent_or_session_is_set_aside_not_deleted(self):
        lines, owned = self.no_agent_or_session()
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual([e["id"] for e in self.sent_by("up1", self.claude)], ["up1"])
        self.assertIn("set aside 2 unreadable", said.getvalue())
        with open(self.spool + ".unreadable", "rb") as handle:
            self.assertEqual(handle.read(), b"".join(lines))
        with open(self.spool, "ab") as handle:
            handle.write(owned)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual([e["id"] for e in self.sent_by("up2", "")], ["up2"])
        with open(self.spool + ".unreadable", "rb") as handle:
            self.assertIn(owned, handle.read())

    def test_a_line_with_no_session_stays_if_it_cannot_be_set_aside(self):
        lines, _ = self.no_agent_or_session()
        os.mkfifo(self.spool + ".unreadable")
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertEqual([e["id"] for e in self.sent_by("up", self.claude)], ["up"])
        self.assertIn("could not set aside 2 unreadable", said.getvalue())
        self.assertEqual(self.contents(), b"".join(lines))

    def test_a_worker_sets_aside_its_own_line_with_an_empty_or_missing_agent(self):
        for agent in ("", None):
            event = dict(self.event("mine"), binding=report.binding(self.event("mine"), self.claude))
            event["agent"] = agent
            if agent is None:
                del event["agent"]
            # the same fault under another token's mark is not ours to move
            theirs = dict(event, id="theirs",
                          binding=report.binding(self.event("theirs"), self.codex))
            mine, theirs = (json.dumps(e).encode() + b"\n" for e in (event, theirs))
            with open(self.spool, "wb") as handle:
                handle.write(mine + theirs)
            with contextlib.redirect_stderr(io.StringIO()) as said:
                self.assertEqual([e["id"] for e in self.sent_by("up", self.claude)], ["up"])
            self.assertIn("set aside 1 unreadable", said.getvalue())
            self.assertEqual(self.contents(), theirs)
            with open(self.spool + ".unreadable", "rb") as handle:
                self.assertEqual(handle.read(), mine)
            os.unlink(self.spool + ".unreadable")

    def test_a_failed_spool_rewrite_does_not_set_the_same_lines_aside_twice(self):
        theirs = dict(self.event("theirs"), binding=report.binding(self.event("theirs"), self.codex))
        unmarked = json.dumps(self.event("old")).encode()
        with open(self.spool, "wb") as handle:
            handle.write(b"\n".join([b"\xff\xfe", b"{bad", b"{bad", unmarked,
                                     json.dumps(theirs).encode()]) + b"\n")
        with mock.patch.object(report, "_replace", side_effect=OSError("no space")):
            for ident in ("up1", "up2", "up3"):
                with contextlib.redirect_stderr(io.StringIO()):
                    self.sent_by(ident, self.claude)
        with open(self.spool, "ab") as handle:
            handle.write(b"{new\n")      # one more arrives before the rewrite works
        with contextlib.redirect_stderr(io.StringIO()):
            self.sent_by("up4", self.claude)
        with open(self.spool + ".unreadable", "rb") as handle:
            self.assertEqual(handle.read(), b"\xff\xfe\n{bad\n{bad\n{new\n")
        with open(self.spool + ".unbound", "rb") as handle:
            self.assertEqual(handle.read(), unmarked + b"\n")
        self.assertEqual(self.contents(), json.dumps(theirs).encode() + b"\n")

    def test_unreadable_lines_that_cannot_be_set_aside_stay_in_the_spool(self):
        bad = self.unreadable_lines()
        os.mkfifo(self.spool + ".unreadable")
        for ident, ids in (("up1", ["good", "up1"]), ("up2", ["up2"])):
            with contextlib.redirect_stderr(io.StringIO()) as said:
                self.assertEqual([e["id"] for e in self.sent_by(ident, self.claude)], ids)
            self.assertIn("could not set aside 6 unreadable", said.getvalue())
            self.assertEqual(self.contents(), bad)

    def test_a_rewrite_beside_bad_bytes_keeps_valid_lines_byte_for_byte(self):
        report.keep(self.event("theirs"), self.spool, self.codex)
        theirs = self.contents()
        with open(self.spool, "ab") as handle:
            handle.write(b"\xff\n")
        report.keep(self.event("mine"), self.spool, self.claude)
        self.send_nothing()
        self.assertEqual(self.contents(), theirs)

    def test_a_lone_surrogate_in_the_id_or_mark_does_not_lose_the_next_event(self):
        lines = [json.dumps(dict(self.event(ident), binding=mark)) for ident, mark in (
            ("\ud800", "x"), ("\udfff", "\ud800"), ("plain", "\udc80"))]
        with open(self.spool, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
        before = self.contents()

        report.deliver(self.event("down"), self.DOWN, self.claude, self.spool)
        self.assertTrue(self.contents().startswith(before))
        self.assertEqual(self.waiting()[-1], "down")

        sent = []
        with mock.patch.object(report, "send", lambda events, *_: sent.extend(events)):
            report.deliver(self.event("up"), self.base, self.claude, self.spool)
        self.assertEqual([e["id"] for e in sent], ["down", "up"])
        self.assertEqual(self.contents(), before)       # never sent, left byte for byte

    def test_lone_surrogates_in_other_fields_are_replaced_before_sending(self):
        def dirty(ident):
            return dict(self.event(ident), detail="a\ud800b \U0001f600",
                        extra={"k\udc80": ["\udfff"]})

        report.keep(dirty("old"), self.spool, self.claude)
        report.deliver(dirty("down"), self.DOWN, self.claude, self.spool)
        sent = []
        with mock.patch.object(report, "send", lambda events, *_: sent.extend(events)):
            report.deliver(dirty("up"), self.base, self.claude, self.spool)
        self.assertEqual([e["id"] for e in sent], ["old", "down", "up"])
        for event in sent:
            self.assertEqual(event["detail"], "a\ufffdb \U0001f600")
            self.assertEqual(event["extra"], {"k\ufffd": ["\ufffd"]})
        self.assertFalse(os.path.exists(self.spool))

    def test_the_hub_records_events_that_held_a_lone_surrogate(self):
        report.keep(dict(self.event("old"), detail="old \ud800"), self.spool, self.claude)
        report.deliver(dict(self.event("new"), detail="new \udcff"), self.base,
                       self.claude, self.spool)
        self.assertEqual(self.recorded(), ["new \ufffd", "old \ufffd"])
        self.assertFalse(os.path.exists(self.spool))

    def test_the_hub_takes_a_lone_surrogate_from_any_client(self):
        # a reporter that does not replace them would keep such an event, and resend it, forever
        event = dict(self.event("a\ud800"), name="n\udfff", detail="d\udc80", kind="k\ud800")
        body = {"events": [self.event("first"), dict(event, session="s\ud800"),
                           self.event("last")]}
        for _ in range(2):      # sent again, it is the same event
            self.assertEqual(self.call("/api/hub/trace", body, self.claude),
                             (200, {"accepted": 3}))
        rows = self.hub.trace.events()
        self.assertEqual([r["ext_id"] for r in rows], ["first", "a\ufffd", "last"])
        self.assertEqual([rows[1][k] for k in ("session", "kind", "name", "detail")],
                         ["s\ufffd", "k\ufffd", "n\ufffd", "d\ufffd"])
        other = dict(event, detail="other")     # the id is echoed as its sender wrote it
        self.assertEqual(self.call("/api/hub/trace", other, self.claude),
                         (200, {"accepted": 1, "changed": ["a\ud800"]}))
        status, reply = self.call("/api/hub/trace", self.event("o", agent="x\ud800"))
        self.assertEqual(status, 200, reply)
        self.assertEqual(self.hub.trace.events()[-1]["agent"], "x\ufffd")

    def test_ids_that_differ_only_in_a_lone_surrogate_lose_no_line(self):
        with open(self.spool, "w", encoding="utf-8") as handle:
            for ident, detail in (("\ud800", "one"), ("\udfff", "two")):
                event = dict(self.event(ident), detail=detail)
                event["binding"] = report.binding(event, self.claude)
                handle.write(json.dumps(event) + "\n")
        report.deliver(self.event("new"), self.base, self.claude, self.spool)
        self.assertEqual(self.recorded(), ["new", "one"])
        with open(self.spool + ".edited", encoding="utf-8") as handle:
            self.assertIn('"two"', handle.read())

    def deep_lines(self):
        """Hand-made lines, marked for claude so that only their depth holds them back."""
        def nested(depth):
            return "[" * depth + "]" * depth

        def line(ident, key, depth):
            event = self.event(ident)
            event["binding"] = report.binding(event, self.claude)
            event[key] = "@"
            return json.dumps(event).replace('"@"', nested(depth))

        # the parser gives up on the deepest; the others parse and would fail later, or not
        lines = [line("x%d-%s" % (depth, key), key, depth)
                 for depth in (report.MAX_DEPTH, 500, 990, 100000)
                 for key in ("extra", "id", "agent", "binding")]
        return lines + [nested(100000), '{"a":' * 100000 + "1" + "}" * 100000]

    def test_a_deeply_nested_line_is_never_sent_and_loses_no_event(self):
        report.keep(self.event("a1"), self.spool, self.claude)
        with open(self.spool, "a", encoding="utf-8") as handle:
            handle.write("\n".join(self.deep_lines()) + "\n")
        before = self.contents()

        report.deliver(self.event("down"), self.DOWN, self.claude, self.spool)
        self.assertTrue(self.contents().startswith(before))     # appended, nothing rewritten
        self.assertEqual(json.loads(self.contents()[len(before):])["id"], "down")

        sent = []
        real = report.send
        with mock.patch.object(report, "send", lambda events, *a: (
                sent.extend(events), real(events, *a))):
            report.deliver(self.event("up"), self.base, self.claude, self.spool)
        self.assertEqual([e["id"] for e in sent], ["a1", "down", "up"])
        self.assertEqual(self.recorded(), ["a1", "down", "up"])
        self.assertFalse(os.path.exists(self.spool))
        self.assertFalse(os.path.exists(self.spool + ".unbound"))
        with open(self.spool + ".unreadable", "rb") as handle:      # like other unreadable lines
            self.assertEqual(len(handle.read().split(b"\n")), len(self.deep_lines()) + 1)

    def test_deep_lines_beside_a_valid_one_leave_it_byte_for_byte(self):
        report.keep(self.event("theirs"), self.spool, self.codex)
        theirs = self.contents()
        with open(self.spool, "a", encoding="utf-8") as handle:
            handle.write("\n".join(self.deep_lines()) + "\n")
        self.assertIn("set aside %d unreadable" % len(self.deep_lines()), self.send_nothing())
        self.assertEqual(self.contents(), theirs)

    def test_a_deeply_nested_new_event_is_kept_and_delivered(self):
        def deep(ident, depth):
            value = []
            for _ in range(depth):
                value = [value]
            return dict(self.event(ident), extra=value)

        for depth in (500, 100000):
            down, up = "down%d" % depth, "up%d" % depth
            report.deliver(deep(down, depth), self.DOWN, self.claude, self.spool)
            self.assertEqual(self.waiting(), [down])
            sent = []
            with mock.patch.object(report, "send", lambda events, *_: sent.extend(events)):
                report.deliver(deep(up, depth), self.base, self.claude, self.spool)
            self.assertEqual([(e["id"], e["extra"]) for e in sent],
                             [(down, report.TOO_DEEP), (up, report.TOO_DEEP)])

    def test_an_event_at_the_depth_limit_is_not_kept_and_then_dropped(self):
        for depth in range(report.MAX_DEPTH - 2, report.MAX_DEPTH + 2):
            value = "v"
            for _ in range(depth):
                value = [value]
            down = "down%d" % depth
            report.deliver(dict(self.event(down), name=value), self.DOWN, self.claude, self.spool)
            sent = []
            with mock.patch.object(report, "send", lambda events, *_: sent.extend(events)):
                report.deliver(self.event("up"), self.base, self.claude, self.spool)
            self.assertEqual([e["id"] for e in sent], [down, "up"], depth)
            self.assertEqual(sent[0]["name"],
                             value if depth < report.MAX_DEPTH else report.TOO_DEEP, depth)
            self.assertFalse(os.path.exists(self.spool), depth)

    def test_a_trickled_reply_is_given_up_on_and_the_event_kept(self):
        refusal = b'{"error": "This token may only report as x"}'

        def answer(server, status, slow, stop):
            conn = server.accept()[0]
            with conn, contextlib.suppress(OSError):
                conn.recv(65536)
                head = b"HTTP/1.1 %s\r\nContent-Length: %d\r\n" % (status, len(refusal) + 200)
                if slow == "headers":
                    conn.sendall(head)
                    data = b"X-Slow: " + b"y" * 200
                else:
                    conn.sendall(head + b"\r\n")
                    data = refusal + b" " * 200
                for byte in data:
                    if stop.wait(0.05):
                        break
                    conn.sendall(bytes([byte]))

        cases = ((b"200 OK", "headers"), (b"200 OK", "body"), (b"403 Forbidden", "headers"),
                 (b"403 Forbidden", "body"), (b"302 Found", "headers"))
        for n, (status, slow) in enumerate(cases):
            stop = threading.Event()
            server = socket.create_server(("127.0.0.1", 0))
            self.addCleanup(server.close)
            self.addCleanup(stop.set)
            threading.Thread(target=answer, args=(server, status, slow, stop), daemon=True).start()
            url = "http://127.0.0.1:%d" % server.getsockname()[1]
            began = time.monotonic()
            with mock.patch.object(report, "SEND_DEADLINE", 0.3):
                report.deliver(self.event("e%d" % n), url, self.claude, self.spool)
            self.assertLess(time.monotonic() - began, 1.5, (status, slow))
            stop.set()
            self.assertEqual(self.waiting()[-1], "e%d" % n, (status, slow))

    def test_a_deeply_nested_hook_input_is_still_reported(self):
        real, deliver = report.deliver, mock.Mock()
        deliver.side_effect = lambda event, url, token: real(event, self.DOWN, self.claude,
                                                             self.spool)
        for depth in (10, 500, 990, 100000):
            for key in ("tool_input", "session_id", "tool_name"):
                text = '{"hook_event_name": "PostToolUse", "%s": %s}' % (
                    key, "[" * depth + "]" * depth)
                with mock.patch.object(report, "deliver", deliver), \
                        mock.patch.object(sys, "stdin", io.StringIO(text)), \
                        contextlib.redirect_stderr(io.StringIO()) as said:
                    self.assertEqual(report.main(["--agent", "claude"]), 0)
                self.assertEqual(said.getvalue(), "", (depth, key))
                self.assertEqual(len(self.waiting()), 1, (depth, key))
                os.unlink(self.spool)

    def refused(self, body):
        """The opener as it is when the hub answers 403 with this body."""
        def refuse(opener, request, *args, **kwargs):
            raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, body)
        return mock.patch.object(report.urllib.request.OpenerDirector, "open", refuse)

    def cut_short(self):
        return mock.Mock(read=mock.Mock(side_effect=http.client.IncompleteRead(b"{")))

    def test_an_unreadable_403_reply_keeps_the_event(self):
        deep = b"[" * 100000 + b"]" * 100000
        bodies = (io.BytesIO(b'{"error":' + deep + b"}"), io.BytesIO(deep),
                  io.BytesIO(b"<html>"), io.BytesIO(b'{"error": "no"}'), self.cut_short())
        for n, body in enumerate(bodies):
            with self.refused(body), contextlib.redirect_stderr(io.StringIO()) as said:
                report.deliver(self.event("e%d" % n), self.base, self.claude, self.spool)
            self.assertEqual(said.getvalue(), "", n)
            self.assertEqual(self.waiting(), ["e%d" % i for i in range(n + 1)])
        report.deliver(self.event("up"), self.base, self.claude, self.spool)
        self.assertEqual(self.recorded(), ["e0", "e1", "e2", "e3", "e4", "up"])
        self.assertFalse(os.path.exists(self.spool))

    def test_a_refused_name_is_still_dropped(self):
        body = io.BytesIO(b'{"error": "This token may only report as codex"}')
        with self.refused(body), contextlib.redirect_stderr(io.StringIO()) as said:
            report.deliver(self.event("e"), self.base, self.claude, self.spool)
        self.assertIn("report refused", said.getvalue())
        self.assertFalse(os.path.exists(self.spool))

    def test_a_broken_success_reply_keeps_the_event_and_the_waiting_ones(self):
        report.keep(self.event("a1"), self.spool, self.claude)
        before = self.contents()
        for n, fault in enumerate((http.client.IncompleteRead(b"{"),
                                   http.client.BadStatusLine("junk"))):
            with mock.patch.object(report, "send", side_effect=fault):
                report.deliver(self.event("b%d" % n), self.base, self.claude, self.spool)
            self.assertTrue(self.contents().startswith(before))
        self.assertEqual(self.waiting(), ["a1", "b0", "b1"])

    @contextlib.contextmanager
    def raw_hub(self, head, body=b"", forever=False):
        """A hub that answers one request with exactly these bytes."""
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)

        def answer():
            conn = server.accept()[0]
            with conn, contextlib.suppress(OSError):
                conn.recv(65536)
                conn.sendall(b"HTTP/1.1 " + head + b"\r\nConnection: close\r\n\r\n" + body)
                stop = time.monotonic() + 10
                while forever and time.monotonic() < stop:
                    conn.sendall(b"x" * 65536)

        thread = threading.Thread(target=answer)
        thread.start()
        yield "http://127.0.0.1:%d" % server.getsockname()[1]
        thread.join(15)

    def test_a_reply_of_impossible_or_endless_size_loses_no_event(self):
        sizes = [(b"Content-Length: %d" % n, b"{}") for n in (10 ** 15, 10 ** 30)]
        sizes += [(b"Transfer-Encoding: chunked", b"%x\r\nab" % n) for n in (10 ** 15, 10 ** 30)]
        cases = [(status, header, body, False)
                 for status in (b"200 OK", b"403 Forbidden") for header, body in sizes]
        cases += [(b"%d Moved\r\nLocation: /x" % code, b"Content-Length: %d" % 10 ** 30, b"", False)
                  for code in (301, 302, 303, 307, 308)]
        cases += [(b"403 Forbidden", b"X: y", b"", True),
                  (b"302 Found\r\nLocation: /x", b"X: y", b"", True),
                  # a whole refusal inside a reply that was cut short is not to be believed
                  (b"403 Forbidden", b"Content-Length: 500",
                   b'{"error": "This token may only report as codex"}', False)]
        for n, (status, header, body, forever) in enumerate(cases):
            with self.raw_hub(status + b"\r\n" + header, body, forever) as url:
                report.deliver(self.event("e%d" % n), url, self.claude, self.spool)
            self.assertEqual(self.waiting(), ["e%d" % n], (status, header, body))
            os.unlink(self.spool)
        with self.raw_hub(b"200 OK", forever=True) as url:     # accepted, so not kept
            report.deliver(self.event("big"), url, self.claude, self.spool)
        self.assertFalse(os.path.exists(self.spool))

    def two_waiting(self):
        """One event the next claude sender takes and one it must leave; returns the bytes."""
        report.keep(self.event("theirs"), self.spool, self.codex)
        report.keep(self.event("mine"), self.spool, self.claude)
        return self.contents()

    def contents(self):
        with open(self.spool, "rb") as handle:
            return handle.read()

    def send_nothing(self):
        with mock.patch.object(report, "send", lambda *_: None), \
                contextlib.redirect_stderr(io.StringIO()) as said:
            report.deliver(self.event("up"), self.base, self.claude, self.spool)
        return said.getvalue()

    def test_a_failure_before_the_rename_leaves_the_spool_as_it_was(self):
        before = self.two_waiting()
        for step in ("fchmod", "fsync", "replace"):
            real = getattr(os, step)

            def fail(*args, step=step, real=real):
                # fchmod is also used on the spool and lock; fail only on the new file
                if step != "fchmod" or os.path.exists(self.spool + ".tmp"):
                    raise OSError("simulated")
                return real(*args)

            with mock.patch.object(os, step, fail):
                self.assertIn("was not rewritten (simulated)", self.send_nothing(), step)
            self.assertEqual(self.contents(), before, step)
            self.assertFalse(os.path.exists(self.spool + ".tmp"), step)
        with mock.patch.object(os, "fsync", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.send_nothing()
        self.assertEqual(self.contents(), before)
        self.assertFalse(os.path.exists(self.spool + ".tmp"))

    def test_a_rewrite_swaps_in_a_private_file_and_leaves_no_temp(self):
        before = self.two_waiting()
        old = os.stat(self.spool).st_ino
        mask = os.umask(0o777)
        try:
            self.assertEqual(self.send_nothing(), "")
        finally:
            os.umask(mask)
        self.assertEqual(self.contents(), before.splitlines(True)[0])
        self.assertEqual(os.stat(self.spool).st_mode & 0o777, 0o600)
        self.assertNotEqual(os.stat(self.spool).st_ino, old)    # renamed over, not truncated
        self.assertFalse(os.path.exists(self.spool + ".tmp"))

    def test_a_sender_killed_before_the_rename_loses_nothing(self):
        before = self.two_waiting()
        script = (
            "import os, signal, sys\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from hub import report\n"
            "report.send = lambda *_: None\n"
            "os.replace = lambda *_: os.kill(os.getpid(), signal.SIGKILL)\n"
            "report.deliver({'agent': 'claude', 'id': 'up'}, '', sys.argv[2], sys.argv[3])\n")
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        done = subprocess.run([sys.executable, "-c", script, root, self.claude, self.spool],
                              timeout=30)
        self.assertEqual(done.returncode, -signal.SIGKILL)
        self.assertEqual(self.contents(), before)
        self.assertEqual(os.stat(self.spool + ".tmp").st_mode & 0o777, 0o600)   # left over
        self.assertEqual(self.send_nothing(), "")               # the next sender clears it
        self.assertFalse(os.path.exists(self.spool + ".tmp"))
        self.assertEqual(self.waiting(), ["theirs"])

    def test_a_link_or_pipe_left_as_the_temp_file_is_not_used(self):
        target = os.path.join(self.tmp.name, "target")
        for plant in (lambda: os.symlink(target, self.spool + ".tmp"),
                      lambda: os.mkfifo(self.spool + ".tmp")):
            self.two_waiting()
            plant()
            self.assertEqual(self.send_nothing(), "")
            self.assertFalse(os.path.exists(target))
            self.assertFalse(os.path.lexists(self.spool + ".tmp"))
            self.assertEqual(set(self.waiting()), {"theirs"})

    def test_a_spool_that_changes_during_the_rewrite_is_not_renamed_over(self):
        target = os.path.join(self.tmp.name, "target")

        def link():
            os.rename(self.spool, target)
            os.symlink(target, self.spool)

        def pipe():
            os.unlink(self.spool)
            os.mkfifo(self.spool)

        def append():       # keep() does this when it cannot get the lock
            with open(self.spool, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(self.event("late")) + "\n")

        for change, check in (
                (append, lambda: self.assertEqual(self.waiting(), ["theirs", "mine", "late"])),
                (link, lambda: self.assertTrue(os.path.islink(self.spool))),
                (pipe, lambda: self.assertTrue(stat.S_ISFIFO(os.lstat(self.spool).st_mode)))):
            if os.path.exists(self.spool):
                os.unlink(self.spool)
            self.two_waiting()
            with mock.patch.object(os, "fsync", lambda _: change()):
                self.assertIn("it changed while being rewritten", self.send_nothing())
            check()
            self.assertFalse(os.path.exists(self.spool + ".tmp"))

    def after_reading(self, change):
        """Run `change` just after the spool is read again to drop what was sent."""
        real, reads = report._lines, []

        def lines(fd):
            got = real(fd)
            reads.append(1)
            if len(reads) == 2:
                change()
            return got
        return mock.patch.object(report, "_lines", lines)

    def test_a_line_added_after_the_last_read_is_not_unlinked(self):
        report.keep(self.event("old"), self.spool, self.claude)

        def append():       # by hand, or keep() when it cannot get the lock
            with open(self.spool, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(self.event("late")) + "\n")

        with self.after_reading(append):
            self.assertIn("it changed while being rewritten", self.send_nothing())
        self.assertEqual(self.waiting(), ["old", "late"])

    def test_a_spool_read_while_an_editor_has_emptied_it_is_not_unlinked(self):
        report.keep(self.event("old"), self.spool, self.claude)
        real, reads = report._lines, []

        def lines(fd):
            reads.append(1)
            if len(reads) == 2:
                open(self.spool, "w").close()
            return real(fd)

        with mock.patch.object(report, "_lines", lines):
            self.send_nothing()
        self.assertTrue(os.path.exists(self.spool))

    def test_an_edit_of_the_same_size_is_not_renamed_over(self):
        self.two_waiting()
        before = self.contents()
        edited = before.replace(b'"theirs"', b'"THEIRS"')
        self.assertNotEqual(edited, before)

        def edit(_):
            with open(self.spool, "r+b") as handle:
                handle.write(edited)
            os.utime(self.spool, ns=(0, 0))     # a new mtime on any filesystem

        with mock.patch.object(os, "fsync", edit):
            self.assertIn("it changed while being rewritten", self.send_nothing())
        self.assertEqual(self.contents(), edited)

    def after_the_check(self, change):
        """Run `change` between the last check and the unlink or rename."""
        real = report._check_unchanged

        def check(*args):
            real(*args)
            change()
        return mock.patch.object(report, "_check_unchanged", check)

    def test_a_line_added_between_the_check_and_the_unlink_is_kept(self):
        report.keep(self.event("old"), self.spool, self.claude)
        with self.after_the_check(
                lambda: report.keep(self.event("late"), self.spool, self.claude)):
            self.send_nothing()
        self.assertEqual(self.waiting(), ["late"])

    def test_a_reporter_that_cannot_get_the_lock_is_not_renamed_over(self):
        self.two_waiting()      # "theirs" stays, so the spool is renamed over
        with mock.patch.object(report, "LOCK_WAIT", 0.05), self.after_the_check(
                lambda: report.keep(self.event("late"), self.spool, self.claude)):
            self.send_nothing()
        self.assertEqual(self.waiting(), ["theirs", "late"])
        report.deliver(self.event("next"), self.base, self.claude, self.spool)
        self.assertEqual(self.recorded(), ["late", "next"])     # its mark still holds

    def test_an_edit_in_place_after_the_check_is_kept(self):
        before = self.two_waiting()

        def edit():
            with open(self.spool, "r+b") as handle:
                handle.write(before.replace(b'"theirs"', b'"THEIRS"'))
            os.utime(self.spool, ns=(0, 0))

        with self.after_the_check(edit):
            self.send_nothing()
        self.assertEqual(self.waiting(), ["theirs", "THEIRS"])

    def test_a_keep_that_stalls_past_the_swap_writes_its_line_again(self):
        report.keep(self.event("old"), self.spool, self.claude)
        opened, go = threading.Event(), threading.Event()
        real_pread, real_locked = os.pread, report._locked

        def pread(*args):       # the last call before the write
            if threading.current_thread().name == "late" and not opened.is_set():
                opened.set()
                go.wait(5)
            return real_pread(*args)

        @contextlib.contextmanager
        def locked(spool):      # the late keep() has timed out on the lock
            if threading.current_thread().name == "late":
                yield False
            else:
                with real_locked(spool) as held:
                    yield held

        late = threading.Thread(name="late", target=report.keep,
                                args=(self.event("late"), self.spool, self.claude))
        with mock.patch.object(report, "_locked", locked), mock.patch.object(os, "pread", pread):
            late.start()
            self.assertTrue(opened.wait(5))
            self.send_nothing()
            go.set()
            late.join(5)
        self.assertEqual(self.waiting(), ["late"])

    def append_copy(self, **changes):
        """Add to the spool a copy of its first line, changed as a hand correction is."""
        with open(self.spool, encoding="utf-8") as handle:
            copy = dict(json.loads(handle.readline()), **changes)
        with open(self.spool, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(copy) + "\n")

    def sent_details(self):
        report.deliver(self.event("next"), self.base, self.claude, self.spool)
        return sorted(r["detail"] for r in self.hub.trace.events(session="s1"))

    def test_a_correction_added_beside_a_waiting_event_is_the_one_sent(self):
        report.keep(dict(self.event("old"), detail="typo"), self.spool, self.claude)
        self.append_copy(detail="corrected")
        self.assertEqual(self.sent_details(), ["corrected", "next"])
        self.assertFalse(os.path.exists(self.spool))

    def test_a_copy_with_a_wrong_mark_replaces_nothing(self):
        report.keep(dict(self.event("old"), detail="kept"), self.spool, self.claude)
        self.append_copy(detail="forged", binding="0" * 32)
        self.assertEqual(self.sent_details(), ["kept", "next"])

    def edit_during_send(self, **changes):
        """Send, and change the first waiting line once the hub has the batch."""
        real = report._send_in_time

        def sent_then_edited(*args):
            real(*args)
            with open(self.spool, encoding="utf-8") as handle:
                line = json.dumps(dict(json.loads(handle.readline()), **changes))
            with open(self.spool, "w", encoding="utf-8") as handle:
                handle.write(line + "\n")

        with mock.patch.object(report, "_send_in_time", sent_then_edited), \
                contextlib.redirect_stderr(io.StringIO()):
            report.deliver(self.event("up"), self.base, self.claude, self.spool)

    def test_a_line_changed_after_it_was_sent_is_set_aside(self):
        report.keep(dict(self.event("old"), detail="typo"), self.spool, self.claude)
        self.edit_during_send(detail="corrected")
        self.assertEqual(self.sent_details(), ["next", "typo", "up"])   # first copy
        with open(self.spool + ".edited", encoding="utf-8") as handle:
            self.assertEqual(json.loads(handle.read())["detail"], "corrected")
        self.assertFalse(os.path.exists(self.spool))

    def test_a_changed_line_that_cannot_be_set_aside_stays(self):
        os.mkdir(self.spool + ".edited")
        report.keep(dict(self.event("old"), detail="typo"), self.spool, self.claude)
        self.edit_during_send(detail="corrected")
        self.assertIn(b"corrected", self.contents())

    def lose_the_reply(self):
        """Keep an event the hub already has, as when its reply never arrives."""
        real = report._send_in_time

        def sent_unheard(*args):
            real(*args)
            raise TimeoutError("no reply")

        with mock.patch.object(report, "_send_in_time", sent_unheard):
            report.deliver(dict(self.event("old"), detail="typo"), self.base, self.claude,
                           self.spool)

    def send_next(self, ident="next"):
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            report.deliver(self.event(ident), self.base, self.claude, self.spool)
        return said.getvalue()

    def correct(self):
        with open(self.spool, "rb") as handle:
            text = handle.read()
        with open(self.spool, "wb") as handle:
            handle.write(text.replace(b'"typo"', b'"corrected"'))

    def set_aside_details(self):
        with open(self.spool + ".edited", encoding="utf-8") as handle:
            return [json.loads(line)["detail"] for line in handle]

    def test_a_line_changed_after_a_lost_reply_is_set_aside(self):
        self.lose_the_reply()
        self.correct()
        self.assertIn("NOT stored", self.send_next())
        self.assertEqual(self.recorded(), ["next", "typo"])     # first copy, no new id
        self.assertEqual(self.set_aside_details(), ["corrected"])
        self.assertFalse(os.path.exists(self.spool))

    def test_an_unchanged_line_sent_again_is_dropped_quietly(self):
        self.lose_the_reply()
        self.assertEqual(self.send_next(), "")
        self.assertEqual(self.recorded(), ["next", "typo"])
        self.assertFalse(os.path.exists(self.spool))
        self.assertFalse(os.path.exists(self.spool + ".edited"))

    def test_a_changed_line_stays_until_it_can_be_set_aside(self):
        os.mkdir(self.spool + ".edited")
        report.keep(dict(self.event("old"), detail="typo"), self.spool, self.claude)
        self.edit_during_send(detail="corrected")
        for ident in ("next1", "next2"):
            self.assertIn("could not set aside", self.send_next(ident))
            self.assertIn(b"corrected", self.contents())
        os.rmdir(self.spool + ".edited")
        self.send_next("next3")
        self.assertEqual(self.set_aside_details(), ["corrected"])
        self.assertFalse(os.path.exists(self.spool))

    def post_as(self, token, detail, ident="old"):
        event = dict(self.event("old"), id=ident, detail=detail)
        return self.call("/api/hub/trace", {"events": [event]}, token=token)[1]

    def rows(self):
        return [(r["owner"], r["ext_id"], r["detail"])
                for r in self.hub.trace.events(session="s1")]

    def test_an_id_another_sender_holds_is_stored_and_answered_like_a_new_one(self):
        second, third = self.bound("w3", "claude"), self.bound("w4", "claude")
        self.post_as(self.claude, "first")
        fresh = self.post_as(second, "unrelated", "unused")
        for token, detail in ((second, "second"), (third, "third")):
            self.assertEqual(self.post_as(token, detail), fresh)
        self.assertEqual(self.rows(), [("w1", "old", "first"), ("w3", "unused", "unrelated"),
                                       ("w3", "old", "second"), ("w4", "old", "third")])

    def test_each_sender_of_a_shared_id_keeps_its_own_first_copy(self):
        second = self.bound("w3", "claude")
        self.post_as(self.claude, "first")
        self.post_as(second, "second")
        for token, detail in ((self.claude, "first"), (second, "second")):
            self.assertNotIn("changed", self.post_as(token, detail))
            self.assertEqual(self.post_as(token, "corrected")["changed"], ["old"])
        self.assertEqual(self.recorded(), ["first", "second"])

    def test_a_shared_id_is_stored_once_after_its_first_holder_is_gone(self):
        second = self.bound("w3", "claude")
        self.post_as(self.claude, "first")
        self.post_as(second, "second")
        self.hub.trace.run("DELETE FROM events WHERE owner='w1'")     # as pruning does
        self.assertNotIn("changed", self.post_as(second, "second"))
        self.assertEqual(self.post_as(second, "corrected")["changed"], ["old"])
        self.assertEqual(self.rows(), [("w3", "old", "second")])

    def test_no_sender_can_take_the_place_the_hub_keeps_for_another(self):
        second, third = self.bound("w3", "claude"), self.bound("w4", "claude")
        self.post_as(self.claude, "first")
        self.post_as(second, "second")
        stored = self.hub.trace.rows("SELECT ext_id FROM events WHERE owner='w3'")[0]["ext_id"]
        self.hub.trace.run("DELETE FROM events WHERE owner='w3'")
        self.post_as(third, "squat", stored)
        self.assertNotIn("changed", self.post_as(second, "second"))
        self.assertIn(("w3", "old", "second"), self.rows())

    def test_a_longest_id_that_is_shared_reads_back_whole(self):
        second, ident = self.bound("w3", "claude"), "x" * 100
        self.post_as(self.claude, "first", ident)
        self.post_as(second, "second", ident)
        self.assertEqual(self.post_as(second, "corrected", ident)["changed"], [ident])
        self.assertEqual([r[1] for r in self.rows()], [ident, ident])

    def test_a_row_stored_before_senders_were_recorded_is_not_stored_again(self):
        self.post_as(self.claude, "first")
        self.hub.trace.run("UPDATE events SET owner=NULL")
        self.assertNotIn("changed", self.post_as(self.claude, "first"))
        self.assertEqual(self.recorded(), ["first"])

    def test_sends_of_a_shared_id_at_once_store_it_once(self):
        def send():
            self.hub.trace.event("claude", "note", detail="second", source="external",
                                 session="s1", owner="w3", ext_id="old")
        self.post_as(self.claude, "first")
        threads = [threading.Thread(target=send) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(self.recorded(), ["first", "second"])

    def test_a_waiting_line_with_a_shared_id_is_delivered_once(self):
        second = self.bound("w3", "claude")
        self.post_as(second, "theirs")
        self.lose_the_reply()               # self.claude's own "old", stored, reply lost
        self.assertEqual(self.send_next(), "")
        self.assertEqual(self.recorded(), ["next", "theirs", "typo"])
        self.assertFalse(os.path.exists(self.spool))

    def test_the_hub_names_a_changed_repeat_only_to_its_sender(self):
        def post(token, detail):
            event = dict(self.event("old"), detail=detail)
            return self.call("/api/hub/trace", {"events": [event]}, token=token)[1]

        other = self.bound("w3", "claude")
        self.assertNotIn("changed", post(self.claude, "typo"))
        self.assertNotIn("changed", post(self.claude, "typo"))
        self.assertNotIn("changed", post(other, "corrected"))
        self.assertEqual(post(self.claude, "corrected")["changed"], ["old"])
        self.assertEqual(self.recorded(), ["corrected", "typo"])    # one each; w1's is unchanged

    def tear(self):
        """A whole waiting event, then half of one, as a killed append leaves it."""
        report.keep(self.event("a1"), self.spool, self.claude)
        whole = self.contents()
        with open(self.spool, "ab") as handle:
            handle.write(whole[:len(whole) // 2])
        return self.contents()

    def test_an_event_kept_after_a_half_line_is_on_its_own_line_and_delivered(self):
        torn = self.tear()
        report.deliver(self.event("a2"), self.DOWN, self.claude, self.spool)
        self.assertTrue(self.contents().startswith(torn + b"\n"))
        lines = self.contents()[len(torn) + 1:].splitlines()
        self.assertEqual([json.loads(line)["id"] for line in lines], ["a2"])
        report.deliver(self.event("a3"), self.base, self.claude, self.spool)
        self.assertEqual(self.recorded(), ["a1", "a2", "a3"])
        self.assertFalse(os.path.exists(self.spool))        # the half line is dropped

    def test_appending_to_an_empty_or_whole_spool_adds_only_the_line(self):
        def line(ident):
            event = self.event(ident)
            mark = report.binding(event, self.claude)
            return (json.dumps(dict(event, binding=mark)) + "\n").encode()

        open(self.spool, "w").close()
        report.keep(self.event("a1"), self.spool, self.claude)
        self.assertEqual(self.contents(), line("a1"))
        report.keep(self.event("a2"), self.spool, self.claude)
        self.assertEqual(self.contents(), line("a1") + line("a2"))

    def test_a_half_line_in_the_set_aside_file_does_not_swallow_the_next(self):
        aside = self.spool + ".unbound"
        with open(aside, "w", encoding="utf-8") as handle:
            handle.write('{"id": "ha')
        self.assertIn("set aside 1", self.unmarked_then_delivered())
        with open(aside, encoding="utf-8") as handle:
            first, second = handle.read().splitlines()
        self.assertEqual(first, '{"id": "ha')
        self.assertEqual(json.loads(second)["id"], "old")

    def test_nothing_is_appended_to_a_pipe_as_the_spool(self):
        os.mkfifo(self.spool)
        reader = None
        for has_reader in (False, True):
            if has_reader:
                reader = os.open(self.spool, os.O_RDONLY | os.O_NONBLOCK)
                self.addCleanup(os.close, reader)
            with contextlib.redirect_stderr(io.StringIO()) as said:
                report.keep(self.event("e"), self.spool, self.claude)
            self.assertIn("NOT kept", said.getvalue())
        with contextlib.suppress(BlockingIOError):
            self.assertEqual(os.read(reader, 100), b"")


if __name__ == "__main__":
    unittest.main()
