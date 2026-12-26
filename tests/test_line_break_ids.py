"""An id ending in a line break reads as the id without it. `$` matches before a final
newline, so each of these checks has to match the whole string."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from abos.ledger import Ledger, LedgerError  # noqa: E402
from abos.vault import Vault, VaultError  # noqa: E402
from hub.config import ConfigError, resolve  # noqa: E402


class LineBreakIdTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name

    def test_the_ledger_refuses_a_job_type_or_event_id_ending_in_a_line_break(self):
        ledger = Ledger(os.path.join(self.folder, "ledger.db"))
        ledger.append("job-1", "checkpoint", "box", event_id="mine")
        for job_id, kind, event_id in (("job-1\n", "checkpoint", None),
                                       ("job-1", "tombstone\n", None),
                                       ("job-1", "checkpoint", "mine\n")):
            with self.assertRaises(LedgerError, msg=repr((job_id, kind, event_id))):
                ledger.append(job_id, kind, "box", event_id=event_id)
        self.assertEqual([e["event_id"] for e in ledger.events("job-1")], ["mine"])

    def test_the_vault_refuses_a_note_id_link_or_task_id_ending_in_a_line_break(self):
        vault = Vault(os.path.join(self.folder, "vault"))
        vault.add("task", "Real", "real", note_id="agent-claude")
        with self.assertRaises(VaultError):
            vault.add("task", "Forged", "forged", note_id="agent-claude\n")
        with self.assertRaises(VaultError):
            vault.add("task", "Linked", links=["agent-claude\n"])
        with self.assertRaises(VaultError):
            vault.checkpoint("task-1\n", "claude", "saved")
        self.assertEqual(list(vault.notes()), ["agent-claude"])

    def test_the_hub_refuses_an_agent_or_fallback_name_ending_in_a_line_break(self):
        self.assertEqual(resolve("claude", {"preset": "remote"})["name"], "claude")
        with self.assertRaises(ConfigError):
            resolve("claude\n", {"preset": "remote"})
        with self.assertRaises(ConfigError):
            resolve("box", {"preset": "remote", "fallbacks": ["claude\n"]})


if __name__ == "__main__":
    unittest.main()
