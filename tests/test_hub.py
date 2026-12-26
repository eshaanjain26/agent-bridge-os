"""The hub: provider failures, failover, outages, team runs, remote workers, visibility."""
import http.client
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_app  # noqa: E402
from abos import server  # noqa: E402
from hub import adapters, engine as engine_module, prompts, remote, report  # noqa: E402
from hub.config import ConfigError, resolve  # noqa: E402
from hub.engine import Engine, HubError  # noqa: E402


class FakeProvider:
    """An OpenAI-compatible server that does whatever the model name says."""

    def __init__(self):
        fake = self
        self.requests = []
        self.replies = {}       # model -> list of answers, used in turn

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"data": [{"id": "good"}, {"id": "other"}]}')

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append((dict(self.headers), body))
                model = body["model"]
                codes = {"limited": 429, "broken": 500, "denied": 401}
                if model in codes:
                    self.send_response(codes[model])
                    self.send_header("Retry-After", "7")
                    self.end_headers()
                    self.wfile.write(("no, " + self.headers.get("Authorization", "")).encode())
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                queued = fake.replies.get(model)
                text = queued.pop(0) if queued else "hello from " + model
                chunks = [{"choices": [{"delta": {"content": text[:3]}}]},
                          {"choices": [{"delta": {"content": text[3:]}}]}]
                if model != "cut":
                    chunks += [{"choices": [{"delta": {}, "finish_reason": "stop"}]},
                               {"choices": [], "usage": {"prompt_tokens": 11,
                                                         "completion_tokens": 7}}]
                for chunk in chunks:
                    self.wfile.write(b"data: %s\n\n" % json.dumps(chunk).encode())
                if model != "cut":
                    self.wfile.write(b"data: [DONE]\n\n")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = "http://127.0.0.1:%d/v1" % self.server.server_address[1]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.fake = FakeProvider()
        self.addCleanup(self.fake.close)
        self.now = [time.time()]
        self.engine = Engine(self.dir, clock=lambda: self.now[0])

    def agent(self, name, model="good", **extra):
        self.engine.config.update(name, dict({"preset": "openai-compatible", "model": model,
                                              "base_url": self.fake.url}, **extra))

    def drain(self, rounds=20):
        for _ in range(rounds):
            if not self.engine.tick(spawn=False):
                return

    def job(self, job_id):
        return self.engine.queue.get(job_id)


class AdapterTest(Base):
    def call(self, model, key="", **extra):
        agent = resolve("a", dict({"preset": "openai-compatible", "model": model,
                                   "base_url": self.fake.url}, **extra))
        return adapters.run(agent, [{"role": "user", "content": "hi"}], key)

    def test_stream_is_assembled_with_measured_usage(self):
        reply = self.call("good", "k-123456789")
        self.assertEqual((reply.text, reply.input_tokens, reply.output_tokens, reply.source),
                         ("hello from good", 11, 7, "measured"))
        self.assertEqual(self.fake.requests[0][0]["Authorization"], "Bearer k-123456789")

    def test_failures_are_classified_and_never_echo_the_key(self):
        for model, kind in (("limited", "rate_limited"), ("broken", "unavailable"),
                            ("denied", "fatal"), ("cut", "failed")):
            with self.assertRaises(adapters.AgentError) as caught:
                self.call(model, "secret-key-value-123")
            self.assertEqual(caught.exception.kind, kind, model)
            self.assertNotIn("secret-key-value-123", caught.exception.detail)
        with self.assertRaises(adapters.AgentError) as caught:
            adapters.run(resolve("a", {"preset": "openai-compatible", "model": "m",
                                       "base_url": "http://127.0.0.1:9"}),
                         [{"role": "user", "content": "x"}])
        self.assertEqual(caught.exception.kind, "unavailable")

    def test_cli_steps_are_traced_and_hangs_are_killed(self):
        script = os.path.join(self.dir, "tool.py")
        with open(script, "w") as handle:
            handle.write(
                "import json,sys,time\nif 'hang' in sys.stdin.read(): time.sleep(60)\n"
                "def out(x): print(json.dumps(x), flush=True)\n"
                "out({'type':'assistant','message':{'content':[{'type':'tool_use','name':'Bash',"
                "'input':{'command':'ls'}}]}})\n"
                "out({'type':'result','result':'done','total_cost_usd':0.5,"
                "'usage':{'input_tokens':3,'cache_read_input_tokens':4,'output_tokens':5}})\n")
        agent = resolve("c", {"preset": "claude-code", "cmd": [sys.executable, script]})
        steps = []
        reply = adapters.run(agent, [{"role": "user", "content": "go"}],
                             on_event=lambda *s: steps.append(s))
        self.assertEqual((reply.text, reply.input_tokens, reply.output_tokens, reply.cost_usd),
                         ("done", 7, 5, 0.5))
        self.assertEqual(steps[0][:2], ("tool", "Bash"))
        started = time.monotonic()
        with self.assertRaises(adapters.AgentError) as caught:
            adapters.run(agent, [{"role": "user", "content": "hang"}],
                         deadline=time.monotonic() + 1)
        self.assertIn("timeout", caught.exception.detail)
        self.assertLess(time.monotonic() - started, 5)


class LimitTest(Base):
    def test_credit_and_quota_errors_are_told_apart_from_rate_limits(self):
        self.assertEqual(adapters.classify(402, "pay").kind, "exhausted")
        self.assertEqual(adapters.classify(429, "insufficient_quota").kind, "exhausted")
        self.assertEqual(adapters.classify(429, "slow down").kind, "rate_limited")
        delay = adapters.reset_delay("hit your limit, resets 7:50am (Europe/Paris)")
        self.assertTrue(delay is None or 0 < delay <= 90030)

    def test_queued_work_moves_off_an_agent_that_is_out(self):
        self.agent("main", fallbacks=["spare"])
        self.agent("spare")
        ids = [self.engine.submit("main", "task %d" % n) for n in range(6)]
        self.engine.queue.cooldown("main", 3600)
        self.engine.move_waiting()
        self.assertEqual({self.engine.queue.get(i)["agent"] for i in ids}, {"spare"})

    def test_short_waits_and_missing_fallbacks_leave_work_queued(self):
        self.agent("main", fallbacks=["spare"])
        self.agent("spare")
        self.agent("alone")
        kept = [self.engine.submit(name, "x") for name in ("main", "alone")]
        self.engine.queue.cooldown("main", 60)
        self.engine.queue.cooldown("alone", 3600)
        self.engine.move_waiting()
        self.assertEqual([self.engine.queue.get(i)["agent"] for i in kept], ["main", "alone"])
        self.assertEqual([self.engine.queue.get(i)["status"] for i in kept], ["queued", "queued"])


class ConfigTest(Base):
    def test_api_cannot_choose_commands_or_move_a_stored_key(self):
        config = self.engine.config
        config.update("g", {"preset": "gemini"})
        for name, body in (("g", {"base_url": "http://evil.test"}), ("g", {"cmd": ["rm"]}),
                           ("g", {"key_env": "HOME"}), ("g", {"preset": "demo"}),
                           ("x", {"preset": "nope"}), ("Bad Name", {"preset": "demo"})):
            with self.assertRaises(ConfigError, msg=body):
                config.update(name, body)
        self.assertEqual(config.agents()["g"]["base_url"].split("/")[2],
                         "generativelanguage.googleapis.com")

    def test_one_bad_entry_does_not_take_the_others_down(self):
        with open(self.engine.config.path, "w") as handle:
            json.dump({"agents": {"ok": {"preset": "demo"}, "bad": {"preset": "demo",
                                                                    "concurrency": 0}}}, handle)
        agents, problems = self.engine.config.load()
        self.assertEqual((list(agents), len(problems)), (["ok"], 1))


class RouterTest(Base):
    def test_chat_keeps_history_and_records_the_trail(self):
        self.agent("a")
        first = self.engine.chat("a", "one")
        second = self.engine.chat("a", "two")
        self.drain()
        self.assertEqual(self.job(first)["result"]["text"], "hello from good")
        self.assertEqual(self.job(second)["status"], "done")
        sent = self.fake.requests[-1][1]["messages"]
        self.assertEqual([m["content"] for m in sent], ["one", "hello from good", "two"])
        kinds = [e["kind"] for e in self.engine.trace.events(job_id=first)]
        self.assertEqual(kinds, ["queued", "started", "done"])
        row = self.engine.trace.leaderboard()[0]
        self.assertEqual((row["agent"], row["success_rate"], row["input_tokens"]), ("a", 1.0, 22))

    def test_failover_when_the_provider_fails(self):
        for model in ("limited", "broken", "denied"):
            self.agent("bad-" + model, model, fallbacks=["spare"])
        self.agent("spare")
        ids = [self.engine.submit("bad-" + m, "go") for m in ("limited", "broken", "denied")]
        self.drain()
        for job_id in ids:
            job = self.job(job_id)
            self.assertEqual((job["status"], job["agent"]), ("done", "spare"))

    def test_outage_waits_without_using_up_attempts_then_recovers(self):
        self.agent("a", "broken")
        job_id = self.engine.submit("a", "go")
        for _ in range(6):              # more outages than max_attempts
            self.drain()
            self.now[0] += 3600
        job = self.job(job_id)
        self.assertEqual((job["status"], job["attempts"]), ("queued", 0))
        self.agent("a", "good")         # the provider is back
        self.drain()
        self.assertEqual(self.job(job_id)["status"], "done")

    def test_an_endless_outage_ends_in_the_dead_letter_list(self):
        self.agent("a", "broken")
        job_id = self.engine.submit("a", "go")
        self.drain()
        for _ in range(engine_module.MAX_OUTAGE_S // engine_module.MAX_BACKOFF_S + 2):
            self.now[0] += engine_module.MAX_BACKOFF_S
            self.drain()
        self.assertEqual(self.job(job_id)["status"], "dead")

    def test_fatal_error_is_dead_lettered_and_can_be_retried(self):
        self.agent("a", "denied")
        job_id = self.engine.submit("a", "go")
        self.drain()
        self.assertEqual(self.job(job_id)["status"], "dead")
        self.agent("a", "good")
        self.assertTrue(self.engine.queue.requeue(job_id))
        self.drain()
        self.assertEqual(self.job(job_id)["status"], "done")

    def test_side_effect_tasks_are_never_rerun_elsewhere(self):
        self.agent("a", "broken", fallbacks=["spare"])
        self.agent("spare")
        job_id = self.engine.submit("a", "send the email", retry_safe=False)
        self.drain()
        job = self.job(job_id)
        self.assertEqual((job["status"], job["agent"]), ("dead", "a"))

    def test_priority_cancel_and_budget(self):
        self.agent("a", daily_token_budget=1)
        low, high = self.engine.submit("a", "low"), self.engine.submit("a", "high", priority=5)
        gone = self.engine.submit("a", "gone", priority=50)
        self.assertTrue(self.engine.queue.cancel(gone))
        self.drain()
        self.assertEqual(self.job(high)["status"], "done")
        self.assertEqual(self.job(low)["status"], "queued")     # budget spent
        self.assertEqual(self.job(gone)["reason"], "canceled")

    def test_secrets_in_a_reply_are_removed(self):
        self.engine.clean = self.engine.trace.clean = lambda t: t.replace("sk-leak", "[redacted]")
        self.agent("a")
        self.fake.replies["good"] = ["the key is sk-leak"]
        job_id = self.engine.submit("a", "go")
        self.drain()
        self.assertEqual(self.job(job_id)["result"]["text"], "the key is [redacted]")
        self.assertIn("security", [e["kind"] for e in self.engine.trace.events(job_id=job_id)])


class TeamRunTest(Base):
    def test_plan_work_combine_judge_and_revise(self):
        for name in ("boss", "w1", "w2", "judge"):
            self.agent(name, name)
        self.fake.replies.update({
            "boss": [json.dumps({"tasks": [
                {"key": "x", "agent": "w1", "prompt": "part one"},
                {"key": "y", "agent": "w2", "prompt": "part two", "after": ["x"]}]}),
                "first answer", "better answer"],
            "judge": ['{"verdict": "revise", "score": 4, "feedback": "add detail"}',
                      'Fine. {"verdict": "pass", "score": 9, "feedback": ""}']})
        run_id = self.engine.start_run("build it", "boss", ["w1", "w2"], "judge", 1)
        self.drain()
        from hub.api import run_view
        run, jobs, attempts = run_view(self.engine, run_id)
        self.assertEqual((run["status"], run["answer"]), ("done", "better answer"))
        self.assertEqual(run["summary"]["agents"], ["boss", "judge", "w1", "w2"])
        self.assertEqual(run["summary"]["failed_jobs"], 0)
        scores = self.engine.trace.rows("SELECT verdict,score FROM scores ORDER BY round")
        self.assertEqual([(s["verdict"], s["score"]) for s in scores], [("revise", 4), ("pass", 9)])
        revise = [r for _, r in self.fake.requests if "add detail" in r["messages"][0]["content"]]
        self.assertEqual(len(revise), 1)

    def test_a_dead_worker_does_not_stall_the_run(self):
        self.agent("boss", "boss")
        self.agent("w", "denied")
        self.fake.replies["boss"] = ['{"tasks": [{"prompt": "a"}]}', "partial answer"]
        run_id = self.engine.start_run("goal", "boss", ["w"])
        self.drain()
        from hub.api import run_view
        run = run_view(self.engine, run_id)[0]
        self.assertEqual((run["status"], run["summary"]["failed_jobs"]), ("done", 1))
        self.assertIn("FAILED", self.fake.requests[-1][1]["messages"][0]["content"])

    def test_plan_parsing_is_defensive(self):
        self.assertEqual(prompts.parse_plan("just an answer", ["a"], 8), [])
        steps = prompts.parse_plan('{"tasks": [{"agent": "ghost", "prompt": "p", "after": ["later"]},'
                                   ' 5, {"prompt": ""}]}', ["a"], 8)
        self.assertEqual([(s["agent"], s["after"]) for s in steps], [("a", [])])
        self.assertEqual(prompts.parse_verdict("looks good")["verdict"], "unclear")

    def test_bad_runs_are_refused(self):
        self.agent("a")
        for args in (("g", "nobody", ["a"]), ("g", "a", []), ("", "a", ["a"])):
            with self.assertRaises(HubError):
                self.engine.start_run(*args)


class ServerTest(unittest.TestCase):
    setUp = test_app.AppTest.setUp
    tearDown = test_app.AppTest.tearDown
    call = test_app.AppTest.call

    def test_http_flow_with_the_dispatcher(self):
        self.server.hub.start()
        self.addCleanup(self.server.hub.shutdown)
        self.assertEqual(self.call("/api/hub/agents/bot", {"preset": "demo"})[0], 200)
        status, made = self.call("/api/hub/chat", {"agent": "bot", "text": "hi"})
        self.assertEqual(status, 201)
        for _ in range(100):
            thread = self.call("/api/hub/chat/bot")[1]
            if thread and thread[0]["status"] == "done":
                break
            time.sleep(0.1)
        self.assertIn("no model was called", thread[0]["answer"])
        for path in ("state", "jobs", "runs", "leaderboard", "sessions", "activity",
                     "jobs/" + made["id"]):
            self.assertEqual(self.call("/api/hub/" + path)[0], 200, path)
        self.assertEqual(self.call("/api/hub/jobs/nope")[0], 404)
        for path, body in (("chat", {"agent": [], "text": "x"}), ("jobs", {"agent": {}}),
                           ("runs", {"goal": "g", "orchestrator": "bot", "workers": [[1]]}),
                           ("agents/z", {"preset": []})):
            self.assertEqual(self.call("/api/hub/" + path, body)[0], 400, path)
        self.assertEqual(self.call("/api/hub/chat", {"agent": "ghost", "text": "x"})[0], 400)
        self.assertEqual(self.call("/api/hub/chat", {"agent": "bot", "text": "x"},
                                   {"Content-Type": "application/json"})[0], 403)

    def test_remote_worker_end_to_end(self):
        self.call("/api/hub/agents/far", {"preset": "remote"})
        job_id = self.call("/api/hub/jobs", {"agent": "far", "prompt": "over there"})[1]["id"]
        agent = resolve("far", {"preset": "demo"})
        client = remote.Client(self.base, "")
        self.assertTrue(remote.work_one(client, "far", agent, threading.Event()))
        self.assertFalse(remote.work_one(client, "far", agent, threading.Event()))
        job = self.call("/api/hub/jobs/" + job_id)[1]
        self.assertEqual((job["job"]["status"], job["attempts"][0]["outcome"]), ("done", "ok"))

    def test_outside_agents_report_and_spool_while_the_hub_is_down(self):
        spool = os.path.join(self.dir, "spool.jsonl")
        event = report.from_hook({"hook_event_name": "PostToolUse", "session_id": "s1",
                                  "tool_name": "Edit", "tool_input": {"file": "a.py"}}, "claude")
        event["id"] = "e1"
        report.deliver(dict(event, id="e0"), "http://127.0.0.1:9", "", spool)
        self.assertTrue(os.path.exists(spool))
        report.deliver(event, self.base, "", spool)
        report.deliver(event, self.base, "", spool)      # a repeat is stored once
        self.assertFalse(os.path.exists(spool))
        rows = self.call("/api/hub/activity?session=s1")[1]
        self.assertEqual([(r["kind"], r["name"]) for r in rows], [("tool", "Edit")] * 2)
        self.assertEqual(self.call("/api/hub/sessions")[1][0]["agent"], "claude")

    def test_a_large_backlog_is_sent_in_parts_the_hub_will_take(self):
        spool = os.path.join(self.dir, "spool.jsonl")
        event = {"agent": "claude", "session": "big", "kind": "note", "name": "old",
                 "detail": "\u4e2d" * 4000}     # 24 kB each once encoded
        for i in range(60):                     # together more than the hub takes in one body
            report.keep(dict(event, id="old%d" % i), spool, "")

        def stored():
            return [r["name"] for r in self.call("/api/hub/activity?session=big")[1]]

        for sends in range(1, 11):
            report.deliver(dict(event, id="new%d" % sends, name="new", detail=""), self.base,
                           "", spool)
            self.assertEqual(stored().count("new"), sends)   # never waits for the backlog
            if not os.path.exists(spool):
                break
        self.assertFalse(os.path.exists(spool))
        self.assertEqual(stored().count("old"), 60)

    def test_a_waiting_event_the_hub_would_refuse_does_not_take_the_batch_with_it(self):
        spool = os.path.join(self.dir, "spool.jsonl")
        event = {"agent": "claude", "session": "bad", "kind": "note", "name": "old"}
        report.keep(dict(event, id="no-agent", agent=""), spool, "")
        report.keep(dict(event, id="no-session", session=""), spool, "")
        report.keep(dict(event, id="good"), spool, "")
        report.deliver(dict(event, id="new", name="new"), self.base, "", spool)
        self.assertEqual([r["name"] for r in self.call("/api/hub/activity?session=bad")[1]],
                         ["old", "new"])
        self.assertFalse(os.path.exists(spool))

    def test_a_waiting_event_with_a_huge_field_is_cut_and_sent(self):
        spool = os.path.join(self.dir, "spool.jsonl")
        event = {"agent": "claude", "session": "long", "kind": "note", "name": "n" * 2_000_000}
        report.keep(dict(event, id="old"), spool, "")
        report.deliver(dict(event, id="new", name="new"), self.base, "", spool)
        self.assertEqual([r["name"] for r in self.call("/api/hub/activity?session=long")[1]],
                         ["n" * 120, "new"])
        self.assertFalse(os.path.exists(spool))

    def test_only_a_reply_that_refuses_the_event_itself_drops_it(self):
        event = {"agent": "claude", "session": "s", "kind": "note", "id": "e"}
        for code, kept in ((400, False), (413, False), (404, True), (405, True), (408, True),
                           (429, True)):
            spool = os.path.join(self.dir, "spool%d.jsonl" % code)
            error = urllib.error.HTTPError(self.base, code, "no", {}, io.BytesIO(b""))
            with mock.patch.object(report, "send", side_effect=error):
                report.deliver(event, self.base, "", spool)
            self.assertEqual(os.path.exists(spool), kept, code)

    def test_a_new_event_the_hub_refuses_is_not_dropped_silently(self):
        spool = os.path.join(self.dir, "spool.jsonl")
        event = {"agent": "", "session": "s", "kind": "note", "id": "e"}
        with mock.patch.object(sys, "stderr", new_callable=io.StringIO) as said:
            report.deliver(event, self.base, "", spool)
        self.assertIn("NOT kept: the hub refused it (HTTP 400)", said.getvalue())
        self.assertFalse(os.path.exists(spool))

    def fail_after(self, stored):
        """The hub stores this many events of the next batch, then fails."""
        real, seen = self.server.hub.trace.event, []

        def event(*args, **kwargs):
            if len(seen) == stored:
                raise RuntimeError("boom")
            seen.append(1)
            real(*args, **kwargs)
        return mock.patch.object(self.server.hub.trace, "event", event)

    def names(self, session):
        return [r["name"] for r in self.call("/api/hub/activity?session=" + session)[1]]

    def test_events_with_no_id_are_stored_once_when_a_part_stored_batch_is_resent(self):
        spool = os.path.join(self.dir, "spool.jsonl")
        event = {"agent": "claude", "session": "noid", "kind": "note"}
        for name, extra in (("missing", {}), ("empty", {"id": ""}), ("zero", {"id": 0}),
                            ("none", {"id": None})):
            report.deliver(dict(event, name=name, **extra), "http://127.0.0.1:9", "", spool)
        # as a hand-edited spool, and twice over: both are wanted
        report.keep(dict(event, name="hand"), spool, "")
        report.keep(dict(event, name="hand"), spool, "")
        with self.fail_after(6):        # all the waiting ones, not the new one
            report.deliver(dict(event, name="new"), self.base, "", spool)
        report.deliver(dict(event, name="later"), self.base, "", spool)
        self.assertEqual(sorted(self.names("noid")),
                         sorted(["missing", "empty", "zero", "none", "hand", "hand", "new",
                                 "later"]))
        self.assertFalse(os.path.exists(spool))

    def test_writing_ids_leaves_every_other_spool_line_as_it_was(self):
        spool = os.path.join(self.dir, "spool.jsonl")
        event = {"agent": "claude", "session": "keep", "kind": "note"}
        report.keep(dict(event, name="theirs"), spool, "other-token")
        others = (b"not utf-8 \xff\n" + '{"name": "a\u2028b"}\n'.encode() + b"cr\rlf\r\nhalf a li")
        with open(spool, "ab") as handle:
            handle.write(others)
        with open(spool, "rb") as handle:
            before = handle.read()
        report.keep(dict(event, name="mine"), spool, "")
        report.deliver(dict(event, name="new"), "http://127.0.0.1:9", "", spool)
        with open(spool, "rb") as handle:
            after = handle.read()
        self.assertTrue(after.startswith(before + b"\n"), after)
        mine = json.loads(after[len(before):].split(b"\n")[1])
        self.assertTrue(mine["id"])
        self.assertEqual(mine["binding"], report.binding(mine, ""))

    def test_an_event_that_cannot_be_given_an_id_waits_and_is_reported(self):
        spool = os.path.join(self.dir, "spool.jsonl")
        event = {"agent": "claude", "session": "held", "kind": "note"}
        report.keep(dict(event, name="old"), spool, "")
        with mock.patch.object(report, "_replace", side_effect=OSError("disk full")), \
                mock.patch.object(sys, "stderr", new_callable=io.StringIO) as said:
            report.deliver(dict(event, name="new"), self.base, "", spool)
        self.assertIn("1 waiting event(s) with no id not sent", said.getvalue())
        self.assertEqual(self.names("held"), ["new"])
        report.deliver(dict(event, name="later"), self.base, "", spool)
        self.assertEqual(self.names("held"), ["new", "old", "later"])
        self.assertFalse(os.path.exists(spool))

    def test_report_script_never_fails_its_caller(self):
        env = dict(os.environ, HOME=self.dir, ABOS_URL="http://127.0.0.1:9")
        for data in ("not json", '{"hook_event_name": "Stop", "session_id": "s"}'):
            run = subprocess.run([sys.executable, os.path.join(ROOT, "hub", "report.py")],
                                 input=data, env=env, capture_output=True, text=True, timeout=20)
            self.assertEqual(run.returncode, 0, run.stderr)


class AgentKeyTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        with mock.patch.dict(os.environ, {"ABOS_DATA_DIR": self.dir}):
            self.server = server.make_server(0, self.dir)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)

    def post(self, path, body):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1])
        connection.request("POST", path, json.dumps(body),
                           {"Content-Type": "application/json", "X-ABOS": "1"})
        reply = connection.getresponse()
        return reply.status, reply.read().decode()

    def test_a_key_is_saved_used_and_never_shown_or_carried_over(self):
        hub, secret = self.server.hub, "not-a-real-key-0123456789"
        self.post("/api/hub/agents/g", {"preset": "groq"})
        status, text = self.post("/api/hub/agents/g/key", {"key": secret})
        self.assertEqual(status, 200)
        self.assertNotIn(secret, text)
        with mock.patch.dict(os.environ, {"GROQ_API_KEY": ""}):
            self.assertEqual(hub.key(hub.agent("g")), secret)
            self.assertNotIn(secret, open(os.path.join(self.dir, "audit.jsonl")).read())
            self.post("/api/hub/agents/g/delete", {})
            self.post("/api/hub/agents/g", {"preset": "groq"})
            self.assertEqual(hub.key(hub.agent("g")), "")

    def test_agents_whose_address_can_change_take_no_key(self):
        self.post("/api/hub/agents/l", {"preset": "openai-compatible", "model": "m"})
        self.assertEqual(self.post("/api/hub/agents/l/key", {"key": "not-a-real-key-01"})[0], 400)
        self.post("/api/hub/agents/g", {"preset": "groq"})
        self.assertEqual(self.post("/api/hub/agents/g/key", {"key": "bad\r\nkey-123456"})[0], 400)


class AccessTest(unittest.TestCase):
    TOKEN = "t" * 24

    def test_opening_beyond_this_machine_needs_a_token(self):
        for env in ({"ABOS_BIND": "0.0.0.0"}, {"ABOS_ALLOWED_HOSTS": "x.example"},
                    {"ABOS_TOKEN": "short"}):
            with mock.patch.dict(os.environ, env), self.assertRaises(SystemExit):
                server.access_settings()

    def test_token_and_allowed_host(self):
        with mock.patch.dict(os.environ, {"ABOS_TOKEN": self.TOKEN,
                                          "ABOS_ALLOWED_HOSTS": "me.example"}):
            test_app.AppTest.setUp(self)
        self.addCleanup(test_app.AppTest.tearDown, self)
        call = lambda headers: test_app.AppTest.call(self, "/api/health", headers=headers)[0]
        good = {"Authorization": "Bearer " + self.TOKEN}
        self.assertEqual(call({}), 401)
        self.assertEqual(call({"Authorization": "Bearer wrong"}), 401)
        self.assertEqual(call(good), 200)
        self.assertEqual(call(dict(good, Host="me.example", Origin="https://me.example")), 200)
        self.assertEqual(call(dict(good, Host="evil.example")), 403)


class HardeningTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def test_damaged_task_file_is_kept_aside_and_service_continues(self):
        from abos.store import Store
        with open(os.path.join(self.dir, "tasks.json"), "w") as handle:
            handle.write("{half")
        self.assertEqual(Store(self.dir).tasks(), {})
        self.assertTrue([n for n in os.listdir(self.dir) if n.startswith("tasks.json.corrupt")])

    def test_half_written_audit_row_does_not_swallow_the_next(self):
        from abos.store import Store
        store = Store(self.dir)
        store.audit("one")
        with open(store.path("audit.jsonl"), "a") as handle:
            handle.write('{"half')
        store.audit("two")
        self.assertEqual(store.audit_rows()[-1]["action"], "two")
        self.assertFalse(store.audit_intact())

    def test_audit_check_is_cached_but_still_sees_tampering(self):
        from abos.store import Store
        store = Store(self.dir)
        store.audit("one", agent="claude")
        self.assertTrue(store.audit_intact())
        with mock.patch.object(store, "_verify_chain", side_effect=AssertionError):
            store.audit("two")
            self.assertTrue(store.audit_intact())
        with open(store.path("audit.jsonl")) as handle:
            text = handle.read()
        with open(store.path("audit.jsonl"), "w") as handle:
            handle.write(text.replace("claude", "gemini"))
        store.audit("three")
        self.assertFalse(store.audit_intact())

    def test_failed_task_can_be_retried(self):
        from abos.store import Store
        from abos.tasks import TaskError, Tasks
        tasks = Tasks(Store(self.dir))
        made = tasks.create("t", "claude", max_attempts=1)
        with self.assertRaises(TaskError):
            tasks.retry(made["id"])
        config = tasks.store.config()
        config["agents"]["claude"]["enabled"] = True
        tasks.store.save_config(config)
        leased = tasks.claim("claude")
        tasks.fail(made["id"], leased["lease"]["id"], "boom")
        again = tasks.retry(made["id"])
        self.assertEqual((again["status"], again["attempts"]), ("queued", 0))

    def test_old_dashboard_survives_odd_job_files(self):
        sys.path.insert(0, os.path.join(ROOT, "dashboard"))
        import dashboard_server
        for name, job in (("a", {"id": "a", "started_at": "2026-01-01T00:00:00+00:00",
                                 "created_at": "2026-01-01", "task": {"agent": "x"}}),
                          ("b", {"id": "b", "started_at": "2026-01-02T00:00:00+00:00",
                                 "created_at": None, "task": {"agent": "x"}}),
                          ("c", {"id": "c"}), ("d", [1])):
            with open(os.path.join(self.dir, name + ".json"), "w") as handle:
                json.dump(job, handle)
        with mock.patch.object(dashboard_server, "JOBS_DIR", self.dir), \
                mock.patch.object(dashboard_server, "fetch_json", return_value={}):
            self.assertEqual(dashboard_server.build_status()["counts"]["jobs_total"], 3)

    def test_old_dashboard_refuses_unknown_host_names(self):
        sys.path.insert(0, os.path.join(ROOT, "dashboard"))
        import dashboard_server
        server = dashboard_server.ThreadingHTTPServer(("127.0.0.1", 0), dashboard_server.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        for host, code in (("127.0.0.1:8768", 200), ("localhost", 200),
                           ("mac.tail0000.ts.net", 200), ("evil.example", 403),
                           ("evil.ts.net.example", 403)):
            connection = http.client.HTTPConnection(*server.server_address, timeout=5)
            connection.request("GET", "/dashboard", headers={"Host": host})
            self.assertEqual(connection.getresponse().status, code, host)
            connection.close()

    def test_command_can_take_the_prompt_as_an_argument(self):
        agent = resolve("h", {"preset": "hermes-cli", "cmd": [
            sys.executable, "-c", "import sys; print('got ' + sys.argv[1])", "{prompt}"]})
        reply = adapters.run(agent, [{"role": "user", "content": "-x; $(no shell)"}])
        self.assertIn("got", reply.text)
        self.assertIn("-x; $(no shell)", reply.text)


if __name__ == "__main__":
    unittest.main()
