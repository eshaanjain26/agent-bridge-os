"""Stop a background server without touching any other process.

"server.py --daemon" records the PID it started, with that process's start time
and command line. "--stop" signals that one PID, and only while both still match,
so a PID the system has since reused is left alone.
"""
import json
import os
import signal
import subprocess
import time


def _record_path(store, port):
    return store.path("server-%d.pid" % port)


def identity(pid):
    """Start time and command line of a live process, or None if it is gone."""
    reply = subprocess.run(["ps", "-ww", "-p", str(pid), "-o", "lstart=", "-o", "command="],
                           capture_output=True, text=True, env=dict(os.environ, LC_ALL="C"))
    return reply.stdout.strip() or None


def track(store, port, pid):
    who = identity(pid)
    if who:
        with open(_record_path(store, port), "w", encoding="utf-8") as handle:
            json.dump({"pid": pid, "identity": who}, handle)


def stop(store, port, timeout=5.0):
    """Returns (stopped, message). Never signals a group and never force kills."""
    path = _record_path(store, port)
    try:
        with open(path, encoding="utf-8") as handle:
            record = json.load(handle)
        pid, who = record["pid"], record["identity"]
    except FileNotFoundError:
        return False, "No tracked server on port %d. Nothing was stopped." % port
    except (ValueError, KeyError, TypeError):
        return False, "Unreadable record %s. Nothing was stopped." % path
    # 0 and negative numbers mean whole process groups to os.kill; 1 is the system.
    if type(pid) is not int or pid <= 1 or not isinstance(who, str):
        return False, "Invalid record %s. Nothing was stopped." % path

    now = identity(pid)
    if now is None:
        os.remove(path)
        return True, "Server pid %d had already exited." % pid
    if now != who:
        os.remove(path)
        return False, "Pid %d now belongs to another process. Nothing was stopped." % pid

    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    except PermissionError:
        return False, "Not allowed to stop pid %d." % pid
    deadline = time.monotonic() + timeout
    while identity(pid) == who:
        if time.monotonic() >= deadline:
            return False, "Pid %d is still running after SIGTERM. Not force killing." % pid
        time.sleep(0.1)
    os.remove(path)
    return True, "Stopped server pid %d." % pid
