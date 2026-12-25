import unittest

import test_app  # also puts the repo root on sys.path; imported as a module so its tests run once

from abos import rbac


class CommandTest(unittest.TestCase):
    setUp = test_app.AppTest.setUp
    tearDown = test_app.AppTest.tearDown
    call = test_app.AppTest.call
    enable = test_app.AppTest.enable

    def task(self, title, agent="claude"):
        self.enable(agent)
        return self.call("/api/tasks", {"title": title, "agent": agent})[1]

    def say(self, text, **extra):
        return self.call("/api/command", dict(extra, text=text))

    def confirm(self, text, **extra):
        status, preview = self.say(text)
        self.assertEqual((status, preview.get("done")), (200, False), preview)
        return self.say(text, confirm=True, task_id=preview["task"]["id"], **extra)

    def get(self, task):
        return self.call("/api/tasks/" + task["id"])[1]

    def claim(self, agent="claude"):
        return self.call("/api/claim", {"agent": agent})[1]["task"]

    def report(self, task, action="heartbeat"):
        return self.call("/api/tasks/%s/%s" % (task["id"], action),
                         {"lease_id": task["lease"]["id"]})

    def test_preview_changes_nothing(self):
        task = self.task("Write report")
        self.say("abort write report")
        self.assertEqual(self.get(task)["status"], "queued")
        self.assertEqual(self.call("/api/orchestrator")[1]["notices"], [])

    def test_abort_refuses_the_worker_and_informs_orchestrator(self):
        task = self.task("Write report")
        leased = self.claim()
        status, done = self.confirm("Please stop the task write report.", channel="voice")
        self.assertEqual((status, done["done"]), (200, True))
        self.assertEqual(self.get(task)["status"], "aborted")
        self.assertEqual(self.report(leased)[0], 409)
        self.assertEqual(self.report(leased, "complete")[0], 409)
        self.assertIsNone(self.claim())
        feed = self.call("/api/orchestrator")[1]
        note = feed["notices"][0]
        self.assertEqual((note["action"], note["task"], note["channel"], note["was"]),
                         ("abort", task["id"], "voice", "leased"))
        self.assertEqual(self.call("/api/orchestrator?after=%d" % feed["next"])[1]["notices"], [])
        self.assertEqual(self.call("/api/health")[1]["tasks"]["aborted"], 1)
        self.assertTrue(self.server.store.audit_intact())

    def test_modify_requeues_without_using_an_attempt(self):
        task = self.task("Draft intro to agents")
        leased = self.claim()
        self.assertEqual(self.confirm("modify draft intro to agents to Draft the summary")[0], 200)
        after = self.get(task)
        self.assertEqual((after["title"], after["status"], after["attempts"]),
                         ("Draft the summary", "queued", 0))
        self.assertEqual(self.report(leased)[0], 409)
        self.confirm("brief latest: two pages only")
        self.assertEqual(self.claim()["brief"], "two pages only")

    def test_reassign(self):
        task = self.task("Index files")
        self.assertEqual(self.confirm("reassign index files to codex")[0], 409)  # disabled
        self.enable("codex")
        self.confirm("reassign index files to Codex")
        self.assertEqual(self.get(task)["agent"], "codex")
        self.assertEqual(self.say("reassign index files to nobody")[0], 400)

    def test_update_reaches_worker_without_stopping_it(self):
        self.task("Build chart")
        leased = self.claim()
        self.confirm("update build chart colon use log scale")
        status, task = self.report(leased)
        self.assertEqual((status, task["updates"][0]["text"]), (200, "use log scale"))

    def test_keys_are_redacted_from_updates(self):
        task = self.task("Build chart")
        key = "sk-ant-api03-" + "A" * 40
        self.confirm("update build chart: key is " + key)
        self.assertNotIn(key, str(self.get(task)) + str(self.call("/api/orchestrator")[1]))

    def test_ambiguous_unknown_and_stale_commands_are_refused(self):
        first, second = self.task("Report alpha"), self.task("Report beta")
        status, reply = self.say("abort report")
        self.assertEqual(status, 400)
        self.assertIn("matches 2 tasks", reply["error"])
        for text in ("", "delete everything", "abort", "abort gamma", "update report alpha"):
            self.assertEqual(self.say(text)[0], 400, text)
        self.assertEqual(self.say("abort latest", confirm=True, task_id=first["id"])[0], 409)
        self.assertEqual({self.get(first)["status"], self.get(second)["status"]}, {"queued"})
        self.assertIn("2 open task(s)", self.say("status")[1]["reply"])
        self.assertIn("queued on claude", self.say("status " + first["id"][:12])[1]["reply"])

    def test_commands_need_submit_permission(self):
        need = rbac.permission_for("POST", "/api/command")
        self.assertEqual((rbac.allows("worker", need), rbac.allows("operator", need)), (False, True))


if __name__ == "__main__":
    unittest.main()
