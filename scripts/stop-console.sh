#!/usr/bin/env bash
# Stop the console only (mynews keeps running).
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
runtime="$root/../runtime"
pidfile="$runtime/console.pid"
# True if the PID file points at our process (a reused PID does not count).
running() { [[ -f $pidfile ]] && grep -qsF "$root/console/app.py" "/proc/$(<"$pidfile")/cmdline"; }
if ! running; then echo "Console not running"; rm -f "$pidfile"; exit 0; fi
kill "$(<"$pidfile")"
rm -f "$pidfile"
echo "Console stopped"
