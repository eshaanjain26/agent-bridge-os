# Hermes ingress cutover checklist

Status: **HOLD**. The flag stays off (`bridgeq/config.example.json:3`). The upstream
ack receiver is not in this repo. Line numbers are from `bridgeq/ingress.py` at 3b673b5.

## What exists

- `Ingress.submit` (l.96): takes eligible tasks only (`eligible` l.69, `SAFE_KINDS` l.24).
- `Ingress.deliver(task_id, send_ack)` (l.286): claims, sends, records the ack.
- `_records` (l.128): builds `ack_key` as `<task_id>:<finished_at>` (l.144).
- `is_older_key` (l.48), `_keep_order` (l.149): ordering of finishes.
- `reconcile` (l.174), `mark_acked` (l.188): drain, also with the flag off.
- Missing: a real `send_ack`, and a production caller of `deliver`. In the repo only
  tests call it, and the CLI has `submit`, `reconcile` and `ack` only.

## Receiver contract (all required)

- [ ] Persist the last accepted `ack_key` per `task_id`, durably, across restarts.
- [ ] Same key again: return success, apply nothing. `is_older_key` returns False for
      an equal key, so check equality separately.
- [ ] Older key: return success, apply nothing. Compare the part after the last `:`
      as a float, not as a string (`rsplit`, l.53).
- [ ] Newer key: apply the result and store the key in one atomic step.
- [ ] Return success only after that commit. `send_ack` raises or returns False
      otherwise (l.289). Note that returning None counts as success (l.271).
- [ ] Handle `status` `done` and `dead`. A dead record has `result` None and a `reason`.
- [ ] `send_ack` has its own network timeout under 600 s (`SEND_TIMEOUT_S`, l.28).
      A hung call is not cancelled and can still land after the resend (l.298-302).

## Owner questions (answer each, with a name)

1. Who owns the receiver, and which repo and endpoint is it?
2. What does "apply" do upstream, and can it share a transaction with the key store?
   If it has an outside side effect, how is that made idempotent?
3. How long are keys kept? Dropping one lets a late resend apply again.
4. What process calls `deliver`, how often, and who restarts it?
5. Which process calls `submit`, and does it skip its own path for any non-None return?
   On backpressure it must not ack and must submit again (l.99-101).
6. What is the real `hermes` runner command? The example config has a placeholder.
7. Who watches `reconcile` for `failed` and stuck `open` or `completed` tasks?
8. Who can turn the flag on and off, and who makes the go or no-go call?

## Pre-cutover tests

- [ ] `python3 -m unittest tests.test_ingress` passes on the commit being cut over.
- [ ] Receiver: same key twice applies once.
- [ ] Receiver: newer then older leaves the newer result.
- [ ] Receiver: two concurrent sends of one key apply once.
- [ ] Receiver: crash between apply and reply, then resend, applies once.
- [ ] Receiver: crash mid-commit leaves both result and key, or neither.
- [ ] End to end on a scratch db: submit, run, deliver, `reconcile` shows nothing unacked.
- [ ] Receiver down: task stays in `reconcile`, then delivers once it is back.
- [ ] Hung receiver: network timeout fires before 600 s.
- [ ] Rollback drill: flag off, `reconcile`, finish or ack by hand.

## Rollback

1. Set `hermes_ingress.enabled` to false in the live config and restart every process
   that loaded it (it is read in `Ingress.__init__`, l.79). `submit` and `deliver`
   then do nothing (l.103, l.309).
2. Stop the bridgeq workers.
3. Run `python3 -m bridgeq --config CFG ingress reconcile`.
4. Finish or ack `open`, `completed` and `failed` by hand. Do not rerun them on the old
   path without checking, that repeats work. For a manual ack use
   `ingress ack TASK_ID --finished-at T`.
5. With the flag off `submit` returns None even for tasks bridgeq already took,
   including acked ones that `reconcile` no longer lists. Make sure the old path
   does not pick up a redelivery of those.
6. Keep the queue database. It holds the ack and ordering state.
