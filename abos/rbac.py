"""Roles and bearer tokens. Off until the first user is added.

Only token hashes are stored, in <data>/users.json. A damaged file denies
everyone rather than switching checks off.
"""
import hashlib
import hmac
import json
import os
import re
import secrets

ROLES = {
    # sees only their own hub work and usage; no shared board, audit or settings
    "member": {"own", "submit", "report"},
    "viewer": {"read"},
    "worker": {"read", "work", "report"},
    "operator": {"read", "work", "submit", "audit", "report", "approve"},
    "admin": {"read", "work", "submit", "audit", "admin", "report", "approve"},
}


class Users:
    def __init__(self, data_dir):
        self.path = os.path.join(data_dir, "users.json")

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            return {}
        if not isinstance(data, dict) or not all(
                isinstance(u, dict) and u.get("role") in ROLES and isinstance(u.get("hash"), str)
                and isinstance(u.get("agent", ""), str) for u in data.values()):
            raise ValueError("users.json is damaged")
        return data

    def _save(self, data):
        os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
        fd = os.open(self.path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
        os.replace(self.path + ".tmp", self.path)

    def enabled(self):
        try:
            return bool(self._load())
        except ValueError:
            return True

    def add(self, name, role, agent=None):
        """Returns the token. It is shown once and cannot be recovered.

        A worker token acts for one agent only: `agent`, or else the user name."""
        # fullmatch, not $, which also matches before a final newline
        if not re.fullmatch(r"[\w.-]{1,40}", name or ""):
            raise ValueError("name must be 1-40 letters, digits, dot, dash or underscore")
        if role not in ROLES:
            raise ValueError("role must be one of: %s" % ", ".join(ROLES))
        # ABOS_TOKEN acts under this name, and hub data is kept apart by name
        if name == "owner" and role != "admin":
            raise ValueError("the name owner is ABOS_TOKEN's, so only an admin may have it")
        if agent is not None:
            if role != "worker":
                raise ValueError("only a worker is bound to an agent")
            if not re.fullmatch(r"[\w.-]{1,40}", agent):
                raise ValueError("agent must be 1-40 letters, digits, dot, dash or underscore")
        data = self._load()
        if name in data:
            raise ValueError("user already exists")
        if not data and role != "admin":
            raise ValueError("the first user must be an admin")
        token = "abos_" + secrets.token_urlsafe(32)
        data[name] = {"role": role, "hash": _hash(token)}
        if agent is not None:
            data[name]["agent"] = agent
        self._save(data)
        return token

    def remove(self, name):
        data = self._load()
        if name not in data:
            raise ValueError("unknown user")
        del data[name]
        if data and not any(u["role"] == "admin" for u in data.values()):
            raise ValueError("cannot remove the last admin while other users exist")
        self._save(data)

    def list(self):
        return {name: user["role"] for name, user in self._load().items()}

    def agent_of(self, name):
        """The one agent this worker may act for."""
        return self._load()[name].get("agent") or name

    def authenticate(self, header):
        """(name, role) for an "Authorization: Bearer ..." value, else None."""
        if not header or not header.startswith("Bearer "):
            return None
        digest = _hash(header[7:].strip())
        try:
            users = self._load()
        except ValueError:
            return None
        for name, user in users.items():
            if hmac.compare_digest(digest, user["hash"]):
                return name, user["role"]
        return None


def _hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def refusal(who, agent=""):
    """Why this (name, role) may not sign in, else None. For users added before `Users.add`
    refused their names: each would pass for someone else wherever people are told apart by
    name. An admin gains nothing that way and may be the only one, so is let in. `agent` is
    the one a worker acts for."""
    name, role = who
    if role == "admin":
        return None
    if name.rstrip("\n") == "owner":
        return ("The name owner is ABOS_TOKEN's. An admin must remove this user and add "
                "it again under another name.")
    if name.endswith("\n"):
        return ("This user name ends in a line break, so it reads as another name. An admin "
                "must remove this user and add it again without it.")
    if role == "worker" and agent.endswith("\n"):
        return ("This worker's agent name ends in a line break, so it reads as another agent. "
                "An admin must remove this user and add it again without it.")
    return None


def allows(role, permission):
    if permission is None:
        return role in ROLES
    if permission == "hub-read":
        return bool({"read", "own"} & ROLES.get(role, set()))
    return permission in ROLES.get(role, ())


def permission_for(method, path):
    """Permission needed for a route on the main server. Unknown writes need admin."""
    if method == "GET":
        if path in ("/api/me", "/api/health"):
            return None                        # any signed-in user
        if path.startswith("/api/hub/"):
            return "hub-read"
        return "audit" if path.startswith("/api/audit") else "read"
    if path in ("/api/needs", "/api/ledger") or re.match(r"^/api/needs/[\w-]+/authorize$", path):
        return "work"
    if re.match(r"^/api/needs/[\w-]+/(answer|approve|deny|cancel|retry|override|reassign|pause)$", path):
        return "approve"
    if path == "/api/hub/trace":
        return "report"
    if path.startswith("/api/hub/worker/"):
        return "work"
    if path in ("/api/hub/chat", "/api/hub/jobs", "/api/hub/runs", "/api/hub/requeue-dead") \
            or re.match(r"^/api/hub/jobs/[\w-]+/(priority|cancel|requeue)$", path):
        return "submit"
    if path == "/api/claim" or re.match(r"^/api/tasks/[\w-]+/(heartbeat|complete|fail|checkpoint)$",
                                        path):
        return "work"
    if path in ("/api/tasks", "/api/vault/notes", "/api/demo", "/api/demo/clear", "/api/command"):
        return "submit"
    return "admin"
