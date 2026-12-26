import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from abos import rbac, server  # noqa: E402

OWNER = "owner-token-0123456789"
ACTION = {"type": "shell", "command": "make release"}


class Base(unittest.TestCase):
    token = OWNER

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        env = {"ABOS_TOKEN": self.token, "ABOS_ALLOWED_HOSTS": "", "ABOS_BIND": "",
               "ABOS_VAULT_DIR": ""}
        with mock.patch.dict(os.environ, env):
            self.server = server.make_server(0, self.tmp.name)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.hub, self.tasks = self.server.hub, self.server.tasks

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def call(self, path, body=None, token=None):
        headers = {}
        if token is None:
            token = self.token
        if token:
            headers["Authorization"] = "Bearer " + token
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers.update({"Content-Type": "application/json", "X-ABOS": "1"})
        try:
            with urllib.request.urlopen(
                    urllib.request.Request(self.base + path, data, headers), timeout=10) as reply:
                return reply.status, json.load(reply)
        except urllib.error.HTTPError as error:
            with error:
                return error.code, json.load(error)

    def user(self, name, role):
        users = rbac.Users(self.tmp.name)
        if not users.list():
            users.add("root", "admin")
        return users.add(name, role, "claude" if role == "worker" else None)

    def seed_job(self):
        """A real queued hub job with the fixed id "job-1". Requests need one."""
        if not self.hub.queue.get("job-1"):
            made = self.hub.queue.submit({"agent": "seed", "title": "seed"})
            with self.hub.queue._tx() as con:
                con.execute("UPDATE jobs SET id='job-1' WHERE id=?", (made,))

    def ask(self, token=None, key="k1", kind="approval", **extra):
        if extra.get("job_id", "job-1") == "job-1":
            self.seed_job()
        body = dict({"kind": kind, "job_id": "job-1", "agent": "claude", "title": "Go?",
                     "action": ACTION, "idempotency_key": key}, **extra)
        return self.call("/api/needs", body, token)

    def dead_job(self, retry_safe=True, key="a"):
        """A hub job that fails for good."""
        job_id = self.hub.queue.submit({"agent": "x" + key, "title": "work " + key,
                                        "retry_safe": retry_safe})
        job = self.hub.queue.claim("x" + key, "test")
        self.hub.queue.fail(job_id, job["lease_token"], "boom", retry=False)
        return job_id

    def waiting(self):
        status, data = self.call("/api/needs")
        self.assertEqual(status, 200)
        self.assertEqual(data["problems"], [])
        return data["waiting"]


class ApiTest(Base):
    def test_dead_letter_and_unknown_outcome(self):
        safe = self.dead_job()
        unsafe = self.dead_job(retry_safe=False, key="b")
        items = {i["job_id"]: i for i in self.waiting()}
        self.assertEqual(items[safe]["kind"], "dead_letter")
        self.assertEqual(items[unsafe]["kind"], "unknown_outcome")
        self.assertEqual(self.waiting()[0]["job_id"], unsafe)
        self.assertNotIn("retry", items[unsafe]["actions"])
        status, _ = self.call("/api/needs/%s/retry" % items[unsafe]["id"], {})
        self.assertEqual(status, 409)
        self.assertEqual(self.hub.queue.get(unsafe)["status"], "dead")
        for _ in range(2):
            status, done = self.call("/api/needs/%s/retry" % items[safe]["id"], {})
            self.assertEqual(status, 200)
        self.assertTrue(done["duplicate"])
        self.assertEqual(self.hub.queue.get(safe)["status"], "queued")

    def test_retry_that_cannot_happen_is_not_reported_as_done(self):
        job_id = self.dead_job()
        item = self.waiting()[0]
        self.hub.queue.requeue(job_id)              # someone else got there first
        status, reply = self.call("/api/needs/%s/retry" % item["id"], {})
        self.assertEqual(status, 409, reply)
        self.assertEqual(self.call("/api/needs/" + item["id"])[1]["state"], "pending")

    def test_cancelled_job_is_not_a_dead_letter_and_voids_approvals(self):
        job_id = self.hub.queue.submit({"agent": "x", "title": "t"})
        _, item = self.ask(job_id=job_id)
        self.hub.queue.cancel(job_id)
        self.assertEqual(self.waiting(), [])
        self.assertEqual(self.call("/api/needs/" + item["id"])[1]["state"], "cancelled")

    def test_cancel_blocks_use_even_if_nobody_looked(self):
        bot = self.user("bot", "worker")
        job_id = self.hub.queue.submit({"agent": "x", "title": "t"})
        _, item = self.ask(bot, job_id=job_id)
        path = "/api/needs/%s/" % item["id"]
        self.assertEqual(self.call(path + "approve", {"action_hash": item["action_hash"]})[0], 200)
        self.hub.queue.cancel(job_id)
        status, reply = self.call(path + "authorize",
                                  {"job_id": job_id, "agent": "claude", "action": ACTION}, bot)
        self.assertEqual(status, 409, reply)

    def test_quota_block_is_surfaced(self):
        self.hub.queue.cooldown("claude", 600)
        row = {"name": "claude", "queued": 1, "status": "cooling down"}
        with mock.patch("hub.api.agent_rows", return_value=[row]):
            self.assertEqual([i["kind"] for i in self.waiting()], ["quota_block"])
        with mock.patch("hub.api.agent_rows", side_effect=OSError()):
            _, data = self.call("/api/needs")
        self.assertEqual(len(data["waiting"]), 1)   # an unreadable source removes nothing
        self.assertTrue(data["problems"])

    def test_failed_task_is_a_dead_letter_and_retries(self):
        server.update_agent(self.server.store, "claude", {"enabled": True})
        task = self.tasks.create("t", "claude", [], 30, 1)
        leased = self.tasks.claim("claude")
        self.tasks.fail(task["id"], leased["lease"]["id"], "no")
        item = self.waiting()[0]
        self.assertEqual(item["kind"], "dead_letter")
        self.assertEqual(self.call("/api/needs/%s/retry" % item["id"], {})[0], 200)
        self.assertEqual(self.tasks.store.tasks()[task["id"]]["status"], "queued")

    def test_unwired_actions_say_so_and_change_nothing(self):
        _, item = self.ask(self.user("bot", "worker"))
        for name in ("pause", "reassign"):
            status, reply = self.call("/api/needs/%s/%s" % (item["id"], name), {})
            self.assertEqual((status, reply["wired"]), (501, False))
        self.assertEqual(self.call("/api/needs/" + item["id"])[1]["state"], "pending")

    def test_approve_and_use_over_http(self):
        bot = self.user("bot", "worker")
        status, item = self.ask(bot)
        self.assertEqual(status, 201)
        self.assertEqual(self.ask(bot)[0], 200)
        use = {"job_id": "job-1", "agent": "claude", "action": ACTION}
        path = "/api/needs/%s/" % item["id"]
        self.assertEqual(self.call(path + "authorize", use, bot)[0], 409)
        self.assertEqual(self.call(path + "approve", {"action_hash": item["action_hash"]})[0], 200)
        self.assertEqual(self.call(path + "authorize", use, bot)[0], 200)
        self.assertEqual(self.call(path + "authorize", use, bot)[0], 409)
        _, log = self.call("/api/ledger?job=job-1")
        self.assertTrue(log["intact"])
        self.assertEqual([e["type"] for e in log["events"]][:2],
                         ["decision.approval_requested", "decision.refused"])

    def test_who_may_decide(self):
        bot, viewer = self.user("bot", "worker"), self.user("v", "viewer")
        member = self.user("m", "member")
        _, item = self.ask(bot)
        path = "/api/needs/%s/approve" % item["id"]
        body = {"action_hash": item["action_hash"]}
        for token in (bot, viewer, member):
            self.assertEqual(self.call(path, body, token)[0], 403)
        self.assertEqual(self.call(path, body, "wrong-token")[0], 401)
        self.assertEqual(self.call("/api/needs", token="")[0], 401)
        self.assertEqual(self.call("/api/needs", token=member)[0], 403)
        self.assertEqual(self.ask(viewer, "k2")[0], 403)
        _, own = self.ask(OWNER, "k3")              # asked with the approver's own token
        self.assertEqual(self.call("/api/needs/%s/approve" % own["id"],
                                   {"action_hash": own["action_hash"]})[0], 403)

    def test_ledger_post_rules(self):
        bot = self.user("bot", "worker")
        self.seed_job()
        post = {"job_id": "job-1", "type": "checkpoint", "event_id": "e1", "actor": "owner",
                "payload": {"note": "used " + OWNER + " and " + bot}}
        status, event = self.call("/api/ledger", post, bot)
        self.assertEqual((status, event["actor"]), (201, "bot"))
        self.assertNotIn(OWNER, json.dumps(event))
        self.assertNotIn(bot, json.dumps(event))
        self.assertEqual(self.call("/api/ledger", post, bot)[0], 200)
        self.assertEqual(self.call("/api/ledger", dict(post, payload={}), bot)[0], 409)
        for forged in ("decision.approved", "needs.created"):
            self.assertEqual(self.call("/api/ledger", dict(post, type=forged, event_id="e2"),
                                       bot)[0], 403)


class LedgerExistenceTest(Base):
    def post(self, job_id, **extra):
        return self.call("/api/ledger", dict({"job_id": job_id, "type": "checkpoint"}, **extra))

    def read(self, job_id):
        return self.call("/api/ledger?job=" + job_id)

    def test_a_made_up_job_gets_no_event_and_no_transcript(self):
        self.seed_job()
        head = self.server.inbox.ledger.head()
        for job_id in ("job-2", "agent:nobody"):
            for status, reply in (self.post(job_id), self.read(job_id)):
                self.assertEqual((status, reply["error"]), (400, "Unknown job."), job_id)
        self.assertEqual(self.server.inbox.ledger.head(), head)

    def test_malformed_ids_are_refused_not_crashed_on(self):
        for job_id in (None, "", 7, ["job-1"], {"id": "job-1"}, "two words"):
            status, reply = self.post(job_id)
            self.assertEqual(status, 400, (job_id, reply))

    def test_hub_jobs_and_tasks_both_count(self):
        server.update_agent(self.server.store, "claude", {"enabled": True})
        self.seed_job()
        for job_id in ("job-1", self.tasks.create("t", "claude")["id"]):
            self.assertEqual(self.read(job_id)[0], 200)
            self.assertEqual(self.post(job_id)[0], 201)

    def test_history_of_a_job_that_is_gone_stays_readable_and_removable(self):
        self.seed_job()
        self.assertEqual(self.post("job-1", event_id="e1")[0], 201)
        with self.hub.queue._tx() as con:
            con.execute("DELETE FROM jobs WHERE id='job-1'")
        self.assertEqual(self.post("job-1")[0], 400)        # nothing new for it
        self.assertEqual(self.post("job-1", type="tombstone", supersedes="e1")[0], 201)
        status, reply = self.read("job-1")
        self.assertEqual((status, len(reply["events"])), (200, 2))

    def test_a_marker_cannot_invent_a_job(self):
        for kind in ("tombstone", "superseded"):
            for extra in ({}, {"supersedes": "nothing"}):
                self.assertEqual(self.post("job-2", type=kind, **extra)[0], 400, (kind, extra))
        self.assertEqual(self.server.inbox.ledger.head(), 0)


class OpenLoopbackTest(Base):
    """No token and no users: looking and refusing work, permitting does not."""
    token = ""

    def test_nothing_can_be_permitted_without_sign_in(self):
        status, item = self.ask()
        self.assertEqual(status, 201)
        _, question = self.ask(kind="question", key="q")
        self.dead_job()
        dead = [i for i in self.waiting() if i["kind"] == "dead_letter"][0]
        for path, body in (("%s/approve" % item["id"], {"action_hash": item["action_hash"]}),
                           ("%s/answer" % question["id"], {"answer": "yes"}),
                           ("%s/retry" % dead["id"], {})):
            status, reply = self.call("/api/needs/" + path, body)
            self.assertEqual(status, 403, reply)
        self.assertEqual({i["state"] for i in self.waiting()}, {"pending"})
        self.assertEqual(self.call("/api/needs/%s/deny" % item["id"], {})[0], 200)


if __name__ == "__main__":
    unittest.main()
