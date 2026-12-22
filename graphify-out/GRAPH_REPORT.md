# Graph Report - agent-bridge-os  (2026-12-21)

## Corpus Check
- 64 files · ~42,593 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 10 file(s) not represented in the graph (top: .mmd 7, (none) 3)

## Summary
- 1005 nodes · 2632 edges · 41 communities (32 shown, 9 thin omitted)
- Extraction: 91% EXTRACTED · 9% INFERRED · 0% AMBIGUOUS · INFERRED: 229 edges (avg confidence: 0.86)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `261d83fb`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- dashboard.js
- vault.py
- abos/server.py
- Tasks
- Store
- Agent Bridge OS
- command.py
- CommandTest
- Changelog
- PollerTest
- Ingress
- agent_metrics
- Queue
- test_os.py
- hardware.py
- test_bridgeq.py
- backup.py
- adapters.py
- dashboard_server.py
- abos/__main__.py
- AppTest
- Base
- .ensure
- ModelManager
- json
- machine
- LeaderboardRouteTest
- FakeProbes
- export.py
- build_pack
- dashboard.py
- Handler
- mcp.py
- bridgeq
- Multi-machine federation (design only, not implemented)
- OS features
- dashboard
- FrontendTest
- VaultApiTest
- HygieneTest
- TokenPromptTest

## God Nodes (most connected - your core abstractions)
1. `Queue` - 59 edges
2. `el()` - 47 edges
3. `Ingress` - 43 edges
4. `IngressTest` - 36 edges
5. `Store` - 29 edges
6. `Vault` - 29 edges
7. `main()` - 27 edges
8. `api()` - 27 edges
9. `main()` - 26 edges
10. `panel()` - 24 edges

## Surprising Connections (you probably didn't know these)
- `Job flow` --references--> `plan()`  [INFERRED]
  docs/FEDERATION.md → abos/models.py
- `Receiver contract (all required)` --references--> `is_older_key()`  [INFERRED]
  docs/INGRESS-CUTOVER.md → bridgeq/ingress.py
- `What exists` --references--> `is_older_key()`  [INFERRED]
  docs/INGRESS-CUTOVER.md → bridgeq/ingress.py
- `What exists` --references--> `eligible()`  [INFERRED]
  docs/INGRESS-CUTOVER.md → bridgeq/ingress.py
- `queue()` --calls--> `Queue`  [EXTRACTED]
  abos/__main__.py → bridgeq/queue.py

## Import Cycles
- None detected.

## Communities (41 total, 9 thin omitted)

### Community 0 - "dashboard.js"
Cohesion: 0.11
Nodes (76): failure(), health(), LIVE, main, PAGES, render(), skeleton(), unsaved() (+68 more)

### Community 1 - "vault.py"
Cohesion: 0.06
Nodes (18): check_sources(), estimate_tokens(), for_store(), known_keys(), link_targets(), main(), parse_note(), redact() (+10 more)

### Community 2 - "abos/server.py"
Cohesion: 0.16
Nodes (7): serve(), _digest(), tokens_today(), total_tokens(), metrics(), listening(), main()

### Community 3 - "Tasks"
Cohesion: 0.10
Nodes (10): _event(), _int(), _limit(), normalise_usage(), TaskError, Tasks, chain_problem(), clean_config() (+2 more)

### Community 4 - "Store"
Cohesion: 0.06
Nodes (16): make_server(), main(), queue(), available_models(), OllamaRuntime, _hash(), Users, make_server() (+8 more)

### Community 5 - "Agent Bridge OS"
Cohesion: 0.06
Nodes (30): Backend (`abos/`), Code map, Common changes, Frontend (`static/`), Rules to keep, Command line, Context packs, HTTP API (+22 more)

### Community 6 - "command.py"
Cohesion: 0.06
Nodes (26): _agent_id(), _brief_view(), CommandError, _describe(), _matches(), notices(), _one(), parse() (+18 more)

### Community 8 - "Changelog"
Cohesion: 0.15
Nodes (12): 0.1.0, 0.2.0 - 2026-12-20, 0.3.0 - 2026-12-20, 0.4.0 - 2026-12-20, Added, Added, Added, Added (+4 more)

### Community 9 - "PollerTest"
Cohesion: 0.11
Nodes (5): FeedPoller, poll(), PollerHttpTest, make(), PollerTest

### Community 10 - "Ingress"
Cohesion: 0.07
Nodes (23): eligible(), from_message(), Ingress, is_older_key(), _safe(), main(), Hermes ingress cutover checklist, Owner questions (answer each, with a name) (+15 more)

### Community 11 - "agent_metrics"
Cohesion: 0.19
Nodes (9): agent_metrics(), _is_timeout(), leaderboard(), _m(), _na(), _num(), leaderboard(), LeaderboardTests (+1 more)

### Community 12 - "Queue"
Cohesion: 0.07
Nodes (10): _dumps(), Queue, Metrics routes, Base, Clock, QueueTest, WorkerTest, AdapterTest (+2 more)

### Community 14 - "hardware.py"
Cohesion: 0.10
Nodes (10): _cpu_model(), detect(), _gb(), _gpus(), _meminfo(), _memory(), _pressure(), Probes (+2 more)

### Community 15 - "test_bridgeq.py"
Cohesion: 0.16
Nodes (4): expand(), load_config(), Backpressure, chunk()

### Community 16 - "backup.py"
Cohesion: 0.15
Nodes (10): create(), _files(), _read(), restore(), _safe(), verify(), _file_lock(), _quote() (+2 more)

### Community 17 - "adapters.py"
Cohesion: 0.12
Nodes (8): echo(), main(), ollama(), resolve(), Retry, run_units(), save_to(), split_text()

### Community 18 - "dashboard_server.py"
Cohesion: 0.18
Nodes (9): build_status(), fetch_json(), Handler, job_duration(), parse_iso(), read_json_files(), redact(), redact_obj() (+1 more)

### Community 19 - "abos/__main__.py"
Cohesion: 0.15
Nodes (7): dispatch(), _owned(), RpcError, task_view(), _emit(), _show(), allows()

### Community 21 - "Base"
Cohesion: 0.18
Nodes (4): Base, HeaderTest, InputTest, RegressionTest

### Community 22 - ".ensure"
Cohesion: 0.18
Nodes (4): budgets(), footprint(), ModelTooLarge, NotEnoughMemory

### Community 23 - "ModelManager"
Cohesion: 0.21
Nodes (3): ModelManager, FakeRuntime, ModelTest

### Community 24 - "json"
Cohesion: 0.25
Nodes (8): command_for(), _execute(), _kill_group(), _read_json(), render_prompt(), run_one(), serve(), loop()

### Community 25 - "machine"
Cohesion: 0.22
Nodes (3): plan(), HardwareTest, machine()

### Community 26 - "LeaderboardRouteTest"
Cohesion: 0.24
Nodes (3): Base, LeaderboardRouteTest, PollCommandTest

### Community 28 - "export.py"
Cohesion: 0.33
Nodes (3): _cell(), export_audit(), _write_new()

### Community 29 - "build_pack"
Cohesion: 0.22
Nodes (3): build_pack(), _sections(), SurfaceTest

### Community 30 - "dashboard.py"
Cohesion: 0.31
Nodes (4): make_server(), do_GET(), render(), _table()

### Community 32 - "mcp.py"
Cohesion: 0.39
Nodes (4): call_tool(), _error(), handle(), serve()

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

## Knowledge Gaps
- **9 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `Queue` connect `Queue` to `Store`, `Ingress`, `test_os.py`, `test_bridgeq.py`, `backup.py`, `abos/__main__.py`?**
  _High betweenness centrality (0.129) - this node is a cross-community bridge._
- **Are the 9 inferred relationships involving `Queue` (e.g. with `Ingress` and `Base`) actually correct?**
  _`Queue` has 9 INFERRED edges - model-reasoned connections that need verification._
- **Should `dashboard.js` be split into smaller, more focused modules?**
  _Cohesion score 0.10986367281475541 - nodes in this community are weakly interconnected._
- **Why does `main()` connect `Store` to `abos/server.py`, `PollerTest`, `Queue`, `hardware.py`, `backup.py`, `abos/__main__.py`, `.ensure`, `ModelManager`, `json`, `machine`, `LeaderboardRouteTest`, `export.py`, `mcp.py`?**
  _High betweenness centrality (0.074) - this node is a cross-community bridge._
- **Are the 2 inferred relationships involving `Ingress` (e.g. with `Queue` and `IngressTest`) actually correct?**
  _`Ingress` has 2 INFERRED edges - model-reasoned connections that need verification._
- **Should `vault.py` be split into smaller, more focused modules?**
  _Cohesion score 0.055087719298245616 - nodes in this community are weakly interconnected._
- **Why does `Ingress` connect `Ingress` to `Queue`, `test_bridgeq.py`?**
  _High betweenness centrality (0.049) - this node is a cross-community bridge._