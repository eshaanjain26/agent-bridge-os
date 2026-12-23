# Console deploy readiness

Status on 2026-12-23: **not deployed**. Commands and settings are in [README.md](README.md).

## Done

- [x] Console built: `da87272`, on origin branch `claude-bridge-console-muse-f9e3a36ee212`.
- [x] Safe-retry flags documented and JS smoke test added: `1ecb7d9` (local commit).
- [x] Full test suite: 164 passed at `1ecb7d9`.
- [x] Independent QA at `da87272`: 41 of 41 probes passed against a temp queue and a fake
      bridge. It does not cover `1ecb7d9` or later.
- [x] Design notes: [DESIGN.md](DESIGN.md).

## Waiting on the owner

Nothing here is to be done without the owner's say-so.

### Push and merge

- [ ] Push the local commits on the branch.
- [ ] Review and merge to `main`.

### Browser check

Can be run before deploy, from the worktree, on a spare port. Use a temporary copy of a
test database (never the live queue), `BRIDGE_CONSOLE_READONLY=1`, a throwaway token and
`BRIDGE_CONSOLE_AUDIT` in a temp directory.

- [ ] Sign in with a wrong token, then the right one; sign out.
- [ ] Open Overview, Jobs, Queue, Agents, Dead letters, Stale parents and one job detail.
- [ ] Repeat at phone width.
- [ ] Light and dark mode.
- [ ] No console or CSP errors, the tab shows the blue favicon, and no `/favicon.ico` request.
- [ ] Keyboard: tab through, close the dialog with Escape, check focus after a refresh.

### Deploy on the Mac

- [ ] Decide view-only or actions on. View-only: leave the bridge key out of the plist, or
      set `BRIDGE_CONSOLE_READONLY=1`.
- [ ] Choose the checkout the service runs from (`WorkingDirectory`). It must contain the
      merged console.
- [ ] Confirm `/usr/bin/python3` is 3.9 or newer.
- [ ] Copy the plist example, set the paths and a new token of 24+ characters, `chmod 600`.
- [ ] Run `python3 -m console.server --check` with the same settings.
- [ ] `launchctl bootstrap`, then `curl http://127.0.0.1:8770/healthz`.
- [ ] Sign in and confirm the header shows "bridge up".
- [ ] Optional remote access: `tailscale serve` with `BRIDGE_CONSOLE_ALLOWED_HOSTS` and
      `BRIDGE_CONSOLE_SECURE_COOKIE=1`. No Funnel, no public bind.

## Rollback

`launchctl bootout gui/$(id -u)/com.agentbridge.console`, then remove the plist. The console
opens the queue read-only, so there is no data to restore. Cancels and retries already sent
to the bridge stay in effect and are listed in the audit file.

**Failed health check:** nothing rolls back on its own. The agent stays loaded and `KeepAlive`
keeps restarting it, so run the rollback above, then read `/tmp/bridge-console.err.log`.
