"""Console tests against temporary databases. Nothing here touches the live queue."""
import importlib.util
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from console import data
from console.server import Config, make_server

TOKEN = "t" * 32
BRIDGE_DIR = Path.home() / "agent-bridge"
ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")
SCHEMA = """
CREATE TABLE jobs(id TEXT PRIMARY KEY, agent TEXT, lane TEXT, kind TEXT, instruction TEXT,
 payload_json TEXT, status TEXT, priority INTEGER DEFAULT 0, attempts INTEGER DEFAULT 0,
 max_attempts INTEGER DEFAULT 1, parent_id TEXT, chunk_index INTEGER, chunk_count INTEGER,
 idempotency_key TEXT UNIQUE, created_at REAL, updated_at REAL, available_at REAL,
 lease_owner TEXT, lease_expires REAL, heartbeat_at REAL, started_at REAL, finished_at REAL,
 result_json TEXT, error TEXT);
CREATE TABLE events(id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, event TEXT, detail TEXT, ts REAL);
"""


def serve(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_address[1]}"


def call(url, body=None, headers=None):
    req = urllib.request.Request(url, headers=headers or {},
                                 data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(req, timeout=10) as res:
            return res.status, res.read().decode(), res.headers
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode(), exc.headers


AUTH = {"Authorization": "Bearer " + TOKEN}
POST = dict(AUTH, **{"Content-Type": "application/json", "X-Bridge-Console": "1"})


class FakeBridge(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, body):
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self._send({"agents": {"claude": {"configured": True, "binary_found": True}}})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append((self.path, body, self.headers["Authorization"]))
        self._send({"id": "new-job", "status": "queued", "outcome": "cancelled"})


class ConsoleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        db = sqlite3.connect(self.tmp / "q.sqlite3")
        db.executescript(SCHEMA)
        now = time.time()
        safe = {"retryable": True, "side_effect_free": True, "api_key": "hunter2"}
        rows = [("dead-safe", "research", "dead_letter", safe, None, now),
                ("dead-send", "email", "dead_letter", safe, None, now),
                ("dead-unmarked", "research", "dead_letter", {}, None, now),
                ("live", "dev", "queued", {}, None, now),
                ("parent", "dev", "waiting", {}, 2, now - 7200)]
        for jid, kind, status, payload, chunks, created in rows:
            db.execute("INSERT INTO jobs(id,agent,lane,kind,instruction,payload_json,status,chunk_count,"
                       "created_at,updated_at,finished_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (jid, "claude", "claude", kind, "do 100% <b>x</b>", json.dumps(payload), status,
                        chunks, created, created, created if status == "dead_letter" else None))
        db.commit()
        db.close()
        self.bridge = ThreadingHTTPServer(("127.0.0.1", 0), FakeBridge)
        self.bridge.calls = []
        self.url = self.start({})
        self.addCleanup(self.stop, self.bridge)

    def start(self, extra):
        if not getattr(self, "bridge_url", None):
            self.bridge_url = serve(self.bridge)
        env = dict({"BRIDGE_CONSOLE_TOKEN": TOKEN, "BRIDGE_CONSOLE_DB": str(self.tmp / "q.sqlite3"),
                    "BRIDGE_CONSOLE_BRIDGE_URL": self.bridge_url, "AGENT_BRIDGE_API_KEY": "k" * 32,
                    "BRIDGE_CONSOLE_PORT": "0", "BRIDGE_CONSOLE_AUDIT": str(self.tmp / "audit.jsonl")}, **extra)
        server = make_server(Config(env))
        self.addCleanup(self.stop, server)
        return serve(server)

    @staticmethod
    def stop(server):
        server.shutdown()
        server.server_close()

    def get(self, path):
        status, body, _ = call(self.url + path, headers=AUTH)
        return status, json.loads(body)

    def post(self, path, headers=POST, url=None):
        status, body, _ = call((url or self.url) + path, {}, headers)
        return status, json.loads(body)

    def test_connection_burst_is_queued(self):
        # Not serving yet, so every connection has to wait in the listen backlog.
        server = make_server(Config({"BRIDGE_CONSOLE_PORT": "0"}))
        self.addCleanup(server.server_close)
        for _ in range(40):
            client = socket.create_connection(server.server_address, timeout=2)
            self.addCleanup(client.close)

    def test_auth_required(self):
        for path in ("/api/overview", "/api/jobs", "/api/jobs/live", "/api/agents", "/metrics"):
            self.assertEqual(call(self.url + path)[0], 401, path)
        self.assertEqual(self.post("/api/jobs/live/cancel",
                                   {"Content-Type": "application/json", "X-Bridge-Console": "1"})[0], 401)
        self.assertEqual(self.bridge.calls, [])

    def test_login_session_logout(self):
        headers = {"Content-Type": "application/json", "X-Bridge-Console": "1"}
        self.assertEqual(call(self.url + "/api/login", {"token": "no"}, headers)[0], 401)
        status, _, reply = call(self.url + "/api/login", {"token": TOKEN}, headers)
        self.assertEqual(status, 200)
        cookie = reply["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        session = {"Cookie": cookie.split(";")[0]}
        self.assertEqual(call(self.url + "/api/jobs", headers=session)[0], 200)
        call(self.url + "/api/logout", {}, dict(headers, **session))
        self.assertEqual(call(self.url + "/api/jobs", headers=session)[0], 401)

    def test_login_rate_limit(self):
        headers = {"Content-Type": "application/json", "X-Bridge-Console": "1"}
        url = self.url + "/api/login"
        codes = [call(url, {"token": "bad"}, headers)[0] for _ in range(11)]
        self.assertEqual(codes, [401] * 10 + [429])
        status, _, reply = call(url, {"token": TOKEN}, headers)
        self.assertEqual(status, 200)
        session = {"Cookie": reply["Set-Cookie"].split(";")[0]}
        self.assertEqual(call(self.url + "/api/jobs", headers=session)[0], 200)
        self.assertEqual(call(url, {"token": "bad"}, headers)[0], 429)

    def test_bearer_rate_limit(self):
        url, bad = self.url + "/api/jobs", {"Authorization": "Bearer bad"}
        with mock.patch("console.server.time.time", return_value=1000.0) as clock:
            self.assertEqual([call(url, headers=bad)[0] for _ in range(11)], [401] * 10 + [429])
            self.assertEqual(call(url, headers=AUTH)[0], 200)
            self.assertEqual(self.post("/api/jobs/live/cancel")[0], 200)
            self.assertEqual(len(self.bridge.calls), 1)
            self.assertEqual(call(url, headers=bad)[0], 429)  # success does not reset the count
            clock.return_value = 1061.0
            self.assertEqual(call(url, headers=bad)[0], 401)

    def test_limits_are_counted_separately(self):
        headers = {"Content-Type": "application/json", "X-Bridge-Console": "1"}
        for _ in range(11):
            call(self.url + "/api/jobs", headers={"Authorization": "Bearer bad"})
        self.assertEqual(call(self.url + "/api/login", {"token": "bad"}, headers)[0], 401)

    def test_csrf_and_host_checks(self):
        self.assertEqual(call(self.url + "/api/jobs/live/cancel", {}, AUTH)[0], 403)
        self.assertEqual(call(self.url + "/healthz", headers={"Host": "evil.example"})[0], 421)
        self.assertEqual(self.bridge.calls, [])

    def test_views(self):
        overview = self.get("/api/overview")[1]
        self.assertEqual(overview["counts"]["dead_letter"], 3)
        self.assertEqual(overview["queue_depth"], 2)
        self.assertEqual(overview["stale_parents"], 1)
        self.assertTrue(overview["bridge"]["up"])
        self.assertEqual(self.get("/api/jobs?status=active")[1]["total"], 2)
        self.assertEqual(self.get("/api/jobs?q=100%25")[1]["total"], 5)
        self.assertEqual(self.get("/api/jobs?q=1_0")[1]["total"], 0)
        self.assertEqual(self.get("/api/jobs?status=bogus")[0], 400)
        self.assertEqual(self.get("/api/stale-parents")[1]["parents"][0]["id"], "parent")
        self.assertTrue(self.get("/api/agents")[1]["agents"][0]["binary_found"])
        self.assertIn('bridge_jobs{status="queued"} 1', call(self.url + "/metrics", headers=AUTH)[1])

    def test_detail_redacts_secrets(self):
        job = self.get("/api/jobs/dead-safe")[1]
        self.assertEqual(job["payload"]["api_key"], "[redacted]")
        self.assertNotIn("hunter2", json.dumps(job))
        self.assertEqual(data.redact("x sk-" + "a" * 20), "x [redacted]")

    def test_retry_only_safe_jobs(self):
        for jid in ("dead-send", "dead-unmarked", "live", "parent"):
            self.assertEqual(self.post(f"/api/jobs/{jid}/retry")[0], 409, jid)
        self.assertEqual(self.bridge.calls, [])
        self.assertEqual(self.post("/api/jobs/dead-safe/retry")[0], 200)
        path, body, auth = self.bridge.calls[0]
        self.assertEqual(path, "/jobs")
        self.assertEqual(body["payload"]["idempotency_key"], "console-retry:dead-safe")
        self.assertEqual(auth, "Bearer " + "k" * 32)
        # The retry carries both flags forward, plus where it came from.
        self.assertIs(body["payload"]["retryable"], True)
        self.assertIs(body["payload"]["side_effect_free"], True)
        self.assertEqual(body["payload"]["retry_of"], "dead-safe")

    def test_retry_flags_must_both_be_json_true(self):
        job = {"status": "dead_letter", "kind": "research"}
        flags = {"retryable": True, "side_effect_free": True}
        for kind in data.SAFE_RETRY_KINDS:
            self.assertIsNone(data.retry_refusal(dict(job, kind=kind, payload=flags)), kind)
        for payload in (None, {}, [1], "retryable", {"retryable": True}, {"side_effect_free": True},
                        dict(flags, retryable="true"), dict(flags, side_effect_free=1),
                        dict(flags, side_effect_free=False)):
            self.assertIn("not marked", data.retry_refusal(dict(job, payload=payload)), payload)
        for kind in ("email", "apply", "call", "edit", "dev"):
            self.assertIn("side effects", data.retry_refusal(dict(job, kind=kind, payload=flags)), kind)

    def test_readme_retry_example_is_accepted(self):
        readme = (ROOT / "console" / "README.md").read_text(encoding="utf-8")
        task = json.loads(re.search(r"```json\n(.*?)```", readme, re.S).group(1))
        self.assertIsNone(data.retry_refusal(dict(task, status="dead_letter")))

    @unittest.skipUnless(NODE, "node not on this machine")
    def test_js_syntax(self):
        for path in (ROOT / "console" / "static" / "app.js", ROOT / "tests" / "console_smoke.js"):
            done = subprocess.run([NODE, "--check", str(path)], capture_output=True, text=True, timeout=30)
            self.assertEqual(done.returncode, 0, done.stderr)

    @unittest.skipUnless(NODE, "node not on this machine")
    def test_js_render_smoke(self):
        done = subprocess.run([NODE, str(ROOT / "tests" / "console_smoke.js"), self.url, TOKEN,
                               str(ROOT / "console" / "static")], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual([c[0] for c in self.bridge.calls], ["/jobs", "/jobs/live/cancel", "/jobs/live/cancel"])

    def test_cancel_goes_through_bridge_and_is_audited(self):
        self.assertEqual(self.post("/api/jobs/live/cancel")[0], 200)
        self.assertEqual(self.bridge.calls[0][0], "/jobs/live/cancel")
        self.assertIn('"action": "cancel"', (self.tmp / "audit.jsonl").read_text())

    def test_read_only_mode(self):
        url = self.start({"BRIDGE_CONSOLE_READONLY": "1"})
        self.assertEqual(self.post("/api/jobs/live/cancel", url=url)[0], 403)
        self.assertEqual(self.bridge.calls, [])

    def test_status_colours_meet_wcag_aa(self):
        css = (ROOT / "console" / "static" / "style.css").read_text(encoding="utf-8")
        light, dark = css.split("@media (prefers-color-scheme: dark)")

        def luminance(colour):
            parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            r, g, b = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
            return 0.2126 * r + 0.7152 * g + 0.0722 * b

        # White, and the dark page and dialog backgrounds browsers use.
        for block, backgrounds in ((light, ("#ffffff",)), (dark, ("#121212", "#1e1e1e"))):
            for token in ("--ok", "--bad", "--run"):
                colour = re.search(token + r": (#[0-9a-f]{6});", block).group(1)
                for background in backgrounds:
                    low, high = sorted((luminance(colour), luminance(background)))
                    ratio = (high + 0.05) / (low + 0.05)
                    self.assertGreaterEqual(ratio, 4.5, (token, colour, background))

    def test_favicon_is_inline_and_allowed_by_csp(self):
        _, body, headers = call(self.url + "/")
        self.assertIn('<link rel="icon" href="data:image/svg+xml,', body)
        self.assertIn("img-src 'self' data:", headers["Content-Security-Policy"])

    def test_static_files_and_headers(self):
        for path in ("/", "/app.js", "/style.css"):
            status, _, headers = call(self.url + path)
            self.assertEqual(status, 200)
            self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        self.assertEqual(call(self.url + "/../server.py", headers=AUTH)[0], 404)


@unittest.skipUnless((BRIDGE_DIR / "agent_bridge.py").is_file(), "bridge source not on this machine")
class RealBridgeTest(unittest.TestCase):
    """The real bridge handler and queue, under a temporary HOME. No scheduler, so no agent runs."""

    def test_cancel_and_retry_end_to_end(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        env = {"HOME": str(tmp), "AGENT_BRIDGE_API_KEY": "k" * 32, "CLAUDE_AGENT_CMD": "true"}
        with mock.patch.dict(os.environ, env), mock.patch.object(sys, "path", [str(BRIDGE_DIR)] + sys.path):
            spec = importlib.util.spec_from_file_location("bridge_under_test", BRIDGE_DIR / "agent_bridge.py")
            bridge = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(bridge)
        self.assertTrue(bridge.QUEUE.path.startswith(str(tmp)))
        bridge.LOG_PATH = tmp / "log.jsonl"  # the real one sits beside the source
        import bridge_queue
        self.assertEqual(data.SAFE_RETRY_KINDS, bridge_queue.SAFE_RETRY_KINDS)

        queue = bridge.QUEUE
        task = {"agent": "claude", "kind": "research", "instruction": "look",
                "payload": {"retryable": True, "side_effect_free": True}}
        queue.enqueue(dict(task, id="job-a"))
        server = ThreadingHTTPServer(("127.0.0.1", 0), bridge.Handler)
        self.addCleanup(ConsoleTest.stop, server)
        console = make_server(Config({
            "BRIDGE_CONSOLE_TOKEN": TOKEN, "BRIDGE_CONSOLE_DB": queue.path,
            "BRIDGE_CONSOLE_BRIDGE_URL": serve(server), "AGENT_BRIDGE_API_KEY": bridge.API_KEY,
            "BRIDGE_CONSOLE_PORT": "0", "BRIDGE_CONSOLE_AUDIT": str(tmp / "audit.jsonl")}))
        self.addCleanup(ConsoleTest.stop, console)
        url = serve(console)

        status, body, _ = call(url + "/api/jobs/job-a/cancel", {}, POST)
        self.assertEqual((status, json.loads(body)["outcome"]), (200, "cancelled"), body)
        self.assertEqual(queue.get("job-a")["status"], "cancelled")
        status, body, _ = call(url + "/api/jobs/job-a/retry", {}, POST)
        self.assertEqual(status, 202, body)
        new_id = json.loads(body)["id"]
        self.assertEqual(queue.get(new_id)["status"], "queued")
        again = json.loads(call(url + "/api/jobs/job-a/retry", {}, POST)[1])
        self.assertEqual((again["id"], again.get("duplicate")), (new_id, True))
        self.assertEqual(json.loads(call(url + "/api/overview", headers=AUTH)[1])["counts"]["queued"], 1)


if __name__ == "__main__":
    unittest.main()
