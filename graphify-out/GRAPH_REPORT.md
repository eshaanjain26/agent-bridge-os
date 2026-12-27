# Graph Report - agent-bridge-os  (2026-12-26)

## Corpus Check
- 74 files · ~60,487 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 11 file(s) not represented in the graph (top: .mmd 7, (none) 3, .example 1)

## Summary
- 1331 nodes · 3263 edges · 48 communities (38 shown, 10 thin omitted)
- Extraction: 92% EXTRACTED · 8% INFERRED · 0% AMBIGUOUS · INFERRED: 250 edges (avg confidence: 0.86)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `f0adcb2c`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- dashboard.js
- vault.py
- abos/server.py
- Tasks
- AppTest
- Agent Bridge OS
- Handler
- Registry
- Changelog
- PollerTest
- Ingress
- agent_metrics
- routing.py
- test_os.py
- hardware.py
- test_bridgeq.py
- main
- adapters.py
- dashboard_server.py
- test_console.py
- Store
- Base
- .ensure
- OllamaRuntime
- json
- machine
- ConsoleTest
- FakeProbes
- console_smoke.js
- Queue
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
- Dynamic routing
- command.py
- a2a.py
- Handler
- Handler
- FakeBridge
- .ensure
- HygieneTest

## God Nodes (most connected - your core abstractions)
1. `Queue` - 55 edges
2. `el()` - 44 edges
3. `Ingress` - 43 edges
4. `IngressTest` - 36 edges
5. `Registry` - 29 edges
6. `lane()` - 29 edges
7. `Store` - 29 edges
8. `Vault` - 29 edges
9. `Router` - 26 edges
10. `main()` - 26 edges

## Surprising Connections (you probably didn't know these)
- `Job flow` --references--> `plan()`  [INFERRED]
  docs/FEDERATION.md → abos/models.py
- `Receiver contract (all required)` --references--> `is_older_key()`  [INFERRED]
  docs/INGRESS-CUTOVER.md → bridgeq/ingress.py
- `What exists` --references--> `is_older_key()`  [INFERRED]
  docs/INGRESS-CUTOVER.md → bridgeq/ingress.py
- `What exists` --references--> `eligible()`  [INFERRED]
  docs/INGRESS-CUTOVER.md → bridgeq/ingress.py
- `ExportBackupTest` --uses--> `Store`  [INFERRED]
  tests/test_os.py → abos/store.py

## Import Cycles
- None detected.

## Communities (48 total, 10 thin omitted)

### Community 0 - "dashboard.js"
Cohesion: 0.11
Nodes (73): failure(), health(), LIVE, main, PAGES, render(), skeleton(), unsaved() (+65 more)

### Community 1 - "vault.py"
Cohesion: 0.06
Nodes (18): check_sources(), estimate_tokens(), for_store(), known_keys(), link_targets(), main(), parse_note(), redact() (+10 more)

### Community 2 - "abos/server.py"
Cohesion: 0.13
Nodes (13): diagrams(), _public(), serve(), vault_get(), tokens_today(), total_tokens(), agents(), external() (+5 more)

### Community 3 - "Tasks"
Cohesion: 0.08
Nodes (12): _event(), _int(), _limit(), normalise_usage(), TaskError, Tasks, chain_problem(), clean_config() (+4 more)

### Community 4 - "AppTest"
Cohesion: 0.11
Nodes (8): _hash(), Users, make_server(), AppTest, call(), rpc(), RbacTest, start()

### Community 5 - "Agent Bridge OS"
Cohesion: 0.06
Nodes (30): Backend (`abos/`), Code map, Common changes, Frontend (`static/`), Rules to keep, Command line, Context packs, HTTP API (+22 more)

### Community 6 - "Handler"
Cohesion: 0.09
Nodes (13): check_format(), live_check(), mask(), _NoRedirect, allows(), permission_for(), _agent(), ApiError (+5 more)

### Community 7 - "Registry"
Cohesion: 0.06
Nodes (12): clean_lane(), estimate_tokens(), Registry, Router, CarbonBudgetTest, EscalationTest, FakeExecutor, lane() (+4 more)

### Community 8 - "Changelog"
Cohesion: 0.15
Nodes (12): 0.1.0, 0.2.0 - 2026-12-20, 0.3.0 - 2026-12-20, 0.4.0 - 2026-12-20, Added, Added, Added, Added (+4 more)

### Community 9 - "PollerTest"
Cohesion: 0.12
Nodes (5): FeedPoller, http_fetch(), PollerHttpTest, make(), PollerTest

### Community 10 - "Ingress"
Cohesion: 0.07
Nodes (20): eligible(), Ingress, is_older_key(), Hermes ingress cutover checklist, Owner questions (answer each, with a name), Pre-cutover tests, Receiver contract (all required), Rollback (+12 more)

### Community 11 - "agent_metrics"
Cohesion: 0.22
Nodes (8): agent_metrics(), _is_timeout(), leaderboard(), _m(), _na(), _num(), LeaderboardTests, row()

### Community 12 - "routing.py"
Cohesion: 0.05
Nodes (14): ActionLog, _chunk_problem(), visit(), classify(), compress_context(), Ledger, _length_score(), Orchestrator (+6 more)

### Community 14 - "hardware.py"
Cohesion: 0.10
Nodes (10): _cpu_model(), detect(), _gb(), _gpus(), _meminfo(), _memory(), _pressure(), Probes (+2 more)

### Community 15 - "test_bridgeq.py"
Cohesion: 0.16
Nodes (7): from_message(), _safe(), expand(), load_config(), main(), Backpressure, chunk()

### Community 16 - "main"
Cohesion: 0.13
Nodes (12): make_server(), create(), _files(), restore(), _safe(), verify(), _cell(), export_audit() (+4 more)

### Community 17 - "adapters.py"
Cohesion: 0.12
Nodes (9): echo(), main(), ollama(), resolve(), Retry, run_units(), save_to(), split_text() (+1 more)

### Community 18 - "dashboard_server.py"
Cohesion: 0.18
Nodes (9): build_status(), fetch_json(), Handler, job_duration(), parse_iso(), read_json_files(), redact(), redact_obj() (+1 more)

### Community 19 - "test_console.py"
Cohesion: 0.11
Nodes (7): _read(), Config, main(), make_server(), Server, RealBridgeTest, serve()

### Community 21 - "Base"
Cohesion: 0.18
Nodes (4): Base, HeaderTest, InputTest, RegressionTest

### Community 22 - ".ensure"
Cohesion: 0.19
Nodes (3): ModelManager, FakeRuntime, ModelTest

### Community 24 - "json"
Cohesion: 0.25
Nodes (8): command_for(), _execute(), _kill_group(), _read_json(), render_prompt(), run_one(), serve(), loop()

### Community 25 - "machine"
Cohesion: 0.22
Nodes (3): plan(), HardwareTest, machine()

### Community 26 - "ConsoleTest"
Cohesion: 0.06
Nodes (8): dead_reason(), _json(), redact(), retry_refusal(), Store, App, call(), ConsoleTest

### Community 28 - "console_smoke.js"
Cohesion: 0.07
Nodes (20): assert, [base, token, dir], button(), context, current(), errors, fire(), fs (+12 more)

### Community 29 - "Queue"
Cohesion: 0.05
Nodes (14): queue(), _dumps(), Queue, Metrics routes, Base, Clock, QueueTest, SurfaceTest (+6 more)

### Community 30 - "dashboard.py"
Cohesion: 0.31
Nodes (4): make_server(), do_GET(), render(), _table()

### Community 31 - "Console design notes"
Cohesion: 0.07
Nodes (25): Browser check, Console deploy readiness, Deploy on the Mac, Done, Push and merge, Rollback, Waiting on the owner, Badge colours by status (+17 more)

### Community 32 - "mcp.py"
Cohesion: 0.18
Nodes (6): call_tool(), _error(), handle(), serve(), available_models(), _file_lock()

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

### Community 40 - "Dynamic routing"
Cohesion: 0.22
Nodes (8): Attribution: CAIR, Configuration, Contribution boundary, Dynamic routing, Enabling (owner action, not done by this branch), How selection works, Measured versus estimated, Residuals

### Community 43 - "command.py"
Cohesion: 0.14
Nodes (12): _agent_id(), _brief_view(), CommandError, _describe(), _matches(), notices(), _one(), parse() (+4 more)

### Community 44 - "a2a.py"
Cohesion: 0.31
Nodes (4): dispatch(), _owned(), RpcError, task_view()

### Community 49 - ".ensure"
Cohesion: 0.18
Nodes (4): budgets(), footprint(), ModelTooLarge, NotEnoughMemory

## Knowledge Gaps
- **10 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `Queue` connect `Queue` to `AppTest`, `Ingress`, `test_os.py`, `test_bridgeq.py`, `main`?**
  _High betweenness centrality (0.060) - this node is a cross-community bridge._
- **Are the 5 inferred relationships involving `Queue` (e.g. with `Ingress` and `Base`) actually correct?**
  _`Queue` has 5 INFERRED edges - model-reasoned connections that need verification._
- **Should `dashboard.js` be split into smaller, more focused modules?**
  _Cohesion score 0.11431090214516602 - nodes in this community are weakly interconnected._
- **Why does `Ingress` connect `Ingress` to `test_bridgeq.py`, `Queue`?**
  _High betweenness centrality (0.045) - this node is a cross-community bridge._
- **Are the 2 inferred relationships involving `Ingress` (e.g. with `Queue` and `IngressTest`) actually correct?**
  _`Ingress` has 2 INFERRED edges - model-reasoned connections that need verification._
- **Should `vault.py` be split into smaller, more focused modules?**
  _Cohesion score 0.055087719298245616 - nodes in this community are weakly interconnected._
- **Why does `AppTest` connect `AppTest` to `abos/server.py`, `test_os.py`?**
  _High betweenness centrality (0.042) - this node is a cross-community bridge._