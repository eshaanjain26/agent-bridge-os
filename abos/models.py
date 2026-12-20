"""Decide which local models fit this machine, and load them without overcommitting.

Memory figures for a model are estimates (weights * 1.2 + 0.5 GB). Set
"footprint_gb" on a model once you have measured it. A model goes wholly into
one pool (GPU or system); partial GPU offload is not planned for.
"""
import json
import os
import urllib.request
from contextlib import contextmanager
from urllib.parse import urlsplit

from .hardware import GB

# Approximate download sizes, used only when the runtime cannot list installed
# models. Override with a "models" list in the config.
CATALOG = [
    {"name": "llama3.2:1b", "size_gb": 1.3},
    {"name": "llama3.2:3b", "size_gb": 2.0},
    {"name": "qwen2.5:7b", "size_gb": 4.7},
    {"name": "qwen2.5:14b", "size_gb": 9.0},
    {"name": "qwen2.5:32b", "size_gb": 20.0},
    {"name": "llama3.3:70b", "size_gb": 43.0},
]
DEFAULT_POLICY = {"reserve_fraction": 0.2, "reserve_min_gb": 2.5, "vram_fraction": 0.9}


class ModelTooLarge(Exception):
    """This machine can never hold the model."""


class NotEnoughMemory(Exception):
    """It could fit, but not right now. Try again later."""


def footprint(model):
    return float(model.get("footprint_gb") or round(model["size_gb"] * 1.2 + 0.5, 2))


def budgets(hw, policy=None):
    """Usable GB per pool."""
    policy = dict(DEFAULT_POLICY, **(policy or {}))
    total = hw.get("ram_total_gb")
    if not total:
        raise NotEnoughMemory("total RAM is unknown, so no model can be admitted")
    reserve = max(policy["reserve_min_gb"], total * policy["reserve_fraction"])
    pools = {"system": round(max(total - reserve, 0), 2)}
    vram = sum(g["vram_gb"] or 0 for g in hw.get("gpus", []) if not g["unified"])
    if vram:
        pools["gpu"] = round(vram * policy["vram_fraction"], 2)
    return pools


def available_models(configured=None, runtime=None):
    """(models, source): the config list, else what is installed, else the catalog."""
    if configured:
        return configured, "config"
    try:
        installed = (runtime or OllamaRuntime()).installed()
    except (OSError, ValueError, KeyError):
        installed = []
    return (installed, "installed") if installed else (CATALOG, "catalog")


def plan(hw, models=None, policy=None):
    """Which models can stay loaded together. Higher "priority" is placed first."""
    pools = budgets(hw, policy)
    free = dict(pools)
    resident, on_demand, too_large = [], [], []
    ranked = sorted(models or CATALOG, key=lambda m: (-m.get("priority", 0), -footprint(m)))
    for model in ranked:
        need = footprint(model)
        row = {"name": model["name"], "footprint_gb": need}
        if need > max(pools.values()):
            too_large.append(row)
            continue
        pool = next((p for p in ("gpu", "system") if p in free and need <= free[p]), None)
        if pool:
            free[pool] = round(free[pool] - need, 2)
            resident.append(dict(row, pool=pool))
        else:
            on_demand.append(row)
    return {"budgets_gb": pools, "resident": resident, "on_demand": on_demand,
            "too_large": too_large, "footprints": "estimated"}


class OllamaRuntime:
    """Talks to an Ollama server on this machine only."""

    def __init__(self, base="http://127.0.0.1:11434", keep_alive="10m"):
        if urlsplit(base).hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("the model runtime must be on this machine")
        self.base, self.keep_alive = base.rstrip("/"), keep_alive
        # A configured HTTP proxy must never see local prompts.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _call(self, path, body=None, timeout=280):
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(self.base + path, data=data,
                                         headers={"Content-Type": "application/json"})
        with self.opener.open(request, timeout=timeout) as reply:
            return json.loads(reply.read() or b"{}")

    def installed(self):
        return [{"name": m["name"], "size_gb": round(m["size"] / GB, 2)}
                for m in self._call("/api/tags", timeout=10).get("models", [])]

    def loaded(self):
        return [{"name": m["name"], "size_gb": round(m["size"] / GB, 2),
                 "pool": "gpu" if m.get("size_vram") else "system",
                 "expires": m.get("expires_at", "")}
                for m in self._call("/api/ps", timeout=10).get("models", [])]

    def load(self, name):
        self._call("/api/generate", {"model": name, "keep_alive": self.keep_alive})

    def unload(self, name):
        self._call("/api/generate", {"model": name, "keep_alive": 0})

    def generate(self, name, prompt, timeout=280):
        reply = self._call("/api/generate", {"model": name, "prompt": prompt, "stream": False,
                                             "keep_alive": self.keep_alive}, timeout)
        return reply["response"], {"input_tokens": reply.get("prompt_eval_count", 0),
                                   "output_tokens": reply.get("eval_count", 0)}


@contextmanager
def _file_lock(path):
    """Serialise load decisions across worker processes (POSIX)."""
    if not path:
        yield
        return
    try:
        import fcntl
    except ImportError:
        yield
        return
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


class ModelManager:
    def __init__(self, runtime, hardware, models=None, policy=None, lock_path=None):
        """`hardware` is a callable returning hardware.detect() output."""
        self.runtime, self.hardware = runtime, hardware
        self.models = {m["name"]: m for m in models or []}
        self.policy, self.lock_path = policy, lock_path

    def _spec(self, name):
        if name in self.models:
            return self.models[name]
        installed = {m["name"]: m for m in self.runtime.installed()}
        # The runtime lists an untagged model as "name:latest".
        for candidate in (name, name + ":latest"):
            if candidate in installed:
                return installed[candidate]
        raise ModelTooLarge("%s is not installed and not in the config" % name)

    def ensure(self, name):
        """Make `name` resident, evicting others only as needed."""
        spec = self._spec(name)
        name = spec["name"]
        need = footprint(spec)
        with _file_lock(self.lock_path):
            hw = self.hardware()
            pools = budgets(hw, self.policy)
            if need > max(pools.values()):
                raise ModelTooLarge("%s needs about %.1f GB; the largest pool is %.1f GB"
                                    % (name, need, max(pools.values())))
            loaded = self.runtime.loaded()
            for model in loaded:
                if model["name"] == name:
                    return {"model": name, "pool": model["pool"], "evicted": [], "loaded": False}
            pool = self._choose(pools, loaded, need)
            victims = self._victims(hw, pools, loaded, pool, need)
            for victim in victims:
                self.runtime.unload(victim["name"])
            self.runtime.load(name)
            return {"model": name, "pool": pool, "loaded": True,
                    "evicted": [v["name"] for v in victims]}

    def _choose(self, pools, loaded, need):
        """Prefer a pool with free room, then the fastest pool big enough."""
        fitting = [p for p in ("gpu", "system") if p in pools and need <= pools[p]]
        for pool in fitting:
            if need <= pools[pool] - sum(m["size_gb"] for m in loaded if m["pool"] == pool):
                return pool
        return fitting[0]

    def _victims(self, hw, pools, loaded, pool, need):
        mine = [m for m in loaded if m["pool"] == pool]
        used = sum(m["size_gb"] for m in mine)
        free = pools[pool] - used
        available = hw.get("ram_available_gb")
        if pool == "system" and available is not None:
            # Other programs may hold memory that the static budget does not see.
            free = min(free, available)
        # Lowest priority first, then the one closest to expiring (least recently used).
        order = sorted(mine, key=lambda m: (self.models.get(m["name"], {}).get("priority", 0),
                                            m.get("expires", "")))
        victims = []
        while need > free and order:
            victim = order.pop(0)
            victims.append(victim)
            free += victim["size_gb"]
        if need > free:
            raise NotEnoughMemory("needs about %.1f GB, only %.1f GB can be freed" % (need, free))
        return victims
