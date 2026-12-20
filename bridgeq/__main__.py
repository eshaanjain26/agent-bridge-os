"""CLI: python3 -m bridgeq {submit,run,status,show,requeue,dashboard}"""
import argparse
import json
import signal
import sys
import threading
from pathlib import Path

from . import context, dashboard, worker
from .queue import Backpressure, Queue, chunk

ROOT = Path(__file__).resolve().parent.parent
# Only these task kinds are rerun automatically. Anything else (sends, posts,
# unknown kinds) goes to the dead-letter queue on failure for a human to check.
SAFE_KINDS = {"dev", "research", "draft", "review", "analysis"}


def load_config(path):
    return json.loads(Path(path).read_text(encoding="utf-8")) if path else {}


def from_message(message):
    """Turn an agentbus message file (dict) into a job spec."""
    payload = message.get("payload") or {}
    return {"agent": message["to"], "title": message.get("subject") or "",
            "payload": {"body": message.get("body"), "data": payload,
                        "from": message.get("from"), "message_id": message["id"]},
            "idempotency_key": "msg:" + message["id"],
            "retry_safe": payload.get("kind") in SAFE_KINDS}


def expand(entries, config):
    """Apply "chunk" and "context_pack" shorthands from a batch file."""
    specs = []
    for entry in entries:
        spec = dict(entry)
        pack = spec.pop("context_pack", None)
        if pack:
            vault = config.get("vault")
            if not vault:
                raise ValueError("context_pack needs a vault in the config")
            built = context.build_pack(vault, pack["notes"], pack.get("query", ""),
                                       pack.get("max_tokens", 1500))
            if built["missing"]:
                raise ValueError("notes not found: %s" % ", ".join(built["missing"]))
            spec["context"] = built["text"]
        split = spec.pop("chunk", None)
        specs += chunk(spec, **split) if split else [spec]
    return specs


def main(argv=None):
    p = argparse.ArgumentParser(prog="bridgeq")
    p.add_argument("--db", default=str(ROOT / "data" / "bridgeq.db"))
    p.add_argument("--config", help="JSON file with agents, limits, vault")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("submit", help="submit a JSON list of jobs (file or - for stdin)")
    s.add_argument("file")
    m = sub.add_parser("from-msg", help="enqueue agentbus message files")
    m.add_argument("files", nargs="+")
    sub.add_parser("run", help="start workers for the agents in --config")
    sub.add_parser("status")
    for name in ("show", "requeue"):
        sub.add_parser(name).add_argument("id")
    d = sub.add_parser("dashboard")
    d.add_argument("--port", type=int, default=8770)
    args = p.parse_args(argv)

    config = load_config(args.config)
    queue = Queue(args.db, config.get("limits"))

    if args.cmd in ("submit", "from-msg"):
        try:
            if args.cmd == "submit":
                text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text()
                specs = expand(json.loads(text), config)
            else:
                specs = [from_message(load_config(f)) for f in args.files]
            print(json.dumps(queue.submit_batch(specs)))
        except Backpressure as exc:
            print("backpressure: %s" % exc, file=sys.stderr)
            return 75
    elif args.cmd == "run":
        if not config.get("agents"):
            p.error("run needs --config with an agents section")
        stop = threading.Event()
        signal.signal(signal.SIGINT, lambda *_: stop.set())
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
        worker.serve(queue, config["agents"], stop)
    elif args.cmd == "status":
        print(json.dumps(queue.metrics(), indent=2))
    elif args.cmd == "show":
        job = queue.get(args.id)
        print(json.dumps(job, indent=2))
        return 0 if job else 1
    elif args.cmd == "requeue":
        return 0 if queue.requeue(args.id) else 1
    elif args.cmd == "dashboard":
        server = dashboard.make_server(queue, args.port)
        print("http://127.0.0.1:%d/" % server.server_address[1], flush=True)
        server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
