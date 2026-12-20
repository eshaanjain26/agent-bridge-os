"""Model Context Protocol server over stdio: newline delimited JSON-RPC.

A subset (initialize, ping, tools/list, tools/call). The client is a local
process started by you, so it has your rights; no token is checked here.
"""
import json
import sys

from bridgeq.queue import Backpressure

from . import __version__, hardware, models

VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")


def _schema(required=(), **properties):
    return {"type": "object", "properties": {k: {"type": v} for k, v in properties.items()},
            "required": list(required)}


TOOLS = {
    "submit_job": ("Queue a job for an agent. retry_safe defaults to false.",
                   _schema(("agent", "title"), agent="string", title="string", payload="object",
                           retry_safe="boolean")),
    "get_job": ("Status and result of a job.", _schema(("id",), id="string")),
    "cancel_job": ("Cancel a job that has not finished.", _schema(("id",), id="string")),
    "queue_status": ("Queue depth, latency and dead letters.", _schema()),
    "hardware": ("RAM, CPU, GPU, disk and OS of this machine.", _schema()),
    "model_plan": ("Which local models fit this machine (estimates).", _schema()),
}


def call_tool(queue, name, args):
    if name == "submit_job":
        for field in ("agent", "title"):
            if not isinstance(args.get(field), str) or not args[field].strip():
                raise ValueError("%s is required" % field)
        return {"id": queue.submit({"agent": args["agent"], "title": args["title"],
                                    "payload": args.get("payload") or {},
                                    "retry_safe": args.get("retry_safe") is True})}
    if name in ("get_job", "cancel_job"):
        if name == "cancel_job":
            return {"canceled": queue.cancel(str(args.get("id")))}
        job = queue.get(str(args.get("id")))
        if not job:
            raise ValueError("unknown job")
        return {k: job[k] for k in ("id", "agent", "title", "status", "result", "reason",
                                    "progress")}
    if name == "queue_status":
        return queue.metrics()
    if name == "hardware":
        return hardware.detect()
    found, source = models.available_models()
    return dict(models.plan(hardware.detect(), found), models_from=source)


def handle(queue, message):
    """One request in, one reply out. None for notifications."""
    if not isinstance(message, dict):
        return _error(None, -32600, "Invalid request")
    ident, method = message.get("id"), message.get("method")
    params = message.get("params") or {}
    if "id" not in message:
        return None
    if method == "initialize":
        asked = params.get("protocolVersion")
        result = {"protocolVersion": asked if asked in VERSIONS else VERSIONS[0],
                  "capabilities": {"tools": {}},
                  "serverInfo": {"name": "agent-bridge-os", "version": __version__}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [{"name": n, "description": d, "inputSchema": s}
                            for n, (d, s) in TOOLS.items()]}
    elif method == "tools/call":
        name = params.get("name")
        if name not in TOOLS:
            return _error(ident, -32602, "Unknown tool")
        try:
            value, failed = call_tool(queue, name, params.get("arguments") or {}), False
        except (ValueError, TypeError, Backpressure, models.NotEnoughMemory) as error:
            value, failed = str(error), True
        text = value if isinstance(value, str) else json.dumps(value)
        result = {"content": [{"type": "text", "text": text}], "isError": failed}
    else:
        return _error(ident, -32601, "Method not found")
    return {"jsonrpc": "2.0", "id": ident, "result": result}


def _error(ident, code, message):
    return {"jsonrpc": "2.0", "id": ident, "error": {"code": code, "message": message}}


def serve(queue, stdin=None, stdout=None):
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    for line in stdin:
        if not line.strip():
            continue
        try:
            reply = handle(queue, json.loads(line))
        except ValueError:
            reply = _error(None, -32700, "Parse error")
        except Exception as error:     # one bad call must not end the session
            reply = _error(None, -32603, "Internal error (%s)" % type(error).__name__)
        if reply is not None:
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()
