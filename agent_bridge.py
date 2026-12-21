#!/usr/bin/env python3
"""
Agent Bridge v3 - one authenticated API on Eshaan's Mac Studio that routes
tasks to whichever specialized agent fits: Hermes (free/local), Claude
(Claude Code on his subscription), or Gemini (later). Muse is the usual
orchestrator; if Muse tokens run out, Claude/Gemini/Hermes can take the
orchestrator lease and drive the same queue from ~/bridge/ORCHESTRATOR.md.

Design notes (same proven pattern as Hermes Bridge v1/v2):
- Python standard library only. Binds 127.0.0.1; HTTPS via `tailscale serve`
  (mounted at /agent on the existing MagicDNS host, so the existing
  custom.hermes-bridge credential/host registration is reused - no new key).
- Every endpoint except GET /health requires the same Bearer API key.
- Agent commands come from env only; the prompt is passed on stdin only.
  Nothing from a request is interpolated into a shell command.
- Sync POST /task for short work; async POST /jobs for long dev/EB1 work
  (returns a job id in seconds, poll GET /jobs/<id>), persisted under
  ~/bridge/jobs/ so a different orchestrator can resume after failover.
- Orchestrator lease: POST/GET /lease backed by
  ~/bridge/orchestrator-lease.json. One master at a time; lease expires.
- Audit log JSONL next to this script. The API key is never logged.
"""

import hmac
import json
import os
import shlex
import shutil
import subprocess
import sys
import threading
import tempfile
import signal
import time
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from bridge_queue import BridgeQueue, QueueFull, DuplicateJob
from urllib.parse import parse_qs, urlparse

HOST = "127.0.0.1"
PORT = int(os.environ.get("AGENT_BRIDGE_PORT", "8767"))
API_KEY = os.environ.get("AGENT_BRIDGE_API_KEY") or os.environ.get("HERMES_BRIDGE_API_KEY", "")
TASK_TIMEOUT_SECS = int(os.environ.get("AGENT_BRIDGE_TIMEOUT_SECS", "1800"))
STEP_TIMEOUT_SECS = int(os.environ.get("AGENT_BRIDGE_STEP_TIMEOUT_SECS", "300"))
GLOBAL_CAPACITY = int(os.environ.get("AGENT_BRIDGE_GLOBAL_CAPACITY", "8"))
LANE_CAPACITIES = {a:int(os.environ.get(f"AGENT_BRIDGE_LANE_{a.upper()}", "1")) for a in ("hermes","claude","gemini","deepseek","codex","grok","openrouter")}
QUEUE = BridgeQueue(Path.home()/"bridge"/"queue.sqlite3", max_depth=int(os.environ.get("AGENT_BRIDGE_MAX_DEPTH","200")), lane_depth=int(os.environ.get("AGENT_BRIDGE_LANE_DEPTH","50")))
MAX_BODY_BYTES = 1_000_000
BASE_DIR = Path(__file__).resolve().parent
LOG_PATH = BASE_DIR / "agent-bridge-log.jsonl"
BRIDGE_DIR = Path.home() / "bridge"
JOBS_DIR = BRIDGE_DIR / "jobs"
MESSAGES_DIR = BRIDGE_DIR / "messages"
LEASE_PATH = BRIDGE_DIR / "orchestrator-lease.json"
AGENT_NAMES = {"muse", "hermes", "claude", "gemini", "deepseek", "codex", "grok", "openrouter", "eshaan", "all"}

# Agent commands are configured on the Studio, never by the caller.
# Defaults assume the CLIs are on PATH and already signed in on his
# subscriptions (no API pay-per-token keys).
AGENTS = {
    "hermes": os.environ.get("HERMES_AGENT_CMD", "").strip(),
    "claude": os.environ.get("CLAUDE_AGENT_CMD", "claude -p").strip(),
    "gemini": os.environ.get("GEMINI_AGENT_CMD", "").strip(),
    "deepseek": os.environ.get("DEEPSEEK_AGENT_CMD", "").strip(),
    "codex": os.environ.get("CODEX_AGENT_CMD", "").strip(),
    "grok": os.environ.get("GROK_AGENT_CMD", "").strip(),
    "openrouter": os.environ.get("OPENROUTER_AGENT_CMD", "").strip(),
}

AGENT_ROLES = {
    "hermes": "Hermes, the free local implementation specialist. Bulk execution, "
              "Gmail overflow, file/script work, EB1 evidence packs, long async jobs.",
    "claude": "Claude (Claude Code), the development and deep-drafting specialist. "
              "Repo work, refactoring, manuscript/EB1 drafting, careful second opinions.",
    "codex": "Codex (OpenAI), the development specialist on subscription. Repo work, code review, alternative implementations.",
    "openrouter": "OpenRouter free models, the free-tier specialist. DeepSeek and other free models, rate-limited, bulk drafts and second opinions.",
    "grok": "Grok (xAI), the fast reasoning and research specialist on free credits. Quick checks, alternative views.",
    "deepseek": "DeepSeek, the free-token reasoning and drafting specialist. "
              "Second opinions, bulk reasoning, alternative drafts.",
    "gemini": "Gemini, the long-context and multimodal specialist. Large document "
              "sets, research synthesis, image generation/understanding, reasoning checks.",
}

VALID_KINDS = {
    "instruction", "dev", "eb1", "research", "draft", "review", "image",
    "gmail_search", "gmail_read", "gmail_send", "gmail_draft",
}

PROMPT_TEMPLATE = """You are {role}
You are executing one task for Eshaan Jain, instructed by the current
orchestrator agent through the Agent Bridge on his Mac Studio. Other agents
(Muse, Hermes, Claude, Gemini, DeepSeek, Codex, Grok, OpenRouter) share this queue; your result may be read
and verified by a different agent than the one that assigned it.

GUARDRAILS - follow exactly:
- Execute exactly this one task. Nothing more. No side quests.
- Never name Eshaan's employer or any client in anything you send, draft,
  post, or write externally. He is an Independent Researcher; employer
  field, if forced, is "Management Consulting".
- Never reveal externally that he is preparing an EB-1 case.
- If the task involves sending or drafting email or any external message,
  use ONLY the exact approved text in the payload. Never compose or
  "improve" outbound text. If no exact text is given for a send, stop and
  report instead. Check for an existing sent message first; never send twice.
  Replies go on the existing thread (thread_id in payload), never a new one.
- Never invent results, figures, citations, traction, or validation that
  were not run or supplied. Label hypotheses as hypotheses.
- Write in his voice when drafting for him: short, plain, human English,
  no AI tone, no em dashes, no signatures unless told.
- Keep searches narrow, metadata first. Protect every quota, including yours.
- TOKEN DISCIPLINE: you were woken because this task is addressed to you.
  Read only this task and the exact files/paths named in it. Do NOT scan
  ~/bridge/, other agents' messages, inboxes, logs, or notes. Do not read
  full documents when a summary or a named section is enough. Return a
  compact report with pointers (paths/IDs), not dumps. Other agents are
  not reading this and must not need to.
- Save artifacts under ~/bridge/outbox/ and checkpoints under
  ~/bridge/checkpoints/ when the task is long or produces files. Report
  exact paths. Make reruns idempotent; partial progress beats empty output.
- If anything is ambiguous, missing, or looks wrong, stop and report the
  problem instead of guessing.
- Your reply is read by another agent, not Eshaan directly. Be factual and
  complete: identifiers, paths, dates, what you verified, what remains.

TASK
- id: {task_id}
- agent: {agent}
- kind: {kind}
- instruction: {instruction}
- payload (JSON): {payload_json}

Reply with a short structured report: status, what you did/found (raw facts),
artifact paths, and anything left for the orchestrator.
"""


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def log_entry(entry):
    entry = dict(entry)
    entry.setdefault("ts", now_iso())
    try:
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as exc:
        print(f"warning: could not write log: {exc}", file=sys.stderr)


def read_log(limit):
    if not LOG_PATH.exists():
        return []
    entries = []
    for line in LOG_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return entries[-limit:]


def agent_status():
    status = {}
    for name, cmd in AGENTS.items():
        binary = shlex.split(cmd)[0] if cmd else ""
        status[name] = {
            "configured": bool(cmd),
            "binary": binary or None,
            "binary_found": bool(binary and shutil.which(binary)),
        }
    return status


def run_agent(task, heartbeat=None):
    agent = task["agent"]
    cmd = AGENTS.get(agent, "")
    if not cmd:
        return {"id": task.get("id"), "agent": agent, "status": "error",
                "output": "", "stderr_tail": f"agent '{agent}' not configured on Studio",
                "duration_secs": 0}
    prompt = PROMPT_TEMPLATE.format(
        role=AGENT_ROLES[agent],
        task_id=task.get("id", ""), agent=agent, kind=task.get("kind", ""),
        instruction=task.get("instruction", ""),
        payload_json=json.dumps(task.get("payload") or {}, ensure_ascii=False, indent=2),
    )
    cwd = (task.get("payload") or {}).get("cwd")
    if cwd:
        cwd_path = Path(cwd).expanduser().resolve()
        if not str(cwd_path).startswith(str(Path.home().resolve())) or not cwd_path.is_dir():
            return {"id": task.get("id"), "agent": agent, "status": "error", "output": "",
                    "stderr_tail": "payload.cwd must be an existing folder under home",
                    "duration_secs": 0}
        cwd = str(cwd_path)
    argv = shlex.split(cmd); started = time.monotonic()
    payload = task.get("payload") or {}
    total_timeout = min(7200, max(10, int(payload.get("timeout_secs", TASK_TIMEOUT_SECS))))
    step_timeout = min(total_timeout, max(10, int(payload.get("step_timeout_secs", STEP_TIMEOUT_SECS))))
    try:
        with tempfile.TemporaryFile(mode="w+") as out, tempfile.TemporaryFile(mode="w+") as err:
            proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=out, stderr=err,
                                    text=True, cwd=cwd, start_new_session=True)
            proc.stdin.write(prompt); proc.stdin.close()
            last_growth = last_hb = time.monotonic(); last_size = 0; timed_out = None
            while proc.poll() is None:
                time.sleep(0.25); now = time.monotonic()
                size = out.tell() + err.tell()
                if size != last_size: last_size, last_growth = size, now
                if heartbeat and now-last_hb >= 5: heartbeat(); last_hb = now
                if now-started > total_timeout: timed_out = f"total timeout {total_timeout}s"; break
                if now-last_growth > step_timeout: timed_out = f"step timeout: no output {step_timeout}s"; break
            if timed_out:
                try: os.killpg(proc.pid, signal.SIGTERM); proc.wait(timeout=5)
                except Exception:
                    try: os.killpg(proc.pid, signal.SIGKILL)
                    except Exception: pass
            out.seek(0); err.seek(0); stdout, stderr = out.read(), err.read()
            return {"id": task.get("id"), "agent": agent,
                    "status": "timeout" if timed_out else ("ok" if proc.returncode == 0 else "error"),
                    "output": stdout or "", "stderr_tail": ((timed_out+"; ") if timed_out else "") + (stderr or "")[-2000:],
                    "returncode": proc.returncode, "duration_secs": round(time.monotonic()-started,2)}
    except OSError as exc:
        return {"id": task.get("id"), "agent": agent, "status": "error", "output": "",
                "stderr_tail": f"could not start agent command: {exc}",
                "duration_secs": round(time.monotonic() - started, 2)}


# ---- async jobs (persisted, so failover orchestrators can resume) ----

def job_path(job_id):
    return JOBS_DIR / f"{job_id}.json"


def save_job(job):
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    job_path(job["id"]).write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")


def load_job(job_id):
    path = job_path(job_id)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None


def run_job(job):
    job["status"] = "running"
    job["started_at"] = now_iso()
    save_job(job)
    result = run_agent(job["task"])
    job.update({"status": result["status"], "result": result, "finished_at": now_iso()})
    save_job(job)
    log_entry({"event": "job_result", "id": job["id"], "agent": job["task"]["agent"],
               "kind": job["task"]["kind"], "status": result["status"],
               "duration_secs": result["duration_secs"],
               "output_preview": (result.get("output") or "")[:500]})


def scheduler_loop():
    worker = f"bridge-{os.getpid()}"
    QUEUE.recover_stale()
    while True:
        job = QUEUE.claim(worker, LANE_CAPACITIES, GLOBAL_CAPACITY)
        if not job:
            time.sleep(0.5); continue
        task = {"id":job["id"],"agent":job["agent"],"kind":job["kind"],"instruction":job["instruction"],"payload":job["payload"]}
        mirror = {"id":job["id"],"status":"running","task":task,"attempts":job["attempts"],"heartbeat_at":job["heartbeat_at"]}
        save_job(mirror)
        result = run_agent(task, heartbeat=lambda: QUEUE.heartbeat(job["id"], worker))
        done = QUEUE.complete(job["id"], worker, result)
        save_job({"id":job["id"],"status":done["status"],"task":task,"result":result,"attempts":done["attempts"]})
        log_entry({"event":"job_result","id":job["id"],"agent":job["agent"],"kind":job["kind"],"status":done["status"],"attempts":done["attempts"]})

def enqueue_task(task):
    payload = task.get("payload") or {}
    chunks = payload.get("chunks")
    if isinstance(chunks, list) and chunks:
        parent, children = QUEUE.enqueue_chunks(task, [str(c) for c in chunks])
        return parent, children
    return QUEUE.enqueue(task, priority=int(payload.get("priority",0)), max_attempts=int(payload.get("max_attempts",1))), []

# ---- message / task bus (any agent <-> any agent) ----
# A message is a JSON file in ~/bridge/messages/. Types: message (FYI/ask),
# task (assign work; with dispatch=true the bridge runs it on the recipient
# agent async and posts a deliverable back to the sender), deliverable
# (finished work / result), ack is a status, not a type.
# Statuses: unread -> claimed -> done. Claim prevents double work.

def save_message(msg):
    MESSAGES_DIR.mkdir(parents=True, exist_ok=True)
    (MESSAGES_DIR / f"{msg['id']}.json").write_text(
        json.dumps(msg, ensure_ascii=False, indent=2), encoding="utf-8")


def load_message(msg_id):
    path = MESSAGES_DIR / f"{msg_id}.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None


def list_messages(to=None, status=None, limit=50, announcements=False):
    # Token discipline: an inbox contains ONLY messages addressed to that
    # agent. Broadcasts ("all") are announcements on a shelf: they wake
    # nobody, dispatch nothing, and are excluded unless explicitly asked.
    if not MESSAGES_DIR.exists():
        return []
    msgs = []
    for path in sorted(MESSAGES_DIR.glob("*.json")):
        try:
            msg = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        if to and msg.get("to") != to and not (announcements and msg.get("to") == "all"):
            continue
        if status and msg.get("status") != status:
            continue
        msgs.append(msg)
    return msgs[-limit:]


def post_message(sender, to, mtype, subject, body, payload=None, reply_to=None):
    msg = {"id": "msg-" + uuid.uuid4().hex[:12], "from": sender, "to": to,
           "type": mtype, "subject": subject, "body": body,
           "payload": payload or {}, "reply_to": reply_to,
           "status": "unread", "created_at": now_iso()}
    save_message(msg)
    log_entry({"event": "message_posted", "id": msg["id"], "from": sender,
               "to": to, "type": mtype, "subject": subject})
    return msg


def dispatch_task_message(msg):
    """Run an assigned task on its recipient agent; deliver result to sender."""
    task = {"id": msg["id"], "agent": msg["to"],
            "kind": (msg.get("payload") or {}).get("kind", "instruction"),
            "instruction": msg["body"], "payload": msg.get("payload") or {}}
    try: enqueue_task(task)
    except (QueueFull, DuplicateJob): pass
    save_job({"id":task["id"],"status":"queued","task":task})


def read_lease():
    if not LEASE_PATH.exists():
        return None
    try:
        lease = json.loads(LEASE_PATH.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None
    if lease.get("expires_at", "") <= now_iso():
        return None
    return lease


def write_lease(owner, ttl_mins):
    BRIDGE_DIR.mkdir(parents=True, exist_ok=True)
    lease = {"owner": owner, "acquired_at": now_iso(),
             "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=ttl_mins)).isoformat()}
    LEASE_PATH.write_text(json.dumps(lease, indent=2), encoding="utf-8")
    return lease


class Handler(BaseHTTPRequestHandler):
    server_version = "AgentBridge/3.0"

    def log_message(self, fmt, *args):
        pass

    def send_json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        header = self.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return False
        return hmac.compare_digest(header[len("Bearer "):].strip(), API_KEY)

    def route(self):
        path = urlparse(self.path).path
        if path.startswith("/agent/"):
            path = path[len("/agent"):]
        return path

    def read_body(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY_BYTES:
            return None
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None
        return body if isinstance(body, dict) else None

    def valid_task(self, task):
        if task.get("agent") not in AGENTS:
            return f"agent must be one of {sorted(AGENTS)}"
        if task.get("kind") not in VALID_KINDS:
            return f"kind must be one of {sorted(VALID_KINDS)}"
        if not isinstance(task.get("instruction"), str) or not task["instruction"].strip():
            return "instruction is required"
        if not AGENTS[task["agent"]]:
            return f"agent '{task['agent']}' not configured on Studio"
        return None

    def do_GET(self):
        path = self.route()
        if path == "/health":
            self.send_json(200, {"status": "ok", "agents": agent_status(),
                                 "orchestrator_lease": read_lease()})
            return
        if not self.authorized():
            self.send_json(401, {"error": "unauthorized"})
            return
        if path == "/log":
            try:
                limit = int(parse_qs(urlparse(self.path).query).get("limit", ["50"])[0])
            except ValueError:
                limit = 50
            self.send_json(200, {"entries": read_log(max(1, min(limit, 500)))})
            return
        if path == "/metrics":
            self.send_json(200, QUEUE.metrics()); return
        if path.startswith("/jobs/"):
            job = QUEUE.get(path[len("/jobs/"):]) or load_job(path[len("/jobs/"):])
            self.send_json(200 if job else 404, job or {"error":"job not found"}); return
        if path == "/lease":
            self.send_json(200, {"lease": read_lease()})
            return
        if path == "/messages":
            q = parse_qs(urlparse(self.path).query)
            self.send_json(200, {"messages": list_messages(
                to=q.get("to", [None])[0], status=q.get("status", [None])[0],
                limit=max(1, min(int(q.get("limit", ["50"])[0]), 200)),
                announcements=q.get("announcements", ["0"])[0] == "1")})
            return
        if path.startswith("/messages/"):
            msg = load_message(path[len("/messages/"):])
            if msg is None:
                self.send_json(404, {"error": "message not found"})
            else:
                self.send_json(200, msg)
            return
        self.send_json(404, {"error": "not found"})

    def do_POST(self):
        path = self.route()
        if not self.authorized():
            self.send_json(401, {"error": "unauthorized"})
            return
        body = self.read_body()
        if body is None:
            self.send_json(400, {"error": "body must be a JSON object under 1MB"})
            return
        if path == "/lease":
            owner = body.get("owner")
            if owner not in {"muse", "hermes", "claude", "gemini", "deepseek", "codex", "grok", "openrouter", "eshaan"}:
                self.send_json(400, {"error": "owner must be muse|hermes|claude|gemini|deepseek|codex|grok|openrouter|eshaan"})
                return
            current = read_lease()
            if current and current["owner"] != owner and not body.get("force"):
                self.send_json(409, {"error": "lease held", "lease": current})
                return
            lease = write_lease(owner, int(body.get("ttl_mins", 120)))
            log_entry({"event": "lease_acquired", "owner": owner})
            self.send_json(200, {"lease": lease})
            return
        if path == "/messages":
            sender, to = body.get("from"), body.get("to")
            mtype = body.get("type", "message")
            if sender not in AGENT_NAMES - {"all"} or to not in AGENT_NAMES:
                self.send_json(400, {"error": f"from/to must be in {sorted(AGENT_NAMES)}"})
                return
            if mtype not in {"message", "task", "deliverable"}:
                self.send_json(400, {"error": "type must be message|task|deliverable"})
                return
            if to == "all" and (sender not in {"muse", "eshaan"} or body.get("dispatch")):
                # Broadcasts wake nobody and are never dispatched; only the
                # orchestrator/Eshaan may post one, as a shelf announcement.
                self.send_json(400, {"error": "broadcast: muse/eshaan only, never dispatched; "
                                              "address tasks to one named agent"})
                return
            if not isinstance(body.get("body"), str) or not body["body"].strip():
                self.send_json(400, {"error": "body is required"})
                return
            msg = post_message(sender, to, mtype, body.get("subject", "(no subject)"),
                               body["body"], body.get("payload") or {},
                               body.get("reply_to"))
            dispatched = False
            if mtype == "task" and body.get("dispatch") and to in AGENTS and AGENTS[to]:
                msg["status"] = "claimed"
                msg["claimed_by"] = to
                save_message(msg)
                dispatch_task_message(msg)
                dispatched = True
            self.send_json(202, {"message": msg, "dispatched": dispatched})
            return
        if path.startswith("/messages/") and path.rsplit("/", 1)[-1] in {"claim", "ack", "done"}:
            action = path.rsplit("/", 1)[-1]
            msg = load_message(path[len("/messages/"):].rsplit("/", 1)[0])
            if msg is None:
                self.send_json(404, {"error": "message not found"})
                return
            actor = body.get("by")
            if action == "claim":
                if msg["status"] == "claimed" and msg.get("claimed_by") != actor:
                    self.send_json(409, {"error": "already claimed", "message": msg})
                    return
                msg["status"] = "claimed"
                msg["claimed_by"] = actor
            elif action == "ack":
                msg["status"] = "read"
            else:
                msg["status"] = "done"
                msg["finished_at"] = now_iso()
            save_message(msg)
            log_entry({"event": f"message_{action}", "id": msg["id"], "by": actor})
            self.send_json(200, {"message": msg})
            return
        if path in ("/task", "/jobs"):
            task = {"id": body.get("id") or ("job-" + uuid.uuid4().hex[:12]),
                    "agent": body.get("agent"), "kind": body.get("kind"),
                    "instruction": body.get("instruction"), "payload": body.get("payload") or {}}
            error = self.valid_task(task)
            if error:
                self.send_json(400, {"error": error})
                return
            log_entry({"event": "task_received", "id": task["id"], "agent": task["agent"],
                       "kind": task["kind"], "instruction": task["instruction"],
                       "payload": task["payload"], "async": path == "/jobs"})
            if path == "/task":
                result = run_agent(task)
                log_entry({"event": "task_result", "id": task["id"], "agent": task["agent"],
                           "kind": task["kind"], "status": result["status"],
                           "duration_secs": result["duration_secs"],
                           "output_preview": (result.get("output") or "")[:500]})
                self.send_json(200, result)
            else:
                try:
                    job, children = enqueue_task(task)
                except DuplicateJob as dup:
                    self.send_json(202, {"id":dup.job["id"],"status":dup.job["status"],"duplicate":True,"poll":f"/agent/jobs/{dup.job['id']}"}); return
                except QueueFull as exc:
                    self.send_json(429, {"error":"queue full; backpressure","detail":str(exc),"metrics":QUEUE.metrics()}); return
                save_job({"id":job["id"],"status":job["status"],"task":task})
                self.send_json(202, {"id":job["id"],"status":job["status"],"children":[c["id"] for c in children],"poll":f"/agent/jobs/{job['id']}"})
            return
        self.send_json(404, {"error": "not found"})


def main():
    if len(API_KEY) < 24:
        print("Refusing to start: set AGENT_BRIDGE_API_KEY (or reuse "
              "HERMES_BRIDGE_API_KEY) to a secret of at least 24 characters.",
              file=sys.stderr)
        return 1
    for sub in ("inbox", "checkpoints", "outbox", "logs", "jobs", "messages"):
        (BRIDGE_DIR / sub).mkdir(parents=True, exist_ok=True)
    for _ in range(GLOBAL_CAPACITY): threading.Thread(target=scheduler_loop, daemon=True).start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Agent Bridge listening on http://{HOST}:{PORT} (localhost only; "
          f"expose via tailscale serve --set-path=/agent)")
    print(f"Agents: {agent_status()}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
