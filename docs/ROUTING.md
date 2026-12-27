# Dynamic routing

Smart lane selection for jobs: classify the work, then send it to the cheapest,
lowest-carbon lane that still meets the accuracy floor for its complexity.
The engine lives in `abos/routing.py`. It is standalone: the feature flag is
off by default and the default mode is `shadow` (decisions are classified and
logged, work is never moved). Nothing in the running server changes behaviour
until the owner turns the flag on.

## Attribution: CAIR

The carbon-aware routing principle follows:

> Eshaan Jain and Preethi Raghuveeran, "Real-Time Carbon-Aware Inference
> Routing", DOI [10.1109/GAISS66401.2026.11779716](https://doi.org/10.1109/GAISS66401.2026.11779716).

The paper reports a 45.5 percent carbon reduction. That figure is the paper's
own measured result on the authors' testbed. It is **not** a result of this
product, and must never be quoted as one. This codebase has not measured a
carbon reduction of its own yet; it only records per-lane carbon estimates so
that a real measurement can be made later.

## Contribution boundary

What comes from CAIR:

- The core idea: choose an inference lane by carbon intensity subject to a
  quality constraint, in real time, per request.

What is original to Agent Bridge OS (not claimed by the paper):

- A deterministic complexity classifier (low/medium/high/critical) built from
  task type, length, tools, risk, ambiguity, code scope and safety words.
- A capability registry per lane: quality tier, cost per 1k tokens or free
  quota, latency, context window, tools, configurable carbon factor, and
  health/quota/resting state.
- Decomposition orchestration: high-complexity work goes to the strongest
  available planner, which splits it into small idempotent chunks with
  acceptance criteria; chunks are routed to the cheapest capable lanes; the
  planner synthesizes; a judge runs only on final or high-stakes work.
- Guardrails: per-job token budget, context compression, result cache and
  dedupe, max depth and fanout, an idempotency log that suppresses duplicate
  external actions, and a rule that an unknown outcome is never blind-retried.
- A routing decision ledger (append-only JSONL) with reason, complexity,
  rejected candidates and reasons, estimated cost/carbon/tokens, and later
  actual outcomes for learning.
- Config hardening in the house style: every bad value falls back to a safe
  default and is reported, so a hand-edit mistake never takes the app down.

## Measured versus estimated

The ledger marks every estimate as an estimate (`estimates_are_estimates: true`):

- Token counts are **measured** when the vendor returns them, and **estimated**
  (characters / 4) otherwise, the same convention as the task store.
- Cost figures are **estimates** from the configured price per lane.
- Carbon factors are **configurable estimates** per lane. They become measured
  only if a vendor publishes per-token carbon intensity; until then they are
  planning inputs, not measurements.
- Latency and context figures are configuration, not probes.

## Configuration

All keys live under `"routing"` in `config.json`. Defaults are safe: the flag
is off and the mode is shadow.

| Key | Default | Bounds | Meaning |
| --- | --- | --- | --- |
| `enabled` | `false` | bool | Feature flag. Off means nothing is routed. |
| `mode` | `"shadow"` | shadow, enforce | Shadow decides and logs only; enforce moves work. |
| `max_depth` | `1` | 0-5 | Decomposition depth. 0 disables decomposition. |
| `max_fanout` | `8` | 1-64 | Most chunks one job may spawn. |
| `job_token_budget` | `250000` | 0-1e9 | Per-job token cap; 0 means no cap. |
| `carbon_budget_g` | `0` | 0-1e9 | Per-job carbon cap in grams; 0 means no cap. |
| `cache_ttl_secs` | `900` | 0-86400 | Result cache lifetime. |
| `judge_high_stakes` | `true` | bool | Judge final and high-stakes work only. |
| `lanes` | `[]` | list | Capability registry entries; see below. |

A lane entry:

```json
{"id": "local-llama", "quality_tier": 2, "cost_per_1k_tokens_usd": 0.0,
 "free_quota_tokens": 0, "latency_ms": 800, "context_tokens": 32768,
 "tools": ["shell"], "carbon_g_per_token": 0.05, "local": true,
 "health": "ok", "planner": false}
```

`quality_tier` 0-3 must meet the complexity floor (low 0, medium 1, high 2,
critical 3). The floor is never lowered to save cost or carbon: if no lane
qualifies, the job waits or goes to review. `free_quota_tokens: 0` with a
zero price means an unlimited free lane (for example a local model).
`health` accepts `ok`, `degraded` or `down`; a `down` lane is never chosen.
`resting_until` (unix seconds) parks a lane after a failure or quota event.

## How selection works

1. Classify the job. Signals: task type, length, tools, risk words,
   ambiguity, code scope, safety words. Weighted score maps to
   low/medium/high/critical; safety-critical words force critical.
2. Screen every lane: health, resting, quota, quality floor, context window,
   required tools, carbon budget. Rejections are recorded with reasons.
3. Rank the survivors: free and local lanes first, then cheapest, then
   lowest carbon, then lowest latency.
4. High or critical complexity goes to the strongest available planner for
   decomposition; chunks are routed individually and the planner synthesizes.
   A judge runs only on final or high-stakes work.
5. Ambiguous briefs raise the accuracy floor one tier (low confidence
   escalates). An unknown outcome stops the job for review; it is never
   blind-retried. External actions carry idempotency keys and are suppressed
   on repeat.

Every step is written to the routing decision ledger
(`data/routing_ledger.jsonl` when the server wires it in): kind, job, lane,
complexity, reason, rejected candidates, and the estimates above.

## Enabling (owner action, not done by this branch)

1. Set `routing.enabled: true` and keep `mode: "shadow"`.
2. Watch the ledger for a week: check classifications and rejections.
3. Only then set `mode: "enforce"`.

## Residuals

- The live task lifecycle (`abos/tasks.py`) is not wired to the router yet;
  the engine is standalone behind the flag. Wiring it in is a separate,
  deliberate change.
- Carbon factors are owner-configured estimates; no vendor carbon data is
  fetched automatically.
- The classifier is a readable word-and-length heuristic on purpose. It is
  auditable, not a model.