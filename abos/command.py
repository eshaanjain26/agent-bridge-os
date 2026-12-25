"""Chat and voice commands: abort, modify, update and status for tasks.

Text is parsed by fixed rules, never by a model. A command that changes a task
is previewed first and runs only when the same text is sent back with confirm
and the task id from the preview, so a misheard word cannot act on its own.
Every change is written to the audit log, which is what the orchestrator reads.
"""
import re

from . import providers
from .tasks import ACTIVE, TaskError, check_editable

HELP = ("Try: abort <task> | modify <task> to <new title> | brief <task>: <text> | "
        "reassign <task> to <agent> | update <task>: <note> | status [task]. "
        "<task> is an id, part of a title, or 'latest'.")
MAX_TEXT = 600
NOTICE_PREFIX = "command."

# verb -> (action, separators between the task and the value)
VERBS = {
    "abort": ("abort", ()), "cancel": ("abort", ()), "stop": ("abort", ()),
    "modify": ("title", (" to ",)), "rename": ("title", (" to ",)),
    "brief": ("brief", (":", " colon ", " with ")),
    "reassign": ("agent", (" to ",)),
    "update": ("note", (":", " colon ", " with ")), "tell": ("note", (":", " colon ", " that ")),
    "status": ("status", ()),
}


class CommandError(ValueError):
    pass


def _matches(ref, tasks):
    """Tasks that a spoken or typed reference could mean."""
    ref = ref.strip().strip("\"'").casefold()
    for candidate in (ref, re.sub(r"^(the )?(task )?", "", ref)):
        if not candidate:
            continue
        if candidate in ("latest", "last", "latest task", "last task"):
            return sorted(tasks, key=lambda t: t["created"])[-1:]
        found = [t for t in tasks if candidate in (t["id"], t["id"][5:])]
        if not found and re.match(r"^(task-)?[0-9a-f]{4,}$", candidate):
            prefix = candidate if candidate.startswith("task-") else "task-" + candidate
            found = [t for t in tasks if t["id"].startswith(prefix)]
        if not found:
            found = [t for t in tasks if t["title"].casefold() == candidate]
        if not found:
            found = [t for t in tasks if candidate in t["title"].casefold()]
        if found:
            return found
    return []


def _one(ref, tasks):
    found = _matches(ref, tasks)
    if not found:
        raise CommandError("No matching task for '%s'." % ref)
    if len(found) > 1:
        names = ", ".join("%s (%s)" % (t["id"][:13], t["title"][:40]) for t in found[:5])
        raise CommandError("'%s' matches %d tasks: %s. Use the id." % (ref, len(found), names))
    return found[0]


def _split(rest, separators, tasks):
    """(task, value). The longest left side that names a task wins, as titles may hold 'to'."""
    cuts = []
    for sep in separators:
        cuts += [(m.start(), m.end()) for m in re.finditer(re.escape(sep), rest, re.IGNORECASE)]
    error = None
    for start, end in sorted(cuts, reverse=True):
        ref, value = rest[:start].strip(), rest[end:].strip()
        if not ref or not value:
            continue
        try:
            return _one(ref, tasks), value
        except CommandError as problem:
            error = problem
    raise error or CommandError("Say which task and what to change. " + HELP)


def _agent_id(name):
    wanted = name.strip().casefold()
    for spec in providers.AGENTS:
        if wanted in (spec["id"], spec["name"].casefold()):
            return spec["id"]
    raise CommandError("Unknown agent '%s'." % name)


def parse(text, tasks):
    """(action, task or None, value). `tasks` is the task dictionary from the store."""
    text = " ".join(str(text or "").split())
    if len(text) > MAX_TEXT:
        raise CommandError("Command is too long.")
    text = re.sub(r"^please ", "", text, flags=re.IGNORECASE).rstrip(".!?")
    verb, _, rest = text.partition(" ")
    verb = verb.casefold().rstrip(",:")
    if verb not in VERBS:
        raise CommandError(HELP)
    action, separators = VERBS[verb]
    every = list(tasks.values())
    if action == "status":
        return action, _one(rest, every) if rest else None, ""
    live = [t for t in every if t["status"] in ACTIVE and not t["demo"]]
    if not rest:
        raise CommandError("Say which task. " + HELP)
    if action == "abort":
        return action, _one(rest, live), ""
    task, value = _split(rest, separators, live)
    return action, task, _agent_id(value) if action == "agent" else value


def _brief_view(task):
    return {k: task[k] for k in ("id", "title", "status", "agent")}


def _describe(action, task, value):
    name = "'%s' (%s, %s on %s)" % (task["title"], task["id"][:13], task["status"], task["agent"])
    text = {"abort": "Abort %s" % name,
            "title": "Rename %s to '%s'" % (name, value),
            "brief": "Replace the brief of %s with '%s'" % (name, value),
            "agent": "Reassign %s to %s" % (name, value),
            "note": "Send an update to %s: '%s'" % (name, value)}[action]
    if action in ("title", "brief", "agent") and task["status"] == "leased":
        text += ". This stops the current attempt and queues it again"
    elif action == "abort" and task["status"] == "leased":
        text += ". The worker is told to stop at its next report"
    return text + "."


def run(store, tasks, clean, body, actor=""):
    """Handle one POST /api/command body. `clean` redacts key-shaped strings."""
    channel = "voice" if body.get("channel") == "voice" else "chat"
    with store.lock:
        tasks.sweep()
        action, task, value = parse(clean(str(body.get("text") or "")), store.tasks())
        if action == "status":
            if task:
                reply = "'%s' is %s on %s, attempt %d of %d." % (
                    task["title"], task["status"], task["agent"], task["attempts"],
                    task["max_attempts"])
            else:
                live = [t for t in store.tasks().values()
                        if t["status"] in ACTIVE and not t["demo"]]
                reply = "%d open task(s)." % len(live) + "".join(
                    "\n%s  %s on %s  %s" % (t["id"][:13], t["status"], t["agent"], t["title"])
                    for t in sorted(live, key=lambda t: t["created"])[-20:])
            return {"action": action, "done": True, "reply": reply}
        if action in ("title", "brief", "agent"):
            check_editable(task)     # never preview a requeue that confirm would refuse
        if body.get("confirm") is not True:
            return {"action": action, "done": False, "task": _brief_view(task),
                    "reply": _describe(action, task, value)}
        if body.get("task_id") != task["id"]:
            raise TaskError("That command now points at a different task. Send it again.")
        was = task["status"]
        if action == "abort":
            task = tasks.abort(task["id"])
        elif action == "note":
            task = tasks.add_update(task["id"], value)
        else:
            task = tasks.modify(task["id"], **{action: value})
        store.audit(NOTICE_PREFIX + action, task=task["id"], agent=task["agent"], value=value[:600],
                    channel=channel, by=actor, was=was)
    done = {"abort": "Aborted", "note": "Update sent to"}.get(action, "Changed")
    return {"action": action, "done": True, "task": _brief_view(task),
            "reply": "%s '%s'. The orchestrator feed has it." % (done, task["title"])}


def notices(store, after=0, limit=100):
    """Command events for the orchestrator, oldest first. Pass back `next` as `after`."""
    rows = []
    for seq, row in enumerate(store.audit_rows(), 1):
        if seq > after and str(row.get("action", "")).startswith(NOTICE_PREFIX):
            item = {k: row.get(k, "") for k in ("ts", "task", "agent", "value", "channel", "by",
                                                "was")}
            item.update(seq=seq, action=row["action"][len(NOTICE_PREFIX):])
            rows.append(item)
    rows = rows[:limit]
    return {"notices": rows, "next": rows[-1]["seq"] if rows else after}
