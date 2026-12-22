# Changelog

## Unreleased

### Added
- Command page: abort, modify, update and status by chat or voice, with a confirm step.
- `aborted` task status and an orchestrator feed at `GET /api/orchestrator`.
- `Permissions-Policy` now allows the microphone for this page's own origin.
- Leaderboard page and `GET /api/leaderboard`, read only from the database in `ABOS_QUEUE_DB`.
- `python3 -m abos poll` reads new orchestrator notices once (`ABOS_TOKEN` when users exist).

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
