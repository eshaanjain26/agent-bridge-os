import os
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from abos.ledger import Conflict, Ledger  # noqa: E402
from abos.needs import POLICY_VERSION, Needs, NeedsError, Refused  # noqa: E402

ACTION = {"type": "shell", "command": "make release"}


class NeedsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.now = 1000.0
        self.audits = []
        self.ledger = Ledger(os.path.join(self.tmp.name, "needs.db"), clock=lambda: self.now)
        self.needs = Needs(self.ledger, lambda action, **f: self.audits.append((action, f)))

    def tearDown(self):
        self.tmp.cleanup()

    def approval(self, key="k1", action=ACTION, **extra):
        return self.needs.request_approval("job-1", "claude", "Release?", action, key, **extra)

    def approve(self, item):
        return self.needs.decide(item["id"], "approve", "owner", seen_hash=item["action_hash"])

    def use(self, item, action=ACTION, job="job-1", agent="claude"):
        return self.needs.authorize(item["id"], job, agent, action)

    def types(self):
        return [e["type"] for e in self.ledger.events("job-1")]

    def test_approval_is_bound_and_single_use(self):
        item = self.approval()
        self.assertEqual(item["policy_version"], POLICY_VERSION)
        self.assertEqual(item["expires_at"], self.now + 3600)
        with self.assertRaises(Refused):
            self.use(item)                                   # pending never runs
        self.approve(item)
        for wrong in ({"job": "job-2"}, {"agent": "codex"}):
            with self.assertRaises(Refused):
                self.use(item, **wrong)
        self.assertIsNotNone(self.use(item)["consumed_at"])
        with self.assertRaises(Refused):
            self.use(item)
        self.assertIn("needs.consumed", [a for a, _ in self.audits])
        self.assertTrue(self.ledger.intact())

    def test_changed_action_invalidates(self):
        item = self.approval()
        self.approve(item)
        with self.assertRaises(Refused):
            self.use(item, {"type": "shell", "command": "make release --force"})
        self.assertEqual(self.needs.get(item["id"])["state"], "superseded")
        with self.assertRaises(Refused):
            self.use(item)                                   # the original is void too

    def test_new_action_supersedes_the_old_approval(self):
        old = self.approval()
        self.approve(old)
        new = self.approval("k2", {"type": "shell", "command": "rm -r build"})
        self.assertEqual(self.needs.get(old["id"])["superseded_by"], new["id"])
        with self.assertRaises(Refused):
            self.use(old)

    def test_approve_needs_the_hash_that_was_shown(self):
        item = self.approval()
        for seen in (None, "0" * 64):
            with self.assertRaises(Conflict):
                self.needs.decide(item["id"], "approve", "owner", seen_hash=seen)
        self.assertEqual(self.needs.get(item["id"])["state"], "pending")

    def test_duplicate_requests_and_decisions(self):
        item = self.approval()
        self.assertTrue(self.approval()["duplicate"])
        with self.assertRaises(Conflict):
            self.approval(action={"type": "other"})
        self.approve(item)
        before = self.ledger.head()
        self.assertTrue(self.approve(item)["duplicate"])
        self.assertEqual(self.ledger.head(), before)
        with self.assertRaises(Conflict):
            self.needs.decide(item["id"], "deny", "owner")

    def test_concurrent_use_runs_once(self):
        item = self.approval()
        self.approve(item)
        results = []

        def go():
            try:
                self.use(item)
                results.append("ran")
            except Refused:
                results.append("refused")

        threads = [threading.Thread(target=go) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results.count("ran"), 1)

    def test_expiry_never_executes(self):
        item = self.approval(expires_in=60)
        late = self.approval("k-late", expires_in=60)        # same action, second request
        self.approve(late)
        self.now += 61
        with self.assertRaises(Refused):
            self.use(late)
        self.assertEqual(self.needs.get(late["id"])["state"], "expired")
        self.assertNotEqual(self.needs.get(item["id"])["state"], "approved")
        other = self.needs.request_approval("job-9", "claude", "t", ACTION, "k9", expires_in=60)
        self.now += 61
        with self.assertRaises(Refused):
            self.approve(other)

    def test_deny_cancel_and_job_cancel_never_execute(self):
        for number, decision in enumerate(("deny", "cancel")):
            item = self.approval("k%d" % number)
            self.needs.decide(item["id"], decision, "owner")
            with self.assertRaises(Refused):
                self.use(item)
        item = self.approval("k5")
        self.approve(item)
        self.needs.decide(item["id"], "cancel", "owner")     # revoke before use
        with self.assertRaises(Refused):
            self.use(item)
        item = self.approval("k6")
        self.approve(item)
        self.needs.cancel_job("job-1")
        with self.assertRaises(Refused):
            self.use(item)

    def test_secret_in_action_is_refused(self):
        with self.assertRaises(NeedsError):
            self.approval(action={"cmd": "curl -H 'Authorization: Bearer abcdefghijklmnopqrstu'"})
        with self.assertRaises(NeedsError):
            self.approval(action={"token": "abos_" + "a" * 32})

    def test_question_answer_and_order(self):
        def derived(kind, key):
            return {"kind": kind, "source_key": key, "job_id": key, "agent": "a",
                    "title": kind, "detail": ""}
        self.needs.sync("hub", [derived("quota_block", "q"), derived("dead_letter", "d"),
                                derived("unknown_outcome", "u")], self.ledger.head(), True)
        question = self.needs.ask("job-1", "claude", "Which region?", "q1")
        self.approval()
        waiting, _ = self.needs.list()
        self.assertEqual([i["kind"] for i in waiting],
                         ["unknown_outcome", "approval", "question", "dead_letter", "quota_block"])
        with self.assertRaises(NeedsError):
            self.needs.decide(question["id"], "answer", "owner", answer="  ")
        done = self.needs.decide(question["id"], "answer", "owner", answer="eu")
        self.assertEqual((done["state"], done["answer"]), ("answered", "eu"))
        with self.assertRaises(Conflict):
            self.needs.decide(question["id"], "answer", "owner", answer="us")

    def test_stale_snapshot_cannot_delete_or_revive(self):
        def dead(key):
            return {"kind": "dead_letter", "source_key": key, "job_id": key, "agent": "a",
                    "title": key, "detail": ""}

        def pending():
            return sorted(i["job_id"] for i in self.needs.list()[0])

        old_revision = self.ledger.head()
        self.needs.sync("hub", [dead("one")], old_revision, True)
        newer = self.ledger.head()
        self.needs.sync("hub", [dead("one"), dead("two")], newer, True)
        self.needs.sync("hub", [], old_revision, True)       # stale: removes nothing
        self.assertEqual(pending(), ["one", "two"])
        self.needs.sync("hub", [], self.ledger.head(), False)  # truncated: removes nothing
        self.assertEqual(pending(), ["one", "two"])
        # taken before "three" existed, so it cannot speak about it
        before_three = self.ledger.head()
        self.needs.sync("hub", [dead("one"), dead("two"), dead("three")], before_three, True)
        self.needs.sync("hub", [], before_three, True)
        self.assertEqual(pending(), ["three"])
        self.needs.sync("hub", [], self.ledger.head(), True)
        self.assertEqual(pending(), [])
        self.needs.sync("hub", [dead("one")], old_revision, True)  # stale: revives nothing
        self.assertEqual(pending(), [])
        self.needs.sync("hub", [dead("one")], self.ledger.head(), True)
        self.assertEqual(pending(), ["one"])


if __name__ == "__main__":
    unittest.main()
