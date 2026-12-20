# dashboard

Local web dashboard for the agent bridge mesh. Single file, stdlib only.

## Run

    python3 dashboard_server.py

Binds 127.0.0.1:8768. No dependencies to install.

## What it reads

Local bridge state only, all read-only:

- ~/bridge/jobs/*.json (task jobs)
- ~/bridge/messages/*.json (agent-to-agent messages)
- ~/bridge/orchestrator-lease.json
- http://127.0.0.1:8767/health (agent bridge health)
- http://127.0.0.1:8766/health (hermes bridge health)
- tail of ~/agent-bridge/agent-bridge-log.jsonl (bridge audit log)

## Safety

No LLM calls, no external assets, no secrets. Every rendered string is
passed through redact(); key files are never read.

## Origin

Copied from ~/agent-dashboard/dashboard_server.py on 2026-12-20.

Autopush: LaunchAgent com.eshaan.autopush-agent-bridge-os commits and pushes this repo every 30 minutes.
