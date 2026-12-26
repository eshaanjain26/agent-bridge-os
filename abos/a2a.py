"""Agent2Agent (A2A 0.3 JSON-RPC subset) gateway onto bridgeq.

Loopback only, bearer token always required (abos.rbac), and jobs can only be
sent to agents listed in the config. Supports message/send, tasks/get and
tasks/cancel; no streaming or push. Not run against the A2A conformance suite.
Jobs from here are never retried automatically.
"""
import json
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from bridgeq.queue import Backpressure, Unstorable

from . import __version__, rbac

MAX_BODY = 64 * 1024
STATES = {"queued": "submitted", "leased": "working", "waiting": "working",
          "done": "completed", "dead": "failed"}


class RpcError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def card(port, agents):
    return {"protocolVersion": "0.3.0", "name": "Agent Bridge OS", "version": __version__,
            "description": "Queues work for local agents.",
            "url": "http://127.0.0.1:%d/" % port, "preferredTransport": "JSONRPC",
            "capabilities": {"streaming": False, "pushNotifications": False},
            "defaultInputModes": ["text/plain"], "defaultOutputModes": ["text/plain"],
            "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}},
            "security": [{"bearer": []}],
            "skills": [{"id": a, "name": a, "description": "Queue work for %s." % a,
                        "tags": ["agent"]} for a in agents]}


def task_view(job):
    state = "canceled" if job["reason"] == "canceled" else STATES[job["status"]]
    stamp = job["finished_at"] or job["started_at"] or job["created_at"]
    task = {"kind": "task", "id": job["id"], "contextId": job["batch_id"],
            "status": {"state": state,
                       "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stamp))}}
    if job["status"] == "done":
        result = job["result"]
        text = result if isinstance(result, str) else json.dumps(result)
        task["artifacts"] = [{"artifactId": job["id"] + "-result",
                              "parts": [{"kind": "text", "text": text}]}]
    return task


def _owned(queue, job_id, user, role):
    """Only jobs that came through this gateway, and your own unless admin."""
    job = queue.get(str(job_id))
    key = (job or {}).get("idem_key") or ""
    mine = key.startswith("a2a:%s:" % user) or (role == "admin" and key.startswith("a2a:"))
    if not mine:
        raise RpcError(-32001, "Task not found")
    return job


def dispatch(queue, agents, user, role, method, params):
    need = {"message/send": "submit", "tasks/cancel": "submit", "tasks/get": "read"}.get(method)
    if not need:
        raise RpcError(-32601, "Method not found")
    if not rbac.allows(role, need):
        raise RpcError(-32004, "Your role does not allow this")
    if method == "message/send":
        message = params.get("message")
        if not isinstance(message, dict):
            raise RpcError(-32602, "message is required")
        text = "\n".join(p["text"] for p in message.get("parts") or []
                         if isinstance(p, dict) and p.get("kind") == "text"
                         and isinstance(p.get("text"), str)).strip()
        agent = (message.get("metadata") or {}).get("agent") or (agents[0] if agents else None)
        if not text:
            raise RpcError(-32602, "message needs a text part")
        if agent not in agents:
            raise RpcError(-32602, "That agent is not open to A2A")
        try:
            job_id = queue.submit({
                "agent": agent, "title": text[:200], "payload": {"body": text, "from": user},
                "retry_safe": False,
                "idempotency_key": "a2a:%s:%s" % (user, message.get("messageId") or uuid.uuid4().hex)})
        except Backpressure as error:
            raise RpcError(-32000, str(error))
        except Unstorable as error:
            raise RpcError(-32602, str(error))
        return task_view(queue.get(job_id))
    job = _owned(queue, params.get("id"), user, role)
    if method == "tasks/cancel":
        if not queue.cancel(job["id"]):
            raise RpcError(-32002, "Task cannot be canceled")
        job = queue.get(job["id"])
    return task_view(job)


class Handler(BaseHTTPRequestHandler):
    server_version, sys_version, timeout = "AgentBridgeOS", "", 30

    def log_message(self, *args):
        pass

    def _send(self, status, payload):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _host_ok(self):
        port = self.server.server_address[1]
        return self.headers.get("Host") in ("127.0.0.1:%d" % port, "localhost:%d" % port)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "Host not allowed."})
        if self.path != "/.well-known/agent-card.json":
            return self._send(404, {"error": "Not found."})
        self._send(200, card(self.server.server_address[1], self.server.agents))

    def do_POST(self):
        if not self._host_ok() or self.headers.get("Origin"):
            return self._send(403, {"error": "Not allowed."})
        who = self.server.users.authenticate(self.headers.get("Authorization"))
        if not who:
            return self._send(401, {"error": "A valid bearer token is required."})
        refused = rbac.refusal(who, self.server.users.agent_of(who[0]))
        if refused:
            return self._send(403, {"error": refused})
        ident = None
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 < length <= MAX_BODY:
                raise RpcError(-32600, "Bad request size")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict) or not isinstance(body.get("params", {}), dict):
                raise RpcError(-32600, "Invalid request")
            ident = body.get("id")
            result = dispatch(self.server.queue, self.server.agents, who[0], who[1],
                              body.get("method"), body.get("params", {}))
            reply = {"jsonrpc": "2.0", "id": ident, "result": result}
        except RpcError as error:
            reply = {"jsonrpc": "2.0", "id": ident,
                     "error": {"code": error.code, "message": str(error)}}
        except ValueError:
            reply = {"jsonrpc": "2.0", "id": ident,
                     "error": {"code": -32700, "message": "Parse error"}}
        except Exception as error:
            reply = {"jsonrpc": "2.0", "id": ident, "error": {
                "code": -32603, "message": "Internal error (%s)" % type(error).__name__}}
        self._send(200, reply)


def make_server(queue, users, agents, port=8771):
    if not users.enabled():
        raise ValueError("add a user first: python3 -m abos users add <name> admin")
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.queue, server.users, server.agents = queue, users, list(agents)
    return server
