#!/usr/bin/env python3
"""Agent dashboard server.

Plain Python stdlib. Binds 127.0.0.1:8768. Reads local bridge state only:
  - ~/bridge/jobs/*.json          (task jobs)
  - ~/bridge/messages/*.json      (agent-to-agent messages)
  - ~/bridge/orchestrator-lease.json
  - http://127.0.0.1:8767/health  (agent bridge health)
  - http://127.0.0.1:8766/health  (hermes bridge health)
  - tail of ~/agent-bridge/agent-bridge.out.log (bridge audit log)

No LLM calls, no external assets, no secrets: every string rendered is
run through redact(); key files are never read.
"""
import glob
import json
import os
import re
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOME = os.path.expanduser("~")
BRIDGE = os.path.join(HOME, "bridge")
JOBS_DIR = os.path.join(BRIDGE, "jobs")
MSGS_DIR = os.path.join(BRIDGE, "messages")
LEASE_FILE = os.path.join(BRIDGE, "orchestrator-lease.json")
AGENT_BRIDGE_LOG = os.path.join(HOME, "agent-bridge", "agent-bridge-log.jsonl")
HOST, PORT = "127.0.0.1", 8768

KEY_FIELD_RE = re.compile(
    r"(?i)\b(api[_-]?key|apikey|access[_-]?token|token|secret|password|passwd|"
    r"authorization|credential)\b(\s*[:=]\s*)(\S+)")
SK_RE = re.compile(r"\b(?:sk|tk|ghp|gho|xox[baprs])-[A-Za-z0-9_\-]{8,}\b")
LONG_TOKEN_RE = re.compile(
    r"\b(?=[A-Za-z0-9_\-]*[0-9])(?=[A-Za-z0-9_\-]*[A-Za-z])[A-Za-z0-9_\-]{28,}\b")


def redact(s):
    """Mask key-like strings. Never raises."""
    if not isinstance(s, str):
        return s
    s = KEY_FIELD_RE.sub(lambda m: m.group(1) + m.group(2) + "[REDACTED]", s)
    s = SK_RE.sub("[REDACTED]", s)
    s = LONG_TOKEN_RE.sub("[REDACTED]", s)
    return s


def redact_obj(obj):
    if isinstance(obj, dict):
        return {k: redact_obj(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact_obj(v) for v in obj]
    if isinstance(obj, str):
        return redact(obj)
    return obj


def parse_iso(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s))
    except Exception:
        return None


def fetch_json(url, timeout=3):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:
        return {"status": "unreachable", "error": redact(str(e))}


def read_json_files(d):
    out = []
    for f in sorted(glob.glob(os.path.join(d, "*.json"))):
        try:
            with open(f, "r", encoding="utf-8", errors="replace") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                out.append(data)
        except Exception:
            continue
    return out


def job_duration(job, now):
    r = job.get("result") or {}
    if isinstance(r.get("duration_secs"), (int, float)):
        return round(float(r["duration_secs"]), 1)
    st = parse_iso(job.get("started_at"))
    if st is None:
        return None
    fin = parse_iso(job.get("finished_at")) or (now if job.get("status") == "running" else None)
    if fin is None:
        return None
    return round((fin - st).total_seconds(), 1)


def truncate(s, n):
    s = str(s or "").replace("\n", " ").strip()
    return s if len(s) <= n else s[: n - 1] + "\u2026"


def build_status():
    now = datetime.now(timezone.utc)
    health_agent = fetch_json("http://127.0.0.1:8767/health")
    health_hermes = fetch_json("http://127.0.0.1:8766/health")

    jobs = []
    for j in read_json_files(JOBS_DIR):
        t = j.get("task") or {}
        jobs.append({
            "id": j.get("id"),
            "agent": str(t.get("agent") or "unknown"),
            "kind": t.get("kind"),
            "summary": truncate(t.get("instruction"), 110),
            "status": j.get("status"),
            "created_at": j.get("created_at"),
            "started_at": j.get("started_at"),
            "finished_at": j.get("finished_at"),
            "duration_secs": job_duration(j, now),
        })
    jobs.sort(key=lambda x: str(x.get("started_at") or ""), reverse=True)

    messages = []
    for m in read_json_files(MSGS_DIR):
        messages.append({
            "id": m.get("id"),
            "from": m.get("from"),
            "to": m.get("to"),
            "type": m.get("type"),
            "subject": truncate(m.get("subject"), 90),
            "status": m.get("status"),
            "time": m.get("created_at"),
        })
    messages.sort(key=lambda x: x.get("time") or "", reverse=True)
    messages = messages[:60]

    lease = {"owner": None, "acquired_at": None, "expires_at": None, "expired": None}
    try:
        with open(LEASE_FILE, "r", encoding="utf-8", errors="replace") as fh:
            lj = json.load(fh)
        exp = parse_iso(lj.get("expires_at"))
        lease = {
            "owner": lj.get("owner"),
            "acquired_at": lj.get("acquired_at"),
            "expires_at": lj.get("expires_at"),
            "expired": (exp < now) if exp else None,
        }
    except Exception:
        pass

    # Agent roster: every agent in agent-bridge health + muse + any agent seen in jobs.
    health_agents = health_agent.get("agents") if isinstance(health_agent, dict) else None
    roster = {}
    if isinstance(health_agents, dict):
        for name, cfg in health_agents.items():
            roster[name] = {
                "configured": bool(isinstance(cfg, dict) and cfg.get("configured")),
                "source": "agent-bridge",
            }
    roster.setdefault("muse", {"configured": True, "source": "orchestrator"})
    for j in jobs:
        if j.get("agent"):
            roster.setdefault(j["agent"], {"configured": True, "source": "jobs"})

    # Per-agent stats from jobs.
    for j in jobs:
        a = roster.setdefault(j["agent"], {"configured": True, "source": "jobs"})
        st = parse_iso(j.get("started_at"))
        if st and (a.get("last_activity") is None or (j.get("created_at") or "") > a["last_activity"]):
            a["last_activity"] = j.get("created_at")
        if j.get("status") == "ok":
            a["done"] = a.get("done", 0) + 1
        elif j.get("status") in ("error", "timeout"):
            a["errors"] = a.get("errors", 0) + 1
        if j.get("status") == "running":
            a["current_task"] = j.get("id")
        elif j.get("duration_secs") is not None:
            a.setdefault("_durs", []).append(j["duration_secs"])
    for m in messages:
        for side in (m.get("from"), m.get("to")):
            if side in roster:
                t = m.get("time") or ""
                if roster[side].get("last_activity") is None or t > roster[side]["last_activity"]:
                    roster[side]["last_activity"] = t
    agents = []
    for name in sorted(roster):
        a = roster[name]
        durs = a.pop("_durs", [])
        agents.append({
            "name": name,
            "configured": a.get("configured"),
            "source": a.get("source"),
            "current_task": a.get("current_task"),
            "last_activity": a.get("last_activity"),
            "done": a.get("done", 0),
            "errors": a.get("errors", 0),
            "avg_duration_secs": round(sum(durs) / len(durs), 1) if durs else None,
        })

    by_agent, by_status = {}, {}
    for j in jobs:
        by_agent[j.get("agent") or "?"] = by_agent.get(j.get("agent") or "?", 0) + 1
        by_status[j.get("status") or "?"] = by_status.get(j.get("status") or "?", 0) + 1

    recent_errors = [j for j in jobs if j.get("status") in ("error", "timeout")][:10]

    audit_tail = []
    try:
        with open(AGENT_BRIDGE_LOG, "rb") as fh:
            fh.seek(max(0, os.path.getsize(AGENT_BRIDGE_LOG) - 65536))
            data = fh.read().decode("utf-8", "replace")
        for line in data.splitlines()[-25:]:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except Exception:
                audit_tail.append({"ts": None, "event": truncate(line, 160)})
                continue
            row = {"ts": ev.get("ts"), "event": ev.get("event"), "id": ev.get("id"),
                   "agent": ev.get("agent")}
            if ev.get("status"):
                row["status"] = ev["status"]
            if isinstance(ev.get("duration_secs"), (int, float)):
                row["duration_secs"] = ev["duration_secs"]
            if ev.get("instruction"):
                row["summary"] = truncate(ev["instruction"], 100)
            audit_tail.append(row)
    except Exception:
        pass

    return {
        "generated_at": now.isoformat(),
        "health": {
            "agent_bridge": health_agent,
            "hermes_bridge": health_hermes,
        },
        "lease": lease,
        "agents": agents,
        "counts": {
            "jobs_total": len(jobs),
            "messages_total": len(messages),
            "by_agent": by_agent,
            "by_status": by_status,
        },
        "tasks": jobs[:80],
        "messages": messages,
        "recent_errors": recent_errors,
        "audit_log_tail": audit_tail,
        "paths": {
            "jobs": JOBS_DIR,
            "messages": MSGS_DIR,
            "lease": LEASE_FILE,
            "audit_log": AGENT_BRIDGE_LOG,
        },
    }


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Agent Dashboard</title>
<style>
:root{--bg:#0d1117;--panel:#161b22;--border:#30363d;--txt:#e6edf3;--dim:#8b949e;--ok:#3fb950;--err:#f85149;--warn:#d29922;--acc:#58a6ff}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif}
header{padding:14px 20px;border-bottom:1px solid var(--border);display:flex;justify-content:space-between;align-items:baseline}
h1{font-size:17px;margin:0}h2{font-size:13px;text-transform:uppercase;letter-spacing:.06em;color:var(--dim);margin:22px 0 8px}
main{padding:4px 20px 40px;max-width:1280px;margin:0 auto}
.meta{color:var(--dim);font-size:12px}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:10px}
.card{background:var(--panel);border:1px solid var(--border);border-radius:8px;padding:12px}
.card .nm{font-weight:600;font-size:15px}.badge{display:inline-block;padding:1px 8px;border-radius:10px;font-size:11px;border:1px solid var(--border);color:var(--dim)}
.badge.ok{color:var(--ok);border-color:var(--ok)}.badge.err{color:var(--err);border-color:var(--err)}.badge.warn{color:var(--warn);border-color:var(--warn)}.badge.run{color:var(--acc);border-color:var(--acc)}
.kv{display:grid;grid-template-columns:auto 1fr;gap:2px 10px;margin-top:8px;font-size:12px}.kv b{color:var(--dim);font-weight:400}
table{width:100%;border-collapse:collapse;background:var(--panel);border:1px solid var(--border);border-radius:8px;overflow:hidden}
th,td{text-align:left;padding:6px 10px;border-bottom:1px solid var(--border);font-size:12.5px;vertical-align:top}
th{color:var(--dim);font-weight:500;background:#11151c}tr:last-child td{border-bottom:none}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px}
.lease{background:var(--panel);border:1px solid var(--border);border-radius:8px;padding:10px 14px;margin-top:14px}
.scroll{max-height:340px;overflow:auto;border-radius:8px}
pre.audit{background:var(--panel);border:1px solid var(--border);border-radius:8px;padding:10px;font-size:11.5px;white-space:pre-wrap;word-break:break-all;max-height:220px;overflow:auto}
.counts{display:flex;gap:18px;flex-wrap:wrap;background:var(--panel);border:1px solid var(--border);border-radius:8px;padding:10px 14px;font-size:12.5px}
</style></head><body>
<header><h1>Agent Dashboard</h1><span class="meta" id="meta">loading\u2026</span></header>
<main>
<div class="lease" id="lease"></div>
<h2>Agents</h2><div class="cards" id="cards"></div>
<h2>Breakdown</h2><div class="counts" id="counts"></div>
<h2>Live tasks <span class="meta">(newest first)</span></h2><div class="scroll"><table id="tasks"></table></div>
<h2>Message flow <span class="meta">(newest first)</span></h2><div class="scroll"><table id="msgs"></table></div>
<h2>Recent errors</h2><div class="scroll"><table id="errs"></table></div>
<h2>Bridge audit log tail</h2><pre class="audit" id="audit"></pre>
</main>
<script>
const esc=s=>String(s==null?"":s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
function badge(v){const c={ok:"ok",error:"err",timeout:"err",running:"run",done:"ok",pending:"warn",queued:"warn"}[v]||"";return '<span class="badge '+c+'">'+esc(v||"\u2014")+"</span>"}
function fmtT(s){if(!s)return"\u2014";try{const d=new Date(s);return isNaN(d)?"\u2014":d.toLocaleTimeString([],{hour12:false})}catch(e){return"\u2014"}}
async function refresh(){
 let d;try{const r=await fetch("dashboard/api/status",{cache:"no-store"});d=await r.json()}catch(e){document.getElementById("meta").textContent="fetch error: "+e;return}
 document.getElementById("meta").textContent="updated "+new Date().toLocaleTimeString()+" \u00b7 "+esc(d.generated_at||"");
 const L=d.lease||{};
 document.getElementById("lease").innerHTML="<b>Orchestrator lease:</b> "+esc(L.owner||"none")+
   (L.expires_at?" \u00b7 expires "+esc(fmtT(L.expires_at)):"")+
   " "+badge(L.expired?"expired":"active");
 document.getElementById("cards").innerHTML=(d.agents||[]).map(a=>
  '<div class="card"><div class="nm">'+esc(a.name)+" "+(a.configured?'<span class="badge ok">configured</span>':'<span class="badge warn">not configured</span>')+"</div>"+
  '<div class="kv"><b>current</b><span class="mono">'+esc(a.current_task||"\u2014")+"</span>"+
  "<b>last activity</b><span>"+esc(fmtT(a.last_activity))+"</span>"+
  "<b>done</b><span>"+(a.done||0)+"</span><b>errors</b><span>"+(a.errors||0)+"</span>"+
  "<b>avg duration</b><span>"+(a.avg_duration_secs!=null?a.avg_duration_secs+"s":"\u2014")+"</span></div></div>").join("");
 const C=d.counts||{};
 document.getElementById("counts").innerHTML=
  "<span>jobs: <b>"+(C.jobs_total||0)+"</b></span><span>messages: <b>"+(C.messages_total||0)+"</b></span>"+
  Object.entries(C.by_agent||{}).map(([k,v])=>"<span>"+esc(k)+": "+v+"</span>").join("")+
  Object.entries(C.by_status||{}).map(([k,v])=>"<span>"+esc(k)+": "+v+"</span>").join("");
 document.getElementById("tasks").innerHTML="<tr><th>id</th><th>agent</th><th>kind</th><th>summary</th><th>status</th><th>started</th><th>dur</th></tr>"+
  (d.tasks||[]).map(t=>"<tr><td class='mono'>"+esc(t.id)+"</td><td>"+esc(t.agent)+"</td><td>"+esc(t.kind)+"</td><td>"+esc(t.summary)+"</td><td>"+badge(t.status)+"</td><td>"+esc(fmtT(t.started_at))+"</td><td>"+(t.duration_secs!=null?t.duration_secs+"s":"\u2014")+"</td></tr>").join("");
 document.getElementById("msgs").innerHTML="<tr><th>from</th><th>to</th><th>type</th><th>subject</th><th>status</th><th>time</th></tr>"+
  (d.messages||[]).map(m=>"<tr><td>"+esc(m.from)+"</td><td>"+esc(m.to)+"</td><td>"+esc(m.type)+"</td><td>"+esc(m.subject)+"</td><td>"+badge(m.status)+"</td><td>"+esc(fmtT(m.time))+"</td></tr>").join("");
 document.getElementById("errs").innerHTML="<tr><th>id</th><th>agent</th><th>status</th><th>summary</th><th>time</th></tr>"+
  (d.recent_errors||[]).map(t=>"<tr><td class='mono'>"+esc(t.id)+"</td><td>"+esc(t.agent)+"</td><td>"+badge(t.status)+"</td><td>"+esc(t.summary)+"</td><td>"+esc(fmtT(t.started_at))+"</td></tr>").join("")||"<tr><td colspan=5>none</td></tr>";
 document.getElementById("audit").textContent=(d.audit_log_tail||[]).map(r=>typeof r==="string"?r:[r.ts,r.event,r.id,r.agent,r.status].filter(x=>x!=null).join("  ")).join("\\n")||"(no audit log)";
}
refresh();setInterval(refresh,10000);
</script></body></html>
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "AgentDashboard/1.0"

    def _send(self, code, body, ctype):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _host_allowed(self):
        # A web page can point its own domain at 127.0.0.1 and read this server (DNS
        # rebinding). Allow this machine, Tailscale names, and any names you list.
        host = (self.headers.get("Host") or "").lower()
        name = re.sub(r":\d+$", "", host)
        extra = os.environ.get("DASHBOARD_ALLOWED_HOSTS", "").lower().split(",")
        return (name in ("127.0.0.1", "localhost", "[::1]") or name.endswith(".ts.net")
                or host in [h.strip() for h in extra if h.strip()])

    def do_GET(self):
        if not self._host_allowed():
            return self._send(403, "host not allowed", "text/plain; charset=utf-8")
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path in ("/dashboard", "/"):
            self._send(200, PAGE, "text/html; charset=utf-8")
        elif path in ("/dashboard/api/status", "/api/status"):
            try:
                status = redact_obj(build_status())
                self._send(200, json.dumps(status), "application/json; charset=utf-8")
            except Exception as e:
                self._send(500, json.dumps({"error": redact(str(e))}), "application/json")
        else:
            self._send(404, "not found", "text/plain; charset=utf-8")

    def log_message(self, fmt, *args):
        pass


def main():
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    print("agent dashboard listening on http://%s:%d/dashboard" % (HOST, PORT), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
