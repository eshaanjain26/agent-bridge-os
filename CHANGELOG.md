# Changelog

## Unreleased (needs you)

- One-command installer (`install.sh`) with start, stop, update and uninstall.
- The home page shows your agents and their work; the outside-worker task system appears only when used.
- Before deploying: a non-admin user named `owner`, which an older build allowed, now gets a
  403 (web API and A2A), and a worker whose name is not its agent must be added again.
  See `docs/NEEDS.md`.
- User and agent names can no longer end in a line break, which let a non-admin be added as
  `owner` or as an agent's name. Such a non-admin user now gets a 403.
- The same applies to a worker bound to an agent name ending in a line break, which could
  file and replace approvals as that agent. Ledger job, type and event ids, vault note ids
  and links, and hub agent and fallback names can no longer end in a line break either.
- Failover and reassignment cancel what the earlier agent asked and had not used, and a
  worker token can only supersede or tombstone ledger events it wrote itself.
- Needs you page: questions, approvals, blocked agents, failed jobs and unknown outcomes,
  most urgent first, with a per-job transcript. See `docs/NEEDS.md`.
- Append-only job event ledger and single-use approvals bound to the exact action.
- New `approve` permission for admin and operator. Approving, answering and retrying from
  the inbox need a sign-in.
- Behaviour change: a dead job that is not retry safe and had started can no longer be
  requeued by Retry, Retry all failed or `bridgeq requeue`. It needs a confirmed
  override from the inbox, once, with a reason. `requeue-dead` now also returns `blocked`.
- `/api/tasks` accepts `retry_safe` (default true). A started task with `false` that does
  not complete is an unknown outcome: no requeue, failover or manual retry.
- Cancelling started work that is not retry safe leaves an unknown outcome item.
- An override interrupted by a crash is settled from what the queue did, instead of
  leaving the item closed for good.
- A `retry_safe` value that is not a boolean is now refused instead of read as safe.
- Approvals and questions are cancelled when the job or task that asked fails or is
  cancelled.
- `POST /api/tasks` takes an `idempotency_key`, so a double submit queues one task. The
  dashboard form sends one.
- The Command page no longer previews a requeue for a running task that is not retry safe;
  the edit is refused at once.
- Behaviour change: a `member` token can report steps to `/api/hub/trace` only under its
  own user name. `report.py` users with a member token need `--agent <user name>`.
- Ledger events and transcripts for a job that does not exist are refused.
- `report.py` sends a waiting event only under the token it was kept with. Events already
  waiting at upgrade have no mark and are set aside in `spool.jsonl.unbound`, not sent.
- `report.py` no longer silently removes spool lines it cannot read; after a successful
  send they are set aside in `spool.jsonl.unreadable` and counted on stderr. Waiting events
  with no `agent` or `session` are now set aside there too, not deleted.
- `report.py` no longer deletes or replaces a spool that changed after it was read, such
  as a line appended or edited by hand during a send,
  and puts back a line written into it just as it was being swapped.
  A reporter that writes after the swap writes its line again, and of two waiting copies
  of an event the later one is sent. A waiting line changed while it was being sent, or one
  the hub holds with other content under its id, is set aside in `spool.jsonl.edited`, not
  dropped. `/api/hub/trace` names such ids in `changed`, only for the same owner.
- `/api/hub/trace`: an event `id` is now each user's own. An event whose `id` another user
  already held was answered `accepted` and not stored; it is now stored.
- `/api/hub/trace` no longer answers 500 to an event holding a lone surrogate (it could
  store part of a batch, and a reporter would resend it forever); it is stored as `U+FFFD`.
  `report.py` no longer drops a waiting line whose `id` collides with another that way.
- A lone surrogate no longer makes chat, task, run, worker or requeue requests answer 500.
  A worker's finished answer holding one was recorded as done while the task stayed leased,
  to be run again or ended. Stored text and agent settings now hold `U+FFFD` instead.
- The same for needs, ledger, vault and checkpoint requests. A board task holding one no
  longer stops the vault mirroring tasks. An approval action holding one is refused, as are
  ledger payload keys that differ only in one.
- `bridgeq` stores a lone surrogate as `U+FFFD`. A worker's answer, checkpoint or spawn holding
  one was lost and the job run again, or ended, with the whole text in the failure reason. A
  submitted batch or Hermes task holding one in its text was never queued. `show`, `requeue`
  and `ingress ack` refuse an id that is not valid text instead of crashing.
- `bridgeq` refuses a job whose agent, lane, idempotency key or dependency holds a lone
  surrogate, with a one line message (A2A: invalid params). Nothing is queued. These are matched
  exactly, so they are not rewritten. A Hermes task with such an id is not taken.
- `bridgeq` refuses JSON keys that differ only in a lone surrogate instead of keeping the last
  value. A submit is refused; a worker answer counts as a failed attempt. A checkpoint with such
  keys stops the agent and dead-letters the job (`checkpoint_rejected`) without a retry, which
  would resume from the older checkpoint and could repeat work.
- Operator note: inspect a `checkpoint_rejected` job before requeueing it. A requeue, including
  **Retry all failed**, resumes a retry-safe one from the last good checkpoint and does anything
  after it again. See "Rejected checkpoints" in `docs/BRIDGEQ.md`.

## Unreleased

- `member` role: each person sees only their own hub chats, tasks, runs, usage and reports.
- Hub actions are written to the audit log with who did them.
- Monitor and Audit pages, a side navigation and a dark theme.
- An agent out of allowance or credit is rested until its reset time, and queued work that has not started moves to its fallbacks.
- First run leads to adding an agent or trying the demo; API keys can be pasted on the Team page.
- `hermes-cli` preset. The `gemini` preset now uses `gemini-flash-lite-latest`.

## Unreleased (command page)

### Added
- Command page: abort, modify, update and status by chat or voice, with a confirm step.
- `aborted` task status and an orchestrator feed at `GET /api/orchestrator`.
- `Permissions-Policy` now allows the microphone for this page's own origin.

## 0.4.0 - 2026-12-20

### Added
- Hardware detection (RAM, CPU, GPU, disk, OS) and memory-aware local model loading.
- Plugin adapters for bridgeq workers, including a resumable Ollama adapter.
- MCP server (stdio) and an A2A gateway subset.
- Optional role-based tokens, audit export, and checksummed backup and restore.
- Job cancel, and optional unlimited resume while the checkpoint keeps advancing.
- Backups need a second flag to include API keys. The macOS free-memory estimate is lower
  under memory pressure. The web page asks for the access token once, not once per request.
- Federation design (`docs/FEDERATION.md`, not implemented).

## 0.4.0 - 2026-12-25

### Added
- Hub: chat, team runs with orchestrator, workers and judge, a prioritised queue with
  failover and retries, activity trails, leaderboard and bottlenecks (`hub/`, `docs/HUB.md`).
- Workers on other machines, and reporting from agents run outside the app.
- Optional access token and extra host names. Retry for failed tasks.

### Fixed
- Damaged task file, unflushed writes, slow audit check, small connection backlog,
  claim cost on long backlogs, parent of a requeued sub-job, dashboard HTTP 500 on odd
  job files, Gemini CLI refusing to run headless.
- The old dashboard answers only to localhost, Tailscale names and listed hosts.

## 0.3.0 - 2026-12-20

### Added
- Shared context pool: an Obsidian-compatible markdown vault with task, agent, decision,
  artifact, lesson and checkpoint notes (`abos/vault.py`, `docs/CONTEXT-POOL.md`).
- Token-budgeted context packs per task, returned with `POST /api/claim`.
- Search by keyword, tag, type and graph neighbour. Results carry their sources.
- Checkpoint and resume, and a lessons log for errors and lease timeouts.
- Secret redaction on everything written to or read from the vault.
- Context page with a graph view and pack preview. Command line: `python3 -m abos.vault`.
- Optional `brief` on tasks.

## 0.2.0 - 2026-12-20

### Added
- Redesigned light theme, responsive down to narrow screens.
- Loading, empty and error states on every page.
- Accessibility: skip link, visible focus, keyboard-operable mesh, labelled fields,
  table captions, reduced-motion support.
- Setup wizard progress bar, numbered steps, and a linkable agent (`/setup?agent=codex`).
- Mesh legend, agent detail panel and animated busy links.
- Dashboard status filter, trace timeline, usage and model-split bars, limit meters,
  and a keys panel with a 90 day rotation reminder.
- Config validation (`abos/validate.py`) and `server.py --check`.
- Security headers on all replies, including error replies. Python version no longer advertised.
- `docs/ARCHITECTURE.md`, screenshots, and many more tests.

### Changed
- The single `static/app.js` is now small modules in `static/js/`.
- Unknown token usage shows as "unavailable" instead of 0.

### Fixed
- The failover demo could time out real leases.
- Settings accepted limits that then made task creation fail.
- A non-string agent id returned HTTP 500.
- A broken `config.json` took the app down.
- Diagram edges crossed through boxes.

## 0.1.0
- First build: setup wizard, task leases with failover, dashboard, diagrams, key storage.
