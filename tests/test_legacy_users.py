"""Users added by an older build, when any role could be named owner and no worker
was bound to an agent. They are written straight to users.json, as that build left them."""
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_members  # noqa: E402
from abos import a2a, rbac  # noqa: E402

OWNER_TOKEN = "owner-token-0123456789"


class LegacyUserTest(unittest.TestCase):
    call, drain = test_members.MemberTest.call, test_members.MemberTest.drain

    def setUp(self):
        test_members.MemberTest.setUp(self)
        self.server.token = self.tokens["token"] = OWNER_TOKEN
        self.users = self.server.users

    def legacy(self, name, role, agent=None):
        token = "abos_legacy-%s-%s" % (name.strip(), role)
        data = self.users._load()
        data[name] = {"role": role, "hash": rbac._hash(token)}
        if agent is not None:
            data[name]["agent"] = agent
        self.users._save(data)
        self.tokens[name] = token
        return name

    def test_an_old_non_admin_owner_is_refused(self):
        job = self.call("token", "/api/hub/chat", {"agent": "demo", "text": "owner secret"})[1]["id"]
        self.drain()
        for role in ("member", "viewer", "worker", "operator"):
            who = self.legacy("owner", role)
            for path in ("/api/me", "/api/hub/chat/demo", "/api/hub/jobs/" + job):
                status, reply = self.call(who, path)
                self.assertEqual(status, 403, (role, path))
                self.assertNotIn("owner secret", str(reply))
                self.assertIn("remove", reply["error"])

    def test_an_old_non_admin_owner_cannot_write_as_the_owner(self):
        job = self.call("token", "/api/hub/chat", {"agent": "demo", "text": "x"})[1]["id"]
        event = {"job_id": job, "type": "checkpoint", "event_id": "mine", "payload": {}}
        self.assertEqual(self.call("token", "/api/ledger", event)[0], 201)
        who = self.legacy("owner", "worker")
        gone = {"job_id": job, "type": "tombstone", "supersedes": "mine"}
        self.assertEqual(self.call(who, "/api/ledger", gone)[0], 403)
        self.assertEqual(self.call(who, "/api/hub/trace",
                                   {"agent": "owner", "session": "s"})[0], 403)
        self.assertEqual([e["event_id"] for e in self.server.inbox.ledger.events(job)], ["mine"])

    def test_an_old_non_admin_owner_is_refused_over_a2a(self):
        server = a2a.make_server(self.server.hub.queue, self.users, ["demo"], port=0)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.legacy("owner", "member")
        url = "http://127.0.0.1:%d/" % server.server_address[1]
        headers = {"Authorization": "Bearer " + self.tokens["owner"],
                   "Content-Type": "application/json"}
        with self.assertRaises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(urllib.request.Request(url, b"{}", headers), timeout=10)
        with refused.exception as error:
            self.assertEqual(error.code, 403)

    def test_the_real_owner_and_an_admin_of_that_name_still_get_in(self):
        self.assertEqual(self.call("token", "/api/me")[1]["name"], "owner")
        self.tokens["owner"] = self.users.add("owner", "admin")
        self.assertEqual(self.call("owner", "/api/me")[0], 200)

    def test_an_old_worker_acts_only_as_the_agent_of_its_name_until_added_again(self):
        who = self.legacy("box-1", "worker")
        claim = {"agent": "claude"}
        self.assertEqual(self.call(who, "/api/claim", claim)[0], 403)
        self.assertEqual(self.call(who, "/api/hub/worker/claim", claim)[0], 403)
        self.assertEqual(self.call(who, "/api/claim", {"agent": "box-1"})[0], 409)  # no such agent
        self.users.remove("box-1")
        self.tokens["box-1"] = self.users.add("box-1", "worker", "claude")
        # past the identity check: the answer is now about the agent itself
        self.assertEqual(self.call(who, "/api/claim", claim)[1], {"error": "Agent is disabled."})

    # ---- look-alike names -----------------------------------------------

    def test_no_name_or_agent_may_end_in_a_newline_or_hold_other_hidden_characters(self):
        for name in ("owner\n", "alice\n", " owner", "owner ", "owner\r\n", "own\u200ber"):
            with self.assertRaises(ValueError, msg=repr(name)):
                self.users.add(name, "member")
        with self.assertRaises(ValueError):
            self.users.add("box", "worker", "claude\n")

    def test_an_old_non_admin_name_ending_in_a_newline_is_refused(self):
        # a member may report under their own name, which here reads as the agent claude
        for name, role in (("owner\n", "member"), ("claude\n", "member"), ("claude\n", "worker")):
            who = self.legacy(name, role)
            status, reply = self.call(who, "/api/me")
            self.assertEqual(status, 403, (name, role))
            self.assertIn("remove", reply["error"])
            self.assertEqual(self.call(who, "/api/hub/trace",
                                       {"agent": name, "session": "s"})[0], 403)
            self.users.remove(name)

    def test_an_old_admin_name_ending_in_a_newline_still_gets_in(self):
        # it may be the only admin, and an admin gains nothing by the name
        who = self.legacy("root\n", "admin")
        self.assertEqual(self.call(who, "/api/me")[0], 200)

    def test_an_old_worker_bound_to_a_name_ending_in_a_newline_is_refused(self):
        # the inbox trims the agent's name, so this worker would file and replace approvals
        # as claude
        job = self.call("token", "/api/hub/chat", {"agent": "demo", "text": "x"})[1]["id"]
        asked = {"job_id": job, "kind": "approval", "agent": "claude", "title": "t",
                 "action": {"do": "a"}, "idempotency_key": "real"}
        real = self.call("token", "/api/needs", asked)[1]["id"]
        who = self.legacy("box", "worker", "claude\n")
        forged = dict(asked, agent="claude\n", action={"do": "b"}, idempotency_key="forged")
        status, reply = self.call(who, "/api/needs", forged)
        self.assertEqual(status, 403, reply)
        self.assertIn("remove", reply["error"])
        self.assertEqual(self.server.inbox.needs.get(real)["state"], "pending")

    def test_an_old_worker_bound_to_such_a_name_is_refused_over_a2a(self):
        server = a2a.make_server(self.server.hub.queue, self.users, ["demo"], port=0)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.legacy("box", "worker", "claude\n")
        request = urllib.request.Request(
            "http://127.0.0.1:%d/" % server.server_address[1], data=b"{}",
            headers={"Authorization": "Bearer " + self.tokens["box"],
                     "Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=10)
        self.assertEqual(caught.exception.code, 403)
        self.assertIn("line break", caught.exception.read().decode())

    def test_other_case_and_look_alike_letters_are_other_people(self):
        job = self.call("token", "/api/hub/chat", {"agent": "demo", "text": "owner secret"})[1]["id"]
        self.drain()
        for name in ("Owner", "\u043ewner", "\uff4fwner"):    # Cyrillic o, fullwidth o
            self.tokens[name] = self.users.add(name, "member")
            self.assertEqual(self.call(name, "/api/me")[1]["name"], name)
            self.assertEqual(self.call(name, "/api/hub/jobs/" + job)[0], 404)
            self.assertNotIn("owner secret", str(self.call(name, "/api/hub/chat/demo?owner=owner")[1]))

    # ---- removing and adding again, which is also how a token is replaced --

    def test_a_name_added_again_keeps_its_history_and_the_old_token_stops(self):
        old = self.tokens["carol"] = self.users.add("carol", "member")
        job = self.call("carol", "/api/hub/chat", {"agent": "demo", "text": "hers"})[1]["id"]
        self.users.remove("carol")
        self.tokens["carol"] = self.users.add("carol", "member")
        self.assertEqual(self.call("carol", "/api/hub/jobs/" + job)[0], 200)
        self.tokens["old"] = old
        self.assertEqual(self.call("old", "/api/me")[0], 401)
        self.assertEqual(self.users.list()["carol"], "member")   # roles only, no hash


if __name__ == "__main__":
    unittest.main()
