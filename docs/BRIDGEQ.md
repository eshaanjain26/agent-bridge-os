# bridgeq

A persistent job queue for the Agent Bridge. Python standard library only.
It is standalone: nothing sends work to it until you submit jobs and start workers.

## Run

    cp bridgeq/config.example.json data/bridgeq.config.json   # edit agent commands
    python3 -m bridgeq --config data/bridgeq.config.json submit batch.json
    python3 -m bridgeq --config data/bridgeq.config.json run
    python3 -m bridgeq status
    python3 -m bridgeq show <job-id>
    python3 -m bridgeq requeue <job-id>
    python3 -m bridgeq dashboard          # http://127.0.0.1:8770/

Run from the repo root. The queue lives in `data/bridgeq.db`.

## Batch file

A JSON list. Only `agent` is required.

    [{"agent": "claude", "key": "a", "title": "Audit module", "payload": {"path": "x"},
      "lane": "repo-x", "priority": 5, "timeout_s": 270, "max_attempts": 3},
     {"agent": "hermes", "title": "Summarise audit", "after": ["a"], "cache": true},
     {"agent": "hermes", "title": "Tag files", "payload": {},
      "chunk": {"items": ["f1", "f2"], "seconds_per_item": 60, "parallel": true}},
     {"agent": "claude", "title": "Plan", "allow_spawn": true,
      "context_pack": {"notes": ["Projects/Bridge"], "query": "timeouts", "max_tokens": 1500}}]

## Behaviour

| Area | Rule |
| --- | --- |
| Time limit | Each job is capped at 299s; the process group is killed at the deadline. |
| Chunking | Splits an item list using your per-item time estimate. It cannot split free text. |
| Checkpoints | The agent writes JSON to `$BRIDGEQ_CHECKPOINT`. The next attempt receives it. |
| Resume | A timeout or crash that advanced the checkpoint does not use up an attempt (max 20). |
| Yield | Reply `{"continue": true}` to stop early and resume from the checkpoint. |
| Parallelism | `concurrency` per agent. Jobs sharing a `lane` run one at a time. |
| Limits | `per_minute` per agent. Exit code 75 cools the agent down for `cooldown_s`. |
| Backpressure | A full queue rejects the whole batch (CLI exit 75). |
| Sub-agents | Needs `allow_spawn`. Depth 2, 8 children, one round. Reply `{"result": null, "spawn": [...]}`. |
| Cache | Opt-in with `cache: true`. Never for jobs with dependencies, spawning or `retry_safe: false`. |
| Dead letter | `dead` jobs keep a reason. `requeue` revives them and their dependents. A parent waits again for any unfinished sub-job, whichever was requeued first. A parent already running keeps its lease and may finish without it; if it goes back to the queue instead (retry, lost lease, yield, release, deferral, failover), it waits. A parent stored as queued with an unfinished sub-job (left by an older version) is put to waiting when claim reaches it, so it may show as queued until then. A sub-job wait, a requeue, a failover, or a retry after any other failure (including a lost lease) ends the router's outage window: the next outage is timed afresh. Time in which nobody tried the job (router off, agent disabled, long queue) is left out of the window, apart from one full backoff (15 min) and one attempt per gap. It refuses one that may already have acted (not retry safe and started), see `docs/NEEDS.md`. |

## Rejected checkpoints: inspect before requeue

A job dead with `checkpoint_rejected` saved a checkpoint that could not be stored (two keys
differ only in a lone surrogate). The queue keeps the last good checkpoint, not the
rejected one. Whatever the agent did after that last good checkpoint is not recorded, and
a requeued job does it again.

Before requeueing:

1. Run `python3 -m bridgeq show <job-id>` and read `checkpoint`. Requeue clears `reason`.
2. Check outside the queue (files, sent messages, posts) what the agent did after that step.
3. Requeue only if doing it again is harmless, and fix what made the bad keys or it can
   fail the same way.

A retry-safe job is revived by `bridgeq requeue`, the Queue page's Retry, the inbox's Retry
and also **Retry all failed**, which does not stop for this reason. Check the dead list
before using it. A job that is not retry safe stays refused unless overridden
(`docs/NEEDS.md`), and an override resumes from the same checkpoint.

## Side effects

`retry_safe: false` means never run twice: any failure or lost worker goes to the
dead-letter list. Set it for anything that sends or posts. JSON batches default to
`true`. `from-msg` defaults to `false` unless the message payload kind is dev,
research, draft, review or analysis. `retry_safe` cannot stop an agent repeating
a step within one run.

`from-msg` does not claim or update the agentbus message. Do not also send the same
message with `--dispatch`, or it runs twice.

## Hermes ingress (off by default)

`bridgeq/ingress.py` is the one submission path for eligible Hermes tasks:
`to` is `hermes`, `type` is `task`, there is an `id`, and `payload.kind` is
gmail_search, gmail_read, dev, research, draft, review or analysis. Everything
else stays on the current path.

Live record shape (read from `bin/agentbus.py` and the message files, structure
only): `id` "msg-<12 hex>", `from`, `to`, `type` message|task|deliverable,
`subject`, `body`, `payload` {"kind": ...}, `reply_to`, `status`. Hermes records
use kinds the Hermes bridge accepts: gmail_search, gmail_read, gmail_send,
gmail_draft, instruction. Mismatches with the first version: it never took any
real Hermes record (dev/research/... are not Hermes kinds), and it ignored `type`.
`gmail_send`, `gmail_draft` and `instruction` are not taken. `instruction` is free
text and can send, so it is taken only when the sender sets `payload.retry_safe`
to true. The Hermes bridge's own HTTP task shape (top-level `kind`, `instruction`)
is a different record and has no adapter here. Turn it on with
`"hermes_ingress": {"enabled": true}` in the config.

    python3 -m bridgeq --config CFG ingress submit message.json   # null = not taken
    python3 -m bridgeq --config CFG ingress reconcile             # unacked tasks
    python3 -m bridgeq --config CFG ingress ack TASK_ID --finished-at T   # after upstream accepted

The task id is the idempotency key: a second submit returns the same job and does
not run it again. In Python, `Ingress.deliver(task_id, send_ack)` reads the stored
result, claims that finish in the ingress database, calls `send_ack(record)`, and
marks the task acked only if that succeeds and the job has not finished again.
A second deliverer gets False without sending. A failed send clears the claim. A
crash leaves a claim that expires after 300 s, then the ack is sent again with the
same `record["ack_key"]`, so upstream must treat repeats of that key as one.
`send_ack` runs on its own thread and `deliver` waits at most 600 s for it. Then it
returns False and stops renewing the claim, and the same key is sent again after the
claim expires. The hung call is not cancelled, so give `send_ack` its own shorter
network timeout.

The key is `<task_id>:<finished_at>`: the same for every resend of one finish, new
when a requeued job finishes again. A new finish can be sent while an older one is
still in flight, so upstream may receive the older result last; compare the time in
the key and ignore older ones. For a manual ack, pass `--finished-at` with the value
you sent. Without it the command acks whatever finish is current, including one
that was never sent.

Rollback is flag off: submit returns nothing and `deliver` does nothing. Before the
old path takes over, run `ingress reconcile`. Tasks under `open` are still queued in
bridgeq and `completed` ones are not acked, so running them again on the old path
repeats work. Stop the bridgeq workers, then finish or ack those by hand.

Equal-time re-finish fix (bfa6b42), two caveats:

- It is a trigger on `jobs`, `ingress_finish_order`, created when ingress next opens
  an existing database. With the flag off, `reconcile` and `ack` still do that. It
  is stored in the database and rollback does not remove it.
- A job that re-finished before the trigger existed, at exactly the time of an
  earlier finish handed to upstream, is not repaired. It keeps the old key, so it
  reads as acked if that finish was acked, and upstream takes a resend for a repeat.

## Not verified

- The agent commands in `config.example.json` have not been run through bridgeq.
  Check that each one can write the checkpoint file under its permission settings.
- Tests use a fake agent script. They do not call Hermes or any model.
- The cause of the Hermes timeouts has not been measured.
