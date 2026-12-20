import io
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bridgeq import context, dashboard, worker              # noqa: E402
from bridgeq.__main__ import expand, from_message, main     # noqa: E402
from bridgeq.queue import Backpressure, Queue, chunk        # noqa: E402


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.clock = Clock()
        self.q = Queue(self.tmp / "q.db", {"backoff_seconds": 0}, clock=self.clock)

    def add(self, **spec):
        return self.q.submit(dict({"agent": "a"}, **spec))

    def claim(self, **kw):
        return self.q.claim("a", "w", **dict({"concurrency": 10}, **kw))

    def finish(self, job, result="ok", **kw):
        return self.q.complete(job["id"], job["lease_token"], result, **kw)


class QueueTest(Base):
    def test_persists_and_orders_by_priority(self):
        low, high = self.add(), self.add(priority=5)
        self.q = Queue(self.q.path, clock=self.clock)
        self.assertEqual([self.claim()["id"], self.claim()["id"]], [high, low])
        self.assertIsNone(self.claim())

    def test_unit_is_capped_under_five_minutes(self):
        self.assertLess(self.q.get(self.add(timeout_s=3600))["timeout_s"], 300)

    def test_batch_is_atomic_and_dependencies_order_work(self):
        with self.assertRaises(ValueError):
            self.q.submit_batch([{"agent": "a"}, {"agent": "a", "after": ["nope"]}])
        self.assertIsNone(self.claim())
        first, second = self.q.submit_batch(
            [{"agent": "a", "key": "x"}, {"agent": "a", "after": ["x"]}])
        job = self.claim()
        self.assertEqual(job["id"], first)
        self.assertIsNone(self.claim())
        self.finish(job, "one")
        self.assertEqual(self.claim()["dep_results"], {first: "one"})

    def test_lanes_serialize_but_independent_jobs_run_in_parallel(self):
        a, _, c = self.add(lane="repo"), self.add(lane="repo"), self.add()
        self.assertEqual([self.claim()["id"], self.claim()["id"]], [a, c])
        self.assertIsNone(self.claim())

    def test_concurrency_and_rate_limit(self):
        for _ in range(3):
            self.add()
        job = self.claim(concurrency=1, per_minute=2)
        self.assertIsNone(self.claim(concurrency=1, per_minute=2))
        self.finish(job)
        self.finish(self.claim(concurrency=1, per_minute=2))
        self.assertIsNone(self.claim(concurrency=1, per_minute=2))
        self.clock.now += 61
        self.assertIsNotNone(self.claim(concurrency=1, per_minute=2))

    def test_backpressure_rejects_whole_batch(self):
        self.q.limits["max_queued_per_agent"] = 2
        with self.assertRaises(Backpressure):
            self.q.submit_batch([{"agent": "a"}] * 3)
        self.assertEqual(self.q.metrics()["depth"], {})

    def test_idempotency_key(self):
        self.assertEqual(self.add(idempotency_key="k"), self.add(idempotency_key="k"))

    def test_expired_lease_resumes_from_checkpoint_and_fences_old_worker(self):
        job_id = self.add()
        old = self.claim()
        self.q.heartbeat(job_id, old["lease_token"], checkpoint={"step": 3})
        self.clock.now += 61
        new = self.claim()
        self.assertEqual(new["checkpoint"], {"step": 3})
        self.assertFalse(self.finish(old, "stale"))
        self.assertFalse(self.q.heartbeat(job_id, old["lease_token"]))
        self.assertTrue(self.finish(new))

    def test_unsafe_work_is_never_rerun(self):
        job_id = self.add(retry_safe=False)
        self.claim()
        self.clock.now += 61
        self.assertIsNone(self.claim())
        self.assertIn("not_retry_safe", self.q.get(job_id)["reason"])

    def test_dead_letter_cascade_and_requeue(self):
        first, second = self.q.submit_batch(
            [{"agent": "a", "key": "x", "max_attempts": 1}, {"agent": "a", "after": ["x"]}])
        job = self.claim()
        self.q.fail(job["id"], job["lease_token"], "boom")
        self.assertEqual(self.q.get(first)["reason"], "boom")
        self.assertIn("dependency_failed", self.q.get(second)["reason"])
        self.assertFalse(self.q.requeue(second))
        with self.assertRaises(ValueError):
            self.add(after=[first])
        self.assertTrue(self.q.requeue(first))
        self.assertEqual(self.q.get(second)["status"], "queued")

    def test_cache_is_opt_in_and_skips_side_effects(self):
        spec = {"title": "t", "cache": True}
        self.add(**spec)
        self.finish(self.claim(), {"n": 1})
        hit = self.q.get(self.add(**spec))
        self.assertEqual((hit["status"], hit["result"], hit["cached"]), ("done", {"n": 1}, 1))
        for change in ({"context": "new"}, {"retry_safe": False}, {"cache": False}):
            self.assertEqual(self.q.get(self.add(**dict(spec, **change)))["status"], "queued")

    def test_spawn_needs_authorization_and_respects_depth(self):
        plain = self.add()
        self.finish(self.claim(), spawn=[{"title": "kid"}])
        self.assertEqual(self.q.get(plain)["reason"], "spawn_not_authorized")

        self.q.limits["max_depth"] = 1
        parent = self.add(allow_spawn=True)
        self.finish(self.claim(), spawn=[{"title": "kid", "allow_spawn": True}])
        self.assertEqual(self.q.get(parent)["status"], "waiting")
        kid = self.claim()
        self.assertEqual(kid["depth"], 1)
        self.finish(kid, spawn=[{"title": "grandkid"}])
        self.assertEqual(self.q.get(kid["id"])["reason"], "spawn_depth_exceeded")
        again = self.claim()
        self.assertEqual(again["id"], parent)
        self.assertEqual(again["child_results"][0]["status"], "dead")

    def test_spawn_child_limit_and_bad_spec(self):
        for specs, reason in (([{}] * 9, "too_many"), (["junk"], "spawn_rejected"),
                              ([{}, {"after": ["nope"]}], "spawn_rejected")):
            parent = self.add(allow_spawn=True)
            self.finish(self.claim(), spawn=specs)
            self.assertIn(reason, self.q.get(parent)["reason"])
        self.assertIsNone(self.claim())

    def test_chunking(self):
        units = chunk({"agent": "a", "title": "t"}, list(range(10)), 60, unit_seconds=240)
        self.assertEqual([len(u["payload"]["items"]) for u in units], [4, 4, 2])
        self.assertEqual(units[1]["after"], [units[0]["key"]])
        self.assertEqual(len(self.q.submit_batch(units)), 3)
        self.assertNotIn("after", chunk({"agent": "a"}, [1, 2], 200, parallel=True)[1])
        with self.assertRaises(ValueError):
            chunk({"agent": "a"}, [1], 400)


AGENT = r"""
import json, os, sys, time
request = json.load(sys.stdin)
mode = request["payload"]["mode"]
def save(value):
    with open(request["checkpoint_file"], "w") as f:
        json.dump(value, f)
if mode == "resume":
    if request["checkpoint"] is None:
        save({"step": 1}); time.sleep(30)
    print(json.dumps({"result": request["checkpoint"]["step"]}))
elif mode == "hang":
    time.sleep(30)
elif mode == "limited":
    sys.exit(75)
elif mode == "crash":
    sys.exit("kaboom")
elif mode == "yield":
    if request["checkpoint"] is None:
        save({"half": True}); print(json.dumps({"continue": True}))
    else:
        print("finished")
elif mode == "spawn":
    if request["can_spawn"]:
        print(json.dumps({"result": None,
                          "spawn": [{"title": "k", "payload": {"mode": "echo"}}]}))
    else:
        print(json.dumps({"result": [c["result"] for c in request["child_results"]]}))
else:
    print("echo")
"""


class WorkerTest(Base):
    def setUp(self):
        super().setUp()
        self.q = Queue(self.tmp / "w.db", {"backoff_seconds": 0})
        script = self.tmp / "agent.py"
        script.write_text(AGENT)
        self.config = {"cmd": [sys.executable, str(script)]}

    def run_one(self, **kw):
        return worker.run_one(self.q, "a", self.config, beat_s=0.05, **kw)

    def job(self, mode, **spec):
        return self.add(payload={"mode": mode}, **spec)

    def test_timeout_resumes_from_checkpoint(self):
        job_id = self.job("resume", timeout_s=2, max_attempts=1)
        self.run_one()
        self.assertEqual(self.q.get(job_id)["status"], "queued")
        self.run_one()
        self.assertEqual(self.q.get(job_id)["result"], 1)

    def test_hang_without_progress_is_dead_lettered(self):
        job_id = self.job("hang", timeout_s=0.3, max_attempts=2)
        started = time.time()
        self.run_one()
        self.run_one()
        self.assertLess(time.time() - started, 10)
        self.assertIn("timeout", self.q.get(job_id)["reason"])

    def test_crash_reason_is_kept(self):
        job_id = self.job("crash", max_attempts=1)
        self.run_one()
        self.assertIn("kaboom", self.q.get(job_id)["reason"])

    def test_missing_command_does_not_crash_worker(self):
        job_id = self.job("echo", max_attempts=1)
        self.config = {"cmd": [str(self.tmp / "missing")]}
        self.run_one()
        self.assertIn("worker_error", self.q.get(job_id)["reason"])

    def test_rate_limit_cools_the_agent_down(self):
        job_id = self.job("limited")
        self.job("echo")
        self.run_one()
        job = self.q.get(job_id)
        self.assertEqual((job["status"], job["attempts"]), ("queued", 0))
        self.assertIsNone(self.run_one())

    def test_voluntary_yield(self):
        job_id = self.job("yield", max_attempts=1)
        self.run_one()
        self.run_one()
        self.assertEqual(self.q.get(job_id)["result"], "finished")

    def test_spawn_divide_and_collect(self):
        job_id = self.job("spawn", allow_spawn=True)
        for _ in range(3):
            self.run_one()
        self.assertEqual(self.q.get(job_id)["result"], ["echo"])

    def test_shutdown_releases_job(self):
        job_id = self.job("hang")
        stop = threading.Event()
        stop.set()
        self.run_one(stop=stop)
        job = self.q.get(job_id)
        self.assertEqual((job["status"], job["attempts"]), ("queued", 0))

    def test_serve_runs_agents_in_parallel(self):
        ids = [self.job("echo"), self.q.submit({"agent": "b", "payload": {"mode": "echo"}})]
        stop = threading.Event()
        agents = {"a": self.config, "b": self.config}
        thread = threading.Thread(
            target=worker.serve, args=(self.q, agents, stop), kwargs={"poll_s": 0.05})
        thread.start()
        deadline = time.time() + 20
        while time.time() < deadline and any(self.q.get(i)["status"] != "done" for i in ids):
            time.sleep(0.05)
        stop.set()
        thread.join()
        self.assertEqual([self.q.get(i)["status"] for i in ids], ["done", "done"])


class SurfaceTest(Base):
    def test_context_pack_is_relevant_bounded_and_contained(self):
        vault = self.tmp / "vault"
        (vault / "sub").mkdir(parents=True)
        (vault / "Main.md").write_text(
            "# Queue\nlease timeouts matter [[Linked]]\n# Cooking\n" + "soup " * 500)
        (vault / "sub" / "Linked.md").write_text("# L\nqueue lease detail\n# Other\nzzz\n")
        (self.tmp / "secret.md").write_text("secret")
        pack = context.build_pack(vault, ["Main", "../secret"], "lease timeouts", max_tokens=100)
        self.assertEqual(pack["sources"], ["Main.md", "sub/Linked.md"])
        self.assertEqual(pack["missing"], ["../secret"])
        self.assertNotIn("soup", pack["text"])
        self.assertNotIn("zzz", pack["text"])
        self.assertLessEqual(pack["est_tokens"], 100)
        specs = expand([{"agent": "a", "context_pack": {"notes": ["Main"], "query": "lease"}}],
                       {"vault": str(vault)})
        self.assertIn("lease", specs[0]["context"])

    def test_agentbus_message_mapping(self):
        msg = {"id": "msg-1", "to": "claude", "from": "muse", "subject": "s", "body": "b",
               "payload": {"kind": "dev"}}
        self.assertTrue(from_message(msg)["retry_safe"])
        self.assertFalse(from_message(dict(msg, payload={"kind": "email"}))["retry_safe"])
        self.assertFalse(from_message(dict(msg, payload={}))["retry_safe"])

    def test_cli_submit(self):
        batch = self.tmp / "batch.json"
        batch.write_text(json.dumps([{"agent": "a", "payload": {},
                                      "chunk": {"items": [1, 2], "seconds_per_item": 200}}]))
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["--db", str(self.tmp / "c.db"), "submit", str(batch)]), 0)
        self.assertEqual(len(json.loads(out.getvalue())), 2)

    def test_dashboard(self):
        self.add(title="<script>x</script>", max_attempts=1)
        job = self.claim()
        self.clock.now += 2
        self.q.fail(job["id"], job["lease_token"], "bad")
        self.add()
        self.clock.now += 3
        job = self.claim()
        self.clock.now += 4
        self.finish(job)
        server = dashboard.make_server(self.q, port=0)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        url = "http://127.0.0.1:%d/" % server.server_address[1]
        page = urllib.request.urlopen(url).read().decode()
        self.assertIn("&lt;script&gt;", page)
        self.assertNotIn("<script>", page)
        data = json.load(urllib.request.urlopen(url + "metrics.json"))
        self.assertEqual(data["latency_s"]["wait_p50"], 3.0)
        self.assertEqual(data["latency_s"]["run_p50"], 4.0)
        self.assertEqual(data["throughput"]["done_1h"], 1)
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(urllib.request.Request(url, headers={"Host": "evil.test"}))


if __name__ == "__main__":
    unittest.main()
