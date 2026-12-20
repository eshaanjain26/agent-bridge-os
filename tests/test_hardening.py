"""Security headers, input validation, config validation, regressions and repo hygiene."""
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_app  # noqa: E402
from abos import providers, server, validate, views  # noqa: E402

JS_DIR = os.path.join(ROOT, "static", "js")


class Base(unittest.TestCase):
    """Borrow the server fixture and helpers without re-running AppTest's tests."""
    setUp = test_app.AppTest.setUp
    tearDown = test_app.AppTest.tearDown
    call = test_app.AppTest.call
    enable = test_app.AppTest.enable

    def raw(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        reply = conn.getresponse()
        result = reply.status, {k.lower(): v for k, v in reply.getheaders()}, reply.read()
        conn.close()
        return result


class HeaderTest(Base):
    def test_security_headers_on_every_kind_of_reply(self):
        for method, path, status in (("GET", "/", 200), ("GET", "/js/app.js", 200),
                                     ("GET", "/api/health", 200), ("GET", "/nope", 404),
                                     ("PUT", "/api/tasks", 501)):
            got, headers, _ = self.raw(method, path)
            self.assertEqual(got, status, path)
            for name, value in server.SECURITY_HEADERS:
                self.assertEqual(headers.get(name.lower()), value, "%s %s %s" % (method, path, name))
            self.assertNotIn("Python", headers.get("server", ""))
            self.assertNotIn("access-control-allow-origin", headers)

    def test_content_types(self):
        self.assertTrue(self.raw("GET", "/js/core.js")[1]["content-type"].startswith("text/javascript"))
        self.assertTrue(self.raw("GET", "/favicon.svg")[1]["content-type"].startswith("image/svg+xml"))


class InputTest(Base):
    def post(self, data, extra=None):
        headers = {"X-ABOS": "1", "Content-Type": "application/json"}
        headers.update(extra or {})
        return self.raw("POST", "/api/tasks", data, headers)[0]

    def test_bad_bodies(self):
        self.assertEqual(self.post("{}", {"Content-Type": "text/plain"}), 415)
        self.assertEqual(self.post("{nope"), 400)
        self.assertEqual(self.post("[1]"), 400)
        self.assertEqual(self.raw("POST", "/api/tasks", None, {
            "X-ABOS": "1", "Content-Type": "application/json",
            "Content-Length": str(server.MAX_BODY + 1)})[0], 413)

    def test_wrong_types_are_rejected_not_500(self):
        for body in ({"title": "t", "agent": []}, {"title": "t", "agent": {}},
                     {"title": "t", "agent": "claude", "fallbacks": [{}]},
                     {"title": "", "agent": "claude"}):
            self.assertEqual(self.call("/api/tasks", body)[0], 409, body)
        self.assertEqual(self.call("/api/claim", {"agent": ["x"]})[0], 409)
        self.assertEqual(self.call("/api/agents/claude", {"fallbacks": [[1]]})[0], 400)
        self.assertEqual(self.call("/api/agents/claude", {"fallbacks": ["claude"]})[0], 400)
        self.assertEqual(self.call("/api/agents/claude", {"fallbacks": ["codex", "codex"]})[0], 400)

    def test_settings_and_tasks_share_limit_bounds(self):
        for name, (_, low, high) in validate.LIMITS.items():
            for bad in (low - 1, high + 1, True, "5"):
                status = self.call("/api/agents/claude", {"limits": {name: bad}})[0]
                self.assertEqual(status, 400, (name, bad))
            self.assertEqual(self.call("/api/agents/claude", {"limits": {name: high}})[0], 200)
        # anything the settings API accepts must still allow a task to be created
        self.assertEqual(self.call("/api/tasks", {"title": "t", "agent": "claude"})[0], 201)

    def test_rejected_update_changes_nothing(self):
        before = self.call("/api/config")[1]
        self.call("/api/agents/claude", {"enabled": True, "limits": {"max_attempts": 999}})
        self.assertEqual(self.call("/api/config")[1], before)


class ConfigTest(Base):
    def write_config(self, text):
        with open(os.path.join(self.dir, "config.json"), "w") as handle:
            handle.write(text)

    def test_example_config_is_valid(self):
        with open(os.path.join(ROOT, "config.example.json")) as handle:
            self.assertEqual(validate.clean_config(json.load(handle))[1], [])

    def test_bad_values_fall_back_and_are_reported(self):
        config, problems = validate.clean_config({"agents": {
            "claude": {"enabled": "yes", "fallbacks": ["nobody"], "limits": {"max_attempts": 0}},
            "ghost": {}, "codex": 5}, "bridge_jobs_dir": 7})
        self.assertEqual(config["agents"]["claude"],
                         {"enabled": False, "model": "", "fallbacks": [],
                          "limits": {name: rule[0] for name, rule in validate.LIMITS.items()}})
        self.assertEqual((config["bridge_jobs_dir"], len(problems)), ("", 6), problems)

    def test_broken_file_degrades_health_and_is_backed_up_on_save(self):
        self.write_config("{broken")
        health = self.call("/api/health")[1]
        self.assertEqual(health["status"], "degraded")
        self.assertIn("not valid JSON", health["config_problems"][0])
        self.enable("claude")
        with open(os.path.join(self.dir, "config.json.bak")) as handle:
            self.assertEqual(handle.read(), "{broken")
        self.assertEqual(self.call("/api/health")[1]["config_problems"], [])

    def test_check_flag(self):
        env = dict(os.environ, ABOS_DATA_DIR=self.dir)
        run = lambda: subprocess.run([sys.executable, "-B", os.path.join(ROOT, "server.py"), "--check"],
                                     env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(run().returncode, 0)
        self.write_config("[]")
        self.assertEqual(run().returncode, 1)


class RegressionTest(Base):
    def test_demo_does_not_expire_a_real_lease(self):
        self.enable("grok")
        self.call("/api/tasks", {"title": "real", "agent": "grok", "lease_seconds": 20})
        leased = self.call("/api/claim", {"agent": "grok"})[1]["task"]
        self.call("/api/demo", {})
        task = self.call("/api/tasks/" + leased["id"])[1]
        self.assertEqual((task["status"], task["attempts"]), ("leased", 1))

    def test_key_age_and_rotation_reminder(self):
        self.call("/api/agents/claude/key", {"key": test_app.DUMMY})
        row = lambda: next(a for a in self.call("/api/agents")[1] if a["id"] == "claude")
        self.assertEqual((row()["key_age_days"], row()["key_rotate_due"]), (0, False))
        path = os.path.join(self.dir, "secrets.json")
        with open(path) as handle:
            data = json.load(handle)
        data["claude"]["updated"] = time.time() - (views.ROTATE_AFTER_DAYS + 1) * 86400
        with open(path, "w") as handle:
            json.dump(data, handle)
        self.assertTrue(row()["key_rotate_due"])


class FrontendTest(unittest.TestCase):
    def sources(self):
        for name in sorted(os.listdir(JS_DIR)):
            with open(os.path.join(JS_DIR, name), encoding="utf-8") as handle:
                yield name, handle.read()

    def test_every_module_and_import_is_served(self):
        for name, text in self.sources():
            self.assertIn("/js/" + name, server.FILES)
            for target in re.findall(r"from '\./([\w.]+)'", text):
                self.assertIn("/js/" + target, server.FILES, name)

    def test_csp_safe_and_no_html_injection(self):
        for name, text in self.sources():
            for banned in ("innerHTML", "insertAdjacentHTML", "eval(", "style:", ".style ="):
                self.assertNotIn(banned, text, name)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_modules_parse(self):
        for name, text in self.sources():
            run = subprocess.run(["node", "--input-type=module", "--check"], input=text,
                                 capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, name + "\n" + run.stderr)


class HygieneTest(unittest.TestCase):
    KEY = re.compile(r"(sk-[A-Za-z0-9_-]{20,}|AIza[0-9A-Za-z_-]{35}|xai-[A-Za-z0-9]{20,}|"
                     r"gh[pousr]_[A-Za-z0-9]{30,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)")

    def test_no_keys_in_publishable_files(self):
        skip = {".git", "data", "__pycache__"}
        for folder, dirs, files in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in skip]
            for name in files:
                with open(os.path.join(folder, name), "rb") as handle:
                    text = handle.read().decode("utf-8", "ignore")
                self.assertIsNone(self.KEY.search(text), name)

    def test_local_data_is_ignored(self):
        with open(os.path.join(ROOT, ".gitignore")) as handle:
            ignored = handle.read().split()
        for entry in ("data/", "secrets.json", ".env", "*.log", "CURRENT-SETUP.md"):
            self.assertIn(entry, ignored)


if __name__ == "__main__":
    unittest.main()
