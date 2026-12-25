# Agent Bridge Console

A private web UI for the live Agent Bridge (port 8767). Python 3.9+, standard library only,
no build step.

Pages: Overview, Jobs, Queue, Agents, Dead letters, Stale parents, plus job detail with
events, payload and result. Pages refresh every 5 seconds.

This is separate from Agent Bridge OS (port 8769) and `dashboard/` (port 8768).

## Run

Run from the repository root.

```sh
export BRIDGE_CONSOLE_TOKEN="$(python3 -c 'import secrets;print(secrets.token_urlsafe(32))')"
export AGENT_BRIDGE_API_KEY=...   # the bridge's key; leave unset for view-only
python3 -m console.server --check
python3 -m console.server         # http://127.0.0.1:8770
```

Sign in with the console token. Scripts can send it as `Authorization: Bearer <token>`.

## Settings

| Variable | Default |
| --- | --- |
| `BRIDGE_CONSOLE_TOKEN` | required, 24+ characters |
| `AGENT_BRIDGE_API_KEY` (or `HERMES_BRIDGE_API_KEY`) | none, actions off |
| `BRIDGE_CONSOLE_DB` | `~/bridge/queue.sqlite3` |
| `BRIDGE_CONSOLE_BRIDGE_URL` | `http://127.0.0.1:8767` |
| `BRIDGE_CONSOLE_HOST` / `_PORT` | `127.0.0.1` / `8770` |
| `BRIDGE_CONSOLE_ALLOWED_HOSTS` | extra Host names, comma separated |
| `BRIDGE_CONSOLE_SECURE_COOKIE` | `1` when served over HTTPS |
| `BRIDGE_CONSOLE_READONLY` | `1` turns cancel and retry off |
| `BRIDGE_CONSOLE_AUDIT` | `~/bridge/console-audit.jsonl` |

## Cancel and retry

The console opens the queue database read-only. Both actions call the bridge's API, and each
attempt is written to the audit file.

- Cancel works on queued, running and waiting jobs. A running job is stopped by the bridge.
- Retry submits a new job. It is offered only for a dead-letter or cancelled job that is not
  chunked, has kind `research`, `review`, `gmail_search` or `gmail_read`, and has payload
  `retryable: true` and `side_effect_free: true`. Anything else, including every send,
  call or application, is refused. Each job can be retried once; a repeat returns the same job.

## Marking a job safe to retry

The orchestrator, or whoever submits the job, sets both flags in the payload at submit time:

```json
{
  "agent": "claude",
  "kind": "research",
  "instruction": "Summarize the open issues.",
  "payload": {"retryable": true, "side_effect_free": true}
}
```

- Both must be JSON `true`. `"true"`, `1` or only one flag is refused.
- Set them only when running the job twice changes nothing outside the queue. The flags never
  override the kind list or the chunked-job rule.
- The retried job keeps both flags and records the source job in `retry_of`.
- The bridge reads the same flags for its automatic retries, so setting them also allows those
  while attempts remain. A manual retry from the console does not check remaining attempts.

## Deploy on the Mac

Copy `com.agentbridge.console.plist.example` to
`~/Library/LaunchAgents/com.agentbridge.console.plist`, fill in the paths and secrets,
`chmod 600` it, then:

```sh
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.agentbridge.console.plist
curl http://127.0.0.1:8770/healthz
```

Stop it with `launchctl bootout gui/$(id -u)/com.agentbridge.console`.

If the health check fails, the agent stays loaded and `KeepAlive` keeps restarting it. Roll
back before trying again:

```sh
launchctl bootout gui/$(id -u)/com.agentbridge.console
rm ~/Library/LaunchAgents/com.agentbridge.console.plist   # also discards the token
```

Then read `/tmp/bridge-console.err.log`. `/healthz` needs no token, so check that nothing else
is on the port first (`lsof -nP -iTCP:8770 -sTCP:LISTEN`).

After ten wrong tokens in a minute, further wrong ones get 429 instead of 401. Sign-in and
`Authorization: Bearer` are counted separately. The right token is always accepted, so another
local program cannot lock you out. This also means the limit does not stop guessing: keep the
token long and random, as generated above.

For access from your own devices, put it behind `tailscale serve` on its own HTTPS port
(it expects to be at the site root, not under a path), then set
`BRIDGE_CONSOLE_ALLOWED_HOSTS` to the tailnet host name and `BRIDGE_CONSOLE_SECURE_COOKIE=1`.
Do not use Tailscale Funnel or bind to a public address.

## Limits

- The pages have not been opened in a browser yet. The script is run in Node against a stub
  DOM, which does not check layout, CSS or the content security policy.
- One shared token, no user accounts or roles.
- Sessions are held in memory, so a restart signs everyone out.
- Secret redaction is pattern based. It hides common key shapes, not every possible secret.
- Retry and cancel depend on the bridge being up.

## Tests

```sh
python3 -m unittest discover -s tests -p 'test_console.py'
```

The two JavaScript tests use `node` if it is on `PATH` and are skipped if not.
