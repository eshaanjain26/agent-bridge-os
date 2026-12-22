# Graph Report - agent-bridge-os  (2026-12-21)

## Corpus Check
- 61 files · ~41,701 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 10 file(s) not represented in the graph (top: .mmd 7, (none) 3)

## Summary
- 354 nodes · 688 edges · 12 communities (11 shown, 1 thin omitted)
- Extraction: 99% EXTRACTED · 1% INFERRED · 0% AMBIGUOUS · INFERRED: 10 edges (avg confidence: 0.86)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `a7c4c2fd`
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
- PollerTest
- Handler
- agent_metrics

## God Nodes (most connected - your core abstractions)
1. `Vault` - 26 edges
2. `Tasks` - 20 edges
3. `CommandTest` - 15 edges
4. `Handler` - 14 edges
5. `TaskError` - 14 edges
6. `PollerTest` - 13 edges
7. `_event()` - 13 edges
8. `ApiError` - 12 edges
9. `FeedPoller` - 12 edges
10. `dashboard()` - 12 edges

## Surprising Connections (you probably didn't know these)
- `make()` --calls--> `FeedPoller`  [EXTRACTED]
  tests/test_feed_poller.py → abos/feed_poller.py
- `make()` --calls--> `http_fetch()`  [EXTRACTED]
  tests/test_feed_poller.py → abos/feed_poller.py
- `Handler` --uses--> `TaskError`  [INFERRED]
  abos/server.py → abos/tasks.py
- `run()` --calls--> `TaskError`  [EXTRACTED]
  abos/command.py → abos/tasks.py
- `make_server()` --calls--> `Tasks`  [EXTRACTED]
  abos/server.py → abos/tasks.py

## Import Cycles
- None detected.

## Communities (12 total, 1 thin omitted)

### Community 0 - "dashboard.js"
Cohesion: 0.05
Nodes (28): failure(), health(), LIVE, main, PAGES, render(), skeleton(), unsaved() (+20 more)

### Community 1 - "vault.py"
Cohesion: 0.08
Nodes (16): check_sources(), estimate_tokens(), for_store(), known_keys(), link_targets(), main(), parse_note(), redact() (+8 more)

### Community 2 - "server.py"
Cohesion: 0.11
Nodes (12): diagrams(), make_server(), _public(), serve(), vault_get(), tokens_today(), total_tokens(), agents() (+4 more)

### Community 3 - "Tasks"
Cohesion: 0.14
Nodes (6): _event(), _int(), _limit(), normalise_usage(), TaskError, Tasks

### Community 4 - "rbac.py"
Cohesion: 0.15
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

### Community 9 - "PollerTest"
Cohesion: 0.09
Nodes (5): FeedPoller, http_fetch(), PollerHttpTest, make(), PollerTest

### Community 10 - "Handler"
Cohesion: 0.18
Nodes (5): _agent(), ApiError, Handler, key_action(), update_agent()

### Community 11 - "agent_metrics"
Cohesion: 0.19
Nodes (8): agent_metrics(), _is_timeout(), leaderboard(), _m(), _na(), _num(), LeaderboardTests, row()

## Knowledge Gaps
- **1 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `Tasks` connect `Tasks` to `server.py`?**
  _High betweenness centrality (0.058) - this node is a cross-community bridge._
- **Should `dashboard.js` be split into smaller, more focused modules?**
  _Cohesion score 0.05480225988700565 - nodes in this community are weakly interconnected._
- **Why does `CommandTest` connect `CommandTest` to `rbac.py`, `PollerTest`?**
  _High betweenness centrality (0.052) - this node is a cross-community bridge._
- **Should `vault.py` be split into smaller, more focused modules?**
  _Cohesion score 0.07562008469449485 - nodes in this community are weakly interconnected._
- **Should `server.py` be split into smaller, more focused modules?**
  _Cohesion score 0.10756302521008404 - nodes in this community are weakly interconnected._
- **Should `Tasks` be split into smaller, more focused modules?**
  _Cohesion score 0.1431451612903226 - nodes in this community are weakly interconnected._
- **Should `rbac.py` be split into smaller, more focused modules?**
  _Cohesion score 0.14761904761904762 - nodes in this community are weakly interconnected._