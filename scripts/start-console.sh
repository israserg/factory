#!/usr/bin/env bash
# Start the console in the background: http://127.0.0.1:8800  Logs: runtime/console.log
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
runtime="$root/../runtime"
pidfile="$runtime/console.pid"
# True if the PID file points at our process (a reused PID does not count).
running() { [[ -f $pidfile ]] && grep -qsF "$root/console/app.py" "/proc/$(<"$pidfile")/cmdline"; }
if running; then echo "Console already running (pid $(<"$pidfile"))"; exit 0; fi
mkdir -p "$runtime"
cd "$root"
setsid "$root/.venv/bin/python" "$root/console/app.py" >>"$runtime/console.log" 2>>"$runtime/console.err.log" </dev/null &
echo $! >"$pidfile"
sleep 2
if running; then echo "Console started (pid $(<"$pidfile")): http://127.0.0.1:8800"; else echo "Console failed to start, see $runtime/console.err.log"; exit 1; fi
