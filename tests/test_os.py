"""Hardware detection, model admission, adapters, RBAC, export, backup, MCP, A2A.

Hardware is simulated through hardware.Probes; no real model or vendor is called.
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from abos import a2a, adapters, backup, export, hardware, mcp, models, rbac, server  # noqa: E402
from abos.store import Store  # noqa: E402
from bridgeq import worker  # noqa: E402
from bridgeq.queue import Queue  # noqa: E402

GB = hardware.GB
PROFILES = (8, 16, 32, 64, 128)


class FakeProbes(hardware.Probes):
    def __init__(self, system="Darwin", machine="arm64", ram=16, outputs=None, files=None):
        self._system, self._machine, self.ram = system, machine, ram
        self.outputs, self.files = outputs or {}, files or {}

    def system(self):
        return self._system

    def release(self):
        return "1.0"

    def machine(self):
        return self._machine

    def processor(self):
        return "cpu"

    def cpu_count(self):
        return 8

    def sysconf_ram(self):
        return self.ram * GB

    def windows_memory(self):
        return self.ram * GB, self.ram * GB // 2

    def read(self, path):
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path]

    def glob(self, pattern):
        return [p for p in self.files if "mem_info_vram_total" in p]

    def run(self, command):
        return self.outputs.get(command[0])

    def disk(self, path):
        return 1000 * GB, 400 * GB


def machine(ram, **kw):
    return hardware.detect(probes=FakeProbes(ram=ram, **kw))


class FakeRuntime:
    def __init__(self, sizes, loaded=()):
        self.sizes, self.resident, self.calls = sizes, list(loaded), []

    def installed(self):
        return [{"name": n, "size_gb": s} for n, s in self.sizes.items()]

    def loaded(self):
        return [{"name": n, "size_gb": models.footprint({"size_gb": self.sizes[n]}),
                 "pool": "system", "expires": str(i)} for i, n in enumerate(self.resident)]

    def load(self, name):
        self.resident.append(name)
        self.calls.append(("load", name))

    def unload(self, name):
        self.resident.remove(name)
        self.calls.append(("unload", name))

    def generate(self, name, prompt, timeout=0):
        return "out:" + prompt.split("\n\n", 1)[-1], {}


class Temp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def path(self, *parts):
        return os.path.join(self.tmp, *parts)


class HardwareTest(unittest.TestCase):
    def test_each_profile_and_platform(self):
        for ram in PROFILES:
            for system, arch in (("Darwin", "arm64"), ("Linux", "x86_64"), ("Windows", "AMD64")):
                hw = machine(ram, system=system, machine=arch)
                self.assertEqual((hw["ram_total_gb"], hw["os"], hw["cpu_cores"]), (ram, system, 8))
                self.assertEqual(hw["disk_free_gb"], 400)

    def test_gpu_kinds(self):
        self.assertTrue(machine(16)["gpus"][0]["unified"])
        nvidia = machine(32, system="Linux", machine="x86_64",
                         outputs={"nvidia-smi": "RTX 4090, 24564\n"})
        self.assertEqual(nvidia["gpus"][0]["vram_gb"], 23.99)
        vram = "/sys/class/drm/card0/device/mem_info_vram_total"
        amd = machine(32, system="Linux", machine="x86_64", files={vram: str(16 * GB)})
        self.assertEqual(amd["gpus"][0]["vram_gb"], 16)

    def test_available_and_container_limit(self):
        vm = ("Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
              "Pages free: 65536.\nPages inactive: 65536.\n")
        self.assertEqual(machine(16, outputs={"vm_stat": vm})["ram_available_gb"], 2)
        hw = machine(64, system="Linux", machine="x86_64", files={
            "/proc/meminfo": "MemAvailable: 52428800 kB\n",
            "/sys/fs/cgroup/memory.max": str(8 * GB),
            "/sys/fs/cgroup/memory.current": str(2 * GB)})
        self.assertEqual((hw["ram_total_gb"], hw["ram_available_gb"]), (8, 6))

    def test_memory_pressure_drops_inactive_pages(self):
        vm = ("Mach Virtual Memory Statistics: (page size of 16384 bytes)\n"
              "Pages free: 65536.\nPages inactive: 196608.\nPages speculative: 65536.\n")
        for level, name, gb in (("1", "normal", 5), ("2", "warning", 2), ("4", "critical", 2),
                                (None, None, 5), ("junk", None, 5)):
            outputs = {"vm_stat": vm}
            if level:
                outputs["sysctl"] = level + "\n"
            hw = machine(16, outputs=outputs)
            self.assertEqual((hw["memory_pressure"], hw["ram_available_gb"]), (name, gb), level)
            self.assertEqual(any("pressure" in w for w in hw["warnings"]), gb == 2, level)

    def test_unknown_stays_unknown(self):
        class Broken(FakeProbes):
            def sysconf_ram(self):
                raise OSError()
        hw = hardware.detect(probes=Broken())
        self.assertIsNone(hw["ram_total_gb"])
        self.assertTrue(hw["warnings"])
        with self.assertRaises(models.NotEnoughMemory):
            models.plan(hw)

    def test_real_machine(self):
        hw = hardware.detect()
        self.assertGreater(hw["ram_total_gb"], 0)
        self.assertGreater(hw["cpu_cores"], 0)


class ModelTest(unittest.TestCase):
    def test_plan_scales_and_never_overcommits(self):
        counts = []
        for ram in PROFILES:
            plan = models.plan(machine(ram))
            used = sum(m["footprint_gb"] for m in plan["resident"])
            self.assertLessEqual(used, plan["budgets_gb"]["system"], ram)
            self.assertLess(plan["budgets_gb"]["system"], ram)
            counts.append(len(models.CATALOG) - len(plan["too_large"]))
        self.assertEqual(counts, sorted(counts))
        self.assertLess(counts[0], counts[-1])

    def test_discrete_gpu_pool(self):
        hw = machine(32, system="Linux", machine="x86_64", outputs={"nvidia-smi": "X, 24576\n"})
        pools = {m["name"]: m["pool"] for m in models.plan(hw)["resident"]}
        self.assertEqual((pools["qwen2.5:32b"], pools["qwen2.5:14b"]), ("system", "gpu"))

    def test_manager_per_profile(self):
        sizes = {"small": 2.0, "mid": 9.0, "big": 43.0}
        expected = {8: (None, "too large"), 16: (["small"], None), 32: ([], None),
                    64: ([], None), 128: ([], None)}
        for ram, (evicted, error) in expected.items():
            runtime = FakeRuntime(sizes, ["small"])
            manager = models.ModelManager(runtime, lambda: machine(ram))
            if error:
                with self.assertRaises(models.ModelTooLarge):
                    manager.ensure("mid")
                self.assertEqual(runtime.calls, [])
            else:
                self.assertEqual(manager.ensure("mid")["evicted"], evicted, ram)

    def test_priority_and_reuse(self):
        config = [{"name": "keep", "size_gb": 2, "priority": 5}, {"name": "old", "size_gb": 2},
                  {"name": "new", "size_gb": 2}]
        runtime = FakeRuntime({"keep": 2, "old": 2, "new": 2}, ["keep", "old"])
        manager = models.ModelManager(runtime, lambda: machine(10), config)
        self.assertEqual(manager.ensure("new")["evicted"], ["old"])
        self.assertFalse(manager.ensure("new")["loaded"])

    def test_low_available_memory_defers(self):
        vm = "(page size of 16384 bytes)\nPages free: 65536.\n"    # 1 GB free
        manager = models.ModelManager(FakeRuntime({"mid": 9.0}),
                                      lambda: machine(64, outputs={"vm_stat": vm}))
        with self.assertRaises(models.NotEnoughMemory):
            manager.ensure("mid")

    def test_plan_prefers_installed_and_untagged_names_match(self):
        runtime = FakeRuntime({"m:latest": 1.0})
        self.assertEqual(models.available_models(None, runtime)[1], "installed")
        self.assertEqual(models.available_models(None, FakeRuntime({}))[1], "catalog")
        manager = models.ModelManager(runtime, lambda: machine(16))
        self.assertEqual(manager.ensure("m")["model"], "m:latest")

    def test_runtime_must_be_local(self):
        with self.assertRaises(ValueError):
            models.OllamaRuntime("http://example.com:11434")


class AdapterTest(Temp):
    def test_split_keeps_every_character(self):
        text = ("para one. " * 30 + "\n\n" + "x" * 500 + " end\n") * 3
        pieces = adapters.split_text(text, 200)
        self.assertEqual("".join(pieces), text)
        self.assertTrue(all(0 < len(p) <= 200 for p in pieces))

    def test_yields_then_resumes_without_redoing(self):
        clock, saved, seen = [0.0], [], []

        def work(unit):
            seen.append(unit)
            clock[0] += 40
            return unit

        request = {"deadline_seconds": 100, "checkpoint": None}
        reply = adapters.run_units(request, saved.append, list("abcde"), work, lambda: clock[0])
        while reply.get("continue"):
            request["checkpoint"] = saved[-1]
            reply = adapters.run_units(request, saved.append, list("abcde"), work,
                                       lambda: clock[0])
        self.assertEqual(reply["result"], list("abcde"))
        self.assertEqual(seen, list("abcde"))

    def test_ollama_adapter(self):
        request = {"payload": {"prompt": "sum", "items": ["a", "b"]}, "title": "t",
                   "context": "", "checkpoint": {"outputs": ["done"]}, "deadline_seconds": 100}
        reply = adapters.ollama(request, {"model": "m"}, lambda _: None,
                                FakeRuntime({"m": 1.0}), lambda: machine(16))
        self.assertEqual(reply["result"], ["done", "out:b"])

    def test_plugin_through_real_worker(self):
        with open(self.path("myplugin.py"), "w") as handle:
            handle.write("def run(request, options, save):\n"
                         "    n = (request['checkpoint'] or {}).get('n', 0) + 1\n"
                         "    save({'n': n})\n"
                         "    return {'result': n} if n == 30 else {'continue': True}\n")
        queue = Queue(self.path("q.db"), {"max_continuations": None})
        job = queue.submit({"agent": "a", "title": "long"})
        config = {"adapter": "myplugin:run", "options": {"plugin_dir": self.tmp}}
        for _ in range(30):
            worker.run_one(queue, "a", config)
        done = queue.get(job)
        self.assertEqual((done["status"], done["result"]), ("done", 30), done["reason"])


class QueueTest(Temp):
    def test_cap_still_applies_without_progress(self):
        queue = Queue(self.path("q.db"), {"max_continuations": None})
        job = queue.submit({"agent": "a"})
        for _ in range(21):
            claimed = queue.claim("a", "w")
            queue.yield_(job, claimed["lease_token"])
        self.assertEqual(queue.get(job)["reason"], "too_many_continuations")

    def test_cancel_drops_lease(self):
        queue = Queue(self.path("q.db"))
        job = queue.submit({"agent": "a"})
        token = queue.claim("a", "w")["lease_token"]
        self.assertTrue(queue.cancel(job))
        self.assertFalse(queue.heartbeat(job, token))
        self.assertFalse(queue.cancel(job))


def call(port, path, token=None, body=None, headers=None):
    request = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path),
                                     data=None if body is None else json.dumps(body).encode())
    request.add_header("Content-Type", "application/json")
    request.add_header("X-ABOS", "1")
    if token:
        request.add_header("Authorization", "Bearer " + token)
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=10) as reply:
            return reply.status, json.loads(reply.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def start(test, srv):
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    test.addCleanup(srv.server_close)
    test.addCleanup(srv.shutdown)
    return srv.server_address[1]


class RbacTest(Temp):
    def test_off_until_first_user_then_enforced(self):
        port = start(self, server.make_server(0, self.tmp))
        self.assertEqual(call(port, "/api/tasks")[0], 200)
        users = rbac.Users(self.tmp)
        with self.assertRaises(ValueError):
            users.add("v", "viewer")
        admin, viewer = users.add("root", "admin"), users.add("v", "viewer")
        task = {"title": "t", "agent": "claude"}
        self.assertEqual(call(port, "/api/tasks")[0], 401)
        self.assertEqual(call(port, "/api/tasks", "wrong")[0], 401)
        self.assertEqual(call(port, "/api/tasks", viewer)[0], 200)
        self.assertEqual(call(port, "/api/tasks", viewer, task)[0], 403)
        self.assertEqual(call(port, "/api/audit", viewer)[0], 403)
        self.assertEqual(call(port, "/api/tasks", admin, task)[0], 201)
        with self.assertRaises(ValueError):
            users.remove("root")
        with open(users.path) as handle:
            self.assertNotIn(admin, handle.read())

    def test_damaged_file_denies(self):
        with open(self.path("users.json"), "w") as handle:
            handle.write("{broken")
        users = rbac.Users(self.tmp)
        self.assertTrue(users.enabled())
        self.assertIsNone(users.authenticate("Bearer x"))


# Every /api route on the main server, with the lowest role allowed to use it.
ROUTES = (
    ("viewer", "/api/health", None), ("viewer", "/api/agents", None),
    ("viewer", "/api/tasks", None), ("viewer", "/api/tasks/nope", None),
    ("viewer", "/api/metrics", None), ("viewer", "/api/mesh", None),
    ("viewer", "/api/config", None), ("viewer", "/api/diagrams", None),
    ("viewer", "/api/external", None), ("viewer", "/api/vault/graph", None),
    ("viewer", "/api/vault/search?q=x", None), ("viewer", "/api/vault/note/nope", None),
    ("viewer", "/api/vault/pack/nope", None), ("viewer", "/api/unknown", None),
    ("operator", "/api/audit", None),
    ("worker", "/api/claim", {"agent": "claude"}),
    ("worker", "/api/tasks/nope/heartbeat", {}), ("worker", "/api/tasks/nope/complete", {}),
    ("worker", "/api/tasks/nope/fail", {}), ("worker", "/api/tasks/nope/checkpoint", {}),
    ("operator", "/api/tasks", {"title": "t", "agent": "claude"}),
    ("operator", "/api/vault/notes", {}), ("operator", "/api/demo", {}),
    ("operator", "/api/demo/clear", {}),
    ("admin", "/api/agents/claude", {}), ("admin", "/api/agents/claude/key", {}),
    ("admin", "/api/agents/claude/key/rotate", {}),
    ("admin", "/api/agents/claude/key/validate", {}),
    ("admin", "/api/agents/claude/key/delete", {}), ("admin", "/api/settings", {}),
    ("admin", "/api/unknown", {}),
)


class RouteAuthTest(Temp):
    def test_every_route_with_and_without_a_token(self):
        port = start(self, server.make_server(0, self.tmp))
        users = rbac.Users(self.tmp)
        order = ("admin", "operator", "worker", "viewer")  # most to least powerful
        tokens = {role: users.add(role, role, "claude" if role == "worker" else None)
                  for role in order}
        for needed, path, body in ROUTES:
            with self.subTest(path=path, post=body is not None):
                self.assertEqual(call(port, path, body=body)[0], 401)
                self.assertEqual(call(port, path, "wrong", body)[0], 401)
                for role in order:
                    status = call(port, path, tokens[role], body)[0]
                    if order.index(role) <= order.index(needed):
                        self.assertNotIn(status, (401, 403, 500), role)
                    else:
                        self.assertEqual(status, 403, role)


# Runs core.js in node with a stand-in browser: six requests at once, as the dashboard does.
PROMPT_SCRIPT = """
const fs = require('fs');
const source = fs.readFileSync(process.argv[1], 'utf8');
let answers, asked, store;
globalThis.sessionStorage = {
  getItem: (k) => k in store ? store[k] : null, setItem: (k, v) => { store[k] = v; } };
globalThis.window = { prompt: () => { asked += 1; return answers.shift() ?? null; } };
globalThis.fetch = async (path, options) => {
  const ok = (options.headers || {}).Authorization === 'Bearer good';
  return { status: ok ? 200 : 401, ok, json: async () => ok ? {} : { error: 'no' } };
};
(async () => {
  const out = [];
  for (const given of [['good'], [], ['bad', 'good'], ['bad']]) {
    const { api } = await import('data:text/javascript,' + encodeURIComponent(
      source + '//' + out.length));
    answers = [...given]; asked = 0; store = {};
    const results = await Promise.allSettled([1, 2, 3, 4, 5, 6].map(() => api('/api/x')));
    out.push([asked, results.filter((r) => r.status === 'fulfilled').length]);
  }
  console.log(JSON.stringify(out));
})();
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TokenPromptTest(unittest.TestCase):
    def test_parallel_requests_share_one_prompt(self):
        core = os.path.join(server.STATIC, "js", "core.js")
        done = subprocess.run(["node", "-e", PROMPT_SCRIPT, core], capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        # [prompts, successes]: right token, cancel, wrong then right, wrong then cancel
        self.assertEqual(json.loads(done.stdout), [[1, 6], [1, 0], [2, 6], [2, 0]])


class ExportBackupTest(Temp):
    def seed(self):
        store = Store(self.path("data"))
        store.audit("=cmd()", agent="claude")
        store.set_secret("claude", "not-a-real-key")
        Queue(self.path("data", "bridgeq.db")).submit({"agent": "a", "title": "kept"})
        return store

    def test_export(self):
        manifest = export.export_audit(self.seed(), self.path("a.csv"), "csv")
        self.assertEqual((manifest["rows"], manifest["chain_intact"]), (1, True))
        with open(self.path("a.csv")) as handle:
            self.assertIn("'=cmd()", handle.read())
        with self.assertRaises(FileExistsError):
            export.export_audit(Store(self.path("data")), self.path("a.csv"), "csv")

    def test_backup_restore(self):
        self.seed()
        os.makedirs(self.path("vault"))
        with open(self.path("vault", "n.md"), "w") as handle:
            handle.write("note")
        backup.create(self.path("data"), self.path("b.zip"), vault_dir=self.path("vault"))
        self.assertEqual(backup.verify(self.path("b.zip"))[1], [])
        backup.restore(self.path("b.zip"), self.path("new"))
        self.assertFalse(os.path.exists(self.path("new", "secrets.json")))
        self.assertTrue(os.path.exists(self.path("new", "vault-external", "n.md")))
        self.assertEqual(Queue(self.path("new", "bridgeq.db")).metrics()["depth"],
                         {"a": {"queued": 1}})
        with self.assertRaises(ValueError):
            backup.restore(self.path("b.zip"), self.path("new"))
        with self.assertRaises(ValueError):
            backup.create(self.path("data"), self.path("data", "in.zip"))

    def test_backup_secrets_need_a_second_flag(self):
        self.seed()
        data = self.path("data")
        shutil.copy(os.path.join(data, "secrets.json"), os.path.join(data, "secrets.json.bak"))
        with self.assertRaises(ValueError):
            backup.create(data, self.path("no.zip"), include_secrets=True)
        self.assertFalse(os.path.exists(self.path("no.zip")))
        # A vault folder that contains the data folder must not smuggle the keys in.
        backup.create(data, self.path("plain.zip"), vault_dir=self.tmp)
        with zipfile.ZipFile(self.path("plain.zip")) as archive:
            self.assertFalse([n for n in archive.namelist() if "secrets.json" in n])
        base = [sys.executable, "-m", "abos", "--data", data, "backup"]
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

        def run(*args):
            return subprocess.run(base + list(args), cwd=root, capture_output=True,
                                  text=True, timeout=60)

        refused = run(self.path("cli-no.zip"), "--include-secrets")
        self.assertEqual(refused.returncode, 1)
        self.assertIn("--accept-plaintext-secrets", refused.stderr)
        self.assertFalse(os.path.exists(self.path("cli-no.zip")))
        allowed = run(self.path("yes.zip"), "--include-secrets", "--accept-plaintext-secrets")
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        self.assertIn("WARNING", allowed.stderr)
        self.assertNotIn("not-a-real-key", allowed.stdout + allowed.stderr)
        with zipfile.ZipFile(self.path("yes.zip")) as archive:
            self.assertIn("secrets.json", archive.namelist())

    def test_restore_rejects_tampering(self):
        for name, digest in (("../escape", None), ("ok", "0" * 64)):
            path = self.path("bad%d.zip" % (digest is None))
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr(name, b"x")
                archive.writestr("manifest.json", json.dumps({"files": {name: digest or
                    "2d711642b726b04401627ca9fbac32f5c8530fb1903cc4db02258717921a4881"}}))
            with self.assertRaises(ValueError):
                backup.restore(path, self.path("out"))
        self.assertFalse(os.path.exists(self.path("escape")))


class ProtocolTest(Temp):
    def test_mcp_session(self):
        queue = Queue(self.path("q.db"))
        lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
                  "params": {"protocolVersion": "2025-03-26"}},
                 {"jsonrpc": "2.0", "method": "notifications/initialized"},
                 {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                 {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                  "params": {"name": "submit_job", "arguments": {"agent": "a", "title": "t"}}},
                 {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                  "params": {"name": "get_job", "arguments": {"id": "nope"}}}]
        out = io.StringIO()
        mcp.serve(queue, io.StringIO("".join(json.dumps(m) + "\n" for m in lines) + "junk\n"), out)
        replies = [json.loads(x) for x in out.getvalue().splitlines()]
        self.assertEqual([r.get("id") for r in replies], [1, 2, 3, 4, None])
        self.assertEqual(replies[0]["result"]["protocolVersion"], "2025-03-26")
        job = json.loads(replies[2]["result"]["content"][0]["text"])["id"]
        self.assertFalse(queue.get(job)["retry_safe"])
        self.assertTrue(replies[3]["result"]["isError"])

    def test_a2a(self):
        users, queue = rbac.Users(self.tmp), Queue(self.path("q.db"))
        with self.assertRaises(ValueError):
            a2a.make_server(queue, users, ["a"], 0)
        admin, viewer = users.add("root", "admin"), users.add("v", "viewer")
        other = users.add("op", "operator")
        port = start(self, a2a.make_server(queue, users, ["a"], 0))
        self.assertEqual(call(port, "/.well-known/agent-card.json")[0], 200)

        def rpc(token, method, params, headers=None):
            return call(port, "/", token, {"jsonrpc": "2.0", "id": 1, "method": method,
                                           "params": params}, headers)

        send = {"message": {"messageId": "m1", "parts": [{"kind": "text", "text": "hi"}]}}
        self.assertEqual(rpc(None, "message/send", send)[0], 401)
        self.assertEqual(rpc(admin, "message/send", send, {"Origin": "http://evil"})[0], 403)
        self.assertIn("error", rpc(viewer, "message/send", send)[1])
        task = rpc(admin, "message/send", send)[1]["result"]
        self.assertEqual(task["status"]["state"], "submitted")
        self.assertEqual(rpc(admin, "message/send", send)[1]["result"]["id"], task["id"])
        self.assertIn("error", rpc(other, "tasks/get", {"id": task["id"]})[1])
        done = rpc(admin, "tasks/cancel", {"id": task["id"]})[1]["result"]
        self.assertEqual(done["status"]["state"], "canceled")
        bad = {"message": dict(send["message"], metadata={"agent": "not-open"})}
        self.assertIn("error", rpc(admin, "message/send", bad)[1])


if __name__ == "__main__":
    unittest.main()
