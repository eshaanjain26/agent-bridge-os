# Agent Bridge OS

One place to run your AI agents as a team, and to see everything they do. Chat with any
of them, let one orchestrate while others work and another judges, and follow every step,
token and failure. Python 3.9+, standard library only, no build step.

Agents: Muse, Hermes, Claude Code, Gemini, DeepSeek, Codex, Grok, OpenRouter.

## Install

macOS, Linux, or Windows with [WSL2](https://learn.microsoft.com/windows/wsl/install). You need
Python 3.9 or newer and git. No sudo, no other packages.

```sh
curl -fsSL https://raw.githubusercontent.com/eshaanjain26/agent-bridge-os/main/install.sh | sh
~/.local/bin/agent-bridge start
```

Prefer to read a script before running it? [install.sh](install.sh) is short.

The app opens at http://127.0.0.1:8769 and is reachable only from your computer. Your settings,
keys and history stay in `~/.agent-bridge-os/data`.

| Command | What it does |
| --- | --- |
| `agent-bridge start` / `stop` / `status` | run it in the background |
| `agent-bridge update` | move to the newest release |
| `agent-bridge uninstall` | remove the app, keep your data |
| `agent-bridge users add <name> member` | give someone their own sign-in |

Windows without WSL2 is not supported yet.

## Your first five minutes

1. On the home page choose **Try the demo** and send a message. No key is needed.
2. On **Team**, add a real agent. Either paste an API key (OpenRouter, Gemini and Groq have free
   tiers) or pick a tool already signed in on this machine (Claude Code, Codex, Hermes, or
   Ollama for local models).
3. Add two more, then give the team a goal: one agent plans, the others work, one judges.
4. **Monitor** shows tokens, cost and failures; **Queue** shows what is waiting.

## The hub

- **Chat** with any agent: vendor APIs, free tiers, local Ollama, or the Claude Code,
  Codex and Gemini command line tools.
- **Team runs**: orchestrator, parallel workers, judge, revisions.
- **Queue** with priorities, retries, fallbacks and a failed list you can rerun.
- **Activity**: trails, tokens, cost, leaderboard, bottlenecks, including agents you run
  outside the app.
- Workers on other machines join over HTTP.

Details in [docs/HUB.md](docs/HUB.md).

## Screenshots

Captured from a local run with sample tasks and dummy keys, not real usage.

| Overview | Mesh |
| --- | --- |
| ![Overview page](docs/screenshots/overview.png) | ![Mesh graph](docs/screenshots/mesh.png) |

| Observability | Setup wizard |
| --- | --- |
| ![Observability dashboard](docs/screenshots/dashboard.png) | ![Setup wizard](docs/screenshots/setup.png) |

![Diagrams page](docs/screenshots/diagrams.png)

## Run from a clone

```sh
python3 server.py            # foreground
python3 server.py --daemon   # detached, log in data/server.log
```

Open http://127.0.0.1:8769 and choose **Try the demo**, or **Add an agent** and paste an API key.
Run the tests with `python3 -m unittest discover -s tests`.

To stop a detached server, find it with `lsof -i :8769` and `kill` that process id.

Settings are saved in `data/config.json`. `config.example.json` shows the format; the wizard
writes it for you, so copying the example is optional.

Check a hand-edited config with `python3 server.py --check`. Invalid values fall back to
defaults, show on the Overview page, and the old file is kept as `config.json.bak` before
the next save. Restart the server after pulling new code.

To find your way around the code, read [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## What it does and does not do

- The hub calls models and launches command line agents for the agents you add there.
  The older task API is separate: your workers pull work from it. The optional bridgeq
  workers and local model adapter also run agents and models ([docs/OS.md](docs/OS.md)).
- "CLI found" means the program is on the machine. It does not prove you are signed in.
- Live key tests exist for Claude, Gemini, DeepSeek, Codex, Grok and OpenRouter. Muse and
  Hermes get a format check only. Live tests have not been run against real vendors by the
  test suite.
- Vendor quota is shown as unavailable. Daily token budgets are your own limits, applied
  to reported usage when a task is claimed.

## Worker API

POST requests need `Content-Type: application/json` and `X-ABOS: 1`.

| Call | Body |
| --- | --- |
| `POST /api/tasks` | `title`, `agent`, optional `brief`, `fallbacks`, `lease_seconds`, `max_attempts`, `retry_safe`, `idempotency_key` |
| `POST /api/claim` | `agent`. Returns the task, `lease.id` and a `context` pack, or `task: null` |
| `POST /api/tasks/{id}/checkpoint` | `lease_id`, `summary`, optional `next` |
| `POST /api/tasks/{id}/heartbeat` | `lease_id` |
| `POST /api/tasks/{id}/complete` | `lease_id`, optional `model`, `usage` |
| `POST /api/tasks/{id}/fail` | `lease_id`, `error` |

`usage` is `{"input_tokens", "output_tokens"}` (measured) or `{"input_chars", "output_chars"}`
(estimate, characters / 4). Without it, usage is unavailable.

Send an `idempotency_key` (up to 120 characters) with `POST /api/tasks` to make a retried or
double submit safe: the same person sending the same request again gets 200 with the first
task, and a different request under that key gets 409. Without a key, every call creates a task.

## Commands by chat or voice

The Command page takes `abort <task>`, `modify <task> to <title>`, `brief <task>: <text>`,
`reassign <task> to <agent>`, `update <task>: <note>` and `status`. A change is previewed
and needs Confirm. Abort, modify and reassign take the lease away, so the worker's next
report gets 409. A process that is already running is not killed. Updates appear in the
task's `updates` list on claim and heartbeat. The orchestrator polls
`GET /api/orchestrator?after=<seq>`. These commands cover server tasks, not bridgeq jobs.
Voice uses the browser's speech recognition, which may send audio to the browser vendor.

## Shared context pool

Agents share what they know through an Obsidian-compatible markdown vault: linked
notes for tasks, agents, decisions, artifacts, lessons and checkpoints, searched by
keyword, tag or graph neighbour, and packed into a short brief per task. The Context
page shows the graph and previews each pack. See [docs/CONTEXT-POOL.md](docs/CONTEXT-POOL.md).

## Security

- Listens on 127.0.0.1 unless `ABOS_TOKEN` is set, and checks `Host` and `Origin`.
- Sends a strict Content Security Policy (no inline script or style, no outside assets),
  plus no-sniff, no-framing, no-referrer and same-origin headers. No CORS is allowed.
- Keys are stored in plain text in `data/secrets.json` with mode 600. `data/` is in
  `.gitignore`. The API only ever returns a masked key.
- By default there is no login: any program on this machine, run by any user, can call
  the API, including changing settings, deleting keys and running your agents. Add users
  to require role based tokens ([docs/OS.md](docs/OS.md)) or set `ABOS_TOKEN`
  ([docs/HUB.md](docs/HUB.md)).
- Task titles, briefs and error text are stored as given in `data/`. The vault redacts
  key-shaped strings, but do not put secrets in them.
- The audit log is hash chained, which shows accidental or casual edits. It is not proof
  against someone who can rewrite the whole file.

## External bridge view

The dashboard can list job files from another bridge's folder. It is off by default and
reads only `id`, `agent`, `kind` and `status`.

## Diagrams

The same files are drawn on the in-app Diagrams page.

### Architecture

```mermaid
flowchart TD
  UI[Browser UI] --> API[Local HTTP server]
  Agents[Agent workers] -->|claim and report| API
  API --> Tasks[Task and lease engine]
  API --> Keys[Key manager]
  Tasks --> Data[Local JSON files]
  Keys --> Data
  Tasks --> Audit[Hash chained audit log]
  Keys -->|test only| Vendors[Vendor APIs]
```

### Setup wizard

```mermaid
flowchart TD
  Pick[Pick an agent] --> Detect[Detect CLI]
  Detect -->|missing| Install[Install and sign in]
  Detect -->|found| Key[Add API key if needed]
  Install --> Key
  Key --> Check[Validate key]
  Check -->|rejected| Key
  Check -->|accepted or skipped| Enable[Enable and set limits]
  Enable --> Pick
```

### Task lifecycle

```mermaid
flowchart TD
  Created[Created] --> Queued[Queued]
  Queued -->|claim| Leased[Leased]
  Leased -->|heartbeat| Extended[Lease extended]
  Extended --> Leased
  Leased -->|complete| Done[Done]
  Leased -->|error or expiry| Check[Attempts left]
  Check -->|yes| Queued
  Check -->|no| Failed[Failed]
```

### Mesh

```mermaid
flowchart TD
  O[Orchestrator] --> Muse[Muse]
  O --> Hermes[Hermes]
  O --> Claude[Claude Code]
  O --> Gemini[Gemini]
  O --> DeepSeek[DeepSeek]
  O --> Codex[Codex]
  O --> Grok[Grok]
  O --> OpenRouter[OpenRouter]
```

### Lease failover

```mermaid
flowchart TD
  A[Agent A holds lease] -->|no heartbeat| Expired[Lease expires]
  Expired --> Sweep[Sweeper records timeout]
  Sweep --> Next[Unused enabled fallback]
  Next -->|found| B[Agent B claims task]
  Next -->|none| Retry[Same agent retries]
  B --> Result[Complete with new lease]
  Expired --> Late[Late report from A is rejected]
```

### Token discipline

```mermaid
flowchart TD
  Claim[Claim request] --> Budget[Check daily token budget]
  Budget -->|spent| Refuse[Refuse claim]
  Budget -->|room| Work[Agent does the task]
  Work --> Report[Report usage]
  Report -->|token counts| Measured[Measured]
  Report -->|character counts| Estimate[Estimate]
  Report -->|nothing| Unavailable[Unavailable]
```

### Key rotation

```mermaid
flowchart TD
  New[Enter new key] --> Format[Format check]
  Format --> Test[Live test with vendor]
  Test -->|pass| Swap[Replace stored key]
  Test -->|fail| Keep[Keep old key]
  Keep -->|explicit force| Swap
  Swap --> Log[Audit entry without key]
```

## License

MIT
