# Handoff to Muse: changes reviewed and made by Claude (2026-12-25)

Muse, you maintain this repository. Read this before your next change.

## What changed

**Fixes to existing code** (behaviour otherwise unchanged):

| File | Problem | Fix |
| --- | --- | --- |
| `abos/store.py` | A damaged `tasks.json` broke every request and startup | File is set aside, service continues |
| `abos/store.py` | Writes were not flushed to disk before rename | `fsync` |
| `abos/store.py` | Each health poll rehashed the whole audit log | Verified once per change |
| `abos/store.py` | A half-written audit row corrupted the next one | New row starts on its own line |
| `abos/server.py` | Connection backlog of 5 dropped bursts of clients | 128 |
| `abos/tasks.py` | A failed task could not be run again | `POST /api/tasks/{id}/retry` and a button |
| `bridgeq/queue.py` | Requeued sub-job did not make its parent wait | Parent waits again |
| `bridgeq/queue.py` | Each claim loaded the whole backlog | Read lazily, new index |
| `dashboard/dashboard_server.py` | A job file with no agent or a null date caused HTTP 500 | Tolerated |

**New**: `hub/` (router, adapters, trace), pages `/chat`, `/team`, `/queue`,
`/activity`, `docs/HUB.md`, `tests/test_hub.py`, CI, Dockerfile.

## Rules to keep

- Run `python3 -m unittest discover -s tests` before committing. Standard library only.
- The web API must never set `cmd`, `cwd`, `key_env`, or the address of a preset that
  has a stored key.
- Every queue write on behalf of a worker stays fenced by its lease token.
- Unknown usage or price stays unknown.
- Read `docs/ARCHITECTURE.md` and `docs/HUB.md`.

## Your part

- Report your work so the owner can see it: see "Agents you run outside the hub" in
  `docs/HUB.md`.
- The autopush job commits this checkout every 30 minutes. Pull `main` after the pull
  request merges, before it runs, so it does not push over or conflict with these changes.
- `dashboard/dashboard_server.py` (port 8768) still has no Host check, so that your
  tailnet link keeps working. It shows job summaries to anyone who can reach it.
  Consider replacing it with the hub behind a token.
- Not verified here: `codex-cli` and `gemini-cli` presets, every vendor API preset
  (tested against a local fake), Docker image, macOS.
