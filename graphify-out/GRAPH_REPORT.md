# Graph Report - agent-bridge-os  (2026-12-21)

## Corpus Check
- 57 files · ~40,607 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 10 file(s) not represented in the graph (top: .mmd 7, (none) 3)

## Summary
- 301 nodes · 589 edges · 9 communities (8 shown, 1 thin omitted)
- Extraction: 99% EXTRACTED · 1% INFERRED · 0% AMBIGUOUS · INFERRED: 5 edges (avg confidence: 0.87)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `3d137eb7`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- dashboard.js
- vault.py
- server.py
- Tasks
- rbac.py
- Agent Bridge OS
- command.py
- CommandTest
- Changelog

## God Nodes (most connected - your core abstractions)
1. `Vault` - 26 edges
2. `Tasks` - 20 edges
3. `CommandTest` - 15 edges
4. `Handler` - 14 edges
5. `TaskError` - 14 edges
6. `_event()` - 13 edges
7. `ApiError` - 12 edges
8. `dashboard()` - 12 edges
9. `Users` - 10 edges
10. `parse()` - 8 edges

## Surprising Connections (you probably didn't know these)
- `Handler` --uses--> `TaskError`  [INFERRED]
  abos/server.py → abos/tasks.py
- `run()` --calls--> `TaskError`  [EXTRACTED]
  abos/command.py → abos/tasks.py
- `make_server()` --calls--> `Users`  [EXTRACTED]
  abos/server.py → abos/rbac.py
- `make_server()` --calls--> `Tasks`  [EXTRACTED]
  abos/server.py → abos/tasks.py
- `make_server()` --calls--> `for_store()`  [EXTRACTED]
  abos/server.py → abos/vault.py

## Import Cycles
- None detected.

## Communities (9 total, 1 thin omitted)

### Community 0 - "dashboard.js"
Cohesion: 0.05
Nodes (28): failure(), health(), LIVE, main, PAGES, render(), skeleton(), unsaved() (+20 more)

### Community 1 - "vault.py"
Cohesion: 0.07
Nodes (16): check_sources(), estimate_tokens(), for_store(), known_keys(), link_targets(), main(), parse_note(), redact() (+8 more)

### Community 2 - "server.py"
Cohesion: 0.08
Nodes (17): _agent(), ApiError, diagrams(), Handler, key_action(), make_server(), _public(), serve() (+9 more)

### Community 3 - "Tasks"
Cohesion: 0.13
Nodes (6): _event(), _int(), _limit(), normalise_usage(), TaskError, Tasks

### Community 4 - "rbac.py"
Cohesion: 0.12
Nodes (4): allows(), _hash(), permission_for(), Users

### Community 5 - "Agent Bridge OS"
Cohesion: 0.08
Nodes (23): Backend (`abos/`), Code map, Common changes, Frontend (`static/`), Rules to keep, Agent Bridge OS, Architecture, Commands by chat or voice (+15 more)

### Community 6 - "command.py"
Cohesion: 0.19
Nodes (10): _agent_id(), _brief_view(), CommandError, _describe(), _matches(), notices(), _one(), parse() (+2 more)

### Community 8 - "Changelog"
Cohesion: 0.15
Nodes (12): 0.1.0, 0.2.0 - 2026-12-20, 0.3.0 - 2026-12-20, 0.4.0 - 2026-12-20, Added, Added, Added, Added (+4 more)

## Knowledge Gaps
- **1 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `Tasks` connect `Tasks` to `server.py`?**
  _High betweenness centrality (0.060) - this node is a cross-community bridge._
- **Should `dashboard.js` be split into smaller, more focused modules?**
  _Cohesion score 0.05480225988700565 - nodes in this community are weakly interconnected._
- **Why does `CommandTest` connect `CommandTest` to `rbac.py`?**
  _High betweenness centrality (0.055) - this node is a cross-community bridge._
- **Should `vault.py` be split into smaller, more focused modules?**
  _Cohesion score 0.07364114552893045 - nodes in this community are weakly interconnected._
- **Should `server.py` be split into smaller, more focused modules?**
  _Cohesion score 0.0783673469387755 - nodes in this community are weakly interconnected._
- **Should `Tasks` be split into smaller, more focused modules?**
  _Cohesion score 0.12857142857142856 - nodes in this community are weakly interconnected._
- **Should `rbac.py` be split into smaller, more focused modules?**
  _Cohesion score 0.11666666666666667 - nodes in this community are weakly interconnected._