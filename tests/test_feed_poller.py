import os
import tempfile
import unittest

import test_app  # also puts the repo root on sys.path; imported as a module so its tests run once

from abos.feed_poller import FeedPoller, http_fetch

N = [{"seq": s, "action": "note"} for s in (3, 5, 8)]


class PollerTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.p = os.path.join(self.d.name, "s.json")
        self.seen, self.calls = [], []

    def tearDown(self):
        self.d.cleanup()

    def fetch(self, after):
        self.calls.append(after)
        return {"notices": [n for n in N if n["seq"] > after] + N[:1]}  # also replays seq 3

    def record(self, n):
        self.seen.append(n["seq"])

    def make(self, handler=None):
        return FeedPoller(self.p, self.fetch, handler or self.record)

    def test_handles_in_order_and_skips_replays(self):
        pl = self.make()
        self.assertEqual(pl.poll(), {"status": "ok", "handled": 3})
        self.assertEqual(self.seen, [3, 5, 8])
        self.assertEqual(pl.poll()["handled"], 0)
        self.assertEqual(self.seen, [3, 5, 8])

    def test_last_seq_persists_across_restart(self):
        self.make().poll()
        pl = self.make()
        self.assertEqual(pl.last_seq, 8)
        pl.poll()
        self.assertEqual(self.calls[-1], 8)
        self.assertEqual(self.seen, [3, 5, 8])

    def test_handler_exception_holds_and_does_not_retry(self):
        def h(n):
            self.seen.append(n["seq"])
            if n["seq"] == 5:
                raise RuntimeError("timeout after send")
        pl = self.make(h)
        r = pl.poll()
        self.assertEqual((r["status"], r["handled"], pl.last_seq), ("held", 1, 3))
        for _ in range(3):
            self.assertEqual(pl.poll()["status"], "held")
        self.assertEqual(self.seen, [3, 5])             # 5 ran once, 8 never ran
        self.assertEqual(len(self.calls), 1)            # no refetch while held
        self.assertEqual(self.make(h).hold["seq"], 5)   # hold survives restart

    def test_unknown_return_holds(self):
        pl = self.make(lambda n: "unknown")
        self.assertEqual(pl.poll()["status"], "held")
        self.assertEqual(pl.last_seq, 0)

    def test_release_skip_marks_done(self):
        pl = self.make(lambda n: "unknown")
        pl.poll()
        pl.release(skip=True)
        self.assertEqual((pl.last_seq, pl.hold), (3, None))
        pl.handler = self.record
        pl.poll()
        self.assertEqual(self.seen, [5, 8])

    def test_release_without_skip_reprocesses_held_seq(self):
        pl = self.make(lambda n: "unknown")
        pl.poll()
        pl.release()
        pl.handler = self.record
        pl.poll()
        self.assertEqual(self.seen, [3, 5, 8])

    def test_fetch_failure_does_not_touch_state(self):
        def bad(after):
            raise OSError("down")
        pl = FeedPoller(self.p, bad, lambda n: None)
        self.assertEqual(pl.poll()["status"], "fetch_failed")
        self.assertEqual((pl.last_seq, pl.hold), (0, None))


class PollerHttpTest(unittest.TestCase):
    """http_fetch against the real /api/orchestrator route (throwaway server, temp dir)."""
    setUp = test_app.AppTest.setUp
    tearDown = test_app.AppTest.tearDown
    call = test_app.AppTest.call
    enable = test_app.AppTest.enable

    def test_command_notice_reaches_handler_once(self):
        self.enable("claude")
        self.call("/api/tasks", {"title": "Write report", "agent": "claude"})
        preview = self.call("/api/command", {"text": "abort write report"})[1]
        self.call("/api/command", {"text": "abort write report", "confirm": True,
                                   "task_id": preview["task"]["id"]})
        state = os.path.join(self.dir, "poller.json")
        seen = []

        def make():
            return FeedPoller(state, lambda after: http_fetch(self.base + "/", after), seen.append)

        self.assertEqual(make().poll(), {"status": "ok", "handled": 1})
        self.assertEqual(make().poll(), {"status": "ok", "handled": 0})
        self.assertEqual([n["action"] for n in seen], ["abort"])


if __name__ == "__main__":
    unittest.main()
