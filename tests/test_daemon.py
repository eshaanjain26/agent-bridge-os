import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from abos import daemon  # noqa: E402
from abos.store import Store  # noqa: E402

PORT = 8769  # only names the record file; these tests never bind it


class StopTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.store = Store(self.dir)
        self.record = self.store.path("server-%d.pid" % PORT)

    def sleeper(self, setup=""):
        code = "import signal,time\n%s\nprint('ready', flush=True)\ntime.sleep(60)" % setup
        child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE)
        self.addCleanup(child.stdout.close)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        child.stdout.readline()
        return child

    def write(self, text):
        with open(self.record, "w", encoding="utf-8") as handle:
            handle.write(text)

    def test_no_record_stops_nothing(self):
        with mock.patch("os.kill") as kill:
            self.assertFalse(daemon.stop(self.store, PORT)[0])
        kill.assert_not_called()

    def test_stops_only_the_tracked_process(self):
        tracked, other = self.sleeper(), self.sleeper()
        daemon.track(self.store, PORT, tracked.pid)
        self.assertTrue(daemon.stop(self.store, PORT)[0])
        self.assertIsNotNone(tracked.wait(timeout=5))
        self.assertIsNone(other.poll())
        self.assertFalse(os.path.exists(self.record))

    def test_reused_pid_is_left_alone(self):
        other = self.sleeper()
        self.write(json.dumps({"pid": other.pid, "identity": "an older process"}))
        self.assertFalse(daemon.stop(self.store, PORT)[0])
        self.assertIsNone(other.poll())
        self.assertFalse(os.path.exists(self.record))

    def test_exited_process_clears_the_record(self):
        child = self.sleeper()
        daemon.track(self.store, PORT, child.pid)
        child.kill()
        child.wait()
        with mock.patch("os.kill") as kill:
            self.assertTrue(daemon.stop(self.store, PORT)[0])
        kill.assert_not_called()
        self.assertFalse(os.path.exists(self.record))

    def test_bad_records_never_signal(self):
        bad = ["not json", "[]", "{}"] + [
            json.dumps({"pid": pid, "identity": "x"}) for pid in (0, 1, -1, "123", True, None)]
        for text in bad:
            self.write(text)
            with mock.patch("os.kill") as kill:
                self.assertFalse(daemon.stop(self.store, PORT)[0], text)
            kill.assert_not_called()

    def test_no_force_kill_when_sigterm_is_ignored(self):
        child = self.sleeper("signal.signal(signal.SIGTERM, signal.SIG_IGN)")
        daemon.track(self.store, PORT, child.pid)
        self.assertFalse(daemon.stop(self.store, PORT, timeout=0.5)[0])
        self.assertIsNone(child.poll())
        self.assertTrue(os.path.exists(self.record))

    def test_daemon_then_stop_from_the_command_line(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = dict(os.environ, ABOS_DATA_DIR=self.dir)

        def server(flag):
            return subprocess.run(
                [sys.executable, os.path.join(ROOT, "server.py"), flag, "--port", str(port)],
                env=env, capture_output=True, text=True, timeout=30)

        self.addCleanup(server, "--stop")
        started = server("--daemon")
        self.assertEqual(started.returncode, 0, started.stderr)
        stopped = server("--stop")
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        self.assertIn("Stopped server pid", stopped.stdout)
        with socket.socket() as sock:
            self.assertNotEqual(sock.connect_ex(("127.0.0.1", port)), 0)
        self.assertEqual(server("--stop").returncode, 1)


if __name__ == "__main__":
    unittest.main()
