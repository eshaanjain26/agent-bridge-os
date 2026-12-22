"""CLI: python3 -m abos {hardware,models,users,audit-export,backup,verify,restore,mcp,a2a,poll}"""
import argparse
import json
import os
import sys
import zipfile

from bridgeq.queue import Queue

from . import a2a, backup, export, feed_poller, hardware, mcp, models, rbac
from .store import ROOT, Store


def _show(value):
    print(json.dumps(value, indent=2))


def _emit(notice):
    print(json.dumps(notice), flush=True)  # a failed write raises, so the poller holds


def poll(data, url, release=None):
    """One poll of the orchestrator feed. Notices go to stdout, the outcome to stderr."""
    os.makedirs(data, exist_ok=True)
    token = os.environ.get("ABOS_TOKEN")
    poller = feed_poller.FeedPoller(
        os.path.join(data, "feed_poller.json"),
        lambda after: feed_poller.http_fetch(url, after, token=token), _emit)
    if release:
        poller.release(skip=release == "skip")
    result = poller.poll()
    print(json.dumps(result), file=sys.stderr)
    return 0 if result["status"] == "ok" else 1


def main(argv=None):
    p = argparse.ArgumentParser(prog="python3 -m abos")
    p.add_argument("--data", default=os.environ.get("ABOS_DATA_DIR") or os.path.join(ROOT, "data"))
    p.add_argument("--config", help="bridgeq style JSON config")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("hardware")
    m = sub.add_parser("models")
    m.add_argument("action", choices=("plan", "installed", "ensure"))
    m.add_argument("name", nargs="?")
    u = sub.add_parser("users")
    u.add_argument("action", choices=("add", "remove", "list"))
    u.add_argument("name", nargs="?")
    u.add_argument("role", nargs="?")
    e = sub.add_parser("audit-export")
    e.add_argument("out")
    e.add_argument("--format", choices=("jsonl", "csv"), default="jsonl")
    e.add_argument("--since", type=float, default=0.0, help="unix timestamp")
    b = sub.add_parser("backup")
    b.add_argument("out")
    b.add_argument("--include-secrets", action="store_true")
    b.add_argument("--accept-plaintext-secrets", action="store_true",
                   help="required with --include-secrets; the zip is not encrypted")
    sub.add_parser("verify").add_argument("file")
    r = sub.add_parser("restore")
    r.add_argument("file")
    r.add_argument("target")
    sub.add_parser("mcp", help="MCP server on stdio")
    a = sub.add_parser("a2a", help="A2A gateway on 127.0.0.1")
    a.add_argument("--port", type=int, default=8771)
    f = sub.add_parser("poll", help="fetch new orchestrator notices once")
    f.add_argument("--url", default="http://127.0.0.1:8769")
    f.add_argument("--release", choices=("retry", "skip"),
                   help="clear a held notice after checking its outcome")
    args = p.parse_args(argv)

    config = {}
    if args.config:
        with open(args.config, encoding="utf-8") as handle:
            config = json.load(handle)

    def queue():
        return Queue(os.path.join(args.data, "bridgeq.db"), config.get("limits"))

    try:
        if args.cmd == "hardware":
            _show(hardware.detect(ROOT))
        elif args.cmd == "models":
            runtime = models.OllamaRuntime()
            if args.action == "installed":
                _show(runtime.installed())
            elif args.action == "plan":
                found, source = models.available_models(config.get("models"), runtime)
                _show(dict(models.plan(hardware.detect(), found, config.get("policy")),
                           models_from=source))
            else:
                if not args.name:
                    p.error("ensure needs a model name")
                manager = models.ModelManager(
                    runtime, hardware.detect, config.get("models"), config.get("policy"),
                    os.path.join(args.data, "models.lock"))
                _show(manager.ensure(args.name))
        elif args.cmd == "users":
            users = rbac.Users(args.data)
            if args.action == "list":
                _show(users.list())
            elif args.action == "add":
                print(users.add(args.name, args.role))
                print("Shown once. Restart is not needed.", file=sys.stderr)
            else:
                users.remove(args.name)
        elif args.cmd == "audit-export":
            _show(export.export_audit(Store(args.data), args.out, args.format, args.since))
        elif args.cmd == "backup":
            if not os.path.isdir(args.data):
                raise ValueError("no data folder at %s" % args.data)
            vault = os.environ.get("ABOS_VAULT_DIR") or Store(args.data).config()["vault_dir"]
            made = backup.create(args.data, args.out, args.include_secrets, vault or None,
                                 args.accept_plaintext_secrets)
            if made["includes_secrets"]:
                print("WARNING: %s holds your API keys unencrypted. Keep it private."
                      % args.out, file=sys.stderr)
            _show(made)
        elif args.cmd == "verify":
            problems = backup.verify(args.file)[1]
            _show({"ok": not problems, "problems": problems})
            return 1 if problems else 0
        elif args.cmd == "restore":
            _show(backup.restore(args.file, args.target))
        elif args.cmd == "poll":
            return poll(args.data, args.url, args.release)
        elif args.cmd == "mcp":
            mcp.serve(queue())
        elif args.cmd == "a2a":
            server = a2a.make_server(queue(), rbac.Users(args.data),
                                     config.get("a2a", {}).get("agents", []), args.port)
            print("A2A on http://127.0.0.1:%d/" % server.server_address[1], flush=True)
            server.serve_forever()
    except (ValueError, OSError, zipfile.BadZipFile, models.ModelTooLarge, models.NotEnoughMemory) as error:
        print("error: %s" % error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
