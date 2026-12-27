"""Dynamic routing: classifier, registry, router, orchestrator, ledger, config.

Everything runs against a fake executor; no real model or vendor is called.
Carbon-aware routing follows CAIR (DOI 10.1109/GAISS66401.2026.11779716);
the paper's 45.5 percent figure is its own measured result, never a product
claim. See docs/ROUTING.md.
"""
import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from abos import routing, validate  # noqa: E402


def lane(lane_id, **over):
    base = {"id": lane_id, "quality_tier": 1, "cost_per_1k_tokens_usd": 0.0,
            "free_quota_tokens": 0, "latency_ms": 100, "context_tokens": 8192,
            "tools": [], "carbon_g_per_token": 0.0, "local": False,
            "health": "ok", "planner": False}
    base.update(over)
    return base


class FakeExecutor:
    """Scripted executor: (lane, prompt-substring) -> result dict."""

    def __init__(self, script=None, default=None):
        self.script = script or {}
        self.default = default or {"status": "ok", "text": "done", "tokens": 10}
        self.calls = []

    def run(self, lane_id, prompt, context=""):
        self.calls.append((lane_id, prompt, context))
        for (lid, frag), result in self.script.items():
            if lid == lane_id and frag in prompt:
                return dict(result)
        return dict(self.default)


class ClassifyTest(unittest.TestCase):
    def test_simple_reply_is_low(self):
        out = routing.classify("Reply to a note", "Thanks, see you tomorrow.")
        self.assertEqual(out["level"], "low")

    def test_plan_brief_is_high(self):
        out = routing.classify("Plan the migration",
                               "Design the architecture and plan a multi-file refactor "
                               "of the import pipeline; push after review.")
        self.assertIn(out["level"], ("high", "critical"))

    def test_safety_words_force_critical(self):
        out = routing.classify("Fix the security vulnerability",
                               "Review the production credential handling and medical "
                               "data compliance before the legal audit.")
        self.assertEqual(out["level"], "critical")

    def test_hints_override_type(self):
        out = routing.classify("Chunk it", "short", {"type": "decompose"})
        self.assertEqual(out["signals"]["type"], 3)

    def test_high_stakes_hint_escalates(self):
        out = routing.classify("Write a reply", "short note", {"high_stakes": True})
        self.assertIn(out["level"], ("high", "critical"))

    def test_ambiguous_brief_scores_ambiguity(self):
        out = routing.classify("Maybe figure something out", "not sure, tbd somehow")
        self.assertGreaterEqual(out["signals"]["ambiguity"], 2)


class RegistryTest(unittest.TestCase):
    def test_clean_lane_rejects_bad_values(self):
        _, problem = routing.clean_lane({"id": "x", "quality_tier": 9})
        self.assertIn("quality_tier", problem)
        _, problem = routing.clean_lane({"id": "../etc", "quality_tier": 1})
        self.assertIn("lane id", problem)
        _, problem = routing.clean_lane({"id": "ok", "health": "sometimes"})
        self.assertIn("health", problem)

    def test_duplicate_ids_rejected(self):
        reg = routing.Registry([lane("a"), lane("a")])
        self.assertEqual(len(reg.lanes), 1)
        self.assertTrue(any("duplicate" in p for p in reg.problems))

    def test_quota_and_resting_gate_usable(self):
        reg = routing.Registry([lane("a", free_quota_tokens=100),
                                lane("b", resting_until=4102444800.0)])
        self.assertTrue(reg.usable(reg.get("a"))[0])
        reg.record_usage("a", 100)
        ok, reason = reg.usable(reg.get("a"))
        self.assertFalse(ok)
        self.assertEqual(reason, "quota exhausted")
        ok, reason = reg.usable(reg.get("b"))
        self.assertFalse(ok)
        self.assertEqual(reason, "lane is resting")
        reg.set_resting("b", 0)  # resting_until in the past: gated by nothing
        self.assertTrue(reg.usable(reg.get("b"))[0])

    def test_planner_picks_strongest_available(self):
        reg = routing.Registry([lane("weak", quality_tier=1, planner=True),
                                lane("strong", quality_tier=3, planner=True),
                                lane("down", quality_tier=3, planner=True, health="down")])
        self.assertEqual(reg.planner()["id"], "strong")
        reg.set_health("strong", "down")
        self.assertEqual(reg.planner()["id"], "weak")
        reg.set_health("weak", "down")
        self.assertIsNone(reg.planner())


class RouterMatrixTest(unittest.TestCase):
    """The routing matrix: complexity level x lane quality x cost x carbon."""

    def setUp(self):
        self.lanes = [
            lane("local-free", quality_tier=2, local=True, carbon_g_per_token=0.1,
                 cost_per_1k_tokens_usd=0.0),
            lane("cheap-paid", quality_tier=1, cost_per_1k_tokens_usd=0.01,
                 carbon_g_per_token=0.5),
            lane("strong-paid", quality_tier=3, cost_per_1k_tokens_usd=0.3,
                 carbon_g_per_token=2.0, planner=True),
        ]

    def router(self, **config):
        reg = routing.Registry(self.lanes)
        return routing.Router(reg, config)

    def test_low_goes_to_cheapest_capable(self):
        decision = self.router().route({"id": "j1", "title": "Reply", "brief": "thanks"})
        self.assertEqual(decision["complexity"]["level"], "low")
        # local-free is free and local, so it wins over the paid cheap lane.
        self.assertEqual(decision["lane"], "local-free")

    def test_medium_floor_excludes_tier0(self):
        reg = routing.Registry(self.lanes + [lane("tier0", quality_tier=0,
                                                  cost_per_1k_tokens_usd=0.0)])
        router = routing.Router(reg)
        decision = router.route({"id": "j2", "title": "Summarise a thread",
                                 "brief": "Please review this email thread and plan "
                                          "the reply sequence before the audit."})
        self.assertEqual(decision["complexity"]["level"], "medium")
        rejected = {c["lane"]: c for c in decision["candidates"]}
        self.assertFalse(rejected["tier0"]["ok"])
        self.assertIn("floor", rejected["tier0"]["reason"])
        self.assertNotEqual(decision["lane"], "tier0")

    def test_high_needs_tier2_and_picks_cheapest_that_qualifies(self):
        decision = self.router().route({
            "id": "j3", "title": "Plan the refactor",
            "brief": "Plan a multi-file refactor of the billing module and design "
                     "the new architecture; push the changes."})
        self.assertEqual(decision["complexity"]["level"], "high")
        # strong-paid is the only tier>=2 lane besides local-free (tier 2);
        # local-free is free and local so it must win on cost.
        self.assertEqual(decision["lane"], "local-free")

    def test_tool_requirement_screened(self):
        reg = routing.Registry([lane("no-tools", quality_tier=2, tools=[]),
                                lane("with-tools", quality_tier=2, tools=["shell"])])
        router = routing.Router(reg)
        decision = router.route({"id": "j4", "title": "Run a command",
                                 "brief": "Execute this shell command and report.",
                                 "tools": ["shell"]})
        rejected = {c["lane"]: c for c in decision["candidates"]}
        self.assertFalse(rejected["no-tools"]["ok"])
        self.assertEqual(decision["lane"], "with-tools")

    def test_context_window_screened(self):
        reg = routing.Registry([lane("small", quality_tier=2, context_tokens=256),
                                lane("big", quality_tier=2, context_tokens=100000)])
        router = routing.Router(reg)
        decision = router.route({"id": "j5", "title": "Long job",
                                 "brief": "x" * 5000})
        rejected = {c["lane"]: c for c in decision["candidates"]}
        self.assertFalse(rejected["small"]["ok"])
        self.assertEqual(decision["lane"], "big")

    def test_no_capable_lane_returns_none_not_a_weaker_one(self):
        reg = routing.Registry([lane("only-tier0", quality_tier=0)])
        router = routing.Router(reg)
        decision = router.route({"id": "j6", "title": "Critical fix",
                                 "brief": "Repair the production security vulnerability "
                                          "in the credential store before the audit."})
        self.assertIsNone(decision["lane"])
        self.assertIn("floor", decision["reason"])

    def test_ambiguity_escalates_floor(self):
        reg = routing.Registry([lane("t0", quality_tier=0, cost_per_1k_tokens_usd=0.0),
                                lane("t1", quality_tier=1, cost_per_1k_tokens_usd=0.0)])
        router = routing.Router(reg)
        decision = router.route({"id": "j7", "title": "Thing",
                                 "brief": "maybe do something with it, not sure how"})
        self.assertIn("escalated the accuracy floor",
                      " ".join(decision["complexity"]["reasons"]))
        # the floor was raised above the tier-0 lane, so only t1 can be chosen
        self.assertEqual(decision["lane"], "t1")


class CarbonBudgetTest(unittest.TestCase):
    def test_carbon_budget_down_routes_but_keeps_floor(self):
        lanes = [
            lane("dirty-cheap", quality_tier=2, cost_per_1k_tokens_usd=0.0,
                 carbon_g_per_token=5.0),
            lane("clean-strong", quality_tier=3, cost_per_1k_tokens_usd=0.2,
                 carbon_g_per_token=0.1),
            lane("clean-weak", quality_tier=1, cost_per_1k_tokens_usd=0.0,
                 carbon_g_per_token=0.1),
        ]
        reg = routing.Registry(lanes)
        router = routing.Router(reg, {"carbon_budget_g": 100})
        decision = router.route({"id": "c1", "title": "Plan it",
                                 "brief": "Plan the multi-file refactor and design "
                                          "the architecture for the migration; push "
                                          "the changes."})
        self.assertEqual(decision["complexity"]["level"], "high")
        rejected = {c["lane"]: c for c in decision["candidates"]}
        # dirty-cheap blows the carbon budget; it is down-route rejected.
        self.assertFalse(rejected["dirty-cheap"]["ok"])
        self.assertIn("carbon budget", rejected["dirty-cheap"]["reason"])
        # clean-weak is below the tier-2 floor for high complexity: never chosen.
        self.assertFalse(rejected["clean-weak"]["ok"])
        self.assertIn("floor", rejected["clean-weak"]["reason"])
        self.assertEqual(decision["lane"], "clean-strong")

    def test_carbon_budget_exhausted_no_lane_below_floor(self):
        lanes = [lane("a", quality_tier=2, carbon_g_per_token=5.0),
                 lane("b", quality_tier=1, carbon_g_per_token=0.1)]
        reg = routing.Registry(lanes)
        router = routing.Router(reg, {"carbon_budget_g": 1})
        decision = router.route({"id": "c2", "title": "Plan it",
                                 "brief": "Plan the refactor and design the "
                                          "architecture; push after review."})
        self.assertEqual(decision["complexity"]["level"], "high")
        self.assertIsNone(decision["lane"])
        for candidate in decision["candidates"]:
            if candidate["ok"]:
                self.fail("a lane below the accuracy floor was accepted")

    def test_spend_tracking_shrinks_budget(self):
        lanes = [lane("a", quality_tier=2, carbon_g_per_token=1.0)]
        reg = routing.Registry(lanes)
        router = routing.Router(reg, {"carbon_budget_g": 100})
        router.note_spend("job", 50, "a")  # 50 g spent of 100
        self.assertAlmostEqual(router._carbon_remaining({"id": "job"}), 50.0)


class QuotaAndHealthTest(unittest.TestCase):
    def test_quota_exhausted_falls_to_next_lane(self):
        reg = routing.Registry([lane("free", quality_tier=2, free_quota_tokens=10),
                                lane("paid", quality_tier=2, cost_per_1k_tokens_usd=0.1)])
        router = routing.Router(reg)
        reg.record_usage("free", 10)
        decision = router.route({"id": "q1", "title": "Job", "brief": "do a thing"})
        self.assertEqual(decision["lane"], "paid")
        rejected = {c["lane"]: c for c in decision["candidates"]}
        self.assertEqual(rejected["free"]["reason"], "quota exhausted")

    def test_down_lane_skipped(self):
        reg = routing.Registry([lane("down", quality_tier=3, health="down"),
                                lane("up", quality_tier=2)])
        router = routing.Router(reg)
        decision = router.route({"id": "q2", "title": "Job", "brief": "do a thing"})
        self.assertEqual(decision["lane"], "up")
        rejected = {c["lane"]: c for c in decision["candidates"]}
        self.assertFalse(rejected["down"]["ok"])

    def test_resting_lane_skipped(self):
        reg = routing.Registry([lane("resting", quality_tier=2,
                                     resting_until=4102444800.0),  # year 2100
                                lane("awake", quality_tier=2)])
        router = routing.Router(reg)
        decision = router.route({"id": "q3", "title": "Job", "brief": "do a thing"})
        self.assertEqual(decision["lane"], "awake")


class EscalationTest(unittest.TestCase):
    def test_escalate_picks_next_best_not_tried(self):
        reg = routing.Registry([lane("a", quality_tier=2, cost_per_1k_tokens_usd=0.3),
                                lane("b", quality_tier=2, cost_per_1k_tokens_usd=0.1),
                                lane("c", quality_tier=2, cost_per_1k_tokens_usd=0.2)])
        router = routing.Router(reg)
        decision = router.route({"id": "e1", "title": "Job", "brief": "do a thing"})
        self.assertEqual(decision["lane"], "b")  # cheapest first
        decision["tried"] = ["b"]
        escalation = router.escalate(decision, reason="lane b failed")
        self.assertEqual(escalation["to"], "c")  # next cheapest, not the priciest

    def test_escalate_returns_none_when_exhausted(self):
        reg = routing.Registry([lane("only", quality_tier=2)])
        router = routing.Router(reg)
        decision = router.route({"id": "e2", "title": "Job", "brief": "do a thing"})
        decision["tried"] = ["only"]
        self.assertIsNone(router.escalate(decision))


class OrchestratorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.ledger_path = os.path.join(self.tmp, "ledger.jsonl")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def build(self, lanes, executor=None, **config):
        cfg = dict(routing.ROUTING_DEFAULTS)
        cfg.update(config)
        reg = routing.Registry(lanes)
        ledger = routing.Ledger(self.ledger_path)
        router = routing.Router(reg, cfg, ledger=ledger)
        orch = routing.Orchestrator(router, executor=executor, ledger=ledger, config=cfg)
        return orch, router, reg, ledger

    def test_flag_off_skips_everything(self):
        orch, _, _, ledger = self.build([lane("a", quality_tier=2)],
                                        executor=FakeExecutor())
        out = orch.run({"id": "o1", "title": "Job", "brief": "do a thing"})
        self.assertEqual(out["status"], "disabled")
        kinds = [r["kind"] for r in ledger.rows()]
        self.assertIn("job_skipped", kinds)
        self.assertNotIn("chunk_done", kinds)

    def test_shadow_mode_decides_but_does_not_execute(self):
        executor = FakeExecutor()
        orch, _, _, ledger = self.build([lane("a", quality_tier=2)], executor=executor,
                                        enabled=True, mode="shadow")
        out = orch.run({"id": "o2", "title": "Job", "brief": "do a thing"})
        self.assertEqual(out["status"], "shadow")
        self.assertEqual(executor.calls, [])
        self.assertIn("job_shadow", [r["kind"] for r in ledger.rows()])

    def test_enforce_runs_whole_job_when_simple(self):
        executor = FakeExecutor()
        orch, _, _, ledger = self.build([lane("a", quality_tier=2)], executor=executor,
                                        enabled=True, mode="enforce")
        out = orch.run({"id": "o3", "title": "Reply", "brief": "thanks, see you"})
        self.assertEqual(out["status"], "done")
        self.assertEqual(len(executor.calls), 1)

    def test_high_complexity_decomposes_and_routes_chunks(self):
        script = {
            ("planner", "Decompose"): {"status": "ok", "tokens": 100, "text": json.dumps({
                "chunks": [
                    {"id": "c1", "brief": "Draft the outline", "acceptance": "outline exists",
                     "tools": []},
                    {"id": "c2", "brief": "Write the sections", "acceptance": "sections done",
                     "tools": [], "depends_on": ["c1"]},
                ]})},
            ("planner", "Synthesize"): {"status": "ok", "tokens": 50, "text": "final answer"},
            ("planner", "Judge"): {"status": "ok", "tokens": 20,
                                   "text": '{"verdict": "pass", "reason": "complete"}'},
        }
        executor = FakeExecutor(script)
        lanes = [lane("planner", quality_tier=3, planner=True,
                      cost_per_1k_tokens_usd=0.3),
                 lane("worker", quality_tier=1, cost_per_1k_tokens_usd=0.01)]
        orch, _, _, ledger = self.build(lanes, executor=executor,
                                        enabled=True, mode="enforce")
        out = orch.run({"id": "o4", "title": "Plan the whole report",
                        "brief": "Plan a multi-file research report and design the "
                                 "architecture of the write-up; push the draft after "
                                 "review."})
        self.assertEqual(out["status"], "done")
        self.assertEqual(out["synthesis"], "final answer")
        self.assertEqual(out["judge"]["verdict"], "pass")
        # Chunks went to the cheap worker, not the expensive planner.
        chunk_lanes = [c[0] for c in executor.calls if "Draft" in c[1] or "Write" in c[1]]
        self.assertEqual(chunk_lanes, ["worker", "worker"])
        kinds = [r["kind"] for r in ledger.rows()]
        self.assertIn("decompose", kinds)
        self.assertIn("job_done", kinds)

    def test_decomposition_rejected_on_fanout(self):
        chunks = [{"id": "c%d" % i, "brief": "b%d" % i, "acceptance": "a%d" % i,
                   "tools": []} for i in range(10)]
        executor = FakeExecutor({("planner", "Decompose"): {
            "status": "ok", "tokens": 10, "text": json.dumps({"chunks": chunks})}})
        orch, _, _, ledger = self.build([lane("planner", quality_tier=3, planner=True)],
                                        executor=executor, enabled=True, mode="enforce",
                                        max_fanout=8)
        out = orch.run({"id": "o5", "title": "Plan it",
                        "brief": "Plan the refactor and design the migration; push "
                                 "after review."})
        # Rejected decomposition falls back to routing the whole job.
        self.assertIn(out["status"], ("done", "failed"))
        kinds = [r["kind"] for r in ledger.rows()]
        self.assertIn("decompose_rejected", kinds)

    def test_unknown_outcome_never_blind_retried(self):
        calls = []

        class UnknownExecutor:
            def run(self, lane_id, prompt, context=""):
                calls.append(lane_id)
                return {"status": "unknown", "text": "", "tokens": 5}

        orch, _, _, ledger = self.build([lane("a", quality_tier=2)],
                                        executor=UnknownExecutor(),
                                        enabled=True, mode="enforce")
        out = orch.run({"id": "o6", "title": "Job", "brief": "do a thing"})
        self.assertEqual(out["status"], "needs_review")
        self.assertEqual(len(calls), 1)  # exactly one attempt, no retry
        self.assertIn("needs_review", [r["kind"] for r in ledger.rows()])

    def test_known_failure_escalates_once(self):
        script = {("a", "do a thing"): {"status": "failed", "text": "", "tokens": 5},
                  ("b", "do a thing"): {"status": "ok", "text": "ok", "tokens": 5}}
        executor = FakeExecutor(script)
        lanes = [lane("a", quality_tier=2, cost_per_1k_tokens_usd=0.1),
                 lane("b", quality_tier=2, cost_per_1k_tokens_usd=0.2)]
        orch, _, _, ledger = self.build(lanes, executor=executor,
                                        enabled=True, mode="enforce")
        out = orch.run({"id": "o7", "title": "Job", "brief": "do a thing"})
        self.assertEqual(out["status"], "done")
        self.assertEqual(out["escalated_from"], "a")
        kinds = [r["kind"] for r in ledger.rows()]
        self.assertIn("escalation", kinds)

    def test_external_action_idempotency(self):
        executor = FakeExecutor()
        orch, _, _, ledger = self.build([lane("a", quality_tier=2)], executor=executor,
                                        enabled=True, mode="enforce")
        job = {"id": "o8", "title": "Send the note", "brief": "send an email",
               "hints": {"external_actions": True}}
        first = orch.run(job)
        second = orch.run(job)
        self.assertEqual(first["status"], "done")
        self.assertEqual(second["status"], "duplicate")
        self.assertEqual(len(executor.calls), 1)  # the action ran exactly once
        self.assertIn("duplicate_suppressed", [r["kind"] for r in ledger.rows()])

    def test_token_budget_stops_chunk_run(self):
        chunks = [{"id": "c%d" % i, "brief": "chunk %d" % i, "acceptance": "done",
                   "tools": []} for i in range(5)]
        script = {("planner", "Decompose"): {"status": "ok", "tokens": 10,
                                             "text": json.dumps({"chunks": chunks})}}
        executor = FakeExecutor(script, default={"status": "ok", "text": "x", "tokens": 500})
        orch, _, _, ledger = self.build([lane("planner", quality_tier=3, planner=True),
                                         lane("worker", quality_tier=1)],
                                        executor=executor, enabled=True, mode="enforce",
                                        job_token_budget=1000)
        out = orch.run({"id": "o9", "title": "Plan it",
                        "brief": "Plan the refactor and design the migration; push "
                                 "after review."})
        self.assertEqual(out["status"], "budget_exceeded")
        self.assertIn("budget_exceeded", [r["kind"] for r in ledger.rows()])

    def test_judge_only_for_high_stakes(self):
        executor = FakeExecutor()
        orch, _, _, ledger = self.build([lane("planner", quality_tier=3, planner=True),
                                         lane("worker", quality_tier=1)],
                                        executor=executor, enabled=True, mode="enforce")
        # A low-complexity job is never judged.
        out = orch.run({"id": "o10", "title": "Reply", "brief": "thanks"})
        self.assertNotIn("judge", [r["kind"] for r in ledger.rows()])

    def test_ledger_records_reason_candidates_and_estimates(self):
        orch, _, _, ledger = self.build([lane("a", quality_tier=2,
                                              cost_per_1k_tokens_usd=0.1,
                                              carbon_g_per_token=0.5)],
                                        executor=FakeExecutor(), enabled=True,
                                        mode="enforce")
        orch.run({"id": "o11", "title": "Job", "brief": "do a thing"})
        decisions = [r for r in ledger.rows() if r["kind"] == "decision"]
        self.assertTrue(decisions)
        row = decisions[0]
        self.assertEqual(row["job_id"], "o11")
        self.assertIn("complexity", row)
        self.assertIn("candidates", row)
        self.assertIn("est_cost_usd", row)
        self.assertIn("est_carbon_g", row)
        self.assertIn("est_tokens", row)
        self.assertTrue(row["candidates"])  # rejected candidates are listed


class LedgerTest(unittest.TestCase):
    def test_lane_stats_count_outcomes(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = routing.Ledger(os.path.join(tmp, "l.jsonl"))
            ledger.record("chunk_done", lane="a", job_id="j", tokens=5)
            ledger.record("chunk_failed", lane="a", job_id="j", tokens=5)
            ledger.record("chunk_unknown", lane="b", job_id="j", tokens=5)
            stats = ledger.lane_stats()
            self.assertEqual(stats["a"], {"attempts": 2, "successes": 1,
                                          "failures": 1, "unknown": 0})
            self.assertEqual(stats["b"]["unknown"], 1)

    def test_unreadable_row_does_not_break_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "l.jsonl")
            with open(path, "w") as handle:
                handle.write("{not json}\n")
            ledger = routing.Ledger(path)
            rows = ledger.rows()
            self.assertEqual(rows[0]["kind"], "unreadable-row")


class HelperTest(unittest.TestCase):
    def test_compress_context_keeps_head_and_tail(self):
        text = "A" * 100 + "M" * 100 + "B" * 100
        out = routing.compress_context(text, 120)
        self.assertTrue(out.startswith("A"))
        self.assertTrue(out.endswith("B"))
        self.assertIn("elided", out)
        self.assertEqual(routing.compress_context("short", 120), "short")

    def test_estimate_tokens(self):
        self.assertEqual(routing.estimate_tokens(400), 100)
        self.assertEqual(routing.estimate_tokens(0), 1)

    def test_cache_ttl_and_dedupe(self):
        cache = routing.ResultCache(ttl_secs=10)
        key = cache.key("a", "prompt", "ctx")
        cache.put(key, {"status": "ok"})
        self.assertEqual(cache.get(key), {"status": "ok"})
        self.assertIsNone(cache.get(key, now=time.time() + 11))

    def test_action_log_claims_once(self):
        log = routing.ActionLog()
        self.assertTrue(log.claim("k"))
        self.assertFalse(log.claim("k"))


class ConfigTest(unittest.TestCase):
    def test_routing_defaults_are_safe(self):
        config, problems = validate.clean_config({})
        self.assertEqual(problems, [])
        section = config["routing"]
        self.assertFalse(section["enabled"])       # flag off by default
        self.assertEqual(section["mode"], "shadow")  # shadow before enforce
        self.assertEqual(section["lanes"], [])

    def test_bad_routing_values_fall_back_and_report(self):
        config, problems = validate.clean_config({"routing": {
            "enabled": "yes", "mode": "yolo", "max_fanout": -1,
            "lanes": [{"id": "ok-lane", "quality_tier": 1}, {"id": "ok-lane"}]}})
        section = config["routing"]
        self.assertFalse(section["enabled"])
        self.assertEqual(section["mode"], "shadow")
        self.assertEqual(section["max_fanout"], 8)
        self.assertEqual(len(section["lanes"]), 1)  # duplicate dropped
        self.assertTrue(any("enabled" in p for p in problems))
        self.assertTrue(any("mode" in p for p in problems))
        self.assertTrue(any("duplicate" in p for p in problems))

    def test_example_config_still_valid(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "config.example.json")) as handle:
            config, problems = validate.clean_config(json.load(handle))
        self.assertEqual(problems, [])
        self.assertFalse(config["routing"]["enabled"])


if __name__ == "__main__":
    unittest.main()