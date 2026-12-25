"""A badly typed retry_safe never turns into "safe to run again", and the pages
do not offer a plain retry for unknown outcomes."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_needs_api import Base  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class FlagTest(Base):
    def test_hub_api_refuses_a_flag_that_is_not_a_boolean(self):
        name = "bot"
        self.hub.config.update(name, {"preset": "demo"})
        control = self.call("/api/hub/jobs", {"agent": name, "prompt": "p",
                                              "retry_safe": False})
        self.assertEqual(control[0], 201, control)
        self.hub.queue.cancel(control[1]["id"])
        for value in ("false", 0, None, "no", []):
            status, reply = self.call("/api/hub/jobs", {"agent": name, "prompt": "p",
                                                        "retry_safe": value})
            self.assertEqual(status, 400, (value, reply))
        self.assertEqual(len(self.hub.queue.list()), 1)

    def test_queue_refuses_an_ambiguous_flag(self):
        for value in ("false", "true", 2, []):
            with self.assertRaises(ValueError, msg=value):
                self.hub.queue.submit({"agent": "x", "retry_safe": value})
        for value, stored in ((False, 0), (0, 0), (None, 0), (True, 1), (1, 1)):
            job_id = self.hub.queue.submit({"agent": "x", "retry_safe": value})
            self.assertEqual(self.hub.queue.get(job_id)["retry_safe"], stored, value)

    def test_spawned_child_with_an_ambiguous_flag_is_refused(self):
        parent = self.hub.queue.submit({"agent": "x", "allow_spawn": True})
        job = self.hub.queue.claim("x", "test")
        self.hub.queue.complete(parent, job["lease_token"], "r",
                                spawn=[{"retry_safe": "false"}])
        self.assertTrue(self.hub.queue.get(parent)["reason"].startswith("spawn_rejected"))
        self.assertEqual(len(self.hub.queue.list()), 1)


class PageTest(unittest.TestCase):
    """Text checks only: they do not run the scripts."""

    def read(self, name):
        with open(os.path.join(ROOT, "static", "js", name), encoding="utf-8") as handle:
            return handle.read()

    def test_unknown_outcome_is_checked_before_a_retry_button(self):
        for name, retry in (("dashboard.js", "'/retry'"), ("queue.js", "'requeue'")):
            source = self.read(name)
            self.assertLess(source.index("outcome_unknown"), source.index(retry), name)

    def test_override_is_confirmed_and_needs_sign_in(self):
        source = self.read("needs.js")
        self.assertIn("'retry', 'override'];", source)
        for field in ("confirm: sure.checked", "reason: why.value", "request_id:", "job_hash:"):
            self.assertIn(field, source)


if __name__ == "__main__":
    unittest.main()
