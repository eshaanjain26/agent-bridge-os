"""An operator or admin may name any agent in the inbox and ledger, but not one that
carries invisible characters or padding and so reads as another name."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_needs_api import OWNER, Base  # noqa: E402

BAD = ("claude\n", "claude\r\n", " claude", "claude ", "claude\t", "cla\nude", "claude\x00",
       "claude\x7f", "claude\x85", "claude\u00a0", "claude\u2028", "claude\u200b",
       "\ufeffclaude", "claude\u202e", "\n")


class AgentStringTest(Base):
    def test_an_operator_cannot_file_a_request_under_a_padded_or_invisible_name(self):
        token = self.user("olive", "operator")
        self.seed_job()
        for number, agent in enumerate(BAD):
            for who in (token, OWNER):
                status, reply = self.ask(who, "k%d-%s" % (number, who[:4]), agent=agent)
                self.assertEqual(status, 400, repr((agent, reply)))
        self.assertEqual(self.waiting(), [])

    def test_the_ledger_refuses_the_same_names_and_names_that_are_not_text(self):
        self.seed_job()
        for agent in BAD + (["claude"], {"name": "claude"}, 7, 0, False):
            status, reply = self.call("/api/ledger", {"job_id": "job-1", "type": "checkpoint",
                                                      "agent": agent})
            self.assertEqual(status, 400, repr((agent, reply)))
        self.assertEqual(self.call("/api/ledger?job=job-1")[1]["events"], [])

    def test_any_visible_name_is_still_allowed(self):
        """Policy: look-alike names are allowed, with no refusal and no warning."""
        self.seed_job()
        for number, agent in enumerate(("claude", "Claude", "Claude Code", "cl\u0430ude",
                                        "someone.else")):
            status, reply = self.ask(key="ok%d" % number, agent=agent)
            self.assertEqual((status, reply.get("agent")), (201, agent), reply)
        for agent in ("", None, "claude"):
            status, reply = self.call("/api/ledger", {"job_id": "job-1", "type": "checkpoint",
                                                      "agent": agent})
            self.assertEqual(status, 201, repr((agent, reply)))


if __name__ == "__main__":
    unittest.main()
