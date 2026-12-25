"""Plugin adapters: run a bridgeq job through Python instead of a shell command.

An adapter is  run(request, options, save) -> reply  where reply is
{"result": ...} or {"continue": True}, and save(checkpoint) stores progress.
Built in: "echo", "ollama". A plugin is "module:function", with an optional
options["plugin_dir"]. Plugins run with your user's full rights, the same as
any "cmd" in the worker config, so only configure code you trust.

The worker starts this module as a child process, so its deadline, heartbeat
and kill rules apply to every adapter.
"""
import importlib
import json
import os
import sys
import time

from . import hardware, models

RATE_LIMITED = 75
DEFAULT_CHUNK_CHARS = 6000


class Retry(Exception):
    """Try again later without using up an attempt."""


def split_text(text, max_chars=DEFAULT_CHUNK_CHARS):
    """Cut text into pieces of at most max_chars, preferring paragraph, line,
    then word boundaries. Joining the pieces gives the original text."""
    if max_chars < 1:
        raise ValueError("max_chars must be at least 1")
    pieces = []
    while len(text) > max_chars:
        cut = 0
        for mark in ("\n\n", "\n", " "):
            found = text.rfind(mark, 0, max_chars)
            if found > max_chars // 2:
                cut = found + len(mark)
                break
        cut = min(cut or max_chars, max_chars)
        pieces.append(text[:cut])
        text = text[cut:]
    return pieces + [text] if text else pieces


def run_units(request, save, units, work, clock=time.monotonic, started=None):
    """Do `work(unit)` for each unit, checkpointing after every one, and yield
    before the deadline so the next attempt carries on where this one stopped."""
    state = request.get("checkpoint") or {}
    done = list(state.get("outputs", []))
    budget = request["deadline_seconds"] * 0.85
    started = clock() if started is None else started
    longest, first = 0.0, len(done)
    for index in range(len(done), len(units)):
        if index > first and clock() - started + longest > budget:
            return {"continue": True}
        before = clock()
        done.append(work(units[index]))
        longest = max(longest, clock() - before)
        save({"outputs": done, "progress": "%d/%d" % (len(done), len(units))})
    return {"result": done}


def echo(request, options, save):
    return run_units(request, save, request["payload"].get("items", [request["payload"]]),
                     lambda unit: unit)


def ollama(request, options, save, runtime=None, probe=None):
    """payload: {"prompt"} plus optional "text" (auto split) or "items"."""
    payload = request["payload"]
    name = options.get("model")
    if not name:
        raise ValueError("the ollama adapter needs options.model")
    runtime = runtime or models.OllamaRuntime(options.get("base", "http://127.0.0.1:11434"))
    manager = models.ModelManager(runtime, probe or hardware.detect, options.get("models"),
                                  options.get("policy"), options.get("lock_path"))
    instruction = payload.get("prompt") or payload.get("body") or request["title"]
    if payload.get("text"):
        units = split_text(payload["text"], options.get("chunk_chars", DEFAULT_CHUNK_CHARS))
    else:
        units = payload.get("items") or [""]
    if request.get("context"):
        instruction = "%s\n\nContext:\n%s" % (instruction, request["context"])
    started = time.monotonic()     # loading a model uses up deadline too
    try:
        manager.ensure(name)
    except models.NotEnoughMemory as error:
        raise Retry(str(error))

    def work(unit):
        text = unit if isinstance(unit, str) else json.dumps(unit)
        prompt = "%s\n\n%s" % (instruction, text) if text else instruction
        return runtime.generate(name, prompt, timeout=max(request["deadline_seconds"] - 5, 5))[0]

    return run_units(request, save, units, work, started=started)


BUILTIN = {"echo": echo, "ollama": ollama}


def resolve(name, options):
    if name in BUILTIN:
        return BUILTIN[name]
    module, _, function = name.partition(":")
    if not function:
        raise ValueError("unknown adapter: %s" % name)
    if options.get("plugin_dir"):
        sys.path.insert(0, os.path.expanduser(options["plugin_dir"]))
    return getattr(importlib.import_module(module), function)


def save_to(path):
    def save(checkpoint):
        with open(path + ".tmp", "w", encoding="utf-8") as handle:
            json.dump(checkpoint, handle)
        os.replace(path + ".tmp", path)
    return save


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    name, options = argv[0], json.loads(argv[1]) if len(argv) > 1 else {}
    request = json.load(sys.stdin)
    try:
        reply = resolve(name, options)(request, options, save_to(request["checkpoint_file"]))
    except Retry as error:
        print(error, file=sys.stderr)
        return RATE_LIMITED
    print(json.dumps(reply))
    return 0


if __name__ == "__main__":
    sys.exit(main())
