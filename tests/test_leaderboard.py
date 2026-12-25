import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from abos.leaderboard import METRICS, agent_metrics, leaderboard  # noqa: E402


def row(agent="a", status="ok", s=10.0, f=14.0, error=None):
    return {"agent": agent, "status": status, "started_at": s, "finished_at": f, "error": error}


class LeaderboardTests(unittest.TestCase):
    def test_counts(self):
        m = agent_metrics([row(), row(), row(status="dead_letter", error="boom"),
                           row(status="running", s=None, f=None)])
        self.assertEqual(m["assigned"]["value"], 4)
        self.assertEqual(m["completed"]["value"], 2)
        self.assertEqual(m["dead_letter"]["value"], 1)
        self.assertIsNone(m["timed_out"]["value"])
        self.assertEqual(m["timed_out"]["label"], "unavailable")

    def test_avg_duration(self):
        m = agent_metrics([row(s=0, f=2), row(s=0, f=4), row(status="dead_letter", s=0, f=100)])
        self.assertEqual(m["avg_duration_s"]["value"], 3.0)
        self.assertEqual(m["avg_duration_s"]["label"], "measured")

    def test_duration_unavailable_not_estimated(self):
        for rows in ([], [row(status="running", s=None, f=None)], [row(s=5, f=1)], [row(s=None)]):
            m = agent_metrics(rows)
            self.assertIsNone(m["avg_duration_s"]["value"])
            self.assertEqual(m["avg_duration_s"]["label"], "unavailable")

    def test_blocked_always_unavailable(self):
        for rows in ([row()], [row(status="blocked")]):
            m = agent_metrics(rows)
            self.assertIsNone(m["blocked"]["value"])
            self.assertEqual(m["blocked"]["label"], "unavailable")

    def test_timed_out_from_error_text(self):
        m = agent_metrics([row(status="dead_letter", error="Lease TIMEOUT"),
                           row(status="dead_letter", error="timeout after 60s"),
                           row(status="dead_letter", error="boom"), row(status="timed_out")])
        self.assertEqual(m["timed_out"]["value"], 2)
        self.assertEqual(m["timed_out"]["label"], "measured")
        m = agent_metrics([{"agent": "a"}])
        self.assertEqual(m["timed_out"]["label"], "unavailable")

    def test_leaderboard_no_score_sorted(self):
        lb = leaderboard([row("z"), row("b"), {"status": "ok"}])
        self.assertEqual(list(lb), ["b", "z"])
        self.assertEqual(set(lb["b"]), set(METRICS))
        self.assertNotIn("score", lb["b"])
        for met in lb["b"].values():
            self.assertIn(met["label"], ("measured", "unavailable"))

    def test_empty(self):
        self.assertEqual(leaderboard([]), {})


if __name__ == "__main__":
    unittest.main()
