"""Lone surrogates on the routes outside the hub: needs, ledger, board tasks, vault, settings."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_needs_api import ACTION, Base  # noqa: E402

HALF, KEPT = "a\ud800", "a\ufffd"


class BoardSurrogateTest(Base):
    def task(self, **extra):
        status, reply = self.call("/api/tasks", dict({"title": "t", "agent": "claude"}, **extra))
        self.assertEqual(status, 201, reply)
        return reply

    def test_needs_text_is_stored(self):
        status, item = self.ask(kind="question", title=HALF, detail=HALF)
        self.assertEqual((status, item.get("title"), item.get("detail")), (201, KEPT, KEPT), item)
        status, again = self.ask(kind="question", title=HALF, detail=HALF)
        self.assertEqual((status, again.get("id")), (200, item["id"]), again)
        status, reply = self.call("/api/needs/%s/answer" % item["id"], {"answer": HALF})
        self.assertEqual((status, reply.get("answer")), (200, KEPT), reply)

    def test_an_action_is_refused_not_rewritten(self):
        status, reply = self.ask(action={"command": HALF})
        self.assertEqual(status, 400, reply)
        status, item = self.ask(action={"command": KEPT})
        self.assertEqual(status, 201, item)
        status, reply = self.call("/api/needs/%s/approve" % item["id"],
                                  {"action_hash": item["action_hash"]},
                                  self.user("op", "operator"))
        self.assertEqual(status, 200, reply)
        # what was approved does not cover what differs from it only by a surrogate
        status, reply = self.call("/api/needs/%s/authorize" % item["id"],
                                  {"job_id": "job-1", "agent": "claude",
                                   "action": {"command": HALF}})
        self.assertEqual(status, 409, reply)
        self.assertNotEqual(item["action"], ACTION)

    def test_ledger_keeps_the_text_and_does_not_call_it_a_secret(self):
        self.seed_job()
        body = {"job_id": "job-1", "type": "note", "agent": HALF, "payload": {HALF: HALF}}
        status, event = self.call("/api/ledger", body)
        self.assertEqual((status, event.get("agent"), event.get("payload")),
                         (201, KEPT, {KEPT: KEPT}), event)
        status, reply = self.call("/api/ledger", dict(body, job_id=HALF))
        self.assertEqual(status, 400, reply)
        status, reply = self.call("/api/ledger",
                                  dict(body, payload={"a\ud800": 1, "a\udfff": 2}))
        self.assertEqual(status, 400, reply)
        self.assertEqual(len(self.server.inbox.ledger.events("job-1")), 1)

    def test_a_task_does_not_stop_the_vault_mirror(self):
        first = self.task(title=HALF, brief=HALF)
        second = self.task(title="good")
        self.assertEqual((first["title"], first["brief"]), (KEPT, KEPT))
        for task in (first, second):
            self.assertTrue(self.server.vault.get(task["id"]), task["title"])
        status, reply = self.call("/api/vault/graph")
        self.assertEqual(status, 200, reply)

    def test_a_task_saved_before_the_fix_is_mirrored(self):
        task = self.task()
        saved = self.server.store.tasks()
        saved[task["id"]]["title"] = HALF
        saved[task["id"]]["events"].append(dict(saved[task["id"]]["events"][0], span="old1",
                                                kind="error", detail=HALF))
        self.server.store.save_tasks(saved)
        self.assertEqual(self.server.vault.get(task["id"])["title"], KEPT)
        status, reply = self.call("/api/vault/graph")
        self.assertEqual(status, 200, reply)

    def test_worker_text_and_commands(self):
        task = self.task()
        status, claimed = self.call("/api/claim", {"agent": "claude"})
        if status == 409:       # agents start disabled
            self.call("/api/agents/claude", {"enabled": True})
            status, claimed = self.call("/api/claim", {"agent": "claude"})
        self.assertEqual(status, 200, claimed)
        base = "/api/tasks/%s/" % task["id"]
        ident = {"lease_id": claimed["task"]["lease"]["id"]}
        status, reply = self.call(base + "checkpoint", dict(ident, summary=HALF, next=HALF))
        self.assertEqual(status, 200, reply)
        status, reply = self.call(base + "fail", dict(ident, error=HALF))
        self.assertEqual(status, 200, reply)
        self.assertIn(KEPT, [e["detail"] for e in reply["events"]])
        for text in ("update %s: %s" % (task["id"], HALF), "rename %s to %s" % (task["id"], HALF)):
            status, seen = self.call("/api/command", {"text": text})
            self.assertEqual(status, 200, seen)
            status, reply = self.call("/api/command", {"text": text, "confirm": True,
                                                       "task_id": task["id"]})
            self.assertEqual(status, 200, reply)
        status, reply = self.call("/api/orchestrator")
        self.assertEqual([n["value"] for n in reply["notices"]], [KEPT, KEPT])
        status, reply = self.call("/api/vault/graph")
        self.assertEqual(status, 200, reply)

    def test_vault_notes_and_model_setting(self):
        status, reply = self.call("/api/vault/notes", {"type": "decision", "title": HALF,
                                                       "body": HALF, "sources": ["/" + HALF]})
        self.assertEqual(status, 201, reply)
        self.assertEqual(self.server.vault.get(reply["id"])["title"], KEPT)
        status, reply = self.call("/api/agents/claude", {"model": HALF})
        self.assertEqual((status, reply["model"]), (200, KEPT))


if __name__ == "__main__":
    unittest.main()
