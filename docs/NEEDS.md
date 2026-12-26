# Needs you, and the job event ledger

`/needs` lists what is waiting on a person. Both features live in `data/needs.db`
(SQLite), which `abos.backup` already covers. Nothing here sends, spends, publishes
or runs anything by itself.

## What shows up

Most urgent first:

| Kind | Where it comes from | What you can do |
| --- | --- | --- |
| Unknown outcome | A hub job or task that stopped and is not safe to rerun | Record what you found, run it again with an override, dismiss |
| Approval | An agent asks over the API | Approve, deny, cancel, revoke before use |
| Question | An agent asks over the API | Answer, cancel |
| Failed job | Dead hub jobs, failed tasks | Retry, dismiss |
| Blocked | Jobs waiting on a used up budget or a cooldown over 60s | Dismiss |

States: `pending`, `answered`, `approved`, `denied`, `expired`, `cancelled`, `superseded`.

Pause and reassign are **not wired**. The API answers 501 and changes nothing.

Answers and approvals are only recorded. No worker in this repo reads them yet. An
agent has to fetch its item and, for an approval, call `authorize` before acting.

## Sign-in

- Approve, answer and retry need a signed-in admin or operator. With no `ABOS_TOKEN`
  and no users they are refused. Deny, cancel and dismiss still work.
- You cannot approve a request made with your own token. Give each agent its own
  `worker` user.
- `worker` users can ask, authorize and write ledger events. They cannot decide.
- A worker token acts for one agent: the one named in
  `python3 -m abos users add <name> worker <agent>`, or else the user name. Claiming,
  acking, finishing, asking or authorizing as another agent is a 403. Workers added
  before this rule, whose name is not their agent, must be removed and added again.
- Only an admin may be named `owner`, which is `ABOS_TOKEN`'s name. An older build
  allowed any role. Such a user now gets a 403 everywhere: remove it
  (`python3 -m abos users remove owner`) and add it again under another name.
- An older build also took a user or agent name ending in a line break, which reads as the
  name without it. A non-admin user named that way now gets a 403. `users list` shows the
  break as `\n`; in zsh or bash remove it with `python3 -m abos users remove $'name\n'`.
  The same build took a worker's `--agent` ending in a line break. That worker now gets a 403
  too, and `users list` does not show the binding: look for `\n` in `<data>/users.json`,
  then remove the user and add it again.
- Hub history is kept by user name. Removing a user and adding the same name again, which
  is how a token is replaced, gives the new token that history. Use a new name for a new
  person. Names differing in case or in look-alike letters are different users.
- Look-alike names are allowed on purpose: `Owner`, `OWNER`, or `owner` spelled with a
  Cyrillic or fullwidth letter is an ordinary name, with no refusal and no warning. Check
  `users list` before trusting a name by eye. Still refused: a non-admin named exactly
  `owner`, and names with line breaks, hidden characters or padding. A member named exactly
  like an agent cannot report traces; `Claude` beside `claude` can (see `docs/HUB.md`).
- When a job succeeds, fails or is cancelled, its unused approvals and unanswered
  questions are cancelled.
- When a job fails over or is reassigned, the same happens to what the earlier agent
  asked, even if that agent gets the job back later.
- A `worker` can supersede or tombstone only the ledger events it wrote itself.
  `member` users see none of this.

## Retry safety for `/api/tasks`

`POST /api/tasks` takes `retry_safe` (`true` or `false`, default `true`). A task
with `false` that has been claimed once and then times out or reports a failure is
marked `failed` with `outcome_unknown`. It is not requeued, moved to a fallback or
retried by hand. While it is running, its title, brief and agent cannot be changed
(changing them would start it again); abort it or send an update instead.

## Cancelled work

A job or task that is not retry safe and is cancelled after it started gets an
unknown outcome item. You can record what you found or dismiss it. It can never be
run again from here.

## Unknown outcomes and the override

Work has an unknown outcome if it is not retry safe, was started at least once and
stopped without completing. The queue itself refuses to requeue it, so the Queue page's Retry (409),
Retry all failed (counted as `blocked`), the inbox's Retry and `bridgeq requeue`
all leave it alone. Known failures retry as before.

The only way to run it again:

```
GET  /api/needs/<id>            gives job_hash while an override is possible
POST /api/needs/<id>/override   {"confirm": true, "reason": "...",
                                 "request_id": "...", "job_hash": "..."}
```

- Needs a signed-in admin or operator. `reason` and `request_id` are required.
- `job_hash` covers what would run (agent, title, payload or brief and updates) and
  the failure. If any
  changed, or it failed again since the page was loaded, the answer is 409.
- One override per item. Sending the same request again returns `duplicate: true`
  and runs nothing. A new failure makes a new item.
- The ledger gets `decision.override_started`, then `decision.override` or
  `decision.override_failed`, with actor, reason and request id. The audit log gets
  `needs.override` or `needs.override_failed`.
- A dismissed item and a cancelled job can never be overridden. Queue the work
  again as a new task if you want it.
- The queue saves the request id in the same write as the requeue. If the server
  dies between the two ledger events, the next inbox read or override asks the queue
  what happened. If it was requeued, the override is recorded. If not, that request
  id is barred from ever requeueing and the item opens again, needing a new
  confirmation. Either event carries `recovered: true`. If the job cannot be read or
  is gone, the item stays closed.

## API for agents

```
POST /api/needs
  {"kind": "question", "job_id": "j-1", "agent": "claude", "title": "...",
   "idempotency_key": "j-1-q1"}
  {"kind": "approval", ..., "action": {"type": "shell", "command": "make release"},
   "expires_in": 3600}
GET  /api/needs/<id>                 state and answer
POST /api/needs/<id>/authorize       {"job_id", "agent", "action"}
POST /api/ledger                     {"job_id", "type", "agent", "payload", "event_id", ...}
GET  /api/ledger?job=<id>&after=<seq>
```

Writes need the `X-ABOS: 1` header, like the rest of the API.

## Approval rules (`approval-v1`)

- Bound to job id, agent, SHA-256 of the canonical action, expiry, idempotency key
  and policy version. Default life 1 hour, 30 seconds to 7 days.
- **Act only on a 200 from `authorize`.** It works once. Anything else means stop.
- A different action at `authorize` voids the approval. A new request for the same
  job and agent voids the earlier one.
- Expired, denied and cancelled approvals are refused. When the job or task that
  asked fails or is cancelled, its unused approvals and questions are cancelled,
  including before it is revived by a retry. Ask again with a new idempotency key.
- Repeating a request or a decision changes nothing. A different one is a 409.
- An action that looks like it holds a secret is rejected, not redacted.

## Ledger rules

- A ledger event needs a job or task that exists. `superseded` and `tombstone` need
  their target event instead, so history stays removable after its job is gone.
- A transcript needs a job or task that exists or has recorded history. Anything else
  is refused as an unknown job.
- `seq` only goes up. Rows cannot be updated or deleted, and each is chained by hash.
- Corrections are `superseded` events and removals are `tombstone` events. Decision
  history cannot be superseded.
- Reusing an `event_id` returns the first row, or 409 if the content differs.
- `ts` is when it was recorded, `occurred_at` is when the producer says it happened.
- Event types to use in transcripts: `checkpoint`, `artifact`, `test`, `diff` (text in
  `payload.diff`), anything else is a step. `needs.*` and `decision.*` are reserved.
- A snapshot of the queue can only close an item if it is complete, not older than
  one already applied, and taken after the item was created. The page likewise
  never drops events because a reply was late or partial.

## Limits

- Queue and task history is shown beside the ledger in a transcript. It is not
  copied into it.
- The hash chain detects edits, not someone who can rewrite the whole file.
- A `worker` token acts for one agent only. The owner, admin and operator tokens can
  name any agent.
- Items are refreshed when the inbox is read. Nothing notifies you.
- Tasks are retry safe unless the caller says otherwise, including ones created
  before the flag existed.
- `bridgeq requeue` revives a job without telling this server. An unused approval
  survives that if nothing read it while the job was dead.
- The page scripts are only checked as text. Nothing runs them in a browser.

## Provenance

Written from the task description, on top of this repository's own queue, roles,
redaction and UI helpers. No Alma code, assets, prompts, branding, screenshots or
subsystems were opened or copied, and nothing was forked.
