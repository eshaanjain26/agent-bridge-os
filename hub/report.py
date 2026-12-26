#!/usr/bin/env python3
"""Report what an agent outside the hub is doing, so it shows up in Activity.

As a Claude Code hook (reads the hook JSON on stdin):

  python3 /path/to/agent-bridge-os/hub/report.py --agent claude

From any other tool or script:

  python3 hub/report.py --agent muse --session plan-42 --kind message --detail "..."

It never fails or stalls the agent: two second timeout per network wait, five
seconds for a whole send, always exit 0. If the hub
is down, events are kept in ~/.agent-bridge/spool.jsonl and sent next time, but
only by a sender using the same token (or also none) as when they were kept.
"""
import argparse
import contextlib
import fcntl
import hmac
import http.client
import json
import os
import re
import stat
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SPOOL = os.path.expanduser("~/.agent-bridge/spool.jsonl")
MAX_SPOOL = 5_000_000
BATCH = 100
BATCH_BYTES = 256_000     # of encoded events in one send; the hub refuses a body over 1 MiB
MAX_DEPTH = 20      # events are flat; far deeper ones overflow json part way through a send
TOO_DEEP = "(nested too deep)"
FIELD_MAX = 4000    # of a text field as sent; the hub keeps no more of any
REPLY_MAX = 65536   # a hub reply is tiny; never read more of one than this
SEND_DEADLINE = 5.0  # seconds for a whole send and its reply
LOCK_WAIT = 1.0     # seconds; the lock is only held to change the spool, never while sending
APPEND_TRIES = 3    # writes of a line whose file is swapped away under it
HOOKS = {"UserPromptSubmit": "prompt", "PostToolUse": "tool", "PostToolUseFailure": "error",
         "Stop": "done", "SubagentStop": "done", "SessionStart": "started", "SessionEnd": "ended",
         "Notification": "note"}


def from_hook(data, agent):
    name = data.get("hook_event_name") or ""
    detail = data.get("tool_input") or data.get("prompt") or data.get("message") or ""
    if not isinstance(detail, str):
        try:
            detail = json.dumps(detail)
        except RecursionError:
            detail = TOO_DEEP
    return {"agent": agent, "session": data.get("session_id") or "unknown",
            "kind": HOOKS.get(name, "note"), "name": data.get("tool_name") or name,
            "detail": detail}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib reads a redirect's whole body, then follows a POST as a GET, which delivers
    nothing. So a redirect is left as an error, and the event is kept."""

    def redirect_request(self, *args):
        return None


def _read(reply):
    """The start of a reply, at most REPLY_MAX bytes, whatever size it says it is.
    IncompleteRead if it ends before its Content-Length."""
    body = reply.read(REPLY_MAX)
    if len(body) < REPLY_MAX and getattr(reply, "length", None):
        raise http.client.IncompleteRead(body)      # read(n) alone does not say so
    return body


def send(events, url, token):
    headers = {"Content-Type": "application/json", "X-ABOS": "1"}
    if token:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(url.rstrip("/") + "/api/hub/trace",
                                     data=json.dumps({"events": events}).encode(), headers=headers)
    with urllib.request.build_opener(_NoRedirect).open(request, timeout=2) as reply:
        return _read(reply)


def _changed(reply):
    """The ids the hub says it holds with other content; none if the reply does not say."""
    try:
        return {ident for ident in json.loads(reply)["changed"] if isinstance(ident, str)}
    except (ValueError, KeyError, TypeError, RecursionError):
        return set()


def _send_in_time(events, url, token):
    """send() and its reply, but TimeoutError after SEND_DEADLINE in all: the socket timeout is per read, so
    a reply sent a byte at a time never trips it. A refusal's reason is read here too, as
    error.refusal, so the deadline covers it. A thread left behind dies with the process."""
    failed, replies = [], []

    def run():
        try:
            try:
                replies.append(send(events, url, token))
            except urllib.error.HTTPError as error:
                error.refusal = _name_refusal(error)
                raise
        except BaseException as error:
            failed.append(error)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(SEND_DEADLINE)
    if thread.is_alive():
        raise TimeoutError("the hub took too long")     # an OSError: the event is kept
    if failed:
        raise failed.pop()      # not left in the list: that would be a reference cycle
    return replies[0]


def _clean(event):
    """A copy with every lone surrogate made U+FFFD (JSON can spell one, UTF-8 cannot) and no
    text field longer than the hub keeps, so a huge one cannot make the event too big to send."""
    event = json.loads(re.sub("[\ud800-\udfff]", "\ufffd", json.dumps(event, ensure_ascii=False)))
    for key in ("session", "kind", "name", "detail"):     # not agent: a token must match it
        if isinstance(event.get(key), str):
            event[key] = event[key][:FIELD_MAX]
    return event


def _too_deep(value):
    """Whether lists and objects nest more than MAX_DEPTH deep. Does not recurse."""
    level = [value]
    for _ in range(MAX_DEPTH + 1):
        level = [item for item in level if isinstance(item, (dict, list, tuple))]
        if not level:
            return False
        level = [child for item in level
                 for child in (item.values() if isinstance(item, dict) else item)]
    return True


def _parse(line):
    """A spool line's value; ValueError if it is not UTF-8, not JSON or nested too deep."""
    line.encode()   # fails on bytes that were not UTF-8; never send such a line
    try:
        value = json.loads(line)
    except RecursionError:
        raise ValueError(TOO_DEEP) from None
    if _too_deep(value):
        raise ValueError(TOO_DEEP)
    return value


def deliver(event, url, token, spool=SPOOL):
    # [value]: the event is a level itself, and a kept line must pass _parse
    event = _clean({key: TOO_DEEP if _too_deep([value]) else value
                    for key, value in event.items()})
    # the hub stores an id once, but stores an event with none again every time it is sent
    if not event.get("id"):
        event["id"] = uuid.uuid4().hex
    try:
        waiting = _waiting(spool)
        if any(_lacks_id(line, token) for line in waiting):
            _give_ids(spool, token)
            waiting = _waiting(spool)
    except FileNotFoundError:
        waiting = []
    except OSError as error:
        waiting = []
        print("report: waiting events in %s were not read (%s)"
              % (spool, error.strerror or error), file=sys.stderr)
    events, taken, unmarked, unusable = [], set(), set(), set()
    held = 0
    size = len(json.dumps(event))       # the new event always goes
    older = _older_copies(waiting, event["agent"], token)
    for line in waiting:
        if line in older:       # the hub keeps the first copy of an id it gets
            continue
        try:
            old = _parse(line)
            mark = old.pop("binding", None)
            # a worker token speaks for one agent, and the hub refuses a mixed batch
            other = bool(token) and old.get("agent") != event["agent"]
        except (ValueError, AttributeError, TypeError):
            continue
        if not isinstance(mark, str):
            unmarked.add(line)      # nobody knows whose it was, so nobody may send it
        elif mark == binding(old, token) and not old.get("agent"):
            unusable.add(line)      # ours, and no --agent can ever match or send it
        elif not (other or mark != binding(old, token) or len(events) >= BATCH - 1):
            if not (old.get("agent") and old.get("session")):
                unusable.add(line)  # the hub would refuse the whole batch, new event and all
                continue
            if not old.get("id"):       # no id could be written, so it waits
                held += 1
                continue
            old = _clean(old)
            length = len(json.dumps(old))       # as send() will encode it
            if size + length <= BATCH_BYTES:    # else it waits for a later send
                events.append(old)
                taken.add(line)
                size += length
    # an older copy leaves the spool along with the newer one that was sent for it
    taken.update(line for line, newest in older.items() if newest in taken)
    if held:
        print("report: %d waiting event(s) with no id not sent, as one could not be written into "
              "%s; left there" % (held, spool), file=sys.stderr)
    events.append(event)
    try:
        reply = _send_in_time(events, url, token)
    except urllib.error.HTTPError as error:
        refusal = error.refusal
        if refusal:     # sending it again cannot help, so say why and do not keep it
            print("report refused: %s (--agent takes your user name, or a worker token's agent)"
                  % refusal, file=sys.stderr)
            return
        if error.code in (400, 413):      # the hub will never accept these; do not keep them
            print("report: this event was NOT kept: the hub refused it (HTTP %d)" % error.code,
                  file=sys.stderr)
            return
        # anything else (a wrong --url, a busy or slow server) may pass later
        keep(event, spool, token)
    except (OSError, ValueError, http.client.HTTPException):   # the last: a broken reply
        keep(event, spool, token)
    else:
        if waiting:
            # sent, but not stored: the hub had the id already, with other content
            changed = _changed(reply)
            refused = {line for line in taken - set(older)
                       if str(_clean(_parse(line)).get("id"))[:100] in changed}  # as sent
            try:
                with _locked(spool) as locked:
                    if locked:
                        _clear_sent(spool, token, taken, refused, unmarked, unusable)
                    else:      # they are sent again later; the hub stores each id once
                        print("report: %s is locked; sent events stay in it for now" % spool,
                              file=sys.stderr)
            except FileNotFoundError:
                pass            # another sender already emptied it
            except OSError as error:    # sent again later; the hub stores each id once
                print("report: %s was not rewritten (%s); it is as it was"
                      % (spool, error.strerror or error), file=sys.stderr)


def _older_copies(waiting, agent, token):
    """{line: the newest line with its id}, for waiting lines that a later one replaces, as a
    corrected line added after the original does. Only lines this report could send count."""
    newest, seen = {}, []
    for line in waiting:
        try:
            old = _parse(line)
            mark = old.pop("binding", None)
            if not (mark == binding(old, token) and old.get("id") and old.get("session")
                    and old.get("agent") and (not token or old["agent"] == agent)):
                continue
            ident = json.dumps(old["id"])
        except (ValueError, AttributeError, TypeError):
            continue
        newest[ident] = line
        seen.append((line, ident))
    return {line: newest[ident] for line, ident in seen if line != newest[ident]}


def _marked_id(line, token):
    """The id of a line kept under this token, as text; None for any other line."""
    try:
        old = _parse(line)
        mark = old.pop("binding", None)
        return json.dumps(old["id"]) if mark == binding(old, token) and old.get("id") else None
    except (ValueError, KeyError, AttributeError, TypeError):
        return None


def _waiting(spool):
    return _lines(_open_private(spool, os.O_RDONLY)[0])


def _lines(fd):
    """The spool's lines, split at \\n alone: JSON allows U+2028 and the like inside a string,
    and a \\r stays on its line so a rewrite puts it back. Closes fd."""
    with os.fdopen(fd, encoding="utf-8", errors="surrogateescape", newline="") as handle:
        lines = handle.read().split("\n")
    if lines[-1] == "":
        lines.pop()
    return lines


def _lacks_id(line, token):
    """Whether a spool line is an event kept under this token that has no id."""
    try:
        old = _parse(line)
        mark = old.pop("binding", None)
        return not old.get("id") and mark == binding(old, token)
    except (ValueError, AttributeError, TypeError):
        return False


def _give_ids(spool, token):
    """Write an id into each waiting event of ours that has none, before it is sent, so that
    sending it again stores it once. Every other line stays as it was."""
    try:
        with _locked(spool) as locked:
            if not locked:
                return
            fd, seen = _open_private(spool, os.O_RDONLY)
            lines = _lines(fd)
            had = set(lines)
            for index, line in enumerate(lines):
                if _lacks_id(line, token):
                    old = dict(_parse(line), id=uuid.uuid4().hex)
                    del old["binding"]
                    lines[index] = json.dumps(dict(old, binding=binding(old, token)))
            _replace(spool, lines, seen, had)
    except FileNotFoundError:
        pass            # another sender already emptied it
    except OSError as error:
        print("report: %s was not rewritten (%s); it is as it was"
              % (spool, error.strerror or error), file=sys.stderr)


def _clear_sent(spool, token, taken, refused, unmarked, unusable):
    """Call with the lock held. Read the spool again, so that events added while we were
    sending are kept, then drop what was sent and set aside what has no sender mark, cannot
    be read, or is `unusable` (no agent or session). A line changed after its id was sent, or
    `refused` because the hub holds other content under its id, is set aside too: the hub
    keeps the first copy. Only blank lines are discarded."""
    fd, seen = _open_private(spool, os.O_RDONLY)
    rest, aside, unreadable, edited = [], [], [], []
    sent = {_marked_id(line, token) for line in taken} - {None}
    lines = _lines(fd)
    had = set(lines)
    for line in lines:
        if line in unmarked:
            aside.append(line)
        elif line in refused:
            edited.append(line)
        elif line in taken:
            continue
        elif _marked_id(line, token) in sent:
            edited.append(line)
        elif line not in unusable and _is_event(line):
            rest.append(line)
        elif line.strip():
            unreadable.append(line)
    for lines, path, what in (
            (aside, spool + ".unbound", "waiting event(s) with no sender mark"),
            (unreadable, spool + ".unreadable", "unreadable waiting line(s)"),
            (edited, spool + ".edited", "line(s) changed after being sent, so NOT stored,")):
        if not lines:
            continue
        try:
            _set_aside(lines, path)
        except OSError as error:
            rest = lines + rest         # not lost, tried again next time
            print("report: could not set aside %d %s in %s (%s); left in %s"
                  % (len(lines), what, path, error.strerror or error, spool), file=sys.stderr)
        else:
            print("report: set aside %d %s in %s" % (len(lines), what, path), file=sys.stderr)
    if rest:
        _replace(spool, rest, seen, had)
    elif seen.st_size:      # read empty, it may be part way through an editor's save
        with _removing(spool, seen, had):
            os.unlink(spool)


def _replace(spool, lines, seen, had):
    """Call with the lock held. Swap in a whole new spool, so that dying part way leaves
    the old one. `seen` is the stat of the spool that was read and `had` its lines."""
    temp = spool + ".tmp"
    with contextlib.suppress(FileNotFoundError):
        os.unlink(temp)     # left by a sender that was killed; the lock makes it ours
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        # surrogateescape: a line that was not UTF-8 goes back byte for byte
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape") as handle:
            os.fchmod(handle.fileno(), 0o600)       # whatever the umask is
            handle.write("\n".join(lines) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        with _removing(spool, seen, had):
            os.replace(temp, spool)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise


def _check_unchanged(spool, seen):
    """OSError if the spool is not the file that was read: an editor takes no lock, and
    keep() appends without it if it must. mtime catches an edit of the same size."""
    now = os.lstat(spool)
    if not stat.S_ISREG(now.st_mode) or (
            now.st_dev, now.st_ino, now.st_size, now.st_mtime_ns) != (
            seen.st_dev, seen.st_ino, seen.st_size, seen.st_mtime_ns):
        raise OSError("it changed while being rewritten")


@contextlib.contextmanager
def _removing(spool, seen, had):
    """Around the replace or unlink that drops the old spool. No check can cover the instant
    after it, so the old file is held open and read once more afterwards: a line written into
    it since `had` was read goes back into the spool."""
    try:
        fd = _open_private(spool, os.O_RDONLY)[0]
    except OSError:
        _check_unchanged(spool, seen)       # a link put in its place: say that it changed
        raise
    with os.fdopen(fd, encoding="utf-8", errors="surrogateescape", newline="") as old:
        _check_unchanged(spool, seen)
        yield
        try:
            now = os.fstat(old.fileno())
            if (now.st_size, now.st_mtime_ns) == (seen.st_size, seen.st_mtime_ns):
                return
            late = [line for line in old.read().split("\n") if line.strip() and line not in had]
            if late and not _append(late, spool):
                raise OSError("it is full")
        except OSError as error:        # the spool is already swapped: do not say otherwise
            print("report: line(s) written to %s during a rewrite were NOT kept (%s)"
                  % (spool, error.strerror or error), file=sys.stderr)


def _is_event(line):
    try:
        return isinstance(_parse(line), dict)
    except ValueError:
        return False


@contextlib.contextmanager
def _locked(spool):
    """Hold the spool's lock file (the spool itself is unlinked when emptied, so it cannot
    carry the lock). Yields False if the lock cannot be had in time."""
    fd, held = None, False
    try:
        fd = _open_private(spool + ".lock", os.O_RDWR | os.O_CREAT)[0]
        deadline = time.monotonic() + LOCK_WAIT
        while not held:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held = True
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.01)
    except OSError:
        pass
    try:
        yield held
    finally:
        if fd is not None:
            os.close(fd)        # closing releases the lock


def _name_refusal(error):
    """The hub's reason when a member or worker token used a name it may not use."""
    if error.code != 403:
        return ""
    try:
        reason = str(json.loads(_read(error))["error"])
    except (OSError, ValueError, KeyError, TypeError, RecursionError, http.client.HTTPException):
        return ""       # no reason we can read, so the event is kept
    names = ("This token may only report as ", "This token may only act as agent ")
    return reason if reason.startswith(names) else ""


def binding(event, token):
    """A mark showing which token a waiting event was kept under. It is keyed by the
    token and differs per event; the token itself is never written."""
    return hmac.new(token.encode("utf-8", "surrogateescape"),
                    # surrogatepass: a hand-made line may hold any id, and must not stop us
                    ("abos-spool:%s" % event.get("id")).encode("utf-8", "surrogatepass"),
                    "sha256").hexdigest()[:32]


def keep(event, spool, token):
    os.makedirs(os.path.dirname(spool), mode=0o700, exist_ok=True)
    try:
        # appended even if the lock cannot be had: that is no worse than not keeping it
        with _locked(spool):
            kept = _append([json.dumps(dict(event, binding=binding(event, token)))], spool)
        if not kept:
            print("report: this event was NOT kept: %s is full (over %d bytes)"
                  % (spool, MAX_SPOOL), file=sys.stderr)
    except OSError as error:
        print("report: this event was NOT kept: cannot write %s (%s)"
              % (spool, error.strerror or error), file=sys.stderr)


def _open_private(path, flags):
    """Open a regular file that is not a link and make it 0600. Returns (fd, stat);
    raises OSError otherwise."""
    # non-blocking: a pipe must not stall us
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError("not a regular file")
        os.fchmod(fd, 0o600)
    except BaseException:
        os.close(fd)
        raise
    return fd, info


def _append(lines, path):
    """Append unless the file is already over the cap; say whether the lines went in. A writer
    without the lock can find the file swapped away after it opened it, so it then writes
    again; a line that lands twice is stored once, by its id."""
    for _ in range(APPEND_TRIES):
        fd, info = _open_private(path, os.O_RDWR | os.O_CREAT | os.O_APPEND)
        # surrogateescape: a set-aside line that was not UTF-8 is written byte for byte
        with os.fdopen(fd, "a", encoding="utf-8", errors="surrogateescape") as handle:
            if info.st_size > MAX_SPOOL:
                return False
            # a sender killed part way through a write leaves half a line; end it, or what
            # we add would be read as part of it and lost
            torn = info.st_size and os.pread(fd, 1, info.st_size - 1) != b"\n"
            handle.write(("\n" if torn else "") + "\n".join(lines) + "\n")
            handle.flush()
            if _still_at(path, fd):
                return True
    raise OSError("it kept being replaced while being written to")


def _still_at(path, fd):
    """Whether `path` still names the file open as `fd`."""
    try:
        now = os.lstat(path)
    except FileNotFoundError:
        return False
    return os.path.samestat(now, os.fstat(fd))


def _set_aside(lines, path):
    """Append the lines that `path` does not hold yet. If the spool could not be rewritten
    after an earlier set-aside, the same lines come round again."""
    try:
        there = set(_lines(_open_private(path, os.O_RDONLY)[0]))
    except FileNotFoundError:
        there = set()
    lines = [line for line in lines if line not in there]
    if lines and not _append(lines, path):
        raise OSError("it is full")


def main(argv=None):
    try:
        parser = argparse.ArgumentParser()
        parser.add_argument("--agent", default="claude")
        parser.add_argument("--url", default=os.environ.get("ABOS_URL", "http://127.0.0.1:8769"))
        parser.add_argument("--session")
        parser.add_argument("--kind")
        parser.add_argument("--name", default="")
        parser.add_argument("--detail", default="")
        args = parser.parse_args(argv)
        if args.kind:
            event = {"agent": args.agent, "session": args.session or "manual", "kind": args.kind,
                     "name": args.name, "detail": args.detail}
        else:
            try:
                data = json.load(sys.stdin)
            except RecursionError:      # still report that something happened
                data = {"session_id": args.session,
                        "message": "hook input was nested too deep to read"}
            event = from_hook(data, args.agent)
        from abos.vault import redact      # before anything leaves this process or hits disk
        event["detail"] = redact(event["detail"])[:4000]
        event.update(id=uuid.uuid4().hex, at=time.time())
        deliver(event, args.url, os.environ.get("ABOS_TOKEN", ""))
    except BaseException as error:      # a reporting problem must never break the agent
        if not isinstance(error, SystemExit):
            print("report skipped: %s" % type(error).__name__, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
