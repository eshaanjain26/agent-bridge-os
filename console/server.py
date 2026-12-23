#!/usr/bin/env python3
"""Agent Bridge Console: authenticated web UI over the live bridge queue.

Reads the queue database read-only. Cancel and retry go through the bridge's own
HTTP API, so the console never writes to the queue itself.
"""
import argparse
import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from console.data import STATUSES, Store, retry_refusal

STATIC = Path(__file__).resolve().parent / "static"
FILES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
         "/style.css": ("style.css", "text/css")}
JOB_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")  # safe to place in a bridge URL
SESSION_SECS = 12 * 3600
MAX_BODY = 10_000
FAILS_PER_MINUTE = 10


class Config:
    def __init__(self, env=None):
        env = os.environ if env is None else env
        self.token = env.get("BRIDGE_CONSOLE_TOKEN", "")
        self.db = env.get("BRIDGE_CONSOLE_DB", str(Path.home() / "bridge" / "queue.sqlite3"))
        self.bridge_url = env.get("BRIDGE_CONSOLE_BRIDGE_URL", "http://127.0.0.1:8767").rstrip("/")
        self.bridge_key = env.get("AGENT_BRIDGE_API_KEY") or env.get("HERMES_BRIDGE_API_KEY", "")
        self.read_only = env.get("BRIDGE_CONSOLE_READONLY") == "1"
        self.host = env.get("BRIDGE_CONSOLE_HOST", "127.0.0.1")
        self.port = int(env.get("BRIDGE_CONSOLE_PORT", "8770"))
        self.secure_cookie = env.get("BRIDGE_CONSOLE_SECURE_COOKIE") == "1"
        extra = env.get("BRIDGE_CONSOLE_ALLOWED_HOSTS", "")
        self.allowed_hosts = {"127.0.0.1", "localhost", "::1"} | {
            h.strip().lower() for h in extra.split(",") if h.strip()}
        self.audit = env.get("BRIDGE_CONSOLE_AUDIT", str(Path.home() / "bridge" / "console-audit.jsonl"))


class App:
    def __init__(self, config):
        self.config = config
        self.store = Store(config.db)
        self.sessions = {}
        # Wrong sign-ins and wrong Bearer headers are counted separately.
        self.fails = {"login": [], "bearer": []}
        self.lock = threading.Lock()

    def token_ok(self, candidate):
        return hmac.compare_digest(str(candidate).encode(), self.config.token.encode())

    def check_token(self, kind, candidate):
        """200, 401 or 429. The right token always passes, so nobody can lock its owner out.

        The limit therefore cannot stop guessing; the long random token does that.
        """
        if self.token_ok(candidate):
            return 200
        now = time.time()
        with self.lock:
            fails = self.fails[kind] = [t for t in self.fails[kind] if t > now - 60]
            if len(fails) >= FAILS_PER_MINUTE:
                return 429
            fails.append(now)
            return 401

    def login(self, token):
        """(status, session id or None). Failed attempts are rate limited."""
        status = self.check_token("login", token)
        if status != 200:
            return status, None
        now = time.time()
        with self.lock:
            self.sessions = {k: v for k, v in self.sessions.items() if v > now}
            sid = secrets.token_urlsafe(32)
            self.sessions[sid] = now + SESSION_SECS
            return 200, sid

    def session_ok(self, sid):
        with self.lock:
            return self.sessions.get(sid, 0) > time.time()

    def bridge(self, path, body=None):
        """Call the bridge. Returns (status, json); status 0 means unreachable."""
        headers = {"Content-Type": "application/json"}
        if body is not None or path != "/health":
            headers["Authorization"] = "Bearer " + self.config.bridge_key
        req = urllib.request.Request(
            self.config.bridge_url + path, headers=headers,
            data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(req, timeout=10) as res:
                return res.status, json.loads(res.read() or b"{}")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read() or b"{}")
            except ValueError:
                return exc.code, {"error": "bridge error"}
        except (OSError, ValueError):
            return 0, {"error": "bridge unreachable or gave a bad reply"}

    def audit(self, **entry):
        line = json.dumps(dict(entry, ts=time.time()))
        with self.lock:
            with open(self.config.audit, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")

    def actions_disabled(self):
        if self.config.read_only:
            return "console is in read-only mode"
        if not self.config.bridge_key:
            return "no bridge API key configured"
        return None

    def cancel(self, jid):
        status, reply = self.bridge(f"/jobs/{jid}/cancel",
                                    {"by": "console", "reason": "cancelled from console"})
        self.audit(action="cancel", job=jid, status=status, outcome=reply.get("outcome"))
        return status or 502, reply

    def retry(self, jid):
        job = self.store.raw_job(jid)
        if not job:
            return 404, {"error": "job not found"}
        refusal = retry_refusal(job)
        if refusal:
            self.audit(action="retry", job=jid, status=409, outcome="refused")
            return 409, {"error": refusal}
        # One key per source job: a double click or a second tab cannot run it twice.
        payload = dict(job["payload"], idempotency_key=f"console-retry:{jid}", retry_of=jid)
        status, reply = self.bridge("/jobs", {"agent": job["agent"], "kind": job["kind"],
                                              "instruction": job["instruction"], "payload": payload})
        self.audit(action="retry", job=jid, status=status, outcome=reply.get("id"))
        return status or 502, reply

    def prometheus(self):
        data = self.store.overview()
        lines = ["# TYPE bridge_jobs gauge"]
        lines += [f'bridge_jobs{{status="{s}"}} {data["counts"][s]}' for s in STATUSES]
        for name in ("queue_depth", "oldest_queued_secs", "expired_leases", "stale_parents"):
            lines += [f"# TYPE bridge_{name} gauge", f"bridge_{name} {data[name]}"]
        return "\n".join(lines) + "\n"


class Handler(BaseHTTPRequestHandler):
    server_version = "BridgeConsole/1.0"
    sys_version = ""
    timeout = 30

    @property
    def app(self):
        return self.server.app

    def log_message(self, fmt, *args):
        pass

    def reply(self, code, body, ctype="application/json", cookie=None):
        if ctype == "application/json":
            body = json.dumps(body, ensure_ascii=False)
        raw = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()
        self.wfile.write(raw)

    def host_ok(self):
        """Reject unknown Host names, which blocks DNS rebinding."""
        host = (self.headers.get("Host") or "").strip().lower()
        if host.startswith("["):
            name = host[1:].split("]")[0]
        else:
            name = host.rsplit(":", 1)[0]
        return name in self.app.config.allowed_hosts

    def session_id(self):
        try:
            jar = SimpleCookie(self.headers.get("Cookie", ""))
        except CookieError:
            return ""
        return jar["bc_session"].value if "bc_session" in jar else ""

    def authorized(self):
        """True if signed in. Otherwise the 401 or 429 reply is sent here."""
        header = self.headers.get("Authorization", "")
        if header.startswith("Bearer "):
            status = self.app.check_token("bearer", header[7:].strip())
        else:
            status = 200 if self.app.session_ok(self.session_id()) else 401
        if status != 200:
            message = "too many attempts, wait a minute" if status == 429 else "unauthorized"
            self.reply(status, {"error": message})
        return status == 200

    def cookie(self, value, age):
        secure = "; Secure" if self.app.config.secure_cookie else ""
        return f"bc_session={value}; HttpOnly; SameSite=Strict; Path=/; Max-Age={age}{secure}"

    def do_GET(self):
        if not self.host_ok():
            return self.reply(421, {"error": "host not allowed"})
        url = urlparse(self.path)
        if url.path == "/healthz":
            return self.reply(200, {"status": "ok"})
        if url.path in FILES:
            name, ctype = FILES[url.path]
            return self.reply(200, (STATIC / name).read_text(encoding="utf-8"), ctype)
        if not self.authorized():
            return
        try:
            self.get_data(url)
        except sqlite3.Error as exc:
            self.reply(503, {"error": f"queue database unavailable: {exc}"})

    def get_data(self, url):
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        store = self.app.store
        if url.path == "/metrics":
            return self.reply(200, self.app.prometheus(), "text/plain")
        if url.path == "/api/overview":
            data = store.overview()
            status, health = self.app.bridge("/health")
            data["bridge"] = {"up": status == 200, "lease": health.get("orchestrator_lease")}
            data["actions_disabled"] = self.app.actions_disabled()
            return self.reply(200, data)
        if url.path == "/api/agents":
            agents = store.agents()
            status, health = self.app.bridge("/health")
            for name, info in (health.get("agents") or {}).items():
                entry = agents.setdefault(name, {"agent": name})
                entry["configured"] = info.get("configured")
                entry["binary_found"] = info.get("binary_found")
            return self.reply(200, {"bridge_up": status == 200,
                                    "agents": [agents[k] for k in sorted(agents)]})
        if url.path == "/api/jobs":
            status = query.get("status") or None
            if status and status != "active" and status not in STATUSES:
                return self.reply(400, {"error": "unknown status"})
            try:
                limit = max(1, min(int(query.get("limit", 50)), 200))
                offset = max(0, min(int(query.get("offset", 0)), 10_000_000))
            except ValueError:
                return self.reply(400, {"error": "limit and offset must be integers"})
            return self.reply(200, store.jobs(status, query.get("agent"), query.get("q", "")[:100],
                                              limit, offset))
        if url.path == "/api/stale-parents":
            return self.reply(200, {"parents": store.stale_parents()})
        if url.path.startswith("/api/jobs/"):
            jid = unquote(url.path[len("/api/jobs/"):])
            job = store.job(jid) if JOB_ID.fullmatch(jid) else None
            return self.reply(200 if job else 404, job or {"error": "job not found"})
        return self.reply(404, {"error": "not found"})

    def do_POST(self):
        if not self.host_ok():
            return self.reply(421, {"error": "host not allowed"})
        # A custom header cannot be sent cross-site without a preflight we never grant.
        if self.headers.get("X-Bridge-Console") != "1" or \
                (self.headers.get("Content-Type") or "").split(";")[0] != "application/json":
            return self.reply(403, {"error": "missing console request headers"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 <= length <= MAX_BODY:
                raise ValueError
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self.reply(400, {"error": "body must be a small JSON object"})
        path = urlparse(self.path).path
        if path == "/api/login":
            status, sid = self.app.login(body.get("token", ""))
            if status != 200:
                message = "too many attempts, wait a minute" if status == 429 else "wrong token"
                return self.reply(status, {"error": message})
            return self.reply(200, {"ok": True}, cookie=self.cookie(sid, SESSION_SECS))
        if not self.authorized():
            return
        if path == "/api/logout":
            with self.app.lock:
                self.app.sessions.pop(self.session_id(), None)
            return self.reply(200, {"ok": True}, cookie=self.cookie("", 0))
        parts = path.split("/")
        if len(parts) == 5 and parts[1:3] == ["api", "jobs"] and parts[4] in ("cancel", "retry"):
            jid = unquote(parts[3])
            if not JOB_ID.fullmatch(jid):
                return self.reply(404, {"error": "job not found"})
            disabled = self.app.actions_disabled()
            if disabled:
                return self.reply(403, {"error": disabled})
            try:
                return self.reply(*getattr(self.app, parts[4])(jid))
            except sqlite3.Error as exc:
                return self.reply(503, {"error": f"queue database unavailable: {exc}"})
        return self.reply(404, {"error": "not found"})


class Server(ThreadingHTTPServer):
    # The default of 5 resets connections when a burst arrives at once.
    request_queue_size = 128


def make_server(config):
    server = Server((config.host, config.port), Handler)
    server.app = App(config)
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description="Agent Bridge Console")
    parser.add_argument("--check", action="store_true", help="validate configuration and exit")
    args = parser.parse_args(argv)
    config = Config()
    if len(config.token) < 24:
        print("Refusing to start: set BRIDGE_CONSOLE_TOKEN to at least 24 characters.", file=sys.stderr)
        return 1
    if not Path(config.db).is_file():
        print(f"Refusing to start: queue database not found at {config.db}", file=sys.stderr)
        return 1
    if args.check:
        print(f"ok: db={config.db} bridge={config.bridge_url} actions="
              f"{'off' if config.read_only or not config.bridge_key else 'on'}")
        return 0
    server = make_server(config)
    print(f"Bridge Console on http://{config.host}:{config.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
