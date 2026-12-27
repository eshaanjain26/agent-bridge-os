"""Dynamic routing: classify a job, then pick the cheapest, cleanest lane that
still meets the accuracy floor for its complexity.

Carbon-aware inference routing follows the CAIR paper:

    Eshaan Jain and Preethi Raghuveeran, "Real-Time Carbon-Aware Inference
    Routing", DOI 10.1109/GAISS66401.2026.11779716.

The 45.5 percent carbon reduction reported in that paper is the paper's own
measured result on the authors' testbed. It is NOT a result of this product
and must never be quoted as one. See docs/ROUTING.md for the contribution
boundary and for what here is measured versus estimated.

Design rules kept from the rest of this codebase:
- Standard library only, no build step.
- Every number that is not measured is labelled an estimate.
- The feature flag defaults to off; "shadow" mode decides and logs but never
  moves work.
- An external action is never repeated: each one carries an idempotency key.
- An action whose outcome is unknown is never blind-retried; it stops for
  review instead.
"""
import hashlib
import json
import os
import time

COMPLEXITY = ("low", "medium", "high", "critical")

# Minimum quality tier a lane must have for each complexity level. The floor
# is never lowered to save cost or carbon; if nothing meets it, no lane is
# chosen and the job waits or goes to review.
FLOOR_TIER = {"low": 0, "medium": 1, "high": 2, "critical": 3}

# Words that raise or lower the classification. Deliberately simple and
# auditable: a heuristic the owner can read, not a model.
PLAN_WORDS = ("decompose", "break down", "plan", "architecture", "migration",
              "refactor", "multi-file", "design", "roadmap", "strategy", "audit")
RISK_WORDS = ("delete", "remove", "overwrite", "wipe", "drop", "pay", "payment",
              "send", "deploy", "restart", "push", "merge", "migrate", "revoke",
              "unsubscribe", "purchase", "transfer", "publish", "kill")
SAFETY_WORDS = ("medical", "legal", "financial advice", "security", "credential",
                "password", "private key", "production", "compliance", "safety",
                "vulnerability")
VAGUE_WORDS = ("maybe", "not sure", "unclear", "tbd", "somehow", "figure out",
               "whatever", "idk", "sometime", "probably")
CODE_MARKERS = ("def ", "class ", "import ", "```", ".py", ".js", "function",
                "select ", "curl ", "git ")
TOOL_WORDS = ("shell", "terminal", "command", "browser", "email", "file",
              "git", "api", "database", "sqlite")

# Each signal is scored 0..3, then weighted. Weights are integers so the
# classifier stays deterministic and easy to test.
WEIGHTS = {"type": 2, "risk": 2, "safety": 2, "code_scope": 1,
           "tools": 1, "length": 1, "ambiguity": 1}
# Weighted total thresholds: below 4 is low, 4-7 medium, 8-13 high, 14+ critical.
LEVEL_CUTS = ((4, "medium"), (8, "high"), (14, "critical"))

ROUTING_DEFAULTS = {
    "enabled": False,       # feature flag: off until the owner turns it on
    "mode": "shadow",       # shadow = decide and log; enforce = actually route
    "max_depth": 1,         # decomposition depth; 0 disables decomposition
    "max_fanout": 8,        # most chunks one job may spawn
    "job_token_budget": 250000,
    "carbon_budget_g": 0,   # 0 = no carbon cap for a job
    "cache_ttl_secs": 900,
    "judge_high_stakes": True,
    "lanes": [],
}

LANE_DEFAULTS = {
    "quality_tier": 0,          # 0..3; must meet the complexity floor
    "cost_per_1k_tokens_usd": 0.0,
    "free_quota_tokens": 0,     # 0 with cost 0 means unlimited free (local)
    "latency_ms": 0,
    "context_tokens": 8192,
    "tools": [],
    "carbon_g_per_token": 0.0,  # configurable; an estimate unless measured
    "local": False,
    "health": "ok",             # ok | degraded | down
    "planner": False,           # may act as the decomposition planner
    "resting_until": 0,
    "quota_used": 0,
}

HEALTH_OK = ("ok", "degraded")  # "down" lanes are never chosen


def _score_words(text, words):
    low = text.lower()
    return sum(1 for w in words if w in low)


def _length_score(chars):
    if chars < 400:
        return 0
    if chars < 2000:
        return 1
    if chars < 8000:
        return 2
    return 3


def classify(title="", brief="", hints=None):
    """Return {"level", "score", "signals", "reasons"} for a job.

    Signals come from the task type, length, tools, risk, ambiguity, code
    scope and safety words in the title, brief and hints. Hints may carry
    explicit overrides: {"type", "tools", "high_stakes", "external_actions"}.
    """
    hints = hints or {}
    text = (str(title or "") + "\n" + str(brief or ""))
    chars = len(text)

    hint_type = str(hints.get("type") or "")
    if hint_type in ("decompose", "plan", "build", "research", "write", "reply", "run"):
        type_score = {"run": 1, "reply": 1, "write": 1, "research": 2, "build": 2,
                      "decompose": 3, "plan": 3}[hint_type]
    else:
        type_score = min(3, _score_words(text, PLAN_WORDS))

    tools = hints.get("tools")
    if not isinstance(tools, list):
        tools = [w for w in TOOL_WORDS if w in text.lower()]
    tools_score = min(3, len(tools))

    risk_score = min(3, _score_words(text, RISK_WORDS))
    safety_score = min(3, _score_words(text, SAFETY_WORDS))
    code_score = min(3, _score_words(text, CODE_MARKERS))
    ambiguous = _score_words(text, VAGUE_WORDS) + text.count("??")
    ambiguity_score = min(3, ambiguous)
    length = _length_score(chars)

    signals = {"type": type_score, "risk": risk_score, "safety": safety_score,
               "code_scope": code_score, "tools": tools_score,
               "length": length, "ambiguity": ambiguity_score}
    score = sum(WEIGHTS[k] * signals[k] for k in WEIGHTS)

    reasons = []
    # Hard rules first: safety-critical or heavily risky work is critical.
    if safety_score >= 3 or (risk_score >= 3 and safety_score >= 2):
        level = "critical"
        reasons.append("safety or risk words force critical")
    else:
        level = "low"
        for cut, name in LEVEL_CUTS:
            if score >= cut:
                level = name
        if hints.get("high_stakes"):
            reasons.append("owner marked high stakes")
            if COMPLEXITY.index(level) < COMPLEXITY.index("high"):
                level = "high"
    for name, value in signals.items():
        if value:
            reasons.append("%s=%d" % (name, value))
    reasons.append("weighted score %d" % score)
    return {"level": level, "score": score, "signals": signals, "reasons": reasons}


def clean_lane(raw):
    """Validate one registry entry. Returns (lane, problem)."""
    if not isinstance(raw, dict):
        return None, "lane must be an object"
    lane = dict(LANE_DEFAULTS)
    lane_id = str(raw.get("id") or "").strip()
    if not lane_id or len(lane_id) > 60 or not all(c.isalnum() or c in "-_" for c in lane_id):
        return None, "lane id must be 1-60 letters, digits, dash or underscore"
    lane["id"] = lane_id
    problems = []

    tier = raw.get("quality_tier", 0)
    if isinstance(tier, bool) or not isinstance(tier, int) or not 0 <= tier <= 3:
        problems.append("quality_tier must be a whole number 0-3")
    else:
        lane["quality_tier"] = tier

    cost = raw.get("cost_per_1k_tokens_usd", 0.0)
    if isinstance(cost, bool) or not isinstance(cost, (int, float)) or not 0 <= cost <= 1000:
        problems.append("cost_per_1k_tokens_usd must be a number 0-1000")
    else:
        lane["cost_per_1k_tokens_usd"] = float(cost)

    quota = raw.get("free_quota_tokens", 0)
    if isinstance(quota, bool) or not isinstance(quota, int) or not 0 <= quota <= 10 ** 10:
        problems.append("free_quota_tokens must be a whole number")
    else:
        lane["free_quota_tokens"] = quota

    latency = raw.get("latency_ms", 0)
    if isinstance(latency, bool) or not isinstance(latency, int) or not 0 <= latency <= 10 ** 7:
        problems.append("latency_ms must be a whole number")
    else:
        lane["latency_ms"] = latency

    context = raw.get("context_tokens", 8192)
    if isinstance(context, bool) or not isinstance(context, int) or not 256 <= context <= 10 ** 8:
        problems.append("context_tokens must be a whole number 256-100000000")
    else:
        lane["context_tokens"] = context

    tools = raw.get("tools", [])
    if not isinstance(tools, list) or not all(isinstance(t, str) and len(t) <= 40 for t in tools):
        problems.append("tools must be a list of short strings")
    else:
        lane["tools"] = sorted(set(tools))

    carbon = raw.get("carbon_g_per_token", 0.0)
    if isinstance(carbon, bool) or not isinstance(carbon, (int, float)) or not 0 <= carbon <= 100:
        problems.append("carbon_g_per_token must be a number 0-100")
    else:
        lane["carbon_g_per_token"] = float(carbon)

    for flag in ("local", "planner"):
        value = raw.get(flag, False)
        if not isinstance(value, bool):
            problems.append("%s must be true or false" % flag)
        else:
            lane[flag] = value

    health = raw.get("health", "ok")
    if health not in ("ok", "degraded", "down"):
        problems.append("health must be ok, degraded or down")
    else:
        lane["health"] = health

    resting = raw.get("resting_until", 0)
    if isinstance(resting, bool) or not isinstance(resting, (int, float)) or resting < 0:
        problems.append("resting_until must be a non-negative number")
    else:
        lane["resting_until"] = float(resting)

    used = raw.get("quota_used", 0)
    if isinstance(used, bool) or not isinstance(used, int) or not 0 <= used <= 10 ** 10:
        problems.append("quota_used must be a whole number")
    else:
        lane["quota_used"] = used

    if problems:
        return None, "; ".join(problems)
    return lane, ""


class Registry:
    """Capability registry: one entry per lane (agent or local model)."""

    def __init__(self, lanes=None, problems=None):
        self.lanes = {}
        self.problems = list(problems or [])
        for raw in lanes or []:
            lane, problem = clean_lane(raw)
            if problem:
                self.problems.append(problem)
                continue
            if lane["id"] in self.lanes:
                self.problems.append("duplicate lane id: %s" % lane["id"])
                continue
            self.lanes[lane["id"]] = lane

    def add(self, lane):
        lane, problem = clean_lane(lane)
        if problem:
            self.problems.append(problem)
            return False
        self.lanes[lane["id"]] = lane
        return True

    def get(self, lane_id):
        return self.lanes.get(lane_id)

    def set_health(self, lane_id, health):
        lane = self.lanes.get(lane_id)
        if lane and health in ("ok", "degraded", "down"):
            lane["health"] = health
            return True
        return False

    def set_resting(self, lane_id, until):
        lane = self.lanes.get(lane_id)
        if lane and isinstance(until, (int, float)) and until >= 0:
            lane["resting_until"] = float(until)
            return True
        return False

    def quota_remaining(self, lane):
        """None means unlimited (a free lane with no quota counter)."""
        if lane["free_quota_tokens"] <= 0:
            return None
        return max(0, lane["free_quota_tokens"] - lane["quota_used"])

    def record_usage(self, lane_id, tokens):
        lane = self.lanes.get(lane_id)
        if not lane or not isinstance(tokens, int) or tokens < 0:
            return False
        lane["quota_used"] += tokens
        return True

    def usable(self, lane, now=None):
        """(usable, reason). Health, resting and quota all gate a lane."""
        now = now if now is not None else time.time()
        if lane["health"] == "down":
            return False, "lane is down"
        if lane["resting_until"] > now:
            return False, "lane is resting"
        remaining = self.quota_remaining(lane)
        if remaining is not None and remaining <= 0:
            return False, "quota exhausted"
        return True, ""

    def planner(self, now=None):
        """The strongest available planner, or None."""
        now = now if now is not None else time.time()
        candidates = [lane for lane in self.lanes.values()
                      if lane["planner"] and self.usable(lane, now)[0]]
        if not candidates:
            return None
        return max(candidates, key=lambda l: (l["quality_tier"], l["local"],
                                              -l["cost_per_1k_tokens_usd"]))


class ResultCache:
    """Dedupe identical work: same lane, prompt and context reuse a result."""

    def __init__(self, ttl_secs=900, cap=256):
        self.ttl, self.cap = ttl_secs, cap
        self._rows = {}

    @staticmethod
    def key(lane_id, prompt, context=""):
        blob = json.dumps([lane_id, prompt, context], sort_keys=True)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]

    def get(self, key, now=None):
        now = now if now is not None else time.time()
        row = self._rows.get(key)
        if not row:
            return None
        if now - row["ts"] > self.ttl:
            self._rows.pop(key, None)
            return None
        return row["result"]

    def put(self, key, result, now=None):
        now = now if now is not None else time.time()
        if len(self._rows) >= self.cap:
            oldest = min(self._rows, key=lambda k: self._rows[k]["ts"])
            self._rows.pop(oldest, None)
        self._rows[key] = {"ts": now, "result": result}


class ActionLog:
    """Idempotency guard for external actions. A key is claimed at most once."""

    def __init__(self):
        self._seen = set()

    def claim(self, key):
        """True if this claim is new; False if the action was already claimed."""
        if key in self._seen:
            return False
        self._seen.add(key)
        return True


class Ledger:
    """Append-only routing decision ledger, one JSON object per line.

    Every decision records why, the complexity, the candidates rejected and
    their reasons, and the estimated cost, carbon and tokens. Outcomes are
    appended later so the ledger can be used for learning.
    """

    def __init__(self, path):
        self.path = path

    def record(self, kind, **fields):
        row = {"ts": time.time(), "kind": kind}
        row.update(fields)
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, sort_keys=True) + "\n")
        return row

    def rows(self):
        rows = []
        try:
            with open(self.path, encoding="utf-8") as handle:
                for line in handle:
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        rows.append({"kind": "unreadable-row"})
        except FileNotFoundError:
            pass
        return rows

    def lane_stats(self):
        """Per-lane attempt/success/failure/unknown counts from outcomes."""
        stats = {}
        for row in self.rows():
            if row.get("kind") not in ("chunk_done", "chunk_failed", "chunk_unknown"):
                continue
            lane = row.get("lane", "")
            entry = stats.setdefault(lane, {"attempts": 0, "successes": 0,
                                            "failures": 0, "unknown": 0})
            entry["attempts"] += 1
            if row["kind"] == "chunk_done":
                entry["successes"] += 1
            elif row["kind"] == "chunk_failed":
                entry["failures"] += 1
            else:
                entry["unknown"] += 1
        return stats


def compress_context(text, max_chars):
    """Keep the head and tail of an over-long context, mark the elision."""
    text = str(text or "")
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    head = max_chars * 3 // 5
    tail = max_chars - head
    dropped = len(text) - head - tail
    return (text[:head] + "\n[... middle elided: %d chars ...]\n" % dropped
            + text[-tail:])


def estimate_tokens(chars):
    """Characters / 4, the same estimate the task store uses."""
    try:
        chars = int(chars)
    except (TypeError, ValueError):
        chars = len(str(chars or ""))
    return max(1, chars // 4)


class Router:
    """Pick the cheapest, lowest-carbon lane that meets the accuracy floor."""

    def __init__(self, registry, config=None, ledger=None, cache=None, now=None):
        self.registry = registry
        self.config = dict(ROUTING_DEFAULTS, **(config or {}))
        self.ledger = ledger
        self.cache = cache
        self._now = now
        self._carbon_spent = {}  # job_id -> grams spent so far

    def now(self):
        return self._now if self._now is not None else time.time()

    def _estimate(self, lane, job):
        chars = len(str(job.get("brief") or "")) + len(str(job.get("title") or ""))
        hints = job.get("hints") or {}
        tokens = estimate_tokens(chars) + int(hints.get("est_output_tokens", 512))
        remaining = self.registry.quota_remaining(lane)
        if lane["cost_per_1k_tokens_usd"] == 0 and remaining is None:
            covered = tokens      # free lane with no counter: nothing to pay
        elif remaining is None:
            covered = 0           # paid lane with no quota counter: pay in full
        else:
            covered = min(tokens, remaining)
        cost = ((tokens - covered) / 1000.0) * lane["cost_per_1k_tokens_usd"]
        carbon = tokens * lane["carbon_g_per_token"]
        return {"tokens": tokens, "cost_usd": round(cost, 6), "carbon_g": round(carbon, 6)}

    def _carbon_remaining(self, job):
        budget = self.config.get("carbon_budget_g", 0)
        if not budget:
            return None
        return max(0.0, budget - self._carbon_spent.get(job.get("id", ""), 0.0))

    def _screen(self, lane, job, floor, now):
        usable, reason = self.registry.usable(lane, now)
        if not usable:
            return False, reason
        if lane["quality_tier"] < floor:
            return False, "quality tier %d below floor %d" % (lane["quality_tier"], floor)
        need = estimate_tokens(len(str(job.get("brief") or "")) + len(str(job.get("title") or "")))
        if need > lane["context_tokens"]:
            return False, "context window too small (%d > %d tokens)" % (need, lane["context_tokens"])
        missing = [t for t in (job.get("tools") or []) if t not in lane["tools"]]
        if missing:
            return False, "missing tools: %s" % ", ".join(missing)
        est = self._estimate(lane, job)
        carbon_left = self._carbon_remaining(job)
        if carbon_left is not None and est["carbon_g"] > carbon_left:
            return False, "carbon budget would be exceeded (%.3g g > %.3g g left)" % (
                est["carbon_g"], carbon_left)
        return True, ""

    def _rank(self, lane, est):
        """Free and local lanes first, then cheapest, then lowest carbon."""
        free_group = 0 if (lane["local"] or lane["cost_per_1k_tokens_usd"] == 0) else 1
        health_rank = 0 if lane["health"] == "ok" else 1
        return (health_rank, free_group, est["cost_usd"], est["carbon_g"],
                lane["latency_ms"], lane["id"])

    def route(self, job):
        """Return a decision dict. lane is None when nothing qualifies."""
        now = self.now()
        hints = job.get("hints") or {}
        complexity = classify(job.get("title", ""), job.get("brief", ""), hints)
        floor = FLOOR_TIER[complexity["level"]]
        # Low confidence (vague, ambiguous briefs) escalates the requirement:
        # one tier above the floor, capped, so unclear work gets a stronger lane.
        if complexity["signals"]["ambiguity"] >= 2 and floor < 3:
            floor += 1
            complexity["reasons"].append("ambiguous brief escalated the accuracy floor")
        candidates = []
        for lane in sorted(self.registry.lanes.values(), key=lambda l: l["id"]):
            ok, reason = self._screen(lane, job, floor, now)
            candidates.append({"lane": lane["id"], "ok": ok, "reason": reason})
        chosen, est = None, None
        if ok_candidates := [c for c in candidates if c["ok"]]:
            best = None
            for candidate in ok_candidates:
                lane = self.registry.get(candidate["lane"])
                estimate = self._estimate(lane, job)
                rank = self._rank(lane, estimate)
                if best is None or rank < best[0]:
                    best = (rank, lane, estimate)
            _, chosen, est = best
        decision = {
            "job_id": job.get("id", ""),
            "ts": now,
            "complexity": {"level": complexity["level"], "score": complexity["score"],
                           "signals": complexity["signals"],
                           "reasons": complexity["reasons"]},
            "lane": chosen["id"] if chosen else None,
            "mode": self.config["mode"],
            "enabled": bool(self.config["enabled"]),
            "est_tokens": est["tokens"] if est else None,
            "est_cost_usd": est["cost_usd"] if est else None,
            "est_carbon_g": est["carbon_g"] if est else None,
            "estimates_are_estimates": True,
            "candidates": candidates,
            "reason": ("chosen: cheapest capable lane" if chosen else
                       "no lane meets the accuracy floor, capabilities and carbon budget"),
        }
        if self.ledger:
            self.ledger.record("decision", job_id=decision["job_id"],
                               complexity=decision["complexity"]["level"],
                               lane=decision["lane"], reason=decision["reason"],
                               candidates=candidates,
                               est_tokens=decision["est_tokens"],
                               est_cost_usd=decision["est_cost_usd"],
                               est_carbon_g=decision["est_carbon_g"])
        return decision

    def escalate(self, decision, reason=""):
        """Next best lane not already tried, or None. Used after a known failure."""
        tried = set(decision.get("tried") or [])
        if decision.get("lane"):
            tried.add(decision["lane"])
        floor = FLOOR_TIER[decision["complexity"]["level"]]
        now = self.now()
        best = None
        for lane in self.registry.lanes.values():
            if lane["id"] in tried:
                continue
            ok, _ = self._screen(lane, {"id": decision.get("job_id", ""),
                                        "brief": decision.get("brief", ""),
                                        "tools": decision.get("tools") or []}, floor, now)
            if not ok:
                continue
            estimate = self._estimate(lane, {"brief": decision.get("brief", ""),
                                             "tools": decision.get("tools") or []})
            rank = self._rank(lane, estimate)
            if best is None or rank < best[0]:
                best = (rank, lane)
        if best is None:
            return None
        escalation = {"job_id": decision.get("job_id", ""), "from": decision.get("lane"),
                      "to": best[1]["id"], "reason": str(reason)[:300], "ts": now}
        if self.ledger:
            self.ledger.record("escalation", **escalation)
        return escalation

    def note_spend(self, job_id, tokens, lane):
        """Track carbon and quota spend for a job after a known outcome."""
        lane_obj = self.registry.get(lane)
        if not lane_obj:
            return
        grams = tokens * lane_obj["carbon_g_per_token"]
        self._carbon_spent[job_id] = self._carbon_spent.get(job_id, 0.0) + grams
        self.registry.record_usage(lane, tokens)


def _parse_chunks(text):
    """Pull a chunk list out of a planner reply. Tolerates code fences."""
    if not text:
        return None, "empty planner reply"
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None, "no JSON object in planner reply"
    try:
        payload = json.loads(text[start:end + 1])
    except ValueError as error:
        return None, "planner reply is not valid JSON: %s" % error
    chunks = payload.get("chunks") if isinstance(payload, dict) else None
    if not isinstance(chunks, list):
        return None, "planner reply has no chunks list"
    return chunks, ""


def _chunk_problem(chunks, max_fanout, max_depth):
    """Validate a decomposition. Returns '' or a reason to reject it."""
    if not chunks:
        return "planner returned no chunks"
    if len(chunks) > max_fanout:
        return "fanout %d exceeds max_fanout %d" % (len(chunks), max_fanout)
    ids, deps = set(), []
    for chunk in chunks:
        if not isinstance(chunk, dict):
            return "chunk is not an object"
        chunk_id = str(chunk.get("id") or "").strip()
        if not chunk_id or chunk_id in ids:
            return "chunk ids must be present and unique"
        ids.add(chunk_id)
        if not str(chunk.get("brief") or "").strip():
            return "chunk %s has no brief" % chunk_id
        if not str(chunk.get("acceptance") or "").strip():
            return "chunk %s has no acceptance criteria" % chunk_id
        for dep in chunk.get("depends_on", []) or []:
            deps.append((chunk_id, str(dep)))
    for chunk_id, dep in deps:
        if dep not in ids:
            return "chunk %s depends on unknown chunk %s" % (chunk_id, dep)
    # Cycle check: a chunk may not depend on itself, directly or transitively.
    graph = {chunk_id: [dep for cid, dep in deps if cid == chunk_id] for chunk_id in ids}
    visiting, done = set(), set()

    def visit(node):
        if node in visiting:
            return True
        if node in done:
            return False
        visiting.add(node)
        cycle = any(visit(child) for child in graph.get(node, []))
        visiting.discard(node)
        done.add(node)
        return cycle

    if any(visit(node) for node in ids):
        return "chunk dependencies contain a cycle"
    if max_depth < 1:
        return "decomposition disabled by max_depth"
    return ""


class Orchestrator:
    """Run a job through the router: decompose high-complexity work, route
    each chunk to the cheapest capable lane, judge and synthesize only where
    it matters. The executor is injected so tests never call a real vendor."""

    def __init__(self, router, executor=None, ledger=None, actions=None, config=None):
        self.router = router
        self.registry = router.registry
        self.config = dict(ROUTING_DEFAULTS, **(config or router.config))
        self.executor = executor
        self.ledger = ledger or router.ledger
        self.actions = actions or ActionLog()
        self.cache = router.cache or ResultCache(self.config["cache_ttl_secs"])

    def _log(self, kind, **fields):
        if self.ledger:
            self.ledger.record(kind, **fields)

    def _execute(self, lane_id, prompt, context="", idempotency_key=None):
        """Run one executor call. Unknown outcomes are returned as-is and the
        caller must not blind-retry them."""
        if idempotency_key and not self.actions.claim(idempotency_key):
            self._log("duplicate_suppressed", lane=lane_id, key=idempotency_key)
            return {"status": "duplicate", "text": "", "tokens": 0}
        key = self.cache.key(lane_id, prompt, context)
        cached = self.cache.get(key)
        if cached is not None:
            self._log("cache_hit", lane=lane_id, key=key)
            return cached
        result = self.executor.run(lane_id, prompt, context) if self.executor else None
        if not isinstance(result, dict) or result.get("status") not in ("ok", "failed", "unknown"):
            result = {"status": "unknown", "text": "", "tokens": 0}
        self.cache.put(key, result)
        return result

    def run(self, job):
        """Full pipeline. Returns a result dict; the ledger holds the detail."""
        job_id = str(job.get("id") or "job")
        decision = self.router.route(job)
        if not self.config["enabled"]:
            self._log("job_skipped", job_id=job_id, reason="routing flag is off")
            return {"status": "disabled", "job_id": job_id, "decision": decision}
        if self.config["mode"] == "shadow":
            self._log("job_shadow", job_id=job_id, lane=decision["lane"],
                      reason="shadow mode: decided but not executed")
            return {"status": "shadow", "job_id": job_id, "decision": decision}
        if not decision["lane"]:
            self._log("job_failed", job_id=job_id, reason=decision["reason"])
            return {"status": "no_lane", "job_id": job_id, "decision": decision}

        level = decision["complexity"]["level"]
        plan = None
        if level in ("high", "critical") and self.config["max_depth"] >= 1:
            plan = self._decompose(job, decision)
        if plan is None:
            return self._run_whole(job, decision)
        return self._run_chunks(job, decision, plan, spent=plan.get("tokens", 0))

    def _decompose(self, job, decision):
        planner = self.registry.planner()
        if not planner:
            self._log("no_planner", job_id=job.get("id", ""),
                      reason="high complexity but no planner lane is available")
            return None
        prompt = ("Decompose this job into small idempotent chunks. Reply with JSON "
                  '{"chunks": [{"id", "brief", "acceptance", "tools", "depends_on", '
                  '"high_stakes"}]}. Each chunk must be independently verifiable.\n\n'
                  "Title: %s\nBrief: %s" % (job.get("title", ""), job.get("brief", "")))
        result = self._execute(planner["id"], prompt,
                               idempotency_key="decompose:%s" % job.get("id", ""))
        if result["status"] != "ok":
            self._log("decompose_failed", job_id=job.get("id", ""), lane=planner["id"],
                      status=result["status"])
            return None
        chunks, problem = _parse_chunks(result["text"])
        if problem:
            self._log("decompose_failed", job_id=job.get("id", ""), lane=planner["id"],
                      reason=problem)
            return None
        problem = _chunk_problem(chunks, self.config["max_fanout"], self.config["max_depth"])
        if problem:
            self._log("decompose_rejected", job_id=job.get("id", ""), lane=planner["id"],
                      reason=problem)
            return None
        self._log("decompose", job_id=job.get("id", ""), lane=planner["id"],
                  chunks=len(chunks), tokens=result.get("tokens", 0))
        return {"planner": planner["id"], "chunks": chunks,
                "tokens": result.get("tokens", 0)}

    def _run_whole(self, job, decision):
        """Route the job as one unit to the chosen lane."""
        lane_id = decision["lane"]
        external = bool((job.get("hints") or {}).get("external_actions"))
        key = "whole:%s" % job.get("id", "") if external else None
        result = self._execute(lane_id, str(job.get("brief") or ""),
                               context=str(job.get("context") or ""),
                               idempotency_key=key)
        if result["status"] == "duplicate":
            return {"status": "duplicate", "job_id": job.get("id", ""), "lane": lane_id}
        self._record_outcome(job.get("id", ""), lane_id, result, "whole")
        if result["status"] != "ok":
            if result["status"] == "unknown":
                # An unknown outcome is never blind-retried; stop for review.
                self._log("needs_review", job_id=job.get("id", ""), lane=lane_id,
                          reason="outcome unknown; not retried")
                return {"status": "needs_review", "job_id": job.get("id", ""),
                        "lane": lane_id}
            escalation = self.router.escalate(
                {"job_id": job.get("id", ""), "lane": lane_id,
                 "complexity": decision["complexity"], "brief": job.get("brief", ""),
                 "tools": job.get("tools", [])},
                reason="whole-job failed")
            if escalation:
                return self._run_whole_on(job, escalation, decision)
            return {"status": result["status"], "job_id": job.get("id", ""),
                    "lane": lane_id, "decision": decision}
        return {"status": "done", "job_id": job.get("id", ""), "lane": lane_id,
                "result": result.get("text", ""), "decision": decision}

    def _run_whole_on(self, job, escalation, decision):
        lane_id = escalation["to"]
        result = self._execute(lane_id, str(job.get("brief") or ""),
                               context=str(job.get("context") or ""),
                               idempotency_key="retry:%s:%s" % (job.get("id", ""), lane_id))
        self._record_outcome(job.get("id", ""), lane_id, result, "escalated")
        if result["status"] == "ok":
            return {"status": "done", "job_id": job.get("id", ""), "lane": lane_id,
                    "result": result.get("text", ""), "escalated_from": escalation["from"]}
        return {"status": result["status"], "job_id": job.get("id", ""), "lane": lane_id,
                "escalated_from": escalation["from"]}

    def _run_chunks(self, job, decision, plan, spent=0):
        job_id = job.get("id", "")
        budget = self.config["job_token_budget"]
        results = {}
        order = self._order(plan["chunks"])
        for chunk in order:
            chunk_id = chunk["id"]
            chunk_job = {"id": "%s:%s" % (job_id, chunk_id), "title": chunk.get("brief", "")[:80],
                         "brief": chunk.get("brief", ""), "tools": chunk.get("tools", []) or []}
            chunk_decision = self.router.route(chunk_job)
            if not chunk_decision["lane"]:
                self._log("chunk_blocked", job_id=job_id, chunk=chunk_id,
                          reason=chunk_decision["reason"])
                return {"status": "no_lane", "job_id": job_id, "chunk": chunk_id,
                        "decision": chunk_decision}
            est = chunk_decision["est_tokens"] or 0
            if spent + est > budget:
                self._log("budget_exceeded", job_id=job_id, chunk=chunk_id,
                          spent=spent, est=est, budget=budget)
                return {"status": "budget_exceeded", "job_id": job_id, "chunk": chunk_id,
                        "spent": spent}
            external = bool(chunk.get("external_actions"))
            key = "chunk:%s:%s" % (job_id, chunk_id) if external else None
            result = self._execute(chunk_decision["lane"], chunk.get("brief", ""),
                                   context=chunk.get("context", ""), idempotency_key=key)
            if result["status"] == "duplicate":
                continue  # already claimed; the ledger logged the suppression
            spent += result.get("tokens", 0)
            self._record_outcome(job_id, chunk_decision["lane"], result,
                                 "chunk", chunk=chunk_id)
            results[chunk_id] = result
            if result["status"] == "unknown":
                # Never blind-retry an unknown outcome. Stop for review.
                self._log("needs_review", job_id=job_id, chunk=chunk_id,
                          reason="outcome unknown; not retried")
                return {"status": "needs_review", "job_id": job_id, "chunk": chunk_id,
                        "lane": chunk_decision["lane"]}
            if result["status"] == "failed":
                escalation = self.router.escalate(
                    {"job_id": chunk_job["id"], "lane": chunk_decision["lane"],
                     "complexity": chunk_decision["complexity"],
                     "brief": chunk.get("brief", ""), "tools": chunk.get("tools", [])},
                    reason="chunk failed")
                if not escalation:
                    return {"status": "failed", "job_id": job_id, "chunk": chunk_id}
                retry = self._execute(escalation["to"], chunk.get("brief", ""),
                                      context=chunk.get("context", ""),
                                      idempotency_key="chunk-retry:%s:%s" % (job_id, chunk_id))
                spent += retry.get("tokens", 0)
                self._record_outcome(job_id, escalation["to"], retry, "chunk",
                                     chunk=chunk_id, escalated_from=escalation["from"])
                results[chunk_id] = retry
                if retry["status"] != "ok":
                    if retry["status"] == "unknown":
                        return {"status": "needs_review", "job_id": job_id,
                                "chunk": chunk_id}
                    return {"status": "failed", "job_id": job_id, "chunk": chunk_id}
        # Synthesis by the planner, judging only for high stakes or high complexity.
        synthesis, synth_tokens = self._synthesize(job, plan, results)
        spent += synth_tokens
        judged = None
        if (self.config["judge_high_stakes"] and
                (decision["complexity"]["level"] in ("high", "critical") or
                 any(c.get("high_stakes") for c in plan["chunks"]))):
            judged = self._judge(job, plan, results, synthesis)
            spent += (judged or {}).get("tokens", 0)
        status = "done"
        if self.config["job_token_budget"] and spent > self.config["job_token_budget"]:
            status = "budget_exceeded"
        self._log("job_done", job_id=job_id, chunks=len(results), tokens=spent,
                  judged=judged.get("verdict") if judged else None)
        return {"status": status, "job_id": job_id, "chunks": results,
                "synthesis": synthesis, "judge": judged, "tokens": spent}

    def _order(self, chunks):
        """Topological order by depends_on; the cycle check already passed."""
        graph = {c["id"]: list(c.get("depends_on") or []) for c in chunks}
        ordered, emitted = [], set()
        remaining = list(chunks)
        while remaining:
            ready = [c for c in remaining if all(d in emitted for d in graph[c["id"]])]
            if not ready:
                break
            for chunk in sorted(ready, key=lambda c: c["id"]):
                ordered.append(chunk)
                emitted.add(chunk["id"])
                remaining.remove(chunk)
        return ordered

    def _synthesize(self, job, plan, results):
        planner = self.registry.get(plan["planner"])
        if not planner:
            return "", 0
        parts = []
        for chunk in plan["chunks"]:
            outcome = results.get(chunk["id"], {})
            parts.append("Chunk %s (%s): %s" % (chunk["id"], outcome.get("status", "?"),
                                                str(outcome.get("text", ""))[:2000]))
        prompt = ("Synthesize the final answer from these chunk results. "
                  "Title: %s\n\n%s" % (job.get("title", ""), "\n".join(parts)))
        result = self._execute(planner["id"], prompt,
                               idempotency_key="synthesize:%s" % job.get("id", ""))
        if result["status"] != "ok":
            return "", result.get("tokens", 0)
        return result.get("text", ""), result.get("tokens", 0)

    def _judge(self, job, plan, results, synthesis):
        judge_lane = self.registry.planner()
        if not judge_lane:
            return None
        prompt = ("Judge this result. Reply with JSON {\"verdict\": \"pass\" or \"fail\", "
                  "\"reason\": \"...\"}.\n\nResult:\n%s" % synthesis[:4000])
        result = self._execute(judge_lane["id"], prompt,
                               idempotency_key="judge:%s" % job.get("id", ""))
        verdict, reason = "unknown", ""
        if result["status"] == "ok":
            start, end = result["text"].find("{"), result["text"].rfind("}")
            if start >= 0 and end > start:
                try:
                    payload = json.loads(result["text"][start:end + 1])
                    verdict = str(payload.get("verdict", "unknown"))
                    reason = str(payload.get("reason", ""))[:300]
                except ValueError:
                    pass
        self._log("judge", job_id=job.get("id", ""), lane=judge_lane["id"],
                  verdict=verdict, reason=reason)
        return {"verdict": verdict, "reason": reason, "tokens": result.get("tokens", 0)}

    def _record_outcome(self, job_id, lane_id, result, scope, **extra):
        kind = {"ok": "chunk_done", "failed": "chunk_failed"}.get(result["status"],
                                                                  "chunk_unknown")
        fields = {"job_id": job_id, "lane": lane_id, "scope": scope,
                  "status": result["status"], "tokens": result.get("tokens", 0)}
        fields.update(extra)
        self._log(kind, **fields)
        if result["status"] == "ok":
            self.router.note_spend(job_id, result.get("tokens", 0), lane_id)