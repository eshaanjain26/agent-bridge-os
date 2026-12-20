"""Read-only localhost dashboard: queue depth, throughput, latency, DLQ."""
import html
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATES = ("queued", "leased", "waiting", "done", "dead")


def _table(head, rows):
    cells = lambda tag, row: "".join(
        "<%s>%s</%s>" % (tag, html.escape("-" if v is None else str(v)), tag) for v in row)
    return "<table><tr>%s</tr>%s</table>" % (
        cells("th", head), "".join("<tr>%s</tr>" % cells("td", r) for r in rows))


def render(m):
    return (
        "<!doctype html><meta charset=utf-8><meta http-equiv=refresh content=5>"
        "<title>bridgeq</title><style>body{font:14px system-ui;margin:2em}"
        "td,th{border:1px solid #ccc;padding:4px 10px;text-align:left}"
        "table{border-collapse:collapse}</style><h1>bridgeq</h1><h2>Queue depth</h2>"
        + _table(("agent",) + STATES,
                 [[a] + [d.get(s, 0) for s in STATES] for a, d in sorted(m["depth"].items())])
        + "<h2>Throughput</h2>" + _table(tuple(m["throughput"]) + ("cache_hits",),
                                         [list(m["throughput"].values()) + [m["cache_hits"]]])
        + "<h2>Latency, seconds (last hour)</h2>"
        + _table(tuple(m["latency_s"]), [list(m["latency_s"].values())])
        + "<h2>Dead letter</h2>"
        + _table(("id", "agent", "title", "reason"),
                 [[d["id"], d["agent"], d["title"], d["reason"]] for d in m["dead_letter"]]))


def make_server(queue, port=8770):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            # Refuse other Host names so a web page cannot reach this via DNS rebinding.
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            if host not in ("127.0.0.1", "localhost"):
                return self.send_error(403)
            if self.path == "/metrics.json":
                body, ctype = json.dumps(queue.metrics()), "application/json"
            elif self.path == "/":
                body, ctype = render(queue.metrics()), "text/html; charset=utf-8"
            else:
                return self.send_error(404)
            data = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
