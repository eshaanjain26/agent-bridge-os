"""Poller for GET /api/orchestrator?after=<seq>. One poll() call = one fetch, no loop, no retry.

- last seq is persisted after each handled notice (atomic write), so restarts resume.
- notices with seq <= last_seq are skipped (idempotent against replays).
- if the handler raises or returns "unknown", the poller HOLDS on that seq: nothing
  after it is processed and nothing is re-run until a human calls release().
  External actions are never retried automatically.
"""
import json
import os
import urllib.request


def http_fetch(base, after, timeout=10, token=None):
    url = "%s/api/orchestrator?after=%d" % (base.rstrip("/"), after)
    headers = {"Authorization": "Bearer " + token} if token else {}
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
        return json.load(r)


class FeedPoller:
    def __init__(self, state_path, fetch, handler):
        self.path, self.fetch, self.handler = state_path, fetch, handler
        self.state = {"last_seq": 0, "hold": None}
        if os.path.exists(state_path):
            with open(state_path) as f:
                self.state.update(json.load(f))

    def _save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.state, f)
        os.replace(tmp, self.path)

    @property
    def last_seq(self):
        return self.state["last_seq"]

    @property
    def hold(self):
        return self.state["hold"]

    def release(self, skip=False):
        """Human decision after checking the outcome. skip=True marks the held seq as done;
        skip=False clears the hold so the notice is fetched and handled again."""
        h = self.state["hold"]
        if h and skip:
            self.state["last_seq"] = h["seq"]
        self.state["hold"] = None
        self._save()

    def poll(self):
        if self.state["hold"]:
            return {"status": "held", "hold": self.state["hold"], "handled": 0}
        try:
            feed = self.fetch(self.last_seq)
        except Exception as e:   # no retry; the caller decides when to poll again
            return {"status": "fetch_failed", "error": str(e), "handled": 0}
        handled = 0
        for n in feed.get("notices", []):
            if n["seq"] <= self.last_seq:
                continue
            try:
                outcome = self.handler(n)
            except Exception as e:
                outcome, err = "unknown", str(e)
            else:
                err = "handler reported unknown outcome"
            if outcome == "unknown":
                self.state["hold"] = {"seq": n["seq"], "error": err}
                self._save()
                return {"status": "held", "hold": self.state["hold"], "handled": handled}
            self.state["last_seq"] = n["seq"]
            self._save()
            handled += 1
        return {"status": "ok", "handled": handled}
