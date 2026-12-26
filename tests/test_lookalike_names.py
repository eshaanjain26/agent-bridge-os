"""Policy: look-alike names are allowed. A name that differs from another in case, or uses
look-alike letters, is its own name: not refused and not warned about. Only the exact name
`owner` is reserved, and names with line breaks or hidden characters are still refused."""
import contextlib
import io
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_members  # noqa: E402
from abos import __main__ as cli  # noqa: E402
from abos import a2a, rbac  # noqa: E402

# case variants, Cyrillic o, Cyrillic ie, fullwidth o
LIKE_OWNER = ("Owner", "OWNER", "\u043ewner", "own\u0435r", "\uff4fwner")
NON_ADMIN = ("member", "viewer", "worker", "operator")


class LookAlikeNameTest(unittest.TestCase):
    setUp = test_members.MemberTest.setUp
    call, drain = test_members.MemberTest.call, test_members.MemberTest.drain

    def add(self, name, role, agent=None):
        self.tokens[name] = self.server.users.add(name, role, agent)
        return name

    def test_owner_look_alikes_may_have_any_role_and_sign_in_unflagged(self):
        for role in NON_ADMIN + ("admin",):
            plain = self.call(self.add("plain-" + role, role), "/api/me")[1]
            for name in LIKE_OWNER:
                status, me = self.call(self.add(name, role), "/api/me")
                self.assertEqual(status, 200, (name, role, me))
                # the same answer an ordinary name gets: no extra warning field
                self.assertEqual(me, dict(plain, name=name), (name, role))
                self.server.users.remove(name)

    def test_the_command_line_adds_them_without_a_warning(self):
        def add(name):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(["--data", self.server.store.dir, "users", "add", name, "member"])
            return code, err.getvalue()

        plain = add("plain")
        for name in LIKE_OWNER:
            self.assertEqual(add(name), plain, name)
            self.assertIn(name, self.server.users.list())

    def test_a_look_alike_owner_is_not_refused_over_a2a(self):
        server = a2a.make_server(self.server.hub.queue, self.server.users, ["demo"], port=0)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        url = "http://127.0.0.1:%d/" % server.server_address[1]
        for name in LIKE_OWNER:
            self.add(name, "member")
            headers = {"Authorization": "Bearer " + self.tokens[name],
                       "Content-Type": "application/json"}
            try:
                with urllib.request.urlopen(urllib.request.Request(url, b"{}", headers),
                                            timeout=10) as reply:
                    status = reply.status
            except urllib.error.HTTPError as error:
                with error:
                    status = error.code
            self.assertNotIn(status, (401, 403), name)

    def test_a_look_alike_member_reports_under_their_own_name(self):
        for name in LIKE_OWNER + ("cl\u0430ude",):      # Cyrillic a
            self.add(name, "member")
            status, reply = self.call(name, "/api/hub/trace",
                                      {"agent": name, "session": "s", "detail": "d"})
            self.assertEqual(status, 200, (name, reply))

    def test_a_member_named_like_an_agent_in_another_case_reports_as_itself(self):
        self.add("box", "worker", "scout")
        for name in ("Claude", "CLAUDE", "Demo", "Scout"):     # board, board, hub, worker token
            self.add(name, "member")
            status, reply = self.call(name, "/api/hub/trace",
                                      {"agent": name, "session": "s", "detail": "d"})
            self.assertEqual(status, 200, (name, reply))
            # still not allowed to report as the agent itself
            status, reply = self.call(name, "/api/hub/trace",
                                      {"agent": name.lower(), "session": "s", "detail": "d"})
            self.assertEqual(status, 403, (name, reply))
        self.assertEqual([e["agent"] for e in self.server.hub.trace.events()],
                         ["Claude", "CLAUDE", "Demo", "Scout"])

    def test_a_worker_may_be_bound_to_a_look_alike_of_an_agent(self):
        for number, agent in enumerate(("Claude", "cl\u0430ude")):
            name = self.add("box-%d" % number, "worker", agent)
            self.assertEqual(self.server.users.agent_of(name), agent)
            self.assertEqual(self.call(name, "/api/me")[0], 200)

    def test_the_exact_name_owner_is_still_reserved(self):
        for role in NON_ADMIN:
            with self.assertRaises(ValueError, msg=role):
                self.server.users.add("owner", role)
        self.add("owner", "admin")

    def test_line_breaks_and_hidden_characters_are_still_refused(self):
        users = rbac.Users(self.server.store.dir)
        for base in ("owner", "Owner", "\u043ewner"):
            for name in (base + "\n", base + "\r\n", base + "\t", base + "\x00",
                         base + "\u200b", "\u202e" + base, " " + base):
                for role in NON_ADMIN + ("admin",):
                    with self.assertRaises(ValueError, msg=repr((name, role))):
                        users.add(name, role)
                with self.assertRaises(ValueError, msg=repr(name)):
                    users.add("box", "worker", name)


if __name__ == "__main__":
    unittest.main()
