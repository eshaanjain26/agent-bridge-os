"""Run one prompt on one agent: HTTP API (streamed), command line tool, or demo.

Streaming means a long answer never trips a fixed request timeout: the socket
only times out when the provider goes silent, and every job still has a hard
deadline. Failures are classified so the engine knows what to do next.
"""
import json
import os
import re
import signal
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

IDLE_TIMEOUT = 90           # seconds of silence before a stream counts as stalled
MAX_OUTPUT = 400_000        # characters
MAX_TOKENS = 8192           # required by the Anthropic API
LOOPBACK = ("127.0.0.1", "localhost", "::1")
# The account is out of allowance or credit: waiting seconds will not help.
EXHAUSTED = re.compile(
    r"insufficient[_ ](?:quota|credits?|balance|funds)|credit balance is too low|payment required|"
    r"out of credits|you['\u2019]ve hit your [\w\- ]{0,20}limit|usage limit (?:reached|exceeded)|"
    r"quota (?:exceeded|exhausted)|exceeded your current quota", re.I)
RESETS = re.compile(r"resets (\d{1,2})(?::(\d\d))?\s*([ap]m)\s*\(([\w/+\-]+)\)", re.I)
EXHAUSTED_WAIT_S = 1800     # when the provider gives no reset time


def reset_delay(text, now=None):
    """Seconds until a named reset time such as "resets 7:50am (Europe/Paris)", or None."""
    found = RESETS.search(text)
    if not found:
        return None
    try:
        from zoneinfo import ZoneInfo
        now = now or time.time()
        here = datetime.fromtimestamp(now, timezone.utc).astimezone(ZoneInfo(found.group(4)))
        hour = int(found.group(1)) % 12 + (12 if found.group(3).lower() == "pm" else 0)
        target = here.replace(hour=hour, minute=int(found.group(2) or 0), second=0, microsecond=0)
    except Exception:       # unknown zone, impossible time or no zone data
        return None
    if target <= here:
        target += timedelta(days=1)
    return int(target.timestamp() - now) + 30


def exhausted(detail, retry_after=None):
    return AgentError("exhausted", detail,
                      reset_delay(detail) or retry_after or EXHAUSTED_WAIT_S)


class AgentError(Exception):
    """kind: rate_limited, exhausted (out of allowance or credit), unavailable
    (provider down), fatal (needs a person),
    failed (this attempt), aborted (lease lost, cancelled or shutting down)."""

    def __init__(self, kind, detail, retry_after=None):
        super().__init__(detail)
        self.kind = kind
        self.detail = str(detail)[:800]
        self.retry_after = retry_after


class Reply:
    def __init__(self, text, input_tokens=None, output_tokens=None, source="measured",
                 cost_usd=None):
        self.text = text
        self.cost_usd = cost_usd    # only when the tool itself reports it
        if input_tokens is None or output_tokens is None:
            source = "unavailable"
        self.source = source
        self.input_tokens = input_tokens or 0
        self.output_tokens = output_tokens or 0


def estimate(prompt, text):
    return Reply(text, (len(prompt) + 3) // 4, (len(text) + 3) // 4, "estimate")


def run(agent, messages, key="", deadline=None, abort=None, on_text=None, cwd=None,
        on_event=None):
    """messages: [{"role": "system"|"user"|"assistant", "content": str}].

    on_event(kind, name, detail) receives the steps a command line agent takes."""
    deadline = deadline or time.monotonic() + agent["timeout_s"]
    abort = abort or (lambda: False)
    on_text = on_text or (lambda text: None)
    kind = agent["type"]
    if kind == "demo":
        return _demo(messages)
    if kind == "cli":
        return _cli(agent, _flatten(messages), deadline, abort, cwd,
                    on_event or (lambda *step: None), on_text)
    if kind in ("openai", "anthropic"):
        return _http(agent, messages, key, deadline, abort, on_text)
    raise AgentError("fatal", "agent type %s cannot run here" % kind)


def _flatten(messages):
    if len(messages) == 1:
        return messages[0]["content"]
    return "\n\n".join("%s: %s" % (m["role"].capitalize(), m["content"]) for m in messages)


def _demo(messages):
    prompt = messages[-1]["content"]
    if '"verdict"' in prompt:
        text = '{"verdict": "pass", "score": 8, "feedback": "Demo judge: nothing was checked."}'
    elif '"tasks"' in prompt:
        text = json.dumps({"tasks": [{"title": "Demo step A", "prompt": "Say hello."},
                                     {"title": "Demo step B", "prompt": "Say goodbye."}]})
    else:
        text = "Demo reply (no model was called): " + prompt[-200:]
    return estimate(_flatten(messages), text)


# ---- command line agents ---------------------------------------------

def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    proc.wait()


class _Steps:
    """Reads a tool's JSON lines as they appear: steps for the trace, then the answer."""

    def __init__(self, style, path, on_event, on_text):
        self.style, self.path, self.on_event, self.on_text = style, path, on_event, on_text
        self.offset, self.rest = 0, b""
        self.answer, self.error = None, ""
        self.spent = self.made = self.cost = None

    def poll(self):
        if self.style not in ("claude-stream", "codex-json"):
            return
        with open(self.path, "rb") as handle:
            handle.seek(self.offset)
            chunk = handle.read(4 * MAX_OUTPUT)
        self.offset += len(chunk)
        *lines, self.rest = (self.rest + chunk).split(b"\n")
        for line in lines:
            try:
                event = json.loads(line)
                if isinstance(event, dict):
                    getattr(self, "_" + self.style.split("-")[0])(event)
            except (ValueError, KeyError, TypeError, AttributeError):
                continue    # formats drift between tool versions; skip what we cannot read

    def _text(self, text):
        if text:
            self.on_event("message", "", text)
            self.on_text(text)

    def _claude(self, event):
        kind = event.get("type")
        if kind in ("assistant", "user"):
            content = event["message"]["content"]
            for block in content if isinstance(content, list) else []:
                if block.get("type") == "tool_use":
                    self.on_event("tool", block.get("name", ""), json.dumps(block.get("input")))
                elif block.get("type") == "tool_result":
                    self.on_event("tool_result", "error" if block.get("is_error") else "ok",
                                  str(block.get("content")))
                elif block.get("type") == "text" and kind == "assistant":
                    self._text(block.get("text"))
        elif kind == "result":
            self.answer, self.cost = event.get("result"), event.get("total_cost_usd")
            if event.get("is_error"):
                self.error = str(self.answer or event.get("subtype"))[:300]
            usage = event.get("usage") or {}
            if usage.get("input_tokens") is not None:
                self.spent = sum(usage.get(k) or 0 for k in (
                    "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
                self.made = usage.get("output_tokens")

    def _codex(self, event):
        kind = event.get("type")
        if kind == "item.completed":
            item = event["item"]
            what = item.get("type")
            if what in ("agent_message", "assistant_message"):
                self.answer = item.get("text")
                self._text(self.answer)
            else:
                self.on_event("tool", what or "step", json.dumps(
                    {k: v for k, v in item.items() if k not in ("id", "type")})[:2000])
        elif kind == "turn.completed":
            usage = event.get("usage") or {}
            self.spent, self.made = usage.get("input_tokens"), usage.get("output_tokens")
        elif kind in ("turn.failed", "error"):
            self.error = str(event.get("error") or event.get("message"))[:300]


def _cli(agent, prompt, deadline, abort, cwd, on_event, on_text):
    with tempfile.TemporaryDirectory(prefix="hub-") as tmp:
        paths = {n: os.path.join(tmp, n) for n in ("in", "out", "err")}
        with open(paths["in"], "w", encoding="utf-8") as handle:
            handle.write(prompt)
        # tools that do not read stdin take the prompt where the command says {prompt}
        cmd = [prompt if part == "{prompt}" else part for part in agent["cmd"]]
        cmd += ["--model", agent["model"]] if agent["model"] else []
        workdir = os.path.expanduser(agent["cwd"]) if agent["cwd"] else (cwd or tmp)
        os.makedirs(workdir, exist_ok=True)
        try:
            with open(paths["in"], "rb") as fin, open(paths["out"], "wb") as out, \
                    open(paths["err"], "wb") as err:
                proc = subprocess.Popen(cmd, stdin=fin, stdout=out, stderr=err, cwd=workdir,
                                        start_new_session=True)
        except OSError as error:
            raise AgentError("fatal", "cannot start %s: %s" % (cmd[0], type(error).__name__))
        steps = _Steps(agent["output"], paths["out"], on_event, on_text)
        try:
            while True:
                try:
                    proc.wait(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    pass
                steps.poll()
                if abort():
                    raise AgentError("aborted", "stopped")
                if time.monotonic() >= deadline:
                    raise AgentError("failed", "timeout: no answer before the deadline")
                if os.path.getsize(paths["out"]) > 4 * MAX_OUTPUT:
                    raise AgentError("failed", "output too large")
        finally:
            _kill_group(proc)       # also stops helpers the tool left behind

        def read(name, limit):
            with open(paths[name], "rb") as handle:
                if name == "err":
                    handle.seek(max(0, os.path.getsize(paths[name]) - limit))
                return handle.read(limit).decode("utf-8", "replace").strip()

        steps.poll()
        text = read("out", 4 * MAX_OUTPUT)
        if proc.returncode == 75:
            raise AgentError("rate_limited", "exit 75")
        if proc.returncode != 0:
            said = read("err", 800) + "\n" + text[:600]
            if EXHAUSTED.search(said):
                raise exhausted(said.strip())
            raise AgentError("failed", "exit %s: %s" % (proc.returncode, read("err", 800) or text[-800:]))
        if not text:
            raise AgentError("failed", "empty output")
        if steps.error:
            raise AgentError("failed", "the tool reported an error: %s" % steps.error)
        if isinstance(steps.answer, str) and steps.answer:
            answer = steps.answer[:MAX_OUTPUT]
            if steps.spent is None or steps.made is None:
                reply = estimate(prompt, answer)
            else:
                reply = Reply(answer, steps.spent, steps.made)
            reply.cost_usd = steps.cost
            return reply
        return estimate(prompt, text[:MAX_OUTPUT])


# ---- HTTP APIs --------------------------------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None     # never forward a key to another host


def _opener(url):
    handlers = [_NoRedirect()]
    if urlsplit(url).hostname in LOOPBACK:
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def _headers(agent, key):
    headers = {"Content-Type": "application/json", "User-Agent": "agent-bridge-os"}
    if agent["type"] == "anthropic":
        headers["anthropic-version"] = "2023-06-01"
        if key:
            headers["x-api-key"] = key
    elif key:
        headers["Authorization"] = "Bearer " + key
    return headers


def _retry_after(headers):
    try:
        return max(1, min(int(float(headers.get("Retry-After"))), 3600))
    except (TypeError, ValueError):
        return None


def classify(status, detail, retry_after=None):
    if status == 402 or (status in (400, 403, 429) and EXHAUSTED.search(detail)):
        return exhausted("HTTP %d %s" % (status, detail), retry_after)
    if status == 429:
        return AgentError("rate_limited", "HTTP 429 %s" % detail, retry_after)
    if status in (408, 409, 425) or status >= 500:
        return AgentError("unavailable", "HTTP %d %s" % (status, detail), retry_after)
    return AgentError("fatal", "HTTP %d %s" % (status, detail))


def _open(url, headers, data, timeout, secret):
    try:
        return _opener(url).open(urllib.request.Request(url, data=data, headers=headers),
                                 timeout=timeout)
    except urllib.error.HTTPError as error:
        try:
            detail = error.read(600).decode("utf-8", "replace")
        except OSError:
            detail = ""
        if secret:
            detail = detail.replace(secret, "[redacted]")
        raise classify(error.code, detail, _retry_after(error.headers))
    except (OSError, ValueError) as error:  # class name only: messages could echo the request
        raise AgentError("unavailable", "cannot reach the provider (%s)" % type(error).__name__)


def list_models(agent, key):
    reply = _open(agent["base_url"] + "/models", _headers(agent, key), None, 15, key)
    with reply:
        try:
            data = json.loads(reply.read(4_000_000))
            return sorted(str(m["id"]) for m in data["data"])[:1000]
        except (ValueError, KeyError, TypeError):
            raise AgentError("failed", "the provider sent an unreadable model list")


def _request(agent, messages):
    if not agent["model"]:
        raise AgentError("fatal", "no model is set for this agent")
    body = {"model": agent["model"], "stream": True}
    if agent["type"] == "anthropic":
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        body.update(max_tokens=MAX_TOKENS,
                    messages=[m for m in messages if m["role"] != "system"])
        if system:
            body["system"] = system
        return agent["base_url"] + "/messages", body
    body.update(messages=messages, stream_options={"include_usage": True})
    return agent["base_url"] + "/chat/completions", body


def _events(reply, deadline, abort):
    """Yield each JSON event of a server-sent event stream; "DONE" at the end marker."""
    while True:
        if abort():
            raise AgentError("aborted", "stopped")
        if time.monotonic() >= deadline:
            raise AgentError("failed", "timeout: the answer did not finish before the deadline")
        try:
            line = reply.readline(1_000_000)
        except (OSError, ValueError):
            raise AgentError("failed", "the stream stalled or broke")
        if not line:
            return
        if not line.startswith(b"data:"):
            continue
        data = line[5:].strip()
        if data == b"[DONE]":
            yield "DONE"
            return
        try:
            yield json.loads(data)
        except ValueError:
            continue


def _http(agent, messages, key, deadline, abort, on_text):
    if not key and (agent["key_agent"] or agent["key_env"]):
        raise AgentError("fatal", "no API key: add it in Setup or set %s" % agent["key_env"])
    url, body = _request(agent, messages)
    left = deadline - time.monotonic()
    if left <= 0:
        raise AgentError("failed", "timeout before the request was sent")
    reply = _open(url, _headers(agent, key), json.dumps(body).encode(),
                  min(IDLE_TIMEOUT, left), key)
    parts, size, spent, made, finished = [], 0, None, None, False
    anthropic = agent["type"] == "anthropic"
    with reply:
        if "text/event-stream" not in (reply.headers.get("Content-Type") or ""):
            return _whole(anthropic, reply, _flatten(messages))
        for event in _events(reply, deadline, abort):
            if event == "DONE":
                finished = True
                break
            if not isinstance(event, dict):
                continue
            if event.get("error"):
                message = str(event["error"])[:300]
                if key:
                    message = message.replace(key, "[redacted]")
                raise AgentError("unavailable", "stream error: %s" % message)
            piece = ""
            if anthropic:
                kind = event.get("type")
                if kind == "message_start":
                    usage = event.get("message", {}).get("usage", {})
                    spent = sum(usage.get(k) or 0 for k in (
                        "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
                elif kind == "content_block_delta":
                    piece = event.get("delta", {}).get("text") or ""
                elif kind == "message_delta":
                    made = event.get("usage", {}).get("output_tokens", made)
                elif kind == "message_stop":
                    finished = True
            else:
                for choice in event.get("choices") or []:
                    piece += (choice.get("delta") or {}).get("content") or ""
                    finished = finished or bool(choice.get("finish_reason"))
                usage = event.get("usage")
                if usage:
                    spent, made = usage.get("prompt_tokens"), usage.get("completion_tokens")
            if piece:
                parts.append(piece)
                size += len(piece)
                if size > MAX_OUTPUT:
                    raise AgentError("failed", "output too large")
                on_text("".join(parts[-200:]))
    text = "".join(parts)
    if not finished:
        raise AgentError("failed", "the stream ended early")
    if not text:
        raise AgentError("failed", "empty answer")
    if spent is None or made is None:
        return estimate(_flatten(messages), text)
    return Reply(text, spent, made)


def _whole(anthropic, reply, prompt):
    """A provider that ignored stream=true and sent one JSON object."""
    try:
        data = json.loads(reply.read(4 * MAX_OUTPUT))
        usage = data.get("usage") or {}
        if anthropic:
            text = "".join(b.get("text", "") for b in data["content"])
            spent, made = usage.get("input_tokens"), usage.get("output_tokens")
        else:
            text = data["choices"][0]["message"]["content"]
            spent, made = usage.get("prompt_tokens"), usage.get("completion_tokens")
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, OSError):
        raise AgentError("failed", "the provider sent an unreadable reply")
    if not text:
        raise AgentError("failed", "empty answer")
    return estimate(prompt, text) if spent is None or made is None else Reply(text, spent, made)
