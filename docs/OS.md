# OS features

Standard library only, Python 3.9+. Run from the repo root.

    python3 -m abos hardware
    python3 -m abos models plan            # also: installed, ensure <name>
    python3 -m abos users add <name> admin # also: viewer, worker, operator
    python3 -m abos audit-export audit.csv --format csv
    python3 -m abos backup ../abos-backup.zip
    python3 -m abos verify ../abos-backup.zip
    python3 -m abos restore ../abos-backup.zip ../restored
    python3 -m abos mcp                    # MCP server on stdio
    python3 -m abos --config cfg.json a2a  # A2A on 127.0.0.1:8771

`--data <dir>` (before the command) selects a data folder other than `data/`.

## Hardware and models

RAM is read on macOS, Linux (including a cgroup v2 limit) and Windows. GPUs: NVIDIA via
`nvidia-smi`, AMD on Linux, Apple silicon as shared memory. Others show as none.

The usable budget is total RAM minus the larger of 2.5 GB or 20%. A discrete GPU adds a
pool of 90% of its VRAM. A model's footprint is **estimated** as size * 1.2 + 0.5 GB; set
`footprint_gb` once measured. A model that does not fit beside the loaded ones evicts the
lowest priority, least recently used first. Loading also respects the RAM that is free
right now. On macOS that is an estimate from `vm_stat`: free, speculative and inactive
pages. Some inactive pages must be compressed or swapped before they can be reused, so
when the kernel reports memory pressure (`kern.memorystatus_vm_pressure_level` above
normal) inactive pages are not counted. If the level cannot be read, they are.

Config keys: `models` (`[{"name", "size_gb", "priority", "footprint_gb"}]`) and `policy`
(`reserve_fraction`, `reserve_min_gb`, `vram_fraction`). Without `models`, the installed
ones are used. Only Ollama on this machine is supported.

## Plugin adapters

In a bridgeq config an agent uses `cmd`, or `adapter` with `options`:

    {"agents": {"local": {"adapter": "ollama",
                          "options": {"model": "gemma4:12b",
                                      "lock_path": "/absolute/path/data/models.lock"}}}}

Workers that share an absolute `lock_path` load models one at a time. A plugin is
`"module:function"` with `options.plugin_dir`; the function is
`run(request, options, save)` and returns `{"result": ...}` or `{"continue": true}`.
Plugins run with your full rights.

## Long tasks

Each attempt still has a deadline (at most 299 s). Long work gets through by being cut
into units, saving a checkpoint after each, yielding before the deadline and resuming.
The `ollama` adapter splits `payload.text` or walks `payload.items`.

- A job is resumed at most 20 times. Set `"limits": {"max_continuations": null}` to
  remove that limit while the checkpoint keeps changing. A plugin whose checkpoint
  always changes would then run until canceled.
- One unit that cannot finish inside the deadline still fails. Use smaller units.
- "Not enough memory" hands the job back for later. After 20 such tries, or at once for
  `retry_safe: false` jobs, it goes to the dead-letter list.

## Roles

No users means no checks, as before. After the first user (an admin), `/api/*` on the
main server needs `Authorization: Bearer <token>`; the web page prompts for it.

| Role | Can |
| --- | --- |
| viewer | read |
| worker | read, claim and report tasks (for any agent) |
| operator | the above, create tasks, read the audit log |
| admin | everything, including keys and settings |

This guards the HTTP API only. Anyone who can read or write the data folder, use the
CLI, or start the MCP server already has full access.

## MCP and A2A

Both are subsets and have only been tested by this repo's tests, not against third party
clients or a conformance suite. Jobs they create default to `retry_safe: false`.

A2A needs a user token and an allow list: `{"a2a": {"agents": ["hermes"]}}`. A remote
message becomes a prompt for that agent, so only list agents whose permissions you are
willing to give the caller.

## Backups and exports

`secrets.json` is left out. Including it takes both `--include-secrets` and
`--accept-plaintext-secrets`, because the zip is not encrypted. Task text and the vault are inside it. Restore writes only into an empty
folder; to use it, start with `ABOS_DATA_DIR=<folder>`. A vault from outside the data
folder lands in `vault-external/`. Queue databases are consistent copies; take backups
while the server is idle if the JSON files must match each other exactly.

An audit export's manifest says whether the hash chain verified. The chain shows casual
edits; it is not proof against someone who can rewrite the file.

## Limits

bridgeq workers need macOS or Linux (process groups). The hardware profiles in the tests
are simulated. Live model loading through Ollama is not covered by the tests.
