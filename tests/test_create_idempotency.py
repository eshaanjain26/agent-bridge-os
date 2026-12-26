"""Double submit of POST /api/tasks, and edit previews for running unsafe tasks."""
import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_unsafe_tasks import Unsafe  # noqa: E402

from abos.store import Store  # noqa: E402
from abos.tasks import TaskError, Tasks  # noqa: E402

BODY = {"title": "send it", "agent": "claude", "retry_safe": False, "idempotency_key": "form-1"}


class CreateOnceTest(Unsafe):
    def post(self, **changes):
        return self.call("/api/tasks", dict(BODY, **changes))

    def count(self):
        return len(self.tasks.store.tasks())

    def test_replay_returns_the_original_task(self):
        status, first = self.post()
        self.assertEqual(status, 201, first)
        status, again = self.post()
        self.assertEqual((status, again["id"]), (200, first["id"]))
        self.assertEqual(self.count(), 1)

    def test_parallel_submits_create_one_task(self):
        replies = []
        threads = [threading.Thread(target=lambda: replies.append(self.post())) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(s for s, _ in replies), [200] * 7 + [201])
        self.assertEqual(len({t["id"] for _, t in replies}), 1)
        self.assertEqual(self.count(), 1)

    def test_replay_after_the_task_ran_does_not_queue_it_again(self):
        task_id = self.post()[1]["id"]
        lease = self.start(task_id)
        status, running = self.post()
        self.assertEqual((status, running["status"]), (200, "leased"))
        self.assertNotIn("id", running["lease"])
        self.tasks.complete(task_id, lease)
        status, done = self.post()
        self.assertEqual((status, done["id"], done["status"]), (200, task_id, "done"))
        self.assertEqual(self.count(), 1)

    def test_same_key_for_a_different_request_is_refused(self):
        self.post()
        for change in ({"title": "other"}, {"agent": "codex"}, {"retry_safe": True},
                       {"brief": "more"}, {"fallbacks": ["codex"]}, {"max_attempts": 1},
                       {"lease_seconds": 30}):
            status, reply = self.post(**change)
            self.assertEqual(status, 409, (change, reply))
            self.assertIn("idempotency key", reply["error"])
        self.assertEqual(self.count(), 1)

    def test_key_survives_a_restart(self):
        task_id = self.post()[1]["id"]
        restarted = Tasks(Store(self.tasks.store.dir))
        task, created = restarted.create_once("form-1", "owner", "send it", "claude", retry_safe=False)
        self.assertEqual((task["id"], created), (task_id, False))

    def test_keys_are_separate_per_person(self):
        one = self.tasks.create_once("k", "ann", "t", "claude")
        two = self.tasks.create_once("k", "bob", "t", "claude")
        self.assertNotEqual(one[0]["id"], two[0]["id"])

    def test_bad_key_is_refused_and_no_key_still_creates(self):
        for key in ("", "  ", 7, True, "x" * 121, ["a"]):
            status, reply = self.post(idempotency_key=key)
            self.assertEqual(status, 409, (key, reply))
        self.assertEqual(self.count(), 0)
        body = {"title": "t", "agent": "claude"}
        ids = {self.call("/api/tasks", body)[1]["id"] for _ in range(2)}
        self.assertEqual(len(ids), 2)

    def test_refused_request_does_not_use_up_the_key(self):
        self.assertEqual(self.post(agent="nobody")[0], 409)
        self.assertEqual(self.post()[0], 201)


class UnsafeEditPreviewTest(Unsafe):
    EDITS = ("modify %s to new title", "brief %s: new brief", "reassign %s to codex")

    def command(self, text, **extra):
        return self.call("/api/command", dict({"text": text}, **extra))

    def test_running_unsafe_task_is_refused_at_preview(self):
        task_id = self.make()
        self.start(task_id)
        before = dict(self.task(task_id))
        for text in self.EDITS:
            status, reply = self.command(text % task_id)
            self.assertEqual(status, 409, reply)
            self.assertIn("not safe to start again", reply["error"])
            self.assertNotIn("queues it again", str(reply))
            status, reply = self.command(text % task_id, confirm=True, task_id=task_id)
            self.assertEqual(status, 409, reply)
        self.assertEqual(self.task(task_id), before)

    def test_update_and_abort_can_still_be_previewed(self):
        task_id = self.make()
        self.start(task_id)
        for text in ("update %s: use the new file", "abort %s"):
            status, reply = self.command(text % task_id)
            self.assertEqual((status, reply["done"]), (200, False), reply)

    def test_safe_running_task_still_previews_the_requeue(self):
        task_id = self.make(retry_safe=True)
        self.start(task_id)
        for text in self.EDITS:
            status, reply = self.command(text % task_id)
            self.assertEqual(status, 200, reply)
            self.assertIn("queues it again", reply["reply"])

    def test_queued_unsafe_task_can_be_edited_until_it_starts(self):
        task_id = self.make()
        status, reply = self.command("modify %s to new title" % task_id)
        self.assertEqual(status, 200, reply)
        self.assertNotIn("queues it again", reply["reply"])
        self.start(task_id)
        status, reply = self.command("modify %s to new title" % task_id,
                                     confirm=True, task_id=task_id)
        self.assertEqual(status, 409, reply)
        with self.assertRaises(TaskError):
            self.tasks.modify(task_id, title="again")


if __name__ == "__main__":
    unittest.main()
