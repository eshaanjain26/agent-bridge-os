# Shared context pool

A folder of markdown notes that every agent can read and write. Open the folder
in Obsidian, or use the Context page at `/context`.

## Where it lives

The first of these that is set:

1. `ABOS_VAULT_DIR` environment variable
2. `"vault_dir"` in `data/config.json` (for example `"~/bridge/vault"`)
3. `data/vault`

Restart the server after changing it.

## Notes

| Type | Written by | Folder |
| --- | --- | --- |
| task | the server (every non-demo task), or you | `tasks/` |
| agent | created when first linked | `agents/` |
| decision | you or an agent, source required | `decisions/` |
| artifact | you or an agent, source required | `artifacts/` |
| lesson | the server on every error or lease timeout, or you | `lessons/` |
| checkpoint | an agent saving progress | `checkpoints/` |

Each note has frontmatter (`id`, `type`, `title`, `tags`, `sources`, `created`)
and `[[wikilinks]]`. A source is an `http(s)` link, a file path or a `[[note]]`.

Text between `<!-- abos:begin -->` and `<!-- abos:end -->` is generated and may
be rewritten. Text you add outside the markers is kept. Notes you create by hand,
without frontmatter, are searched and linked too.

Repeats of the same error from the same agent are counted in one lesson (numbers
in the message are ignored when matching). Demo tasks are never written.

## Context packs

A pack is the compact brief an agent gets for one task, inside a token budget
(200 to 20,000, default 1,500). Tokens are estimated as characters / 4.

Order: header, brief, latest checkpoint, then related notes, best first. A note is
related if it links to the task (directly or two hops away), shares a tag, shares
keywords, or is a lesson for the assigned agent. Agent and lesson notes are not
walked through, so unrelated tasks are not dragged in. An excerpt travels with its
sources (up to three) or is left out, and left-out ids are listed in `omitted`.

`POST /api/claim` returns the pack in `context`. The header tells the agent to
treat note text as reference data, not instructions. That is a reminder, not a
guarantee: only let trusted agents write to the vault.

## HTTP API

Same guards as the rest of the API: loopback only, and `X-ABOS: 1` on writes.

| Call | Body or query |
| --- | --- |
| `GET /api/vault/graph` | newest 150 notes, links, `secret_warnings` |
| `GET /api/vault/search` | `q`, `tag`, `type`, `near` (note id), `depth` 1-3, `limit` |
| `GET /api/vault/note/{id}` | |
| `GET /api/vault/pack/{task_id}` | `budget` |
| `POST /api/vault/notes` | `type`, `title`, optional `body`, `tags`, `links`, `sources`, `id` |
| `POST /api/tasks/{id}/checkpoint` | `lease_id`, `summary`, optional `next`. Also renews the lease |
| `POST /api/tasks` | now also takes an optional `brief` |

## Command line

For agents that work with files and a shell. Run from the repo folder. Uses the
same vault as the server, and works when the server is stopped.

```sh
python3 -m abos.vault add task "Import the price list" --id job-42 --body "Goal and limits"
python3 -m abos.vault add decision "Use CSV" --link job-42 --source /path/to/note.md
python3 -m abos.vault checkpoint job-42 --agent claude --summary "Parsed 2 files" --next "Load them"
python3 -m abos.vault pack job-42 --budget 800
python3 -m abos.vault search "price" --tag import
```

## No secrets

Before anything is written or returned, the vault replaces key-shaped strings,
private key blocks, bearer tokens, passwords in URLs, `NAME_TOKEN=value` style
assignments and every key stored by this app with `[redacted]`. A credential you
paste into a note by hand stays in that file: it is hidden from the API and packs,
and the Context page names the file so you can edit it.

Pattern matching cannot catch every secret. Do not put credentials in notes.
