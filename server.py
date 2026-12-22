#!/usr/bin/env python3
"""Start Agent Bridge OS. Python 3.9+, standard library only.

  python3 server.py             run in the foreground
  python3 server.py --daemon    run detached, log to data/server.log
  python3 server.py --stop      stop the server that --daemon started on --port
  python3 server.py --check     validate data/config.json and exit
"""
import argparse
import os
import socket
import subprocess
import sys
import time

from abos import daemon
from abos.server import serve
from abos.store import Store


def listening(port):
    with socket.socket() as sock:
        sock.settimeout(1)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def main():
    parser = argparse.ArgumentParser(description="Agent Bridge OS")
    parser.add_argument("--port", type=int, default=8769)
    parser.add_argument("--daemon", action="store_true")
    parser.add_argument("--check", action="store_true", help="validate config and exit")
    parser.add_argument("--stop", action="store_true",
                        help="stop the server that --daemon started on this port")
    args = parser.parse_args()
    if args.stop:
        stopped, message = daemon.stop(Store(), args.port)
        print(message)
        sys.exit(0 if stopped else 1)
    if args.check:
        problems = Store().config_problems()
        print("\n".join(problems) if problems else "Config is valid.")
        sys.exit(1 if problems else 0)
    if listening(args.port):
        sys.exit("Port %d is already in use. Nothing started." % args.port)
    if not args.daemon:
        return serve(args.port)
    store = Store()
    with open(store.path("server.log"), "a") as log:
        child = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "--port", str(args.port)],
            stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
    for _ in range(50):
        time.sleep(0.1)
        if child.poll() is not None:
            sys.exit("Server exited. See " + store.path("server.log"))
        if listening(args.port):
            daemon.track(store, args.port, child.pid)
            print("Started pid %d on http://127.0.0.1:%d" % (child.pid, args.port))
            return
    daemon.track(store, args.port, child.pid)  # still running, so keep it stoppable
    sys.exit("Server did not start in time. See " + store.path("server.log"))


if __name__ == "__main__":
    main()
