import contextlib
import io
import json
import os
import sqlite3
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import test_app  # noqa: E402
from abos import __main__ as cli  # noqa: E402

SCHEMA = ("CREATE TABLE jobs(id TEXT, agent TEXT, status TEXT, error TEXT, payload TEXT,"
          " started_at REAL, finished_at REAL)")


class Base(unittest.TestCase):
    setUp = test_app.AppTest.setUp
    tearDown = test_app.AppTest.tearDown
    call = test_app.AppTest.call
    enable = test_app.AppTest.enable


class LeaderboardRouteTest(Base):
    def get(self, path):
        with mock.patch.dict(os.environ, {"ABOS_QUEUE_DB": path}):
            return self.call("/api/leaderboard")

    def database(self, *rows):
        path = os.path.join(self.dir, "q #1.sqlite3")
        con = sqlite3.connect(path)
        con.execute(SCHEMA)
        con.executemany("INSERT INTO jobs VALUES (?,?,?,?,?,?,?)", rows)
        con.commit()
        con.close()
        return path

    def test_off_when_unset(self):
        self.assertEqual(self.get(""), (200, {"configured": False, "error": "", "agents": {}}))

    def test_metrics_and_no_job_text(self):
        path = self.database(("1", "claude", "ok", None, "private", 10, 14),
                             ("2", "claude", "dead_letter", "timeout after 5s", "private", 1, 2))
        status, data = self.get(path)
        self.assertEqual((status, data["configured"], data["error"]), (200, True, ""))
        claude = data["agents"]["claude"]
        self.assertEqual([claude[k]["value"] for k in ("assigned", "completed", "timed_out",
                                                       "avg_duration_s", "blocked")],
                         [2, 1, 1, 4, None])
        self.assertNotIn("private", json.dumps(data))
        self.assertNotIn("timeout after", json.dumps(data))

    def test_missing_file_is_reported_and_not_created(self):
        path = os.path.join(self.dir, "absent.sqlite3")
        status, data = self.get(path)
        self.assertEqual((status, data["agents"]), (200, {}))
        self.assertTrue(data["error"])
        self.assertFalse(os.path.exists(path))

    def test_wrong_schema_is_reported(self):
        path = os.path.join(self.dir, "other.sqlite3")
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE t(a)")
        con.close()
        self.assertIn("found 0", self.get(path)[1]["error"])

    def test_page_is_served(self):
        self.assertEqual(self.call("/leaderboard")[0], 200)
        self.assertEqual(self.call("/js/leaderboard.js")[0], 200)


class PollCommandTest(Base):
    def run_poll(self, url=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["--data", self.dir, "poll", "--url", url or self.base])
        notices = [json.loads(line) for line in out.getvalue().splitlines()]
        return code, notices, json.loads(err.getvalue())

    def test_notice_is_printed_once(self):
        self.enable("claude")
        self.call("/api/tasks", {"title": "Write report", "agent": "claude"})
        preview = self.call("/api/command", {"text": "abort write report"})[1]
        self.call("/api/command", {"text": "abort write report", "confirm": True,
                                   "task_id": preview["task"]["id"]})
        code, notices, result = self.run_poll()
        self.assertEqual((code, [n["action"] for n in notices], result["handled"]), (0, ["abort"], 1))
        self.assertEqual(self.run_poll()[1], [])

    def test_unreachable_server_exits_1(self):
        code, notices, result = self.run_poll("http://127.0.0.1:1")
        self.assertEqual((code, notices, result["status"]), (1, [], "fetch_failed"))


if __name__ == "__main__":
    unittest.main()
