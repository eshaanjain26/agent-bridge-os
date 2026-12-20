import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from abos import providers, server  # noqa: E402

DUMMY = "dummy-test-key-000000000000ABCD"
DUMMY2 = "dummy-test-key-111111111111WXYZ"


class AppTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.server = server.make_server(0, self.dir)
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.dir)

    def call(self, path, body=None, headers=None):
        data = None if body is None else json.dumps(body).encode()
        if headers is None:
            headers = {} if body is None else {"Content-Type": "application/json", "X-ABOS": "1"}
        request = urllib.request.Request(self.base + path, data=data, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=5) as reply:
                status, raw, kind = reply.status, reply.read(), reply.headers["Content-Type"]
        except urllib.error.HTTPError as error:
            status, raw, kind = error.code, error.read(), error.headers["Content-Type"]
        text = raw.decode()
        return status, json.loads(text) if kind.startswith("application/json") else text

    def enable(self, *agents):
        for agent in agents:
            self.assertEqual(self.call("/api/agents/" + agent, {"enabled": True})[0], 200)

    def test_pages_and_read_apis(self):
        for path in list(server.PAGES) + list(server.FILES) + ["/api/health", "/api/agents",
                                          "/api/tasks", "/api/metrics", "/api/mesh", "/api/audit",
                                          "/api/config", "/api/diagrams", "/api/external"]:
            self.assertEqual(self.call(path)[0], 200, path)
        self.assertEqual(len(self.call("/api/diagrams")[1]), 7)
        self.assertEqual(self.call("/../abos/store.py")[0], 404)

    def test_request_guards(self):
        self.assertEqual(self.call("/api/demo", {}, {"Content-Type": "application/json"})[0], 403)
        self.assertEqual(self.call("/api/health", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.call("/api/health", headers={"Origin": "http://evil.example"})[0], 403)

    def test_config_and_key_roundtrip_then_delete(self):
        self.call("/api/agents/claude", {"enabled": True, "model": "m1", "fallbacks": ["codex"],
                                         "limits": {"max_concurrent": 2}})
        cfg = self.call("/api/config")[1]["agents"]["claude"]
        self.assertEqual((cfg["model"], cfg["fallbacks"], cfg["limits"]["max_concurrent"]),
                         ("m1", ["codex"], 2))
        status, saved = self.call("/api/agents/claude/key", {"key": DUMMY})
        self.assertEqual((status, saved["saved"], saved["check"]), (200, True, "untested"))
        secrets = os.path.join(self.dir, "secrets.json")
        self.assertEqual(stat.S_IMODE(os.stat(secrets).st_mode), 0o600)
        for path in ("/api/agents", "/api/config", "/api/audit", "/api/health"):
            self.assertNotIn(DUMMY, json.dumps(self.call(path)[1]), path)
        self.assertEqual(self.call("/api/agents/claude/key", {"key": DUMMY2})[0], 409)
        self.call("/api/agents/claude/key/delete", {})
        with open(secrets) as handle:
            self.assertNotIn(DUMMY, handle.read())
        self.assertFalse(self.server.store.secrets())

    def test_rotation_tests_before_replacing(self):
        self.call("/api/agents/codex/key", {"key": DUMMY})
        stored = lambda: self.server.store.secrets()["codex"]["key"]
        for result in ("invalid", "unreachable"):
            with mock.patch.object(providers, "live_check", return_value=(result, "no", {})):
                self.assertFalse(self.call("/api/agents/codex/key/rotate", {"key": DUMMY2})[1]["saved"])
            self.assertEqual(stored(), DUMMY)
        with mock.patch.object(providers, "live_check", return_value=("valid", "ok", {})):
            self.assertTrue(self.call("/api/agents/codex/key/rotate", {"key": DUMMY2})[1]["saved"])
        self.assertEqual(stored(), DUMMY2)
        self.assertEqual(self.call("/api/agents/codex/key/rotate", {"key": "bad key\n1234"})[0], 400)

    def test_health_aggregation(self):
        with mock.patch.object(providers, "detect_cli", return_value=""):
            self.assertEqual(self.call("/api/health")[1]["status"], "ok")
            self.enable("claude", "gemini")
            health = self.call("/api/health")[1]
            self.assertEqual(health["status"], "degraded")
            self.assertEqual(health["agents"]["not_ready"], ["claude", "gemini"])
            self.call("/api/agents/claude/key", {"key": DUMMY})
            self.call("/api/agents/gemini/key", {"key": DUMMY2})
            health = self.call("/api/health")[1]
            self.assertEqual((health["status"], health["agents"]["ready"]), ("ok", 2))

    def test_lifecycle_failover_and_usage(self):
        self.enable("codex", "claude")
        _, task = self.call("/api/tasks", {"title": "t", "agent": "codex", "fallbacks": ["claude"],
                                           "lease_seconds": 1})
        first = self.call("/api/claim", {"agent": "codex"})[1]["task"]
        self.assertNotIn("id", self.call("/api/tasks/" + task["id"])[1]["lease"])
        time.sleep(1.1)
        late = self.call("/api/tasks/%s/complete" % task["id"], {"lease_id": first["lease"]["id"]})
        self.assertEqual(late[0], 409)
        second = self.call("/api/claim", {"agent": "claude"})[1]["task"]
        _, done = self.call("/api/tasks/%s/complete" % task["id"], {
            "lease_id": second["lease"]["id"], "usage": {"input_tokens": 10, "output_tokens": 5}})
        self.assertEqual(done["status"], "done")
        self.assertEqual([e["kind"] for e in done["events"]],
                         ["created", "leased", "timeout", "failover", "leased", "completed"])
        metrics = self.call("/api/metrics")[1]
        self.assertEqual(metrics["usage"]["measured"], {"tasks": 1, "tokens": 15})
        self.assertEqual(metrics["split"][0]["reported"], 1)
        self.assertEqual(metrics["events"]["timeout"], 1)

    def test_attempt_limit_and_claim_limits(self):
        self.assertEqual(self.call("/api/claim", {"agent": "grok"})[0], 409)  # disabled
        self.enable("grok")
        self.call("/api/tasks", {"title": "a", "agent": "grok", "max_attempts": 1})
        self.call("/api/tasks", {"title": "b", "agent": "grok"})
        leased = self.call("/api/claim", {"agent": "grok"})[1]["task"]
        self.assertEqual(self.call("/api/claim", {"agent": "grok"})[0], 409)  # concurrency
        _, failed = self.call("/api/tasks/%s/fail" % leased["id"],
                              {"lease_id": leased["lease"]["id"], "error": "boom"})
        self.assertEqual(failed["status"], "failed")
        self.call("/api/agents/grok", {"limits": {"daily_token_budget": 1}})
        second = self.call("/api/claim", {"agent": "grok"})[1]["task"]
        self.call("/api/tasks/%s/complete" % second["id"], {
            "lease_id": second["lease"]["id"], "usage": {"input_chars": 40}})
        self.assertEqual(self.call("/api/claim", {"agent": "grok"})[0], 409)  # budget

    def test_demo_is_excluded_and_clearable(self):
        _, task = self.call("/api/demo", {})
        self.assertEqual((task["status"], task["agent"], task["demo"]), ("done", "claude", True))
        self.assertEqual(self.call("/api/metrics")[1]["usage"]["estimate"]["tasks"], 0)
        self.assertEqual(len(self.call("/api/mesh")[1]["failovers"]), 1)
        self.call("/api/demo/clear", {})
        self.assertEqual(self.call("/api/tasks")[1], [])

    def test_external_view_reads_metadata_only(self):
        jobs = os.path.join(self.dir, "jobs")
        os.mkdir(jobs)
        with open(os.path.join(jobs, "a.json"), "w") as handle:
            json.dump({"id": "j1", "agent": "claude", "status": "done", "instruction": "PRIVATE"}, handle)
        self.call("/api/settings", {"bridge_jobs_dir": jobs})
        result = self.call("/api/external")[1]
        self.assertEqual(result["jobs"][0]["id"], "j1")
        self.assertNotIn("PRIVATE", json.dumps(result))

    def test_audit_tamper_detected(self):
        self.enable("claude")
        self.enable("codex")
        self.assertTrue(self.server.store.audit_intact())
        path = os.path.join(self.dir, "audit.jsonl")
        with open(path) as handle:
            text = handle.read()
        with open(path, "w") as handle:
            handle.write(text.replace("claude", "gemini", 1))
        self.assertFalse(self.server.store.audit_intact())

    def test_readme_matches_diagram_files(self):
        with open(os.path.join(ROOT, "README.md")) as handle:
            readme = handle.read()
        for item in server.diagrams():
            self.assertIn("```mermaid\n" + item["source"] + "```", readme, item["title"])


if __name__ == "__main__":
    unittest.main()
