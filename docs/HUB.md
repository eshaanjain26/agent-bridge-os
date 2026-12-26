# The hub: chat, team runs, queue and activity

Start the server (`python3 server.py`) and open http://127.0.0.1:8769/team.

## Agents

Add an agent on the Team page: pick a kind and give it a name. Add a `demo` agent to
try everything without a key; it calls no model.

| Kind | What runs | Key |
| --- | --- | --- |
| `openrouter-free` | `openrouter/free`, a router over free models | OpenRouter |
| `gemini` | Gemini's OpenAI-compatible API | Gemini |
| `groq` | Groq API | `GROQ_API_KEY` |
| `anthropic`, `openai`, `deepseek`, `xai` | the vendor API | Setup page or env var |
| `ollama` | a model on this machine | none |
| `openai-compatible` | LM Studio, vLLM and similar | none |
| `claude-code`, `codex-cli`, `gemini-cli` | the installed command line tool | its own sign-in |
| `hermes-cli` | the installed Hermes agent (`hermes -z`) | its own sign-in |
| `remote` | a worker on another machine | on that machine |

Keys saved on the Setup page are used automatically. Model names change often: use
"List models" in an agent's settings. Free tiers and their limits are set by each
vendor and change; set "Starts per minute" and "Daily token budget" to stay inside them.

Command line agents run in `data/hub-work/<agent>` with their own default permissions.
To run them elsewhere or with other flags, edit `cmd` or `cwd` in `data/hub.json`.
The web API cannot change either one.

## Team runs

1. The orchestrator plans: up to 8 steps, assigned to the workers you ticked.
2. Workers run the steps, in parallel unless a step waits for another.
3. The orchestrator combines the results. A failed step is reported to it, not hidden.
4. The judge, if chosen, passes the answer or asks for a revision (0 to 3 rounds).

The orchestrator may answer directly when splitting would not help.

## When things fail

| What happened | What the hub does |
| --- | --- |
| Rate limit or provider outage | Fails over to a fallback agent. With none, waits (30s doubling to 15 min) for up to 24 hours of trying; time the router or agent was off does not count. No attempt is used. |
| Bad key, unknown model, missing tool | Fails over, otherwise moves to the failed list. Fix it, then Retry. |
| Timeout, crash, empty or cut-off answer | Retries with backoff, on the fallback for the last try. |
| Server or machine dies mid-task | The lease expires (60s) and the task runs again. |
| Server stopped normally | Running tasks go back to the queue. |
| Task marked `retry_safe: false` | Never rerun. It goes to the failed list for you to check. |

Every try has a time limit of at most 299 seconds (the bridgeq rule). Answers are
streamed, so a long answer does not hit a request timeout; a silent provider is cut
off after 90 seconds.

## Visibility

- **Queue**: waiting, running and failed tasks; raise, lower, cancel, retry.
- **Activity**: leaderboard, bottlenecks, each run's full trail with every agent,
  attempt, tool call, token count and cost.
- Tool calls are shown for `claude-code` (checked against Claude Code 2.1) and
  `codex-cli` (written to the documented format, not yet run against Codex). API
  agents report the reply, tokens and timing only; they have no tool calls.
- Cost comes from the tool when it reports one, otherwise from the prices you enter.
  Without either it shows "unpriced", never a guess.
- "Judge score" is one model's opinion of an answer. It is a signal, not accuracy.

### Agents you run outside the hub

Work you start yourself (a Claude Code terminal, Muse, a script) is invisible unless
it reports in. For Claude Code, add to `~/.claude/settings.json`:

```json
{"hooks": {
  "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "python3 /path/to/agent-bridge-os/hub/report.py --agent claude"}]}],
  "PostToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": "python3 /path/to/agent-bridge-os/hub/report.py --agent claude"}]}],
  "Stop": [{"hooks": [{"type": "command", "command": "python3 /path/to/agent-bridge-os/hub/report.py --agent claude"}]}]
}}
```

From anything else:

```sh
python3 hub/report.py --agent muse --session plan-42 --kind message --detail "Assigned the audit to Hermes"
```

If the hub is down, events wait in `~/.agent-bridge/spool.jsonl`. A waiting event is
sent later only by a reporter using the same token (or also none) as when it was kept,
so after you change a token, events kept under the old one stay in the file. Events
kept by an older version carry no sender mark; they are moved to `spool.jsonl.unbound`
and never sent. Lines that cannot be read (not UTF-8, not a JSON object, or nested too
deep), and events with no `agent` or `session`, are moved to `spool.jsonl.unreadable`.
A line that file already holds is not added to it again. To recover a line, fix it and
append it to `spool.jsonl` with its `id` and `binding` unchanged; it goes with the next
successful report from the same token. One with no `binding` is moved to
`spool.jsonl.unbound`; one whose `id` or `binding` no longer match stays in
`spool.jsonl`, unsent and without a message. An `id` belongs to the user it was sent by: two
users can use the same one, and each event is stored. The hub keeps the first copy of each, so
a change to an event it already has is not stored. A user is known by name, so an event sent
again under another name is stored a second time. A line changed while its report was
being sent, or one the hub answers it already holds with other content (as after a lost
reply), is moved to `spool.jsonl.edited`, and the reporter says so. If that file cannot be
written, the line stays in `spool.jsonl` until it can. To record the correction, report it
as a new event with `report.py --kind` (it gets a new `id`; the first one stays). A change
to `at` alone is not noticed: the hub sets its own time when `at` is more than 30 days old
or ahead of its clock, so `at` cannot show whether a line was changed. The hub compares
text after removing keys, so if the keys it knows or its rules for them change between a
lost reply and the retry, a line you did not edit can be moved to `spool.jsonl.edited`
too. The hub still has the first copy. A hub older than the reporter does not answer
this, so there a line changed outside its send leaves `spool.jsonl` without a message.
Of two waiting copies of one `id`, the later one in the file is sent.
A lone surrogate (half of a `\ud800`-style pair) is stored as `U+FFFD`, by the hub and by
`report.py`. Ids that differ only in one are therefore one `id` to the hub. If hand-made
waiting lines collide this way, they are all moved to `spool.jsonl.edited`, including the
one the hub stored.
Chats, tasks, runs, agent replies and agent settings are stored the same way, as are
board tasks, commands, vault notes, needs-you text and ledger events. An approval action is
not rewritten: one holding a lone surrogate is refused.
With a token, a waiting event is sent only by a report under the same `--agent` name, so
one kept under a mistyped name stays in `spool.jsonl` without a message. A worker token is
never accepted under that name; to recover the event, correct its `agent` in the file and
leave its `id` and `binding` unchanged.
An editor takes no lock. If the reporter sees that the file changed while it was working,
it leaves the file as it is and says so on stderr; a line written into the file at the very
last instant is put back. Two saves can still lose lines: an editor that replaces the file
(rather than writing into it) at that instant, and one that stalls part way through writing
it. If lines are missing after a save, get them back with the editor's undo or local history
and add them with `>>`, leaving `id` and `binding` unchanged. It cannot help when you save a copy older than the file: events added since
you opened it are gone. So edit while your agents are idle, or reload the file just before
you save, and add a line with `>>` rather than in an editor. A `>>` that is held up
between opening the file and writing can still lose its line while a report rewrites the
file. If the event does not show in Activity after the next report, run the same `>>` again
with the same line: the hub stores an `id` once.
If either file is a link, is not a regular
file or is over 5 MB, the lines meant for it stay in `spool.jsonl` instead. A full
`spool.jsonl` keeps no new events. The reporter says so on stderr in both cases. If `spool.jsonl` itself is a link or not a regular file, it is not
read or written and new offline events are not kept; otherwise it is made 0600. This sends prompts
and tool inputs to your hub; key-shaped strings are removed first, but do not rely on
that for secrets.

## Workers on other machines

On the hub, add a `remote` agent, say `studio-claude`. On the other machine:

```sh
ABOS_TOKEN=... python3 -m hub.remote --url https://your-hub --agent studio-claude --preset claude-code
```

## Opening the hub beyond this machine

The server listens on loopback. To reach it through a tunnel or proxy, both are needed:

```sh
ABOS_TOKEN="$(openssl rand -hex 24)" ABOS_ALLOWED_HOSTS=your-machine.tailnet.ts.net:8443 python3 server.py
```

Print the token somewhere safe first; the browser asks for it once per tab. Use HTTPS
in front (for example `tailscale serve`). Anyone with the token can run your agents,
including command line agents on your machine.

## API

All under `/api/hub/`. POST needs `Content-Type: application/json` and `X-ABOS: 1`.

| Call | Body |
| --- | --- |
| `POST chat` | `agent`, `text` |
| `POST jobs` | `agent`, `prompt`, optional `title`, `priority`, `retry_safe` |
| `POST runs` | `goal`, `orchestrator`, `workers`, optional `judge`, `max_rounds` |
| `POST jobs/{id}/priority`, `cancel`, `requeue` | `priority` for the first |
| `POST requeue-dead` | optional `agent`. Unknown outcomes are left alone and counted as `blocked`; `requeue` answers 409 for them. `requeued` counts every job brought back: dependents too, even another agent's, and parents that now wait for a sub-job |
| `POST trace` | `events`: `agent`, `session`, `kind`, `name`, `detail` |
| `GET state`, `jobs`, `jobs/{id}`, `runs`, `runs/{id}`, `leaderboard`, `sessions`, `activity` | |

## Limits of this design

- One server process and one SQLite file. Scale out by adding workers, not servers.
- Measured on a 4-core class cloud container with demo agents: 2,000 tasks submitted
  by 50 clients in 6 s, then processed at about 100 a second. Real agents are bounded
  by the model, not the hub.
- Task history is kept forever; step details are deleted after 30 days.
- Text only. No image inputs, so no image token costs.
- One access token, no user accounts or roles.

## Notes on particular tools

- Google no longer serves Gemini CLI for individual accounts. Use the `gemini` API preset.
- `hermes-cli` passes the prompt as a command argument, so other programs on the same
  machine can read it while it runs.

## Private usage

Give each person their own token with `python3 -m abos users add <name> member` (the first
user must be an `admin`). A member sees only their own chats, tasks, team runs, usage and
reports, on the Monitor, Chat, Team, Queue and Activity pages. Agents are set up by an admin
and shared, so a provider's free limit and any paid key are shared too.

Only member tokens are limited this way. `viewer`, `worker`, `operator` and `admin` tokens
read everyone's prompts, answers and reports, and a `worker` token needs no more than that
role to do so. Give one only to a machine or person allowed to see all of it.

`ABOS_TOKEN` acts under the name `owner`, so only an admin user may have that name. A user
of another role who was given it before this rule still shares the data: remove that user.

A member reporting from outside the hub can only report under their own user name:
`python3 hub/report.py --agent <user name>`. Any other name is refused with 403, and the
helper says so and drops the event instead of holding it for later. A member whose user name
is exactly an agent's name (on the board, in the hub or on a worker token) cannot report at
all. Rename that user. A name differing in case, such as `Claude` beside the agent `claude`,
is a different name and reports as itself.

## Limits, credit and long queues

The queue is on disk and has no depth limit. When a provider says an account is out of
allowance or credit, the hub rests that agent until the reset time it names (30 minutes if it
names none). Jobs that have not started move to the agent's `fallbacks`; with none configured
they wait. Short rate limits wait and do not move work.
