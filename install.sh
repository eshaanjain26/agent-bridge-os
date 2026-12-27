#!/bin/sh
# Install or update Agent Bridge OS for the current user (macOS, Linux, WSL2).
# Nothing needs sudo. The app goes in ~/.agent-bridge-os/app, your data in
# ~/.agent-bridge-os/data, and the command in ~/.local/bin/agent-bridge.
# Settings: ABOS_HOME, ABOS_BIN, ABOS_REF (tag or branch), ABOS_REPO.
set -eu

main() {
    home=${ABOS_HOME:-$HOME/.agent-bridge-os}
    bin=${ABOS_BIN:-$HOME/.local/bin}
    repo=${ABOS_REPO:-https://github.com/eshaanjain26/agent-bridge-os.git}
    case "$home$bin" in *\'*) fail "install paths cannot contain a quote mark" ;; esac

    command -v git >/dev/null 2>&1 || fail "git is required. Install it, then run this again."
    command -v python3 >/dev/null 2>&1 || fail "Python 3.9 or newer is required (python3)."
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' \
        || fail "Python 3.9 or newer is required; python3 is older."

    ref=${ABOS_REF:-}
    if [ -z "$ref" ]; then
        # newest release tag such as v1.2.3, or v1.2.3-rc1 while there is no final one
        tags=$(git ls-remote --tags --refs "$repo" 'v*' | sed 's|.*refs/tags/||')
        ref=$(echo "$tags" | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' | sort -t. -k1.2,1n -k2,2n -k3,3n | tail -1)
        [ -n "$ref" ] || ref=$(echo "$tags" | grep . | sort | tail -1)
        [ -n "$ref" ] || ref=main
    fi

    mkdir -p "$home" "$bin"
    chmod 700 "$home"
    if [ ! -d "$home/app/.git" ]; then
        [ ! -e "$home/app" ] || fail "$home/app exists and is not an install. Move it away first."
        git clone --quiet "$repo" "$home/app"
    else
        git -C "$home/app" fetch --quiet --tags origin
    fi
    if git -C "$home/app" rev-parse -q --verify "refs/remotes/origin/$ref" >/dev/null; then
        git -C "$home/app" checkout --quiet --detach "refs/remotes/origin/$ref"
    else
        git -C "$home/app" checkout --quiet --detach "$ref"
    fi

    launcher=$bin/agent-bridge
    {
        echo '#!/bin/sh'
        echo "ABOS_HOME='$home'"
        echo "LAUNCHER='$launcher'"
        cat <<'EOF'
export ABOS_DATA_DIR="$ABOS_HOME/data"
APP="$ABOS_HOME/app"
PID_FILE="$ABOS_HOME/server.pid"
PORT=${ABOS_PORT:-8769}

running() {
    # the id must still belong to this server, not to a program that reused it
    [ -f "$PID_FILE" ] && ps -p "$(cat "$PID_FILE")" -o command= 2>/dev/null | grep -F "$APP/server.py" >/dev/null
}

start() {
    if running; then echo "Already running (see: $LAUNCHER status)"; return 0; fi
    out=$(python3 "$APP/server.py" --daemon --port "$PORT") || return 1
    echo "$out"
    echo "$out" | sed -n 's/^Started pid \([0-9]*\) .*/\1/p' > "$PID_FILE"
    echo "$PORT" > "$ABOS_HOME/port"
    if [ -z "${ABOS_NO_OPEN:-}" ]; then
        if command -v open >/dev/null 2>&1 && [ "$(uname)" = Darwin ]; then open "http://127.0.0.1:$PORT"
        elif command -v xdg-open >/dev/null 2>&1; then xdg-open "http://127.0.0.1:$PORT" >/dev/null 2>&1 || true
        fi
    fi
}

stop() {
    if ! running; then echo "Not running."; rm -f "$PID_FILE"; return 0; fi
    kill "$(cat "$PID_FILE")"
    n=0
    while running && [ $n -lt 100 ]; do sleep 0.1; n=$((n + 1)); done
    if running; then echo "Still stopping; try again shortly."; return 1; fi
    rm -f "$PID_FILE"
    echo "Stopped."
}

case "${1:-start}" in
    start) start ;;
    stop) stop ;;
    restart) stop && start ;;
    status)
        if running; then echo "Running on http://127.0.0.1:$(cat "$ABOS_HOME/port")"
        else echo "Not running."; fi ;;
    update)
        was=no; running && was=yes
        stop && ABOS_HOME="$ABOS_HOME" ABOS_BIN="$(dirname "$LAUNCHER")" sh "$APP/install.sh" || exit 1
        if [ $was = yes ]; then exec "$LAUNCHER" start; fi ;;
    uninstall)
        stop || exit 1
        rm -rf "$APP" "$LAUNCHER" "$ABOS_HOME/port"
        echo "Removed the app. Your data is still in $ABOS_HOME/data." ;;
    users|backup|restore|export|verify|mcp|a2a)
        cd "$APP" && exec python3 -m abos --data "$ABOS_DATA_DIR" "$@" ;;
    *) echo "Usage: agent-bridge [start|stop|restart|status|update|uninstall|users|backup|restore|export|verify|mcp|a2a]"; exit 2 ;;
esac
EOF
    } > "$launcher.new"
    chmod 755 "$launcher.new"
    mv "$launcher.new" "$launcher"

    echo "Installed Agent Bridge OS ($ref)."
    echo "Start it with:  $launcher start"
    case ":$PATH:" in
        *":$bin:"*) ;;
        *) echo "To type just 'agent-bridge', add $bin to your PATH." ;;
    esac
}

fail() { echo "install: $1" >&2; exit 1; }

# everything is inside main so a half-downloaded script runs nothing
main "$@"
