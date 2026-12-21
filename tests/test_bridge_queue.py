import sys, tempfile, time, unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parents[1]))
from bridge_queue import BridgeQueue, QueueFull, DuplicateJob
class T(unittest.TestCase):
 def setUp(self):
  self.q=BridgeQueue(Path(tempfile.mkdtemp())/"q.sqlite3",max_depth=3,lane_depth=2)
 def task(self,i,agent="hermes",**p): return {"id":f"j{i}","agent":agent,"kind":"instruction","instruction":"x","payload":p}
 def test_lane_capacity_parallel(self):
  self.q.enqueue(self.task(1));self.q.enqueue(self.task(2,"claude"))
  a=self.q.claim("w",{"hermes":1,"claude":1});b=self.q.claim("w",{"hermes":1,"claude":1})
  self.assertEqual({a["agent"],b["agent"]},{"hermes","claude"})
 def test_backpressure_idempotency(self):
  self.q.enqueue(self.task(1,idempotency_key="k"))
  with self.assertRaises(DuplicateJob): self.q.enqueue(self.task(2,idempotency_key="k"))
  self.q.enqueue(self.task(3));self.q.enqueue(self.task(4,"claude"))
  with self.assertRaises(QueueFull): self.q.enqueue(self.task(5,"codex"))
 def test_heartbeat_recovery_dlq(self):
  self.q.enqueue(self.task(1));j=self.q.claim("w",{"hermes":1},lease_secs=-1)
  self.assertEqual(self.q.recover_stale(),[("j1","dead_letter")])
  self.assertEqual(self.q.metrics()["dead_letter"],1)
 def test_retryable_resume(self):
  self.q.enqueue(self.task(1,retryable=True),max_attempts=2);self.q.claim("w",{"hermes":1},lease_secs=-1)
  self.assertEqual(self.q.recover_stale(),[("j1","queued")])
 def test_chunks_sequential_parent(self):
  parent,kids=self.q.enqueue_chunks(self.task(9),["a","b"])
  first=self.q.claim("w",{"hermes":2});self.assertEqual(first["chunk_index"],0)
  self.assertIsNone(self.q.claim("w",{"hermes":2}))
  self.q.complete(first["id"],"w",{"status":"ok","output":"a"})
  second=self.q.claim("w",{"hermes":2});self.assertEqual(second["chunk_index"],1)
  self.q.complete(second["id"],"w",{"status":"ok","output":"b"})
  self.assertEqual(self.q.get(parent["id"])["status"],"ok")
 def test_fail_retry_then_dlq(self):
  self.q.enqueue(self.task(1,retryable=True),max_attempts=1);self.q.claim("w",{"hermes":1})
  self.assertEqual(self.q.complete("j1","w",{"status":"timeout"})["status"],"dead_letter")
if __name__=="__main__":unittest.main()
