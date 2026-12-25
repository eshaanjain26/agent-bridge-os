# Multi-machine federation (design only, not implemented)

## Goal
Let several machines share work without sharing a filesystem or a database.

## Shape
- Each machine keeps its own queue, data folder, keys and audit log. Nothing is replicated.
- A **hub** is any node chosen by the user. Other nodes dial out to it and pull work, so
  workers need no open inbound port.
- A node registers: node id, agents offered, and `python3 -m abos hardware` output.
  It refreshes this on every heartbeat.

## Job flow
1. The hub holds the job and picks only nodes that offer the agent and can hold the model
   (`models.plan` on the node's reported hardware).
2. The node claims it and receives a lease token. Heartbeat and checkpoint go to the hub.
3. The node runs it through its local bridgeq with the hub job id as idempotency key.
4. Result or failure goes back with the lease token. A stale token is rejected.

Lease expiry uses the hub clock only. A partitioned node may keep working, so jobs that
are not `retry_safe` are never reassigned; they go to the dead-letter list for a person.

## Security
- Transport over a private network (WireGuard or SSH tunnel) or mutual TLS. The servers
  stay bound to loopback; the tunnel is the only way in.
- One credential per node, role `worker`, limited to its listed agents. Per-agent scope
  does not exist yet and must be added to `rbac` first. Revocable on the hub.
- API keys never travel. A node uses its own.
- Job payloads are data from another machine: each node keeps its own allow list of
  agents and may refuse any job.

## Order of work
1. Per-agent scope on tokens.
2. Hub endpoints: register, claim, heartbeat, complete.
3. Node agent that bridges the hub to local bridgeq.
4. Failure tests: partition, duplicate delivery, revoked node, clock skew.

## Open questions
Where large artifacts live, hub failover (none in this design), and audit aggregation.
