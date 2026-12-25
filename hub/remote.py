"""Run one "remote" agent on this machine for a hub somewhere else.

  export ABOS_TOKEN=...
  python3 -m hub.remote --url https://hub.example --agent laptop-claude --preset claude-code

The hub builds the prompt and decides about retries; this only runs it. API keys
for this worker come from environment variables on this machine.
"""
import argparse
import json
import os
import signal
import socket
import sys
import threading
import time
import urllib.error
import urllib.request

from . import adapters
from .config import PRESETS, resolve

POLL_S = 2
BEAT_S = 10
SUBMIT_FOR_S = 600      # keep trying to deliver a finished answer this long


class Client:
    def __init__(self, url, token):
        self.url, self.token = url.rstrip("/"), token

    def call(self, action, body):
        headers = {"Content-Type": "application/json", "X-ABOS": "1"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        request = urllib.request.Request(self.url + "/api/hub/worker/" + action,
                                         data=json.dumps(body).encode(), headers=headers)
        with urllib.request.urlopen(request, timeout=20) as reply:
            return json.loads(reply.read())


def work_one(client, name, agent, stop):
    """Claim and run one job. False when there was nothing to do."""
    job = client.call("claim", {"agent": name, "worker": socket.gethostname()})["job"]
    if not job:
        return False
    ident = {"id": job["id"], "lease_token": job["lease_token"]}
    lost, done = threading.Event(), threading.Event()
    steps, text = [], [""]

    def beat():
        while not done.wait(BEAT_S):
            batch = steps[:50]
            try:
                if not client.call("heartbeat", dict(ident, steps=batch, text=text[0][-4000:]))["ok"]:
                    lost.set()
                    return
                del steps[:len(batch)]
            except (OSError, ValueError, KeyError):
                pass        # hub unreachable: keep working, try again

    thread = threading.Thread(target=beat, daemon=True)
    thread.start()
    result = dict(ident, attempt=job["attempt"])
    try:
        key = os.environ.get(agent["key_env"], "") if agent["key_env"] else ""
        reply = adapters.run(
            agent, job["messages"], key, time.monotonic() + job["timeout_s"],
            lambda: lost.is_set() or stop.is_set(), lambda value: text.__setitem__(0, value),
            on_event=lambda *step: steps.append([str(s)[:2000] for s in step]))
        result.update(text=reply.text, input_tokens=reply.input_tokens,
                      output_tokens=reply.output_tokens, usage_source=reply.source)
    except adapters.AgentError as error:
        result["error"] = {"kind": error.kind, "detail": error.detail,
                           "retry_after": error.retry_after}
    finally:
        done.set()
        thread.join(5)
    if steps:
        try:
            client.call("heartbeat", dict(ident, steps=steps[:50]))
        except (OSError, ValueError):
            pass
    end, wait = time.monotonic() + SUBMIT_FOR_S, 1
    while not lost.is_set():
        try:
            client.call("finish", result)
            break
        except urllib.error.HTTPError as error:
            if error.code < 500:
                print("hub refused the result: HTTP %d" % error.code, flush=True)
                break
        except (OSError, ValueError):
            pass
        if time.monotonic() > end or stop.wait(wait):
            print("could not deliver the result; the hub will retry the job", flush=True)
            break
        wait = min(wait * 2, 30)
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python3 -m hub.remote")
    parser.add_argument("--url", required=True)
    parser.add_argument("--agent", required=True, help="name of a remote agent on the hub")
    parser.add_argument("--preset", choices=[p for p in PRESETS if p != "remote"])
    parser.add_argument("--model")
    parser.add_argument("--config", help="JSON settings for this agent, instead of --preset")
    args = parser.parse_args(argv)
    if args.config:
        with open(args.config, encoding="utf-8") as handle:
            entry = json.load(handle)
    else:
        entry = {"preset": args.preset}
    if args.model:
        entry["model"] = args.model
    agent = resolve(args.agent, entry)
    if agent["type"] == "remote":
        parser.error("give --preset or --config saying what to run here")
    client = Client(args.url, os.environ.get("ABOS_TOKEN", ""))
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    print("worker for %s polling %s" % (args.agent, client.url), flush=True)
    wait = POLL_S
    while not stop.is_set():
        try:
            busy = work_one(client, args.agent, agent, stop)
            wait = POLL_S
        except urllib.error.HTTPError as error:
            if error.code in (400, 401, 403):
                print("hub refused this worker: HTTP %d" % error.code, file=sys.stderr)
                return 1
            busy, wait = False, min(wait * 2, 60)
        except (OSError, ValueError, KeyError):
            print("hub unreachable; retrying in %ds" % wait, flush=True)
            busy, wait = False, min(wait * 2, 60)
        if not busy:
            stop.wait(wait)
    return 0


if __name__ == "__main__":
    sys.exit(main())
