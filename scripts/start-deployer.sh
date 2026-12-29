#!/usr/bin/env bash
# Start the deployer in the background: http://127.0.0.1:8765/mcp  Logs: runtime/deployer.log
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
runtime="$root/../runtime"
app="${1:-mynews}"
suffix=""; port=8765
[[ $app == stockpulse ]] && { suffix="-stockpulse"; port=8767; }
pidfile="$runtime/deployer$suffix.pid"
# True if the PID file points at our process (a reused PID does not count).
running() { [[ -f $pidfile ]] && grep -qsF "$root/mcp-deployer/server.py" "/proc/$(<"$pidfile")/cmdline"; }
if running; then echo "Deployer already running (pid $(<"$pidfile"))"; exit 0; fi
mkdir -p "$runtime"
cd "$root/mcp-deployer"
setsid "$root/.venv/bin/python" "$root/mcp-deployer/server.py" "$app" >>"$runtime/deployer$suffix.log" 2>>"$runtime/deployer$suffix.err.log" </dev/null &
echo $! >"$pidfile"
sleep 2
if running; then echo "Deployer started (pid $(<"$pidfile")): http://127.0.0.1:$port/mcp"; else echo "Deployer failed to start, see $runtime/deployer$suffix.err.log"; exit 1; fi
