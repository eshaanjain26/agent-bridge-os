# Metrics routes

Bare `/metrics` is not a route on either server in this repo. Use one of these:

| Server | Route | Default port | Returns | Code |
| --- | --- | --- | --- | --- |
| Agent Bridge OS (`server.py`) | `GET /api/metrics` | 8769 | JSON from `views.metrics(store)` | `abos/server.py:243-244` |
| bridgeq dashboard (`python3 -m bridgeq dashboard`) | `GET /metrics.json` | 8770 | JSON from `queue.metrics()` | `bridgeq/dashboard.py:40-41` |

Notes:

- `/api/metrics` needs an access token once users exist (`abos/server.py:206-215`).
- Both servers bind to `127.0.0.1` and reject other Host names.
- The bridgeq dashboard also shows the same figures as HTML at `/`.
- A client that requests bare `/metrics` gets 404 from both servers. Point it at one of the routes above.

This page covers the code in this repo only. It does not describe the separate live bridge service.
