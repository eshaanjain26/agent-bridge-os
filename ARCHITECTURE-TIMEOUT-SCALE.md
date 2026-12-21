# Hermes / Agent Bridge timeout scale fix

## Why timeouts kept happening
1. `hermes_bridge.py task` used synchronous `POST /task`; client waited 660s, Studio agent cap 600s. Any deploy/call/model job over 10 min returned empty timeout, outcome unknown, duplicate risk.
2. Agent Bridge async `/jobs` existed but spawned one unbounded daemon thread per job. No lane caps, queue depth, heartbeat, lease, recovery, retry policy, DLQ, or metrics. Parallel jobs competed for one Studio/Hermes and all timed out.
3. `subprocess.run(capture_output)` hid progress until exit. No step timeout, partial output, or heartbeat.
4. Open-ended multi-step instructions bundled deploy + verify + call + cleanup in one job. One slow step poisoned whole job.

## New architecture
Client -> POST /agent/jobs -> 202 ack {id,status,poll} in seconds -> SQLite WAL queue ~/bridge/queue.sqlite3 -> scheduler workers -> per-agent lanes (hermes/claude/codex/gemini/grok/deepseek/openrouter, default 1 each, global 8) -> agent subprocess with heartbeat every 5s, step timeout (no output, default 300s), total timeout (default 1800s, payload capped 7200s) -> status/metrics polling.

- Persistent queue: jobs, attempts, lease owner/expiry, heartbeat, priority, available_at, result, error, events.
- Backpressure: global depth 200, lane depth 50 default; HTTP 429 with metrics instead of silent pile-up.
- Idempotency: payload.idempotency_key unique; duplicate returns existing job ack. Required for calls/sends/deploys.
- Resume/recovery: startup + lease expiry. Retryable jobs requeue with exponential backoff; non-retryable/unknown-outcome jobs go dead_letter, never blindly repeat calls/sends.
- Dead letter: status dead_letter after max_attempts or unknown outcome; inspect via status/metrics, manual replay only after state check.
- Chunking: payload.chunks=[step1,step2,...] creates parent + sequential children; parent aggregates chunk results. Use one chunk per externally visible step, checkpoint artifact path in output.
- Parallel lanes: different agents run concurrently; same agent default serial to protect Studio/model/account. Tune AGENT_BRIDGE_LANE_<AGENT>, AGENT_BRIDGE_GLOBAL_CAPACITY.
- Metrics: GET /agent/metrics counts/oldest age/avg duration by status+lane, queue depth, DLQ count.
- Step timeouts: payload timeout_secs, step_timeout_secs. Agent must print progress/checkpoints; silence kills process group and preserves partial stdout/stderr.

## Client rules
- Default: `hermes_bridge.py task ...` async ack. Poll `status <id>` tiny checks. Never hold chat/exec open for job duration.
- `sync-task` legacy only for proven <60s checks.
- Every job: bounded instruction, exact success check, idempotency_key for side effects, retryable=false for calls/sends unless duplicate-safe, chunks for >1 step.
- Timeout now means job state known: queued/running heartbeat/dead_letter, not empty unknown.

## Deploy to Studio
Copy agent_bridge.py + bridge_queue.py to Studio bridge dir, restart com.eshaan.agent-bridge LaunchAgent, verify /agent/health, submit tiny async job, poll status, check /agent/metrics. Rollback: restore prior agent_bridge.py and restart; queue.sqlite3 can remain.
