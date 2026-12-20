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
| Dead letter | `dead` jobs keep a reason. `requeue` revives them and their dependents. |

## Side effects

`retry_safe: false` means never run twice: any failure or lost worker goes to the
dead-letter list. Set it for anything that sends or posts. JSON batches default to
`true`. `from-msg` defaults to `false` unless the message payload kind is dev,
research, draft, review or analysis. `retry_safe` cannot stop an agent repeating
a step within one run.

`from-msg` does not claim or update the agentbus message. Do not also send the same
message with `--dispatch`, or it runs twice.

## Not verified

- The agent commands in `config.example.json` have not been run through bridgeq.
  Check that each one can write the checkpoint file under its permission settings.
- Tests use a fake agent script. They do not call Hermes or any model.
- The cause of the Hermes timeouts has not been measured.
