import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from abos.ledger import Conflict, Ledger, LedgerError  # noqa: E402


class LedgerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.now = 1000.0
        self.path = os.path.join(self.tmp.name, "needs.db")
        self.ledger = Ledger(self.path, clock=lambda: self.now)

    def tearDown(self):
        self.tmp.cleanup()

    def test_sequence_is_monotonic_and_chained(self):
        first = self.ledger.append("job-1", "step", "claude", "claude")
        second = self.ledger.append("job-1", "checkpoint", "claude", "claude")
        self.assertGreater(second["seq"], first["seq"])
        self.assertEqual(second["prev_hash"], first["hash"])
        self.assertTrue(self.ledger.intact())

    def test_rows_cannot_be_changed_or_removed(self):
        self.ledger.append("job-1", "step", "claude")
        con = sqlite3.connect(self.path)
        for sql in ("UPDATE events SET actor='x'", "DELETE FROM events"):
            with self.assertRaises(sqlite3.DatabaseError):
                con.execute(sql)
        con.close()

    def test_tampering_is_detected(self):
        self.ledger.append("job-1", "step", "claude", payload={"n": 1})
        con = sqlite3.connect(self.path)
        con.execute("DROP TRIGGER events_no_update")
        con.execute("UPDATE events SET payload='{\"n\":2}'")
        con.commit()
        con.close()
        self.assertFalse(self.ledger.intact())

    def test_repeated_event_id(self):
        one = self.ledger.append("job-1", "step", "a", event_id="e1", payload={"n": 1})
        self.now += 5
        again = self.ledger.append("job-1", "step", "a", event_id="e1", payload={"n": 1})
        self.assertEqual(again["seq"], one["seq"])
        self.assertTrue(again["duplicate"])
        with self.assertRaises(Conflict):
            self.ledger.append("job-1", "step", "a", event_id="e1", payload={"n": 2})
        self.assertEqual(self.ledger.head(), one["seq"])

    def test_out_of_order_events_keep_both_orders(self):
        self.ledger.append("job-1", "second", "a", occurred_at=900)
        self.ledger.append("job-1", "first", "a", occurred_at=800)
        rows = self.ledger.events("job-1")
        self.assertEqual([r["type"] for r in rows], ["second", "first"])   # ledger order
        self.assertEqual([r["type"] for r in sorted(rows, key=lambda r: r["occurred_at"])],
                         ["first", "second"])
        with self.assertRaises(LedgerError):
            self.ledger.append("job-1", "future", "a", occurred_at=self.now + 3600)

    def test_tombstone_keeps_the_original(self):
        target = self.ledger.append("job-1", "artifact", "a")
        self.ledger.append("job-1", "tombstone", "owner", supersedes=target["event_id"])
        rows = self.ledger.events("job-1")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["removed_by"], "tombstone")
        with self.assertRaises(LedgerError):
            self.ledger.append("job-2", "tombstone", "a", supersedes=target["event_id"])
        with self.assertRaises(LedgerError):
            self.ledger.append("job-1", "tombstone", "a")
        with self.assertRaises(LedgerError):
            self.ledger.append("job-1", "tombstone", "a", supersedes=rows[1]["event_id"])

    def test_decision_history_cannot_be_hidden(self):
        decision = self.ledger.append("job-1", "decision.denied", "owner")
        for marker in ("tombstone", "superseded"):
            with self.assertRaises(LedgerError):
                self.ledger.append("job-1", marker, "a", supersedes=decision["event_id"])

    def test_secrets_are_not_stored(self):
        event = self.ledger.append(
            "job-1", "step", "a",
            payload={"note": "key sk-" + "abcdefghij" * 3,"password": "hunter2hunter2",
                     "deep": [{"api_key": "zzzzzzzzzzzzzzzz"}]})
        text = str(event["payload"])
        for secret in ("sk-abcdefghij", "hunter2", "zzzzzzzz"):
            self.assertNotIn(secret, text)


if __name__ == "__main__":
    unittest.main()
