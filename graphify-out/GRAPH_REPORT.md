# Graph Report - agent-bridge-os  (2026-12-23)

## Corpus Check
- 71 files · ~52,725 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 11 file(s) not represented in the graph (top: .mmd 7, (none) 3, .example 1)

## Summary
- 1166 nodes · 2917 edges · 49 communities (39 shown, 10 thin omitted)
- Extraction: 92% EXTRACTED · 8% INFERRED · 0% AMBIGUOUS · INFERRED: 233 edges (avg confidence: 0.86)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `27cd2d7d`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- dashboard.js
- vault.py
- abos/server.py
- Tasks
- Store
- Agent Bridge OS
- Handler
- CommandTest
- Changelog
- PollerTest
- IngressTest
- agent_metrics
- Queue
- test_os.py
- hardware.py
- test_bridgeq.py
- backup.py
- adapters.py
- dashboard_server.py
- test_console.py
- AppTest
- Base
- .ensure
- FakeRuntime
- json
- machine
- ConsoleTest
- FakeProbes
- console_smoke.js
- .get
- dashboard.py
- Console design notes
- mcp.py
- bridgeq
- Multi-machine federation (design only, not implemented)
- OS features
- dashboard
- FrontendTest
- VaultApiTest
- static/app.js
- TokenPromptTest
- .submit
- Ingress
- command.py
- from_message
- Handler
- sys
- .claim
- FakeBridge

## God Nodes (most connected - your core abstractions)
1. `Queue` - 59 edges
2. `el()` - 44 edges
3. `Ingress` - 43 edges
4. `IngressTest` - 36 edges
5. `Vault` - 29 edges
6. `Store` - 29 edges
7. `main()` - 26 edges
8. `main()` - 26 edges
9. `api()` - 25 edges
10. `ConsoleTest` - 23 edges

## Surprising Connections (you probably didn't know these)
- `Receiver contract (all required)` --references--> `is_older_key()`  [INFERRED]
  docs/INGRESS-CUTOVER.md → bridgeq/ingress.py
- `Job flow` --references--> `plan()`  [INFERRED]
  docs/FEDERATION.md → abos/models.py
- `What exists` --references--> `is_older_key()`  [INFERRED]
  docs/INGRESS-CUTOVER.md → bridgeq/ingress.py
- `What exists` --references--> `eligible()`  [INFERRED]
  docs/INGRESS-CUTOVER.md → bridgeq/ingress.py
- `IngressTest` --uses--> `Ingress`  [INFERRED]
  tests/test_ingress.py → bridgeq/ingress.py

## Import Cycles
- None detected.

## Communities (49 total, 10 thin omitted)

### Community 0 - "dashboard.js"
Cohesion: 0.11
Nodes (73): failure(), health(), LIVE, main, PAGES, render(), skeleton(), unsaved() (+65 more)

### Community 1 - "vault.py"
Cohesion: 0.06
Nodes (18): check_sources(), estimate_tokens(), for_store(), known_keys(), link_targets(), main(), parse_note(), redact() (+10 more)

### Community 2 - "abos/server.py"
Cohesion: 0.16
Nodes (10): diagrams(), _public(), _digest(), tokens_today(), total_tokens(), agents(), external(), health() (+2 more)

### Community 3 - "Tasks"
Cohesion: 0.09
Nodes (11): _event(), _int(), _limit(), normalise_usage(), TaskError, Tasks, chain_problem(), clean_config() (+3 more)

### Community 4 - "Store"
Cohesion: 0.06
Nodes (17): make_server(), main(), queue(), available_models(), OllamaRuntime, _hash(), Users, make_server() (+9 more)

### Community 5 - "Agent Bridge OS"
Cohesion: 0.06
Nodes (30): Backend (`abos/`), Code map, Common changes, Frontend (`static/`), Rules to keep, Command line, Context packs, HTTP API (+22 more)

### Community 6 - "Handler"
Cohesion: 0.11
Nodes (10): check_format(), live_check(), mask(), _NoRedirect, _agent(), ApiError, Handler, key_action() (+2 more)

### Community 7 - "CommandTest"
Cohesion: 0.14
Nodes (7): card(), dispatch(), Handler, _owned(), RpcError, allows(), CommandTest

### Community 8 - "Changelog"
Cohesion: 0.15
Nodes (12): 0.1.0, 0.2.0 - 2026-12-20, 0.3.0 - 2026-12-20, 0.4.0 - 2026-12-20, Added, Added, Added, Added (+4 more)

### Community 9 - "PollerTest"
Cohesion: 0.11
Nodes (6): FeedPoller, http_fetch(), poll(), PollerHttpTest, make(), PollerTest

### Community 10 - "IngressTest"
Cohesion: 0.16
Nodes (6): is_older_key(), IngressTest, accept(), slow_old(), first(), slow()

### Community 11 - "agent_metrics"
Cohesion: 0.19
Nodes (9): agent_metrics(), _is_timeout(), leaderboard(), _m(), _na(), _num(), leaderboard(), LeaderboardTests (+1 more)

### Community 12 - "Queue"
Cohesion: 0.12
Nodes (4): _dumps(), Queue, Metrics routes, QueueTest

### Community 14 - "hardware.py"
Cohesion: 0.10
Nodes (10): _cpu_model(), detect(), _gb(), _gpus(), _meminfo(), _memory(), _pressure(), Probes (+2 more)

### Community 15 - "test_bridgeq.py"
Cohesion: 0.15
Nodes (5): build_pack(), _sections(), expand(), Backpressure, chunk()

### Community 16 - "backup.py"
Cohesion: 0.17
Nodes (9): create(), _files(), _read(), restore(), _safe(), verify(), _cell(), export_audit() (+1 more)

### Community 17 - "adapters.py"
Cohesion: 0.12
Nodes (9): echo(), main(), ollama(), resolve(), Retry, run_units(), save_to(), split_text() (+1 more)

### Community 18 - "dashboard_server.py"
Cohesion: 0.18
Nodes (9): build_status(), fetch_json(), Handler, job_duration(), parse_iso(), read_json_files(), redact(), redact_obj() (+1 more)

### Community 19 - "test_console.py"
Cohesion: 0.14
Nodes (4): permission_for(), main(), make_server(), serve()

### Community 21 - "Base"
Cohesion: 0.18
Nodes (4): Base, HeaderTest, InputTest, RegressionTest

### Community 22 - ".ensure"
Cohesion: 0.17
Nodes (5): budgets(), ModelManager, ModelTooLarge, NotEnoughMemory, ModelTest

### Community 24 - "json"
Cohesion: 0.13
Nodes (12): task_view(), _emit(), _show(), load_config(), command_for(), _execute(), _kill_group(), _read_json() (+4 more)

### Community 25 - "machine"
Cohesion: 0.22
Nodes (3): plan(), HardwareTest, machine()

### Community 26 - "ConsoleTest"
Cohesion: 0.06
Nodes (10): dead_reason(), _json(), redact(), retry_refusal(), Store, App, Config, call() (+2 more)

### Community 28 - "console_smoke.js"
Cohesion: 0.07
Nodes (20): assert, [base, token, dir], button(), context, current(), errors, fire(), fs (+12 more)

### Community 29 - ".get"
Cohesion: 0.13
Nodes (5): Base, Clock, QueueTest, SurfaceTest, WorkerTest

### Community 30 - "dashboard.py"
Cohesion: 0.36
Nodes (4): make_server(), do_GET(), render(), _table()

### Community 31 - "Console design notes"
Cohesion: 0.07
Nodes (25): Browser check, Console deploy readiness, Deploy on the Mac, Done, Push and merge, Rollback, Waiting on the owner, Badge colours by status (+17 more)

### Community 32 - "mcp.py"
Cohesion: 0.21
Nodes (5): call_tool(), _error(), handle(), serve(), _file_lock()

### Community 33 - "bridgeq"
Cohesion: 0.25
Nodes (7): Batch file, Behaviour, bridgeq, Hermes ingress (off by default), Not verified, Run, Side effects

### Community 34 - "Multi-machine federation (design only, not implemented)"
Cohesion: 0.25
Nodes (7): Goal, Job flow, Multi-machine federation (design only, not implemented), Open questions, Order of work, Security, Shape

### Community 35 - "OS features"
Cohesion: 0.25
Nodes (8): Backups and exports, Hardware and models, Limits, Long tasks, MCP and A2A, OS features, Plugin adapters, Roles

### Community 36 - "dashboard"
Cohesion: 0.33
Nodes (5): dashboard, Origin, Run, Safety, What it reads

### Community 39 - "static/app.js"
Cohesion: 0.22
Nodes (24): act(), actError, age(), agents(), api(), badge(), clearErrors(), drawErrors() (+16 more)

### Community 41 - ".submit"
Cohesion: 0.21
Nodes (3): main(), requeue_and_finish(), task()

### Community 42 - "Ingress"
Cohesion: 0.13
Nodes (4): Ingress, stalled(), old(), ack()

### Community 43 - "command.py"
Cohesion: 0.19
Nodes (10): _agent_id(), _brief_view(), CommandError, _describe(), _matches(), notices(), _one(), parse() (+2 more)

### Community 44 - "from_message"
Cohesion: 0.14
Nodes (9): eligible(), from_message(), _safe(), Hermes ingress cutover checklist, Owner questions (answer each, with a name), Pre-cutover tests, Receiver contract (all required), Rollback (+1 more)

### Community 46 - "sys"
Cohesion: 0.36
Nodes (3): serve(), listening(), main()

## Knowledge Gaps
- **10 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `Queue` connect `Queue` to `Store`, `IngressTest`, `test_os.py`, `test_bridgeq.py`, `adapters.py`, `json`, `.get`, `.submit`, `Ingress`, `.claim`?**
  _High betweenness centrality (0.098) - this node is a cross-community bridge._
- **Are the 9 inferred relationships involving `Queue` (e.g. with `Ingress` and `Base`) actually correct?**
  _`Queue` has 9 INFERRED edges - model-reasoned connections that need verification._
- **Should `dashboard.js` be split into smaller, more focused modules?**
  _Cohesion score 0.11431090214516602 - nodes in this community are weakly interconnected._
- **Why does `Ingress` connect `Ingress` to `IngressTest`, `Queue`, `test_bridgeq.py`, `.submit`, `from_message`, `.claim`?**
  _High betweenness centrality (0.049) - this node is a cross-community bridge._
- **Are the 2 inferred relationships involving `Ingress` (e.g. with `Queue` and `IngressTest`) actually correct?**
  _`Ingress` has 2 INFERRED edges - model-reasoned connections that need verification._
- **Should `vault.py` be split into smaller, more focused modules?**
  _Cohesion score 0.055087719298245616 - nodes in this community are weakly interconnected._
- **Why does `main()` connect `.submit` to `IngressTest`, `Queue`, `test_bridgeq.py`, `test_console.py`, `json`, `.get`, `dashboard.py`, `Ingress`, `from_message`?**
  _High betweenness centrality (0.039) - this node is a cross-community bridge._