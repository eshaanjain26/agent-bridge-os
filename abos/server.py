"""HTTP server. Binds to loopback only, unless a token is set.

ABOS_TOKEN          require "Authorization: Bearer <token>" on every /api/ call
ABOS_ALLOWED_HOSTS  extra Host names to accept (behind a proxy or tunnel); needs a token
ABOS_BIND           listen address, default 127.0.0.1; anything else needs a token
"""
import hmac
import json
import os
import re
import signal
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from hub import api as hub_api
from hub import config as hub_config
from hub.engine import Engine, HubError

from . import command, providers, rbac, validate, vault as context_pool, views
from .ledger import Conflict, Ledger, LedgerError
from .needs import Full, Needs, Refused, Unknown
from .needs_api import Forbidden, Inbox, NotWired
from .store import ROOT, Store
from .tasks import TaskError, Tasks

STATIC = os.path.join(ROOT, "static")
DIAGRAMS = os.path.join(ROOT, "docs", "diagrams")
PAGES = ("/", "/setup", "/mesh", "/dashboard", "/diagrams", "/context", "/command",
         "/chat", "/queue", "/team", "/activity", "/monitor", "/audit", "/needs")
# Static files are an explicit allow list, so a request path is never turned into a file path.
FILES = {"/style.css": ("style.css", "text/css"), "/favicon.svg": ("favicon.svg", "image/svg+xml")}
FILES.update({"/js/%s.js" % name: ("js/%s.js" % name, "text/javascript")
              for name in ("app", "core", "charts", "overview", "setup", "mesh",
                           "dashboard", "diagrams", "context", "command", "chat", "queue",
                           "team", "activity", "trail", "monitor", "audit", "needs", "merge")})
MAX_BODY = 64 * 1024
SECURITY_HEADERS = (
    ("Cache-Control", "no-store"),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "no-referrer"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
    ("Permissions-Policy", "camera=(), microphone=(self), geolocation=()"),
    ("Content-Security-Policy", "default-src 'self'; object-src 'none'; base-uri 'none'; "
                                "form-action 'self'; frame-ancestors 'none'"),
)


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _agent(agent_id):
    if not validate.is_agent(agent_id):
        raise ApiError(404, "Unknown agent.")
    return agent_id


def update_agent(store, agent_id, body):
    with store.lock:
        config = store.config()
        cfg = config["agents"][_agent(agent_id)]
        if "enabled" in body:
            if not isinstance(body["enabled"], bool):
                raise ApiError(400, "enabled must be true or false.")
            cfg["enabled"] = body["enabled"]
        if "model" in body:
            cfg["model"] = hub_api.storable(str(body["model"]))[:validate.MAX_MODEL]
        if "fallbacks" in body:
            problem = validate.chain_problem(body["fallbacks"], agent_id)
            if problem:
                raise ApiError(400, problem)
            cfg["fallbacks"] = body["fallbacks"]
        if "limits" in body:
            if not isinstance(body["limits"], dict):
                raise ApiError(400, "limits must be an object.")
            for name, value in body["limits"].items():
                problem = validate.limit_problem(name, value)
                if problem:
                    raise ApiError(400, problem)
                cfg["limits"][name] = value
        store.save_config(config)
        store.audit("agent.updated", agent=agent_id, fields=sorted(body))
        return cfg


def key_action(store, agent_id, action, body):
    """set, rotate, validate, delete. The network check runs outside the store lock."""
    _agent(agent_id)
    old = store.secrets().get(agent_id)
    if action == "delete":
        store.set_secret(agent_id, None)
        store.audit("key.deleted", agent=agent_id)
        return {"saved": False, "deleted": True}
    if action == "validate":
        if not old:
            raise ApiError(400, "No key stored.")
        status, detail, limits = providers.live_check(agent_id, old["key"])
        store.audit("key.validated", agent=agent_id, result=status)
        return {"check": status, "detail": detail, "ratelimits": limits}
    key = body.get("key")
    key = key.strip() if isinstance(key, str) else key
    problem = providers.check_format(key)
    if problem:
        raise ApiError(400, problem)
    force = body.get("force") is True
    if action == "rotate":
        if not old:
            raise ApiError(400, "No key to rotate. Save one first.")
        # test before replace: only a passing live check swaps the key, unless forced
        status, detail, limits = providers.live_check(agent_id, key)
        if status != "valid" and not force:
            store.audit("key.rotate_refused", agent=agent_id, result=status)
            return {"saved": False, "check": status, "detail": detail + " Old key kept."}
    else:
        if old:
            raise ApiError(409, "A key is already stored. Use rotate.")
        if body.get("live") is True:
            status, detail, limits = providers.live_check(agent_id, key)
            if status == "invalid" and not force:
                return {"saved": False, "check": status, "detail": detail}
        else:
            status, detail, limits = "untested", "Format check only.", {}
    with store.lock:
        current = store.secrets().get(agent_id)
        if current != old:
            raise ApiError(409, "The stored key changed during the check. Try again.")
        store.set_secret(agent_id, key)
        store.audit("key.rotated" if old else "key.saved", agent=agent_id,
                    result=status, forced=force and status != "valid")
    return {"saved": True, "check": status, "detail": detail,
            "masked": providers.mask(key), "ratelimits": limits}


def vault_get(vault, tasks_data, path, query):
    """Read routes under /api/vault/."""
    args = {k: v[0] for k, v in parse_qs(query).items()}
    vault.sync(tasks_data)
    if path == "/api/vault/graph":
        return vault.graph()
    if path == "/api/vault/search":
        try:
            depth, limit = int(args.get("depth", 1)), int(args.get("limit", 20))
        except ValueError:
            raise ApiError(400, "depth and limit must be whole numbers.")
        return vault.search(args.get("q", ""), args.get("tag", ""), args.get("type", ""),
                            args.get("near", ""), depth, limit)
    match = re.match(r"^/api/vault/(note|pack)/([^/]+)$", path)
    if match:
        kind, note_id = match.group(1), unquote(match.group(2))
        note = vault.get(note_id)
        if not note:
            raise ApiError(404, "Unknown note.")
        if kind == "pack":
            return vault.pack(note_id, args.get("budget", context_pool.DEFAULT_BUDGET))
        return {k: note[k] for k in ("id", "type", "title", "tags", "sources", "links", "path",
                                     "body", "updated")}
    raise ApiError(404, "Not found.")


def diagrams():
    result = []
    for name in sorted(os.listdir(DIAGRAMS)):
        if name.endswith(".mmd"):
            with open(os.path.join(DIAGRAMS, name), encoding="utf-8") as handle:
                title = name[:-4].split("-", 1)[1].replace("-", " ").capitalize()
                result.append({"title": title, "source": handle.read()})
    return result


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # The default backlog of 5 drops connections when many agents poll at once.
    request_queue_size = 128


class Handler(BaseHTTPRequestHandler):
    server_version = "AgentBridgeOS"
    sys_version = ""  # do not advertise the Python version
    timeout = 30

    def log_message(self, *args):
        pass  # the audit log is the record; request lines are not needed

    def _send(self, status, payload, content_type="application/json"):
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def end_headers(self):
        # Hooked here so library error replies (such as 501) carry the headers too.
        for name, value in SECURITY_HEADERS:
            self.send_header(name, value)
        super().end_headers()

    def _check_host(self):
        port = self.server.server_address[1]
        local = ("127.0.0.1:%d" % port, "localhost:%d" % port)
        extra = self.server.allowed_hosts
        if self.headers.get("Host") not in local + extra:
            raise ApiError(403, "Host not allowed.")
        origin = self.headers.get("Origin")
        if origin and origin not in ["http://" + host for host in local + extra] + \
                ["https://" + host for host in extra]:
            raise ApiError(403, "Origin not allowed.")

    def _handle(self, method):
        try:
            self._check_host()
            path = self.path.split("?", 1)[0]
            self._check_access(path)
            method(path)
        except NotWired as error:
            self._send(501, {"error": str(error), "wired": False})
        except Forbidden as error:
            self._send(403, {"error": str(error)})
        except Unknown as error:
            self._send(404, {"error": str(error)})
        except (Conflict, Refused) as error:
            self._send(409, {"error": str(error)})
        except Full as error:
            self._send(429, {"error": str(error)})
        except LedgerError as error:
            self._send(400, {"error": str(error)})
        except ApiError as error:
            self._send(error.status, {"error": str(error)})
        except command.CommandError as error:
            self._send(400, {"error": str(error)})
        except context_pool.VaultError as error:
            self._send(400, {"error": str(error)})
        except TaskError as error:
            self._send(409, {"error": str(error)})
        except hub_api.Blocked as error:
            self._send(409, {"error": str(error)})
        except hub_api.NotFound as error:
            self._send(404, {"error": str(error)})
        except HubError as error:
            self._send(400, {"error": str(error)})
        except Exception as error:
            self._send(500, {"error": "Internal error (%s)." % type(error).__name__})

    def _check_access(self, path):
        """Pages and static files stay open. The API needs a token once users exist or
        ABOS_TOKEN is set; ABOS_TOKEN is the owner's token and acts as an admin."""
        self.actor, self.role = "", "admin"
        self.agent = None               # set for workers only
        users = self.server.users
        if not path.startswith("/api/") or not (users.enabled() or self.server.token):
            return
        header = self.headers.get("Authorization") or ""
        if self.server.token and hmac.compare_digest(
                header.encode("utf-8", "replace"), ("Bearer " + self.server.token).encode()):
            self.actor = "owner"
            return
        who = users.authenticate(header)
        if not who:
            raise ApiError(401, "A valid access token is required.")
        refused = rbac.refusal(who, users.agent_of(who[0]))
        if refused:
            raise ApiError(403, refused)
        if not rbac.allows(who[1], rbac.permission_for(self.command, path)):
            raise ApiError(403, "Your role does not allow this.")
        self.actor, self.role = who
        if self.role == "worker":
            self.agent = users.agent_of(self.actor)

    def _only_as(self, agent):
        """A worker's token cannot act for any other agent."""
        if self.agent is not None and agent != self.agent:
            raise ApiError(403, "This token may only act as agent %s." % self.agent)

    def _only_as_holder(self, task_id):
        task = self.server.store.tasks().get(task_id)
        if task:                        # an unknown id is refused further on
            self._only_as(task["agent"])

    def _is_agent_name(self, name):
        """Whether any agent goes by this name: on the board, in the hub or on a worker token."""
        users = self.server.users
        names = set(self.server.store.config()["agents"]) | set(self.server.hub.config.agents())
        names |= {users.agent_of(user) for user, role in users.list().items() if role == "worker"}
        return name.casefold() in {agent.casefold() for agent in names}

    def _viewer(self):
        """The name hub data is limited to, or None for people who see everything."""
        return self.actor if self.role == "member" else None

    def do_GET(self):
        self._handle(self._get)

    def _save_hub_key(self, name, body):
        """Store or clear (empty) one hub agent's API key. It is never sent back."""
        agent = self.server.hub.config.agents().get(name)
        if not agent:
            raise ApiError(404, "Unknown agent.")
        if not hub_config.takes_key(agent["preset"]):
            raise ApiError(400, "This kind of agent does not take a saved key.")
        key = body.get("key")
        if not isinstance(key, str):
            raise ApiError(400, "key must be text.")
        key = key.strip()
        if key and not re.fullmatch(r"[\x21-\x7e]{8,500}", key):
            raise ApiError(400, "That does not look like an API key.")
        self.server.store.set_secret(hub_config.secret_id(name, agent["preset"]), key or None)
        self.server.store.audit("hub.key", by=self.actor or "local", ref=name,
                                change="saved" if key else "removed")
        self.server.hub.wake.set()
        return self._send(200, {"name": name, "key_set": bool(self.server.hub.key(agent))})

    def do_POST(self):
        self._handle(self._post)

    def _get(self, path):
        store, tasks = self.server.store, self.server.tasks
        if path in PAGES or path in FILES:
            name, kind = FILES.get(path, ("index.html", "text/html"))
            with open(os.path.join(STATIC, name), "rb") as handle:
                return self._send(200, handle.read(), kind)
        if path == "/api/me":
            return self._send(200, {"name": self.actor, "role": self.role,
                                    "sign_in": bool(self.actor)})
        if path == "/api/audit/trail":
            rows = store.audit_rows()
            return self._send(200, {"intact": store.audit_intact(), "total": len(rows),
                                    "rows": rows[-2000:][::-1]})
        if path.startswith(hub_api.PREFIX):
            return self._send(200, hub_api.get(self.server.hub, path, urlsplit(self.path).query,
                                               self._viewer()))
        tasks.sweep()
        if path == "/api/needs" or path.startswith("/api/needs/") or path == "/api/ledger":
            return self._send(200, self.server.inbox.get(path, urlsplit(self.path).query,
                                                         self.actor, self.role))
        if path == "/api/health":
            full = views.health(store)
            if self.role == "member":       # the shared board is not theirs to see
                full = {k: full[k] for k in ("status", "version")}
            return self._send(200, full)
        if path == "/api/agents":
            return self._send(200, views.agents(store))
        if path == "/api/tasks":
            rows = sorted(store.tasks().values(), key=lambda t: -t["created"])
            return self._send(200, [_public(t) for t in rows[:200]])
        match = re.match(r"^/api/tasks/([\w-]+)$", path)
        if match:
            task = store.tasks().get(match.group(1))
            if not task:
                raise ApiError(404, "Unknown task.")
            return self._send(200, _public(task))
        if path == "/api/metrics":
            return self._send(200, views.metrics(store))
        if path == "/api/mesh":
            return self._send(200, views.mesh(store))
        if path == "/api/audit":
            return self._send(200, {"intact": store.audit_intact(),
                                    "rows": store.audit_rows()[-100:][::-1]})
        if path == "/api/orchestrator":
            after = parse_qs(urlsplit(self.path).query).get("after", ["0"])[0]
            if not after.isdigit():
                raise ApiError(400, "after must be a whole number.")
            return self._send(200, command.notices(store, int(after)))
        if path == "/api/config":
            return self._send(200, store.config())
        if path == "/api/diagrams":
            return self._send(200, diagrams())
        if path == "/api/external":
            return self._send(200, views.external(store))
        if path.startswith("/api/vault/"):
            query = urlsplit(self.path).query
            return self._send(200, vault_get(self.server.vault, store.tasks(), path, query))
        raise ApiError(404, "Not found.")

    def _body(self, limit=MAX_BODY):
        if self.headers.get("X-ABOS") != "1":
            raise ApiError(403, "Missing X-ABOS: 1 header.")
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            raise ApiError(415, "Send application/json.")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ApiError(400, "Bad Content-Length.")
        if not 0 <= length <= limit:
            raise ApiError(413, "Body too large.")
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            raise ApiError(400, "Body is not valid JSON.")
        if not isinstance(body, dict):
            raise ApiError(400, "Body must be an object.")
        return body

    def _post(self, path):
        if path.startswith(hub_api.PREFIX):
            body = self._body(hub_api.MAX_BODY)
            saving = re.match(r"^/api/hub/agents/([a-z0-9-]+)/key$", path)
            if saving:
                return self._save_hub_key(saving.group(1), body)
            removed = re.match(r"^/api/hub/agents/([a-z0-9-]+)/delete$", path)
            old = removed and self.server.hub.config.agents().get(removed.group(1))
            if path.endswith(("/requeue", "/requeue-dead")):
                # a revived job must not inherit approvals from the run that ended
                self.server.inbox.void_ended()
            worker = re.match(r"^/api/hub/worker/(claim|heartbeat|finish)$", path)
            if worker and worker.group(1) == "claim":
                self._only_as(body.get("agent"))
            elif worker:
                # read as hub.api reads it, so the job checked here is the job acted on
                job = self.server.hub.queue.get(hub_api.storable(str(body.get("id"))))
                if job:
                    self._only_as(job["agent"])
            elif path == hub_api.PREFIX + "trace":
                events = body.get("events", [body])
                for event in events if isinstance(events, list) else []:
                    if isinstance(event, dict):
                        self._only_as(event.get("agent"))
                        # a member reports their own work, never under another agent's name
                        if self.role == "member" and event.get("agent") != self.actor:
                            raise ApiError(403, "This token may only report as %s." % self.actor)
                        if self.role == "member" and self._is_agent_name(self.actor):
                            raise ApiError(403, "This token may only report as %s, which is also "
                                           "an agent's name. Ask an admin to rename this user."
                                           % self.actor)
            status, reply = hub_api.post(self.server.hub, path, body, self.actor, self._viewer())
            if old:
                self.server.store.set_secret(hub_config.secret_id(old["name"], old["preset"]), None)
            route = path[len(hub_api.PREFIX):]
            if route != "trace" and not route.startswith("worker/"):
                # who did what; never the prompt, answer or a key
                self.server.store.audit("hub." + route.split("/")[0], by=self.actor or "local",
                                        route=route, fields=sorted(body),
                                        ref=str(reply.get("id") or "")[:40])
            return self._send(status, reply)
        body = self._body()
        store, tasks = self.server.store, self.server.tasks
        if path == "/api/needs" or path.startswith("/api/needs/") or path == "/api/ledger":
            if path == "/api/needs" or path.endswith("/authorize"):
                self._only_as(body.get("agent"))
            elif path == "/api/ledger" and body.get("agent"):
                self._only_as(body.get("agent"))
            status, reply = self.server.inbox.post(path, body, self.actor, self.agent)
            return self._send(status, reply)
        match = re.match(r"^/api/agents/(\w+)$", path)
        if match:
            return self._send(200, update_agent(store, match.group(1), body))
        match = re.match(r"^/api/agents/(\w+)/key(?:/(rotate|validate|delete))?$", path)
        if match:
            return self._send(200, key_action(store, match.group(1), match.group(2) or "set", body))
        if path == "/api/tasks":
            task, created = tasks.create_once(
                body.get("idempotency_key"), getattr(self, "actor", ""), body.get("title"),
                body.get("agent"), body.get("fallbacks"), body.get("lease_seconds"),
                body.get("max_attempts"), brief=body.get("brief", ""),
                retry_safe=body.get("retry_safe", True))
            return self._send(201 if created else 200, _public(task))
        if path == "/api/command":
            return self._send(200, command.run(store, tasks, self.server.vault.clean, body,
                                               getattr(self, "actor", "")))
        if path == "/api/claim":
            # the only response that carries a lease id
            self._only_as(body.get("agent"))
            task = tasks.claim(body.get("agent"))
            reply = {"task": task}
            if task:
                # a claim must succeed even if the vault cannot be read
                try:
                    reply["context"] = self.server.vault.pack(task["id"])
                except Exception as error:
                    reply["context_error"] = type(error).__name__
            return self._send(200, reply)
        match = re.match(r"^/api/tasks/([\w-]+)/(heartbeat|complete|fail|retry)$", path)
        if match:
            task_id, action = match.groups()
            lease = body.get("lease_id")
            self._only_as_holder(task_id)
            if action == "retry":
                self.server.inbox.void_ended()
                task = tasks.retry(task_id)
            elif action == "heartbeat":
                task = tasks.heartbeat(task_id, lease)
            elif action == "complete":
                task = tasks.complete(task_id, lease, body.get("usage"), body.get("model"))
            else:
                task = tasks.fail(task_id, lease, body.get("error", ""))
            return self._send(200, _public(task))
        match = re.match(r"^/api/tasks/([\w-]+)/checkpoint$", path)
        if match:
            # saving progress also renews the lease, and needs the current one
            self._only_as_holder(match.group(1))
            task = tasks.heartbeat(match.group(1), body.get("lease_id"))
            return self._send(200, self.server.vault.checkpoint(
                task["id"], task["agent"], body.get("summary"), body.get("next", "")))
        if path == "/api/vault/notes":
            made = self.server.vault.add(
                body.get("type"), body.get("title"), body.get("body", ""), body.get("tags"),
                body.get("links"), body.get("sources"), body.get("id"))
            store.audit("vault.note", note=made["id"])
            return self._send(201, made)
        if path == "/api/demo":
            return self._send(200, _public(tasks.demo()))
        if path == "/api/demo/clear":
            tasks.clear_demo()
            return self._send(200, {"ok": True})
        if path == "/api/settings":
            folder = str(body.get("bridge_jobs_dir", "")).strip()
            if folder:
                folder = os.path.abspath(os.path.expanduser(folder))
                if not os.path.isdir(folder):
                    raise ApiError(400, "That folder does not exist.")
            with store.lock:
                config = store.config()
                config["bridge_jobs_dir"] = folder
                store.save_config(config)
                store.audit("settings.updated")
            return self._send(200, {"bridge_jobs_dir": folder})
        raise ApiError(404, "Not found.")


def _public(task):
    """Lease ids act as capabilities, so read endpoints omit them."""
    copy = dict(task)
    if copy.get("lease"):
        copy["lease"] = {k: v for k, v in copy["lease"].items() if k != "id"}
    return copy


def access_settings(data_dir=None):
    """(bind address, token, extra host names), refusing open access without a sign-in."""
    bind = os.environ.get("ABOS_BIND") or "127.0.0.1"
    token = os.environ.get("ABOS_TOKEN", "")
    hosts = tuple(h.strip() for h in os.environ.get("ABOS_ALLOWED_HOSTS", "").split(",") if h.strip())
    if token and len(token) < 16:
        raise SystemExit("ABOS_TOKEN must be at least 16 characters.")
    local = bind in ("127.0.0.1", "localhost")
    if not token and (hosts or not local) and not (data_dir and rbac.Users(data_dir).list()):
        raise SystemExit("Add a user or set ABOS_TOKEN before opening the server beyond this machine.")
    return bind, token, hosts


def make_server(port, data_dir=None):
    store = Store(data_dir)
    bind, token, hosts = access_settings(store.dir)
    server = Server((bind, port), Handler)
    server.token, server.allowed_hosts = token, hosts
    server.store = store
    server.users = rbac.Users(server.store.dir)
    server.tasks = Tasks(server.store)
    server.vault = context_pool.for_store(server.store)

    def mirror(tasks):
        try:
            server.vault.sync(tasks)
        except Exception as error:  # task state is already saved; never fail it over a note
            print("vault sync failed:", type(error).__name__, flush=True)

    server.store.on_tasks = mirror
    mirror(server.store.tasks())
    known = context_pool.known_keys(server.store)
    server.hub = Engine(server.store.dir,
                        lambda name: server.store.secrets().get(name, {}).get("key", ""),
                        lambda text: context_pool.redact(text, known()))
    ledger = Ledger(os.path.join(store.dir, "needs.db"),
                    lambda text: context_pool.redact(text, known() + [token]))
    server.inbox = Inbox(Needs(ledger, store.audit), server.hub, server.tasks)
    return server


def serve(port, data_dir=None):
    server = make_server(port, data_dir)

    def sweeper():
        while True:
            time.sleep(2)
            try:
                server.tasks.sweep()
            except Exception as error:  # keep failover running; report the class only
                print("sweep failed:", type(error).__name__, flush=True)

    threading.Thread(target=sweeper, daemon=True).start()
    server.hub.start()

    def stop(*_):
        raise KeyboardInterrupt

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, stop)
    print("Agent Bridge OS on http://127.0.0.1:%d" % port, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.hub.shutdown()       # hand running jobs back to the queue
        server.server_close()
