#!/usr/bin/env python3
"""Muse-side client for the Agent Bridge (multi-agent bus) on the Mac Studio.

Reuses the existing custom.hermes-bridge credential: same MagicDNS host,
mounted at /agent by tailscale serve. The API key never appears here.

Usage:
  agent_bridge_client.py health
  agent_bridge_client.py task <agent> <kind> <instruction> [payload_json]
  agent_bridge_client.py job <agent> <kind> <instruction> [payload_json]   # async
  agent_bridge_client.py status <job_id>
  agent_bridge_client.py send <to> <type> <subject> <body> [--dispatch] [--kind k]
  agent_bridge_client.py inbox [agent] [status]     # default: muse unread
  agent_bridge_client.py claim|ack|done <msg_id>
  agent_bridge_client.py lease [owner]              # no owner: read lease
  agent_bridge_client.py log [limit]

Token discipline: inbox/status are plain script calls. Muse reads only
messages addressed to Muse, and only when this script surfaces them.
"""
import json
import os
import sys
import urllib.request
import uuid

sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
from dynamic_credentials import add_surrogate_to_request, read_json_response

HOST = "eshaans-mac-studio.tail8dc5d2.ts.net"
BASE = f"https://{HOST}/agent"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused, verify the endpoint")


def opener():
    proxy = os.environ["HTTPS_PROXY"].rsplit(":", 1)[0] + ":3130"
    return urllib.request.build_opener(
        NoRedirect(), urllib.request.ProxyHandler({"https": proxy}))


def call(method, path, body=None, auth=True, timeout=660):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    if data:
        req.add_header("Content-Type", "application/json")
    if auth:
        add_surrogate_to_request(req, "custom.hermes-bridge", allowed_hosts=[HOST])
    with opener().open(req, timeout=timeout) as resp:
        return read_json_response(resp)


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "health"
    if cmd == "health":
        print(json.dumps(call("GET", "/health", auth=False, timeout=30), indent=2))
    elif cmd in ("task", "job"):
        agent, kind, instruction = sys.argv[2], sys.argv[3], sys.argv[4]
        payload = json.loads(sys.argv[5]) if len(sys.argv) > 5 else {}
        body = {"id": "muse-" + uuid.uuid4().hex[:12], "agent": agent,
                "kind": kind, "instruction": instruction, "payload": payload}
        path = "/task" if cmd == "task" else "/jobs"
        print(json.dumps(call("POST", path, body, timeout=30 if cmd=="job" else 660), indent=2))
    elif cmd == "status":
        print(json.dumps(call("GET", f"/jobs/{sys.argv[2]}", timeout=30), indent=2))
    elif cmd == "send":
        to, mtype, subject, text = sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]
        rest = sys.argv[6:]
        kind = rest[rest.index("--kind") + 1] if "--kind" in rest else "instruction"
        body = {"from": "muse", "to": to, "type": mtype, "subject": subject,
                "body": text, "payload": {"kind": kind},
                "dispatch": "--dispatch" in rest}
        print(json.dumps(call("POST", "/messages", body, timeout=60), indent=2))
    elif cmd == "inbox":
        agent = sys.argv[2] if len(sys.argv) > 2 else "muse"
        status = sys.argv[3] if len(sys.argv) > 3 else "unread"
        print(json.dumps(call("GET", f"/messages?to={agent}&status={status}",
                              timeout=30), indent=2))
    elif cmd in ("claim", "ack", "done"):
        print(json.dumps(call("POST", f"/messages/{sys.argv[2]}/{cmd}",
                              {"by": "muse"}, timeout=30), indent=2))
    elif cmd == "lease":
        if len(sys.argv) > 2:
            print(json.dumps(call("POST", "/lease", {"owner": sys.argv[2]},
                                  timeout=30), indent=2))
        else:
            print(json.dumps(call("GET", "/lease", timeout=30), indent=2))
    elif cmd == "metrics":
        print(json.dumps(call("GET", "/metrics", timeout=30), indent=2))
    elif cmd == "log":
        limit = sys.argv[2] if len(sys.argv) > 2 else "20"
        print(json.dumps(call("GET", f"/log?limit={limit}", timeout=30), indent=2))
    else:
        sys.exit(f"unknown command: {cmd}")


if __name__ == "__main__":
    main()
