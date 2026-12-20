"""One place for every config rule.

Used twice: strictly when the API changes settings (bad input is rejected), and
leniently when config.json is loaded (bad values fall back to defaults and are
reported, so a hand-edit mistake never takes the app down).
"""
from . import providers

# name: (default, lowest, highest). Task creation and the settings API share these.
LIMITS = {
    "max_concurrent": (1, 1, 100),
    "lease_seconds": (300, 1, 86400),
    "max_attempts": (3, 1, 20),
    "daily_token_budget": (0, 0, 10 ** 9),
}
MAX_MODEL = 80


def is_agent(value):
    return isinstance(value, str) and value in providers.BY_ID


def limit_problem(name, value):
    """Return '' if the value is acceptable, else a sentence saying why not."""
    if name not in LIMITS:
        return "Unknown limit: %s." % str(name)[:40]
    _, low, high = LIMITS[name]
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        return "Invalid limit: %s must be a whole number from %d to %d." % (name, low, high)
    return ""


def chain_problem(chain, agent_id=None):
    """A fallback chain is a list of distinct known agents, never the agent itself."""
    if not isinstance(chain, list) or not all(is_agent(a) for a in chain):
        return "Fallbacks must be a list of known agents."
    if agent_id in chain:
        return "Fallbacks must be other known agents."
    if len(set(chain)) != len(chain):
        return "Fallbacks must not repeat an agent."
    return ""


def clean_config(raw):
    """Turn whatever was in config.json into a complete config plus a list of problems."""
    problems = []
    if not isinstance(raw, dict):
        problems.append("config.json must hold an object. Defaults are in use.")
        raw = {}
    saved = raw.get("agents", {})
    if not isinstance(saved, dict):
        problems.append("agents must be an object.")
        saved = {}
    problems += ["Unknown agent ignored: %s." % name[:40] for name in saved if not is_agent(name)]

    agents = {}
    for spec in providers.AGENTS:
        agent_id = spec["id"]
        mine = saved.get(agent_id, {})
        if not isinstance(mine, dict):
            problems.append("%s: settings must be an object." % agent_id)
            mine = {}
        enabled = mine.get("enabled", False)
        if not isinstance(enabled, bool):
            problems.append("%s: enabled must be true or false." % agent_id)
            enabled = False
        model = mine.get("model", "")
        if not isinstance(model, str) or len(model) > MAX_MODEL:
            problems.append("%s: model must be text up to %d characters." % (agent_id, MAX_MODEL))
            model = ""
        chain = mine.get("fallbacks", [])
        problem = chain_problem(chain, agent_id)
        if problem:
            problems.append("%s: %s" % (agent_id, problem))
            chain = []
        limits = {name: rule[0] for name, rule in LIMITS.items()}
        given = mine.get("limits", {})
        if not isinstance(given, dict):
            problems.append("%s: limits must be an object." % agent_id)
            given = {}
        for name, value in given.items():
            problem = limit_problem(name, value)
            if problem:
                problems.append("%s: %s" % (agent_id, problem))
            else:
                limits[name] = value
        agents[agent_id] = {"enabled": enabled, "model": model, "fallbacks": chain, "limits": limits}

    folder = raw.get("bridge_jobs_dir", "")
    if not isinstance(folder, str):
        problems.append("bridge_jobs_dir must be text.")
        folder = ""
    vault = raw.get("vault_dir", "")
    if not isinstance(vault, str):
        problems.append("vault_dir must be text.")
        vault = ""
    return {"agents": agents, "bridge_jobs_dir": folder, "vault_dir": vault}, problems
