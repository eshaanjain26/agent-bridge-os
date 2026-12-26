"""Workers: run one agent command per job, heartbeat it, enforce its deadline.

The agent command gets the job on stdin (JSON, or plain text when the agent
config says "stdin": "prompt"). It saves progress to the checkpoint file and
prints its answer on stdout. Optional JSON reply:
  {"result": ..., "spawn": [job specs]}   or   {"continue": true}
Exit 0 = ok, 75 = rate limited / try later, anything else = failed attempt.
"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

from .queue import Unstorable, _dumps

RATE_LIMITED = 75
ROOT = str(Path(__file__).resolve().parent.parent)


def command_for(config):
    """An agent runs "cmd", or a plugin "adapter" with its "options"."""
    if config.get("adapter"):
        return [sys.executable, "-m", "abos.adapters", config["adapter"],
                json.dumps(config.get("options") or {})]
    return config["cmd"]


class BadCheckpoint(Exception):
    """The agent saved a checkpoint that cannot be stored."""


def _read_checkpoint(path):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None     # missing or half written; keep the previous checkpoint
    try:
        _dumps(value)
    except Unstorable as exc:
        raise BadCheckpoint(str(exc))
    return value


def render_prompt(request):
    lines = [
        "Task: %s" % request["title"],
        "Payload: %s" % json.dumps(request["payload"], ensure_ascii=False),
        "Time limit: %d seconds. Save progress as valid JSON to %s after each step."
        % (request["deadline_seconds"], request["checkpoint_file"]),
    ]
    if request["checkpoint"] is not None:
        lines.append("Resume from this checkpoint, do not redo finished steps: %s"
                     % json.dumps(request["checkpoint"], ensure_ascii=False))
    if request["dep_results"]:
        lines.append("Earlier results: %s" % json.dumps(request["dep_results"], ensure_ascii=False))
    if request["child_results"]:
        lines.append("Sub-task results: %s"
                     % json.dumps(request["child_results"], ensure_ascii=False))
    if request["can_spawn"]:
        lines.append('To delegate, reply only with JSON {"result": null, "spawn": '
                     '[{"title": "...", "payload": {}}]}.')
    if request["context"]:
        lines.append("Context:\n%s" % request["context"])
    return "\n\n".join(lines) + "\n"


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    proc.wait()


def run_one(queue, agent, config, stop=None, owner=None, beat_s=5.0, lease_s=60):
    """Claim and execute at most one job. Returns its id, or None if idle."""
    stop = stop or threading.Event()
    job = queue.claim(agent, owner or "w-" + uuid.uuid4().hex[:8], lease_s=lease_s,
                      concurrency=config.get("concurrency", 1),
                      per_minute=config.get("per_minute"))
    if not job:
        return None
    job_id, token = job["id"], job["lease_token"]
    try:
        _execute(queue, job, config, stop, beat_s, lease_s)
    except BadCheckpoint as exc:
        # a retry would resume from an older checkpoint and could repeat what was done since
        queue.fail(job_id, token, "checkpoint_rejected: %s" % exc, retry=False)
    except Exception as exc:        # a bad job must not take the worker down
        queue.fail(job_id, token, "worker_error: %r" % exc)
    return job_id


def _execute(queue, job, config, stop, beat_s, lease_s):
    job_id, token = job["id"], job["lease_token"]
    with tempfile.TemporaryDirectory(prefix="bridgeq-") as tmp:
        ckpt = os.path.join(tmp, "checkpoint.json")
        if job["checkpoint"] is not None:
            Path(ckpt).write_text(json.dumps(job["checkpoint"]), encoding="utf-8")
        request = {
            "job_id": job_id, "agent": job["agent"], "title": job["title"],
            "payload": job["payload"], "context": job["context"],
            "checkpoint": job["checkpoint"], "checkpoint_file": ckpt,
            "attempt": job["attempts"], "depth": job["depth"],
            "can_spawn": bool(job["allow_spawn"]) and not job["child_results"]
                         and job["depth"] < queue.limits["max_depth"],
            "dep_results": job["dep_results"], "child_results": job["child_results"],
            "deadline_seconds": int(job["timeout_s"]),
        }
        text = (render_prompt(request) if config.get("stdin") == "prompt"
                else json.dumps(request))
        stdin_path = os.path.join(tmp, "stdin")
        Path(stdin_path).write_text(text, encoding="utf-8")
        out_path, err_path = os.path.join(tmp, "out"), os.path.join(tmp, "err")
        env = dict(os.environ, BRIDGEQ_JOB_ID=job_id, BRIDGEQ_CHECKPOINT=ckpt)
        if config.get("adapter"):
            env["PYTHONPATH"] = os.pathsep.join(filter(None, [ROOT, env.get("PYTHONPATH")]))

        with open(stdin_path, "rb") as fin, open(out_path, "wb") as out, \
                open(err_path, "wb") as err:
            proc = subprocess.Popen(command_for(config), stdin=fin, stdout=out, stderr=err,
                                    env=env, start_new_session=True,
                                    cwd=os.path.expanduser(config.get("cwd") or tmp))
        deadline = time.monotonic() + job["timeout_s"]
        timed_out = False
        try:
            while True:
                try:
                    proc.wait(timeout=max(0.0, min(beat_s, deadline - time.monotonic())))
                    break
                except subprocess.TimeoutExpired:
                    pass
                if stop.is_set():
                    _kill_group(proc)
                    queue.heartbeat(job_id, token, lease_s, checkpoint=_read_checkpoint(ckpt))
                    queue.release(job_id, token, reason="worker_shutdown")
                    return
                if time.monotonic() >= deadline:
                    timed_out = True
                    break
                seen = _read_checkpoint(ckpt)
                note = seen.get("progress") if isinstance(seen, dict) else None
                if not queue.heartbeat(job_id, token, lease_s, checkpoint=seen, progress=note):
                    return      # lease lost; finally kills the process
        finally:
            _kill_group(proc)   # also reaps helpers the agent left behind

        latest = _read_checkpoint(ckpt)
        # compared as it will be stored, or a lone surrogate would look like progress every run
        advanced = latest is not None and json.loads(_dumps(latest)) != job["checkpoint"]
        if latest is not None:
            queue.heartbeat(job_id, token, lease_s, checkpoint=latest)
        if timed_out:
            queue.fail(job_id, token, "timeout after %ss" % int(job["timeout_s"]),
                       resumed=advanced)
            return
        stdout = Path(out_path).read_text(encoding="utf-8", errors="replace").strip()
        stderr = Path(err_path).read_text(encoding="utf-8", errors="replace").strip()
        if proc.returncode == RATE_LIMITED:
            queue.release(job_id, token, cooldown_s=config.get("cooldown_s", 60),
                          reason="rate_limited")
        elif proc.returncode != 0:
            queue.fail(job_id, token, "exit %s: %s" % (proc.returncode, stderr[-800:]),
                       resumed=advanced)
        elif not stdout:
            queue.fail(job_id, token, "empty_output", resumed=advanced)
        else:
            try:
                reply = json.loads(stdout)
            except ValueError:
                reply = stdout
            if isinstance(reply, dict) and reply.get("continue") is True:
                queue.yield_(job_id, token, advanced=advanced)
            elif isinstance(reply, dict) and "result" in reply:
                queue.complete(job_id, token, reply["result"], spawn=reply.get("spawn"))
            else:
                queue.complete(job_id, token, reply)


def serve(queue, agents, stop, poll_s=1.0, beat_s=5.0):
    """One thread per agent slot, so a slow agent never blocks another."""
    def loop(name, config):
        while not stop.is_set():
            try:
                busy = run_one(queue, name, config, stop=stop, beat_s=beat_s)
            except Exception as exc:    # e.g. database locked: log and carry on
                print("bridgeq %s: %r" % (name, exc), flush=True)
                busy = None
            if not busy:
                stop.wait(poll_s)

    threads = [threading.Thread(target=loop, args=(name, cfg), name="%s-%d" % (name, i))
               for name, cfg in agents.items()
               for i in range(cfg.get("concurrency", 1))]
    for t in threads:
        t.start()
    while not stop.wait(0.5):
        pass
    for t in threads:
        t.join()
