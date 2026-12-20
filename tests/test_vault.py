import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_app  # noqa: E402  (also puts the repo root on the path)
from abos import vault  # noqa: E402

# Built from pieces so no credential-shaped literal is ever committed.
FAKE_KEY = "sk-" + "a1B2" * 8


class VaultTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.vault = vault.Vault(self.dir)

    def tearDown(self):
        shutil.rmtree(self.dir)

    def read(self, path):
        with open(path, encoding="utf-8") as handle:
            return handle.read()

    def task(self, note_id="t1", title="Fix login parser", body="Parser drops unicode names."):
        return self.vault.add("task", title, body, note_id=note_id)

    def test_note_has_frontmatter_links_and_keeps_hand_edits(self):
        self.task()
        made = self.vault.add("decision", "Use a tokenizer", "Regex failed.", ["parser"], ["t1"],
                              ["https://example.com/adr"])
        text = self.read(made["path"])
        self.assertTrue(text.startswith("---\n"))
        for part in ('type: "decision"', "[[t1]]", "<https://example.com/adr>"):
            self.assertIn(part, text)
        with open(made["path"], "a", encoding="utf-8") as handle:
            handle.write("\nMy own remark.\n")
        self.vault.add("decision", "Use a tokenizer", "Changed.", note_id=made["id"],
                       sources=["/tmp/x"])
        text = self.read(made["path"])
        self.assertIn("My own remark.", text)
        self.assertIn("Changed.", text)
        self.assertNotIn("Regex failed.", text)

    def test_obsidian_block_lists_and_hand_written_notes(self):
        with open(os.path.join(self.dir, "My idea.md"), "w", encoding="utf-8") as handle:
            handle.write("---\ntags:\n  - parser\n  - '#idea'\n---\nSee [[t1|the task]].\n")
        note = self.vault.get("My idea")
        self.assertEqual((note["type"], note["tags"], note["links"]),
                         ("note", ["parser", "idea"], ["t1"]))

    def test_same_title_does_not_clobber(self):
        first = self.vault.add("decision", "Pick", "A", sources=["/a"])
        again = self.vault.add("decision", "Pick", "A", sources=["/a"])
        other = self.vault.add("decision", "Pick", "B", sources=["/b"])
        self.assertEqual(first["id"], again["id"])
        self.assertNotEqual(first["id"], other["id"])

    def test_bad_input_is_refused(self):
        for args in (("decision", "no source"), ("agent", "x"), ("task", "")):
            self.assertRaises(vault.VaultError, self.vault.add, *args)
        self.assertRaises(vault.VaultError, self.vault.add, "task", "x", note_id="../escape")
        self.assertRaises(vault.VaultError, self.vault.add, "artifact", "x", sources=["trust me"])
        self.assertRaises(vault.VaultError, self.vault.checkpoint, "../x", "claude", "s")

    def test_secrets_never_reach_disk(self):
        samples = [FAKE_KEY, "gh" + "p_" + "A" * 30, "OPENAI_API_KEY=" + "q" * 20,
                   '{"password": "hunter2hunter2"}', "Authorization: Bearer " + "z" * 30,
                   "https://me:pa55word" + "@example.com/x", "stored-secret-value"]
        secrets = ["q" * 20, "hunter2hunter2", "z" * 30, "pa55word", "stored-secret-value",
                   FAKE_KEY, "A" * 30]
        pool = vault.Vault(self.dir, lambda: ["stored-secret-value"])
        made = pool.add("task", "t " + FAKE_KEY, "\n".join(samples), [FAKE_KEY], note_id="s1")
        saved = pool.checkpoint("s1", "claude", " ".join(samples), FAKE_KEY)
        for text in (self.read(made["path"]), self.read(saved["path"]), pool.pack("s1")["text"]):
            for value in secrets:
                self.assertNotIn(value, text)
                self.assertNotIn(value.lower(), text)
        self.assertEqual(vault.redact("daily_token_budget: 40000000"),
                         "daily_token_budget: 40000000")

    def test_hand_pasted_secret_is_hidden_and_reported(self):
        with open(os.path.join(self.dir, "oops.md"), "w", encoding="utf-8") as handle:
            handle.write("key " + FAKE_KEY)
        self.assertNotIn(FAKE_KEY, self.vault.get("oops")["body"])
        self.assertEqual(self.vault.graph()["secret_warnings"], ["oops"])

    def test_search_by_keyword_tag_type_and_neighbours(self):
        self.task()
        self.vault.add("artifact", "Parser patch", "diff", ["parser"], ["t1"], ["/tmp/p.diff"])
        self.vault.add("decision", "Lunch", "Tacos.", ["food"], sources=["/menu"])

        def ids(**kw):
            return [h["id"] for h in self.vault.search(**kw)]

        self.assertEqual(set(ids(query="parser")), {"t1", "artifact-parser-patch"})
        self.assertEqual(ids(tag="food"), ["decision-lunch"])
        self.assertEqual(ids(kind="artifact"), ["artifact-parser-patch"])
        self.assertEqual(ids(near="t1"), ["artifact-parser-patch"])
        self.assertEqual(ids(query="zzzz"), [])
        self.assertEqual(ids(query="a"), [])  # too short to mean anything
        self.assertEqual(self.vault.search("parser patch")[0]["sources"], ["/tmp/p.diff"])

    def test_pack_is_relevant_grounded_and_within_budget(self):
        self.task()
        self.vault.add("decision", "Unicode handling", "Normalise names. " * 200, links=["t1"],
                       sources=["https://example.com/u"])
        self.vault.add("decision", "Lunch", "Tacos.", sources=["/menu"])
        for n in range(30):
            self.vault.add("artifact", "Parser log %d" % n, "parser unicode " * 100,
                           links=["t1"], sources=["/tmp/log%d" % n])
        for budget in (200, 500, 1500):
            pack = self.vault.pack("t1", budget)
            self.assertLessEqual(pack["tokens_estimate"], budget)
            self.assertNotIn("Tacos", pack["text"])
            for item in pack["included"]:
                for source in item["sources"][:3]:
                    self.assertIn(source, pack["text"])
        self.assertTrue(pack["omitted"])
        self.assertIn("decision-unicode-handling", [i["id"] for i in pack["included"]])
        self.assertRaises(vault.VaultError, self.vault.pack, "decision-lunch")
        self.assertRaises(vault.VaultError, self.vault.pack, "t1", "lots")

    def test_checkpoint_resume_is_idempotent_and_latest_first(self):
        self.task()
        self.vault.checkpoint("t1", "codex", "Read the parser", "Write test")
        self.vault.checkpoint("t1", "codex", "Read the parser", "Write test")
        self.vault.checkpoint("t1", "claude", "Test written", "Fix bug")
        history = self.vault.get("checkpoint-t1")["meta"]["history"]
        self.assertEqual([h["agent"] for h in history], ["claude", "codex"])
        pack = self.vault.pack("t1")
        self.assertIn("claude: Test written", pack["text"])
        self.assertNotIn("Read the parser", pack["text"])

    def test_lessons_from_errors_and_timeouts(self):
        def event(span, kind, detail):
            return {"span": span, "kind": kind, "detail": detail, "agent": "codex", "ts": 1}

        base = {"demo": False, "title": "Build index", "agent": "codex", "tried": ["codex"],
                "status": "failed", "brief": ""}
        tasks = {"task-a": dict(base, id="task-a", events=[event("1", "error", "exit code 1")]),
                 "task-b": dict(base, id="task-b", events=[event("2", "error", "exit code 2"),
                                                           event("3", "timeout", "lease expired")])}
        self.assertEqual(self.vault.sync(tasks), 2)
        self.assertEqual(self.vault.sync(tasks), 0)
        vault.Vault(self.dir).sync(tasks)  # a restart must not double count
        lessons = self.vault.search(kind="lesson")
        self.assertEqual(len(lessons), 2)
        error = self.vault.get([h["id"] for h in lessons if "error" in h["tags"]][0])
        self.assertIn("Seen 2 time(s)", error["body"])
        self.assertEqual(error["sources"], ["[[task-a]]", "[[task-b]]"])

    def test_command_line(self):
        def run(*args):
            out = io.StringIO()
            with mock.patch.dict(os.environ, {"ABOS_DATA_DIR": os.path.join(self.dir, "data")}):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    code = vault.main(["--vault", self.dir] + list(args))
            return code, out.getvalue()

        self.assertEqual(run("add", "task", "Ship it", "--id", "job-1")[0], 0)
        self.assertEqual(run("checkpoint", "job-1", "--agent", "claude", "--summary", "half")[0], 0)
        self.assertIn("claude: half", run("pack", "job-1")[1])
        self.assertIn("job-1", [h["id"] for h in json.loads(run("search", "ship")[1])])
        self.assertEqual(run("add", "decision", "x")[0], 1)


class VaultApiTest(unittest.TestCase):
    setUp, tearDown = test_app.AppTest.setUp, test_app.AppTest.tearDown
    call, enable = test_app.AppTest.call, test_app.AppTest.enable

    def test_task_flow_fills_the_vault(self):
        self.enable("claude")
        task = self.call("/api/tasks", {"title": "Index docs", "agent": "claude",
                                        "brief": "Index the handbook."})[1]
        claim = self.call("/api/claim", {"agent": "claude"})[1]
        self.assertIn("Index the handbook.", claim["context"]["text"])
        base, lease = "/api/tasks/" + task["id"], claim["task"]["lease"]["id"]
        self.assertEqual(self.call(base + "/checkpoint", {"lease_id": "nope", "summary": "s"})[0],
                         409)
        self.assertEqual(self.call(base + "/checkpoint", {"lease_id": lease})[0], 400)
        self.assertEqual(self.call(base + "/checkpoint",
                                   {"lease_id": lease, "summary": "Half done"})[0], 200)
        self.call(base + "/fail", {"lease_id": lease, "error": "disk full " + FAKE_KEY})
        again = self.call("/api/claim", {"agent": "claude"})[1]["context"]
        self.assertIn("claude: Half done", again["text"])
        self.assertIn("disk full [redacted]", again["text"])
        pack = self.call("/api/vault/pack/%s?budget=300" % task["id"])[1]
        self.assertLessEqual(pack["tokens_estimate"], 300)
        graph = self.call("/api/vault/graph")[1]
        self.assertTrue({"task", "agent", "lesson", "checkpoint"}
                        <= {n["type"] for n in graph["nodes"]})
        self.assertTrue(graph["edges"])
        self.assertIn(task["id"], [h["id"] for h in
                                   self.call("/api/vault/search?type=task&q=handbook")[1]])

    def test_notes_api_and_errors(self):
        status, made = self.call("/api/vault/notes", {"type": "artifact", "title": "Report",
                                                      "sources": ["/tmp/r.md"]})
        self.assertEqual(status, 201)
        self.assertEqual(self.call("/api/vault/note/" + made["id"])[1]["sources"], ["/tmp/r.md"])
        self.assertEqual(self.call("/api/vault/notes", {"type": "artifact", "title": "x"})[0], 400)
        self.assertEqual(self.call("/api/vault/note/..%2Fsecrets")[0], 404)
        self.assertEqual(self.call("/api/vault/search?depth=x")[0], 400)
        self.assertEqual(self.call("/api/vault/search?near=missing")[0], 400)
        self.assertEqual(self.call("/context")[0], 200)

    def test_demo_stays_out_of_the_vault(self):
        self.call("/api/demo", {})
        self.assertEqual(self.call("/api/vault/graph")[1]["nodes"], [])


if __name__ == "__main__":
    unittest.main()
