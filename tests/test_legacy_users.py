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

    def legacy(self, name, role):
        token = "abos_legacy-%s-%s" % (name, role)
        data = self.users._load()
        data[name] = {"role": role, "hash": rbac._hash(token)}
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


if __name__ == "__main__":
    unittest.main()
