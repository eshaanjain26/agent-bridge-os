# Code map

No framework and no build step. Edit a file, restart `server.py`, reload the page.

## Backend (`abos/`)

| File | Owns |
| --- | --- |
| `server.py` | Routes, request guards, security headers, key actions |
| `tasks.py` | Task lifecycle, leases, failover, usage accounting |
| `command.py` | Chat and voice command parsing, orchestrator feed |
| `views.py` | Read models: what each GET endpoint returns |
| `store.py` | JSON files and the hash chained audit log |
| `validate.py` | Every config rule and limit bound |
| `providers.py` | Agent catalogue, CLI detection, live key checks |
| `hardware.py`, `models.py` | Machine detection, model admission and loading |
| `adapters.py` | Plugin adapters run by bridgeq workers |
| `rbac.py`, `export.py`, `backup.py` | Roles, audit export, backups |
| `mcp.py`, `a2a.py`, `__main__.py` | Protocol servers and the `python3 -m abos` CLI |
| `routing.py` | Dynamic routing: complexity classifier, capability registry, lane selection, decision ledger (see docs/ROUTING.md) |

## Frontend (`static/`)

| File | Owns |
| --- | --- |
| `js/app.js` | Router and live refresh |
| `js/core.js` | DOM helpers, API client, shared UI pieces |
| `js/charts.js` | Bars, meters, mesh graph, flowchart drawing |
| `js/<page>.js` | One file per page |
| `style.css` | All styling; colours are variables at the top |

## Common changes

- **Add an agent:** add an entry to `AGENTS` in `providers.py`.
- **Add a limit:** add it to `LIMITS` in `validate.py`, then a label in `js/setup.js`.
- **Add a page:** create `js/name.js`, register it in `js/app.js`, add its path to `PAGES`
  and its module to `FILES` in `server.py`, and add a link in `index.html`.
- **Add a diagram:** drop a numbered `.mmd` file in `docs/diagrams/` and copy it into the
  README (a test checks they match).

## Rules to keep

- Render stored data as text only. Never use `innerHTML`.
- No inline `style` attributes; the Content Security Policy blocks them.
- Never put key material in an audit field, log line or API reply.
- Unknown usage stays "unavailable". Do not guess numbers.
