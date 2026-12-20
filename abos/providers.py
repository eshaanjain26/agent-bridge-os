"""Agent catalogue, CLI detection and API key validation."""
import os
import shutil
import urllib.error
import urllib.request

AGENTS = [
    {"id": "muse", "name": "Muse", "vendor": "Muse", "cli": ["muse"], "validate": None,
     "install": ["Follow your Muse vendor's instructions. No public install steps are verified here."],
     "signin": ["Sign in as your vendor describes."], "docs": ""},
    {"id": "hermes", "name": "Hermes", "vendor": "Nous Research", "cli": ["hermes"], "validate": None,
     "install": ["Follow the README at github.com/NousResearch/hermes-agent."],
     "signin": ["Run: hermes setup"], "docs": "https://github.com/NousResearch/hermes-agent"},
    {"id": "claude", "name": "Claude Code", "vendor": "Anthropic", "cli": ["claude"],
     "validate": {"url": "https://api.anthropic.com/v1/models", "header": "x-api-key",
                  "prefix": "", "extra": {"anthropic-version": "2023-06-01"}},
     "install": ["Run: npm install -g @anthropic-ai/claude-code"],
     "signin": ["Run: claude, then follow the sign-in prompt."],
     "docs": "https://docs.claude.com/en/docs/claude-code/overview"},
    {"id": "gemini", "name": "Gemini", "vendor": "Google", "cli": ["gemini"],
     "validate": {"url": "https://generativelanguage.googleapis.com/v1beta/models",
                  "header": "x-goog-api-key", "prefix": "", "extra": {}},
     "install": ["Run: npm install -g @google/gemini-cli"],
     "signin": ["Run: gemini, then choose a sign-in method."],
     "docs": "https://github.com/google-gemini/gemini-cli"},
    {"id": "deepseek", "name": "DeepSeek", "vendor": "DeepSeek", "cli": ["deepseek"],
     "validate": {"url": "https://api.deepseek.com/models", "header": "Authorization",
                  "prefix": "Bearer ", "extra": {}},
     "install": ["API based. No CLI is required."],
     "signin": ["Create an API key at platform.deepseek.com and paste it below."],
     "docs": "https://api-docs.deepseek.com"},
    {"id": "codex", "name": "Codex", "vendor": "OpenAI", "cli": ["codex"],
     "validate": {"url": "https://api.openai.com/v1/models", "header": "Authorization",
                  "prefix": "Bearer ", "extra": {}},
     "install": ["Run: npm install -g @openai/codex"], "signin": ["Run: codex login"],
     "docs": "https://github.com/openai/codex"},
    {"id": "grok", "name": "Grok", "vendor": "xAI", "cli": ["grok"],
     "validate": {"url": "https://api.x.ai/v1/models", "header": "Authorization",
                  "prefix": "Bearer ", "extra": {}},
     "install": ["Check the xAI docs for the current CLI. The API key alone is enough for API use."],
     "signin": ["Create an API key at console.x.ai and paste it below."], "docs": "https://docs.x.ai"},
    {"id": "openrouter", "name": "OpenRouter", "vendor": "OpenRouter", "cli": ["openrouter"],
     "validate": {"url": "https://openrouter.ai/api/v1/key", "header": "Authorization",
                  "prefix": "Bearer ", "extra": {}},
     "install": ["API based. No CLI is required."],
     "signin": ["Create an API key at openrouter.ai/keys and paste it below."],
     "docs": "https://openrouter.ai/docs"},
]

BY_ID = {spec["id"]: spec for spec in AGENTS}

EXTRA_PATHS = ["~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "~/.npm-global/bin"]


def detect_cli(agent_id):
    search = os.environ.get("PATH", "") + os.pathsep + os.pathsep.join(
        os.path.expanduser(p) for p in EXTRA_PATHS)
    for name in BY_ID[agent_id]["cli"]:
        found = shutil.which(name, path=search)
        if found:
            return found
    return ""


def check_format(key):
    if not isinstance(key, str) or not 8 <= len(key) <= 512:
        return "Key must be 8 to 512 characters."
    if any(not 33 <= ord(ch) <= 126 for ch in key):
        return "Key must be printable ASCII with no spaces or line breaks."
    return ""


def mask(key):
    return "\u2022" * 8 + key[-4:] if len(key) >= 12 else "\u2022" * 8


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # never forward a key to another host


def live_check(agent_id, key, timeout=12):
    """Return (status, detail, ratelimits). status: valid, invalid, unreachable, unsupported.

    Sends the key only to the vendor's own endpoint. Never echoes the key.
    """
    spec = BY_ID[agent_id]["validate"]
    if not spec:
        return "unsupported", "No live check is available for this agent.", {}
    headers = {spec["header"]: spec["prefix"] + key, "User-Agent": "agent-bridge-os"}
    headers.update(spec["extra"])
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(urllib.request.Request(spec["url"], headers=headers), timeout=timeout) as reply:
            limits = {k.lower(): v for k, v in reply.headers.items() if "ratelimit" in k.lower()}
            return "valid", "Vendor accepted the key.", limits
    except urllib.error.HTTPError as error:
        if error.code in (400, 401, 403):
            return "invalid", "Vendor rejected the key (HTTP %d)." % error.code, {}
        return "unreachable", "Vendor returned HTTP %d." % error.code, {}
    except Exception as error:  # class name only: messages could include request data
        return "unreachable", "Could not reach the vendor (%s)." % type(error).__name__, {}
