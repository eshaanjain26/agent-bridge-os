"""install.sh into a throwaway home, from a local copy of the app. No network."""
import os
import shutil
import socket
import subprocess
import tempfile
import unittest
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(args, env, check=True):
    done = subprocess.run(args, env=env, capture_output=True, text=True, timeout=120)
    if check and done.returncode:
        raise AssertionError("%s: %s%s" % (args, done.stdout, done.stderr))
    return done


@unittest.skipUnless(shutil.which("git") and shutil.which("sh"), "needs git and sh")
class InstallTest(unittest.TestCase):
    def test_install_start_update_stop_uninstall_keeps_data(self):
        temp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, temp, True)
        source = os.path.join(temp, "source")
        # the working files, so uncommitted changes are what gets tested
        shutil.copytree(ROOT, source, ignore=shutil.ignore_patterns(".git", "data", "__pycache__"))
        env = dict(os.environ, HOME=temp, ABOS_HOME=os.path.join(temp, "abos"),
                   ABOS_BIN=os.path.join(temp, "bin"), ABOS_REPO=source, ABOS_NO_OPEN="1",
                   GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
        env.pop("ABOS_REF", None)
        env.pop("ABOS_DATA_DIR", None)
        for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "one"], ["tag", "v0.9.0"],
                     ["tag", "v0.10.0"], ["tag", "v1.0.0-rc1"]):
            run(["git", "-C", source] + args, env)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            env["ABOS_PORT"] = str(sock.getsockname()[1])

        out = run(["sh", os.path.join(source, "install.sh")], env).stdout
        self.assertIn("(v0.10.0)", out)     # newest final release, by number
        command = os.path.join(temp, "bin", "agent-bridge")
        self.addCleanup(lambda: os.path.exists(command) and run([command, "stop"], env, False))
        run([command, "start"], env)
        url = "http://127.0.0.1:%s/api/health" % env["ABOS_PORT"]
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.assertEqual(opener.open(url, timeout=10).status, 200)
        self.assertIn("Running", run([command, "status"], env).stdout)
        self.assertIn("Already running", run([command, "start"], env).stdout)
        run([command, "update"], env)
        self.assertIn("Running", run([command, "status"], env).stdout)
        run([command, "uninstall"], env)
        self.assertFalse(os.path.exists(os.path.join(temp, "abos", "app")))
        self.assertTrue(os.path.isdir(os.path.join(temp, "abos", "data")))
        with self.assertRaises(OSError):
            opener.open(url, timeout=2)


if __name__ == "__main__":
    unittest.main()
