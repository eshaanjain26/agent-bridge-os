"""Hub agents: presets, loading and validation of data/hub.json.

The API may change how an agent behaves but never what runs on this machine or
where a stored vendor key is sent: `cmd`, `key_env` and `cwd` come only from a
preset or a hand edit of hub.json.
"""
import json
import os
import re
import threading
from urllib.parse import urlsplit

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")


def _api(base_url, model, key_agent, key_env, per_minute=None, kind="openai"):
    return {"type": kind, "base_url": base_url, "model": model, "key_agent": key_agent,
            "key_env": key_env, "per_minute": per_minute}


PRESETS = {
    "demo": {"type": "demo", "specialty": "canned replies, no model is called"},
    "openrouter-free": _api("https://openrouter.ai/api/v1", "openrouter/free", "openrouter",
                            "OPENROUTER_API_KEY", 15),
    "gemini": _api("https://generativelanguage.googleapis.com/v1beta/openai",
                   "gemini-flash-lite-latest", "gemini", "GEMINI_API_KEY", 8),
    "groq": _api("https://api.groq.com/openai/v1", "openai/gpt-oss-20b", "", "GROQ_API_KEY", 8),
    "anthropic": _api("https://api.anthropic.com/v1", "claude-sonnet-5-6", "claude",
                      "ANTHROPIC_API_KEY", kind="anthropic"),
    "openai": _api("https://api.openai.com/v1", "", "codex", "OPENAI_API_KEY"),
    "deepseek": _api("https://api.deepseek.com", "", "deepseek", "DEEPSEEK_API_KEY"),
    "xai": _api("https://api.x.ai/v1", "", "grok", "XAI_API_KEY"),
    "ollama": _api("http://127.0.0.1:11434/v1", "llama3.2", "", ""),
    "openai-compatible": _api("http://127.0.0.1:1234/v1", "", "", ""),
    "claude-code": {"type": "cli", "output": "claude-stream",
                    "cmd": ["claude", "-p", "--output-format", "stream-json", "--verbose"]},
    "codex-cli": {"type": "cli", "output": "codex-json",
                  "cmd": ["codex", "exec", "--json", "--skip-git-repo-check", "-"]},
    # without --skip-trust it refuses to run headless in a folder it has not seen
    "gemini-cli": {"type": "cli", "cmd": ["gemini", "--skip-trust"]},
    # takes the prompt as an argument, so other programs on this machine can see it
    "hermes-cli": {"type": "cli", "cmd": ["hermes", "-z", "{prompt}"]},
    "remote": {"type": "remote", "specialty": "a worker on another machine pulls its jobs"},
}
# only these presets have no stored key, so their address is safe to change from the API
EDITABLE_URL = ("ollama", "openai-compatible")

# name: (default, lowest, highest)
NUMBERS = {"concurrency": (1, 1, 32), "per_minute": (None, 1, 10000),
           "daily_token_budget": (0, 0, 10 ** 9), "timeout_s": (270, 5, 299)}
PRICES = ("price_in", "price_out")      # US dollars per million tokens; unset = unknown
FREE_PRESETS = ("demo", "openrouter-free", "ollama")
API_FIELDS = (("enabled", "model", "specialty", "fallbacks", "base_url")
              + tuple(NUMBERS) + PRICES)


class ConfigError(ValueError):
    pass


def takes_key(preset):
    """API presets with a fixed address: a key saved for them can only reach that vendor."""
    return PRESETS[preset]["type"] in ("openai", "anthropic") and preset not in EDITABLE_URL


def secret_id(name, preset):
    # the preset is part of the id, so a re-created agent never sends a key to another vendor
    return "hub:%s:%s" % (name, preset)


def check_url(url):
    parts = urlsplit(str(url))
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username:
        raise ConfigError("base_url must be an http(s) address.")
    return str(url).rstrip("/")


def resolve(name, entry):
    """One hub.json entry -> complete agent settings, or raise ConfigError."""
    if not NAME_RE.fullmatch(name):
        raise ConfigError("Agent names use lower case letters, digits and dashes.")
    if not isinstance(entry, dict):
        raise ConfigError("settings must be an object.")
    preset = entry.get("preset")
    if not isinstance(preset, str) or preset not in PRESETS:
        raise ConfigError("preset must be one of: %s." % ", ".join(PRESETS))
    agent = {"enabled": True, "model": "", "specialty": "", "fallbacks": [], "cmd": None,
             "base_url": "", "key_agent": "", "key_env": "", "output": "", "cwd": ""}
    agent.update({k: v[0] for k, v in NUMBERS.items()})
    agent.update({name: 0 if preset in FREE_PRESETS else None for name in PRICES})
    agent.update(PRESETS[preset])
    agent.update(entry)
    agent["name"] = name
    # the type decides what gets executed, so it cannot be changed away from the preset
    agent["type"] = PRESETS[preset]["type"]
    for field, (_, low, high) in NUMBERS.items():
        value = agent[field]
        if value is None and NUMBERS[field][0] is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ConfigError("%s must be a whole number from %d to %d." % (field, low, high))
    for field in PRICES:
        value = agent[field]
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))
                                  or not 0 <= value <= 10_000):
            raise ConfigError("%s must be a price per million tokens." % field)
    if not isinstance(agent["enabled"], bool):
        raise ConfigError("enabled must be true or false.")
    for field in ("model", "specialty", "key_env", "cwd"):
        if not isinstance(agent[field], str) or len(agent[field]) > 300:
            raise ConfigError("%s must be short text." % field)
    chain = agent["fallbacks"]
    if (not isinstance(chain, list) or name in chain or len(set(map(str, chain))) != len(chain)
            or not all(isinstance(a, str) and NAME_RE.fullmatch(a) for a in chain)):
        raise ConfigError("fallbacks must be a list of other agent names.")
    if agent["type"] in ("openai", "anthropic"):
        agent["base_url"] = check_url(agent["base_url"])
    if agent["type"] == "cli":
        cmd = agent["cmd"]
        if not (isinstance(cmd, list) and cmd and all(isinstance(c, str) for c in cmd)):
            raise ConfigError("cmd must be a list of strings.")
    return agent


class HubConfig:
    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        self._stamp = None
        self._loaded = ({}, [])

    def _raw(self):
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            return {}
        agents = data.get("agents", {}) if isinstance(data, dict) else None
        if not isinstance(agents, dict):
            raise ValueError("agents must be an object")
        return agents

    def load(self):
        """({name: agent}, problems). A bad entry is skipped and reported."""
        with self.lock:
            try:
                info = os.stat(self.path)
                stamp = (info.st_mtime_ns, info.st_size)
            except FileNotFoundError:
                stamp = None
            if stamp != self._stamp:
                agents, problems = {}, []
                try:
                    for name, entry in self._raw().items():
                        try:
                            agents[name] = resolve(name, entry)
                        except ConfigError as error:
                            problems.append("%s: %s" % (name[:40], error))
                except ValueError:
                    problems.append("hub.json is not valid. No hub agents are loaded.")
                self._loaded, self._stamp = (agents, problems), stamp
            return self._loaded

    def agents(self):
        return self.load()[0]

    def _save(self, agents):
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"agents": agents}, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, self.path)
        self._stamp = None

    def update(self, name, body):
        """Create (needs "preset") or change an agent from an API request."""
        with self.lock:
            try:
                raw = self._raw()
            except ValueError:
                raise ConfigError("Fix hub.json by hand first; saving would overwrite it.")
            unknown = sorted(set(body) - set(API_FIELDS) - {"preset"})
            if unknown:
                raise ConfigError("Cannot be set here: %s. Edit hub.json." % ", ".join(unknown)[:200])
            entry = raw.get(name)
            if entry is None:
                entry = {"preset": body.get("preset")}
            elif "preset" in body and body["preset"] != entry.get("preset"):
                raise ConfigError("Delete the agent to change its preset.")
            entry = dict(entry, **{k: v for k, v in body.items() if k != "preset"})
            if "base_url" in body and entry.get("preset") not in EDITABLE_URL:
                raise ConfigError("The address of this preset is fixed, so its key stays safe.")
            agent = resolve(name, entry)
            raw[name] = entry
            self._save(raw)
            return agent

    def delete(self, name):
        with self.lock:
            try:
                raw = self._raw()
            except ValueError:
                raise ConfigError("Fix hub.json by hand first; saving would overwrite it.")
            if raw.pop(name, None) is None:
                return False
            self._save(raw)
            return True
