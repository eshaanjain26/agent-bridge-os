"""A member sees only their own work and usage; other roles see everything."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_app  # noqa: E402
from abos import rbac  # noqa: E402
from hub import report  # noqa: E402


class MemberTest(unittest.TestCase):
    def setUp(self):
        test_app.AppTest.setUp(self)
        self.addCleanup(test_app.AppTest.tearDown, self)
        users = rbac.Users(self.server.store.dir)
        self.tokens = {name: users.add(name, role) for name, role in
                       (("root", "admin"), ("alice", "member"), ("bob", "member"))}
        self.server.hub.config.update("demo", {"preset": "demo"})

    def call(self, who, path, body=None):
        headers = {"Authorization": "Bearer " + self.tokens[who]}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers.update({"Content-Type": "application/json", "X-ABOS": "1"})
        url = "http://127.0.0.1:%d%s" % (self.server.server_address[1], path)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data, headers),
                                        timeout=10) as reply:
                return reply.status, json.load(reply)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

    def drain(self):
        for _ in range(10):
            if not self.server.hub.tick(spawn=False):
                return

    def test_only_an_admin_may_take_the_name_the_owner_token_acts_under(self):
        users = rbac.Users(self.server.store.dir)
        for role in ("member", "viewer", "worker", "operator"):
            with self.assertRaises(ValueError, msg=role):
                users.add("owner", role)
        self.assertNotIn("owner", users.list())
        users.add("owner", "admin")

    def test_members_are_kept_apart(self):
        job = self.call("alice", "/api/hub/chat", {"agent": "demo", "text": "alice secret"})[1]["id"]
        run = self.call("alice", "/api/hub/runs", {"goal": "alice goal", "orchestrator": "demo",
                                                 "workers": ["demo"]})[1]["id"]
        self.assertEqual(self.call("alice", "/api/hub/trace", {
            "agent": "alice", "session": "s1", "kind": "note", "detail": "alice session"})[0], 200)
        self.drain()
        for path in ("/api/hub/jobs", "/api/hub/runs", "/api/hub/sessions", "/api/hub/activity",
                     "/api/hub/chat/demo", "/api/hub/state", "/api/hub/leaderboard",
                     "/api/hub/metrics"):
            status, seen = self.call("bob", path)
            self.assertEqual(status, 200, path)
            self.assertNotIn("alice", json.dumps(seen), path)
        self.assertEqual(self.call("bob", "/api/hub/metrics")[1]["totals"]["attempts"], 0)
        self.assertGreater(self.call("alice", "/api/hub/metrics")[1]["totals"]["attempts"], 1)
        self.assertIn("alice secret", json.dumps(self.call("alice", "/api/hub/chat/demo")[1]))
        for path in ("/api/hub/jobs/" + job, "/api/hub/runs/" + run):
            self.assertEqual(self.call("alice", path)[0], 200)
            self.assertEqual(self.call("bob", path)[0], 404)
            self.assertEqual(self.call("root", path)[0], 200)
        for action in ("cancel", "requeue", "priority"):
            self.assertEqual(self.call("bob", "/api/hub/jobs/%s/%s" % (job, action),
                                       {"priority": 9})[0], 404)
        # every job a team run creates belongs to the person who started it
        owners = {j["payload"]["hub"]["owner"] for j in self.server.hub.queue.list(limit=50)}
        self.assertEqual(owners, {"alice"})

    def test_members_cannot_reach_shared_data_or_settings(self):
        for path in ("/api/tasks", "/api/agents", "/api/audit", "/api/audit/trail",
                     "/api/vault/notes"):
            self.assertEqual(self.call("alice", path)[0], 403, path)
        for path in ("/api/settings", "/api/hub/agents/demo", "/api/hub/worker/claim"):
            self.assertEqual(self.call("alice", path, {"agent": "demo"})[0], 403, path)
        self.assertEqual(self.call("alice", "/api/me")[1],
                         {"name": "alice", "role": "member", "sign_in": True})

    def test_members_report_only_under_their_own_name(self):
        def step(agent, **extra):
            return dict({"agent": agent, "session": "s", "kind": "error",
                         "detail": "made up"}, **extra)
        for body in (step("demo"), step("claude"), step("bob"), step("Alice"),
                     step(["alice"]), {"session": "s"},
                     {"events": [step("alice"), step("demo")]}):
            self.assertEqual(self.call("alice", "/api/hub/trace", body)[0], 403, body)
        # a refused batch records nothing, not even its honest half
        self.assertEqual(self.server.hub.trace.events(), [])
        self.assertEqual(self.call("alice", "/api/hub/trace", step("alice"))[0], 200)
        self.assertEqual(self.call("root", "/api/hub/trace", step("demo"))[0], 200)
        self.assertEqual([e["agent"] for e in self.server.hub.trace.events()], ["alice", "demo"])

    def test_a_member_named_like_an_agent_cannot_report(self):
        users = self.server.users
        users.add("bot", "worker", "scout")
        self.assertIn("claude", self.server.store.config()["agents"])
        self.assertIn("demo", self.server.hub.config.agents())
        for name in ("claude", "Claude", "demo", "scout"):
            key = "member " + name
            self.tokens[key] = users.add(name, "member")
            status, reply = self.call(key, "/api/hub/trace",
                                      {"agent": name, "session": "s", "detail": "made up"})
            self.assertEqual(status, 403, name)
            self.assertIn("agent's name", reply["error"])
        self.assertEqual(self.server.hub.trace.events(), [])

    def test_report_helper_drops_an_event_refused_for_its_name(self):
        base = "http://127.0.0.1:%d" % self.server.server_address[1]
        event = {"agent": "claude", "session": "s", "kind": "note", "detail": "d", "id": "e1"}
        with tempfile.TemporaryDirectory() as folder:
            spool = os.path.join(folder, "spool.jsonl")
            with contextlib.redirect_stderr(io.StringIO()) as said:
                report.deliver(event, base, self.tokens["alice"], spool)
            self.assertIn("report refused", said.getvalue())
            self.assertFalse(os.path.exists(spool))
            # other refusals can be put right, so the event is still kept
            report.deliver(event, base, "wrong token", spool)
            self.assertTrue(os.path.exists(spool))
        self.assertEqual(self.server.hub.trace.events(), [])

    def test_actions_are_audited_without_their_text(self):
        self.call("alice", "/api/hub/chat", {"agent": "demo", "text": "do not log this"})
        trail = self.call("root", "/api/audit/trail")[1]
        row = next(r for r in trail["rows"] if r["action"] == "hub.chat")
        self.assertEqual(row["by"], "alice")
        self.assertTrue(trail["intact"])
        self.assertNotIn("do not log this", json.dumps(trail))


if __name__ == "__main__":
    unittest.main()
