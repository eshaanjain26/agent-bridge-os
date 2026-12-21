#!/usr/bin/env python3
"""Persistent lane queue for Agent Bridge. Stdlib only, SQLite WAL."""
import json, sqlite3, threading, time, uuid
from pathlib import Path

class QueueFull(Exception): pass
class DuplicateJob(Exception):
    def __init__(self, job): self.job=job

class BridgeQueue:
    def __init__(self, path, max_depth=200, lane_depth=50):
        self.path=str(path); self.max_depth=max_depth; self.lane_depth=lane_depth
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._local=threading.local()
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS jobs(
         id TEXT PRIMARY KEY, agent TEXT NOT NULL, lane TEXT NOT NULL, kind TEXT NOT NULL,
         instruction TEXT NOT NULL, payload_json TEXT NOT NULL, status TEXT NOT NULL,
         priority INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
         max_attempts INTEGER NOT NULL DEFAULT 1, parent_id TEXT, chunk_index INTEGER,
         chunk_count INTEGER, idempotency_key TEXT UNIQUE, created_at REAL NOT NULL,
         updated_at REAL NOT NULL, available_at REAL NOT NULL, lease_owner TEXT,
         lease_expires REAL, heartbeat_at REAL, started_at REAL, finished_at REAL,
         result_json TEXT, error TEXT);
        CREATE INDEX IF NOT EXISTS idx_jobs_claim ON jobs(status,lane,priority DESC,created_at);
        CREATE INDEX IF NOT EXISTS idx_jobs_parent ON jobs(parent_id,chunk_index);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,job_id TEXT,event TEXT,detail TEXT,ts REAL);
        """); self.db.commit()
    @property
    def db(self):
        if not hasattr(self._local,"conn"):
            conn=sqlite3.connect(self.path, timeout=30); conn.row_factory=sqlite3.Row
            conn.execute("PRAGMA busy_timeout=30000"); self._local.conn=conn
        return self._local.conn
    def _event(self,jid,event,detail=""):
        self.db.execute("INSERT INTO events(job_id,event,detail,ts) VALUES(?,?,?,?)",(jid,event,str(detail)[:500],time.time()))
    def _row(self,r):
        if not r: return None
        d=dict(r); d["payload"]=json.loads(d.pop("payload_json") or "{}")
        d["result"]=json.loads(d.pop("result_json")) if d.get("result_json") else None
        return d
    def get(self,jid): return self._row(self.db.execute("SELECT * FROM jobs WHERE id=?",(jid,)).fetchone())
    def enqueue(self,task,priority=0,max_attempts=1,parent_id=None,chunk_index=None,chunk_count=None):
        now=time.time(); lane=task.get("lane") or task["agent"]; key=(task.get("payload") or {}).get("idempotency_key")
        with self.db:
            if key:
                old=self.db.execute("SELECT * FROM jobs WHERE idempotency_key=?",(key,)).fetchone()
                if old: raise DuplicateJob(self._row(old))
            depth=self.db.execute("SELECT COUNT(*) c FROM jobs WHERE status IN ('queued','running')").fetchone()["c"]
            lane_depth=self.db.execute("SELECT COUNT(*) c FROM jobs WHERE lane=? AND status IN ('queued','running')",(lane,)).fetchone()["c"]
            if depth>=self.max_depth or lane_depth>=self.lane_depth: raise QueueFull(f"backpressure depth={depth} lane={lane}:{lane_depth}")
            jid=task.get("id") or "job-"+uuid.uuid4().hex[:16]
            self.db.execute("""INSERT INTO jobs(id,agent,lane,kind,instruction,payload_json,status,priority,max_attempts,parent_id,chunk_index,chunk_count,idempotency_key,created_at,updated_at,available_at)
             VALUES(?,?,?,?,?,?,'queued',?,?,?,?,?,?,?,?,?)""",(jid,task["agent"],lane,task["kind"],task["instruction"],json.dumps(task.get("payload") or {}),priority,max(1,int(max_attempts)),parent_id,chunk_index,chunk_count,key,now,now,now))
            self._event(jid,"queued",lane)
        return self.get(jid)
    def enqueue_chunks(self,task,chunks):
        parent_id=task.get("id") or "job-"+uuid.uuid4().hex[:16]
        parent=dict(task,id=parent_id,instruction=f"chunked parent {len(chunks)}")
        self.enqueue(parent,chunk_count=len(chunks))
        # Parent is aggregate only; mark waiting so scheduler never claims it.
        with self.db: self.db.execute("UPDATE jobs SET status='waiting' WHERE id=?",(parent_id,))
        children=[]
        for i,text in enumerate(chunks):
            child=dict(task); child.pop("id",None); child["instruction"]=text
            p=dict(task.get("payload") or {}); p.pop("chunks",None); child["payload"]=p
            children.append(self.enqueue(child,parent_id=parent_id,chunk_index=i,chunk_count=len(chunks),
                                         max_attempts=(task.get("payload") or {}).get("max_attempts",1)))
        return self.get(parent_id),children
    def claim(self,worker,capacities,global_capacity=8,lease_secs=120):
        now=time.time()
        with self.db:
            running=self.db.execute("SELECT lane,COUNT(*) c FROM jobs WHERE status='running' GROUP BY lane").fetchall()
            counts={r["lane"]:r["c"] for r in running}
            if sum(counts.values())>=global_capacity: return None
            rows=self.db.execute("""SELECT * FROM jobs WHERE status='queued' AND available_at<=?
             ORDER BY priority DESC,created_at LIMIT 100""",(now,)).fetchall()
            for r in rows:
                if counts.get(r["lane"],0)>=capacities.get(r["lane"],1): continue
                if r["parent_id"] and r["chunk_index"]:
                    prev=self.db.execute("SELECT status FROM jobs WHERE parent_id=? AND chunk_index=?",(r["parent_id"],r["chunk_index"]-1)).fetchone()
                    if not prev or prev["status"]!="ok": continue
                cur=self.db.execute("""UPDATE jobs SET status='running',attempts=attempts+1,lease_owner=?,lease_expires=?,heartbeat_at=?,started_at=COALESCE(started_at,?),updated_at=?
                 WHERE id=? AND status='queued'""",(worker,now+lease_secs,now,now,now,r["id"]))
                if cur.rowcount:
                    self._event(r["id"],"claimed",worker); return self.get(r["id"])
        return None
    def heartbeat(self,jid,worker,lease_secs=120):
        now=time.time()
        with self.db:
            cur=self.db.execute("UPDATE jobs SET heartbeat_at=?,lease_expires=?,updated_at=? WHERE id=? AND status='running' AND lease_owner=?",(now,now+lease_secs,now,jid,worker))
        return bool(cur.rowcount)
    def complete(self,jid,worker,result):
        status=result.get("status","ok"); now=time.time()
        if status=="ok":
            with self.db:
                self.db.execute("UPDATE jobs SET status='ok',result_json=?,finished_at=?,updated_at=?,lease_owner=NULL WHERE id=? AND lease_owner=?",(json.dumps(result),now,now,jid,worker)); self._event(jid,"ok")
            self._refresh_parent(jid); return self.get(jid)
        return self.fail(jid,worker,result)
    def fail(self,jid,worker,result):
        job=self.get(jid); now=time.time(); retryable=bool((job["payload"] or {}).get("retryable"))
        dead=not retryable or job["attempts"]>=job["max_attempts"]
        status="dead_letter" if dead else "queued"; delay=min(300,5*(2**max(0,job["attempts"]-1)))
        with self.db:
            self.db.execute("UPDATE jobs SET status=?,result_json=?,error=?,available_at=?,finished_at=?,updated_at=?,lease_owner=NULL WHERE id=? AND lease_owner=?",
             (status,json.dumps(result),str(result.get("stderr_tail") or status)[:1000],now+delay,now if dead else None,now,jid,worker)); self._event(jid,status,result.get("status"))
        self._refresh_parent(jid); return self.get(jid)
    def _refresh_parent(self,jid):
        job=self.get(jid)
        if not job or not job["parent_id"]: return
        kids=[self._row(r) for r in self.db.execute("SELECT * FROM jobs WHERE parent_id=? ORDER BY chunk_index",(job["parent_id"],))]
        if any(k["status"]=="dead_letter" for k in kids): status="dead_letter"
        elif kids and all(k["status"]=="ok" for k in kids): status="ok"
        else: status="waiting"
        result={"status":status,"chunks":[{"id":k["id"],"index":k["chunk_index"],"status":k["status"],"result":k["result"]} for k in kids]}
        with self.db: self.db.execute("UPDATE jobs SET status=?,result_json=?,finished_at=?,updated_at=? WHERE id=?",(status,json.dumps(result),time.time() if status!="waiting" else None,time.time(),job["parent_id"]))
    def recover_stale(self):
        now=time.time(); recovered=[]
        rows=self.db.execute("SELECT * FROM jobs WHERE status='running' AND lease_expires<?",(now,)).fetchall()
        for r in rows:
            job=self._row(r); retryable=bool((job["payload"] or {}).get("retryable"))
            status="queued" if retryable and job["attempts"]<job["max_attempts"] else "dead_letter"
            with self.db:
                self.db.execute("UPDATE jobs SET status=?,lease_owner=NULL,available_at=?,updated_at=?,error='lease expired; outcome unknown' WHERE id=?",(status,now,now,job["id"])); self._event(job["id"],"recovered",status)
            recovered.append((job["id"],status)); self._refresh_parent(job["id"])
        return recovered
    def metrics(self):
        now=time.time(); by={}
        for r in self.db.execute("SELECT status,lane,COUNT(*) c,MIN(created_at) oldest,AVG(finished_at-started_at) avg_secs FROM jobs GROUP BY status,lane"):
            by.setdefault(r["status"],{})[r["lane"]]={"count":r["c"],"oldest_age_secs":round(now-r["oldest"],1) if r["oldest"] else None,"avg_duration_secs":round(r["avg_secs"],2) if r["avg_secs"] else None}
        return {"by_status_lane":by,"queue_depth":sum(v["count"] for s in ("queued","running","waiting") for v in by.get(s,{}).values()),
                "dead_letter":sum(v["count"] for v in by.get("dead_letter",{}).values())}
