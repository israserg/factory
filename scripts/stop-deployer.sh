#!/usr/bin/env bash
# Stop the deployer only (mynews keeps running).
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
runtime="$root/../runtime"
pidfile="$runtime/deployer.pid"
# True if the PID file points at our process (a reused PID does not count).
running() { [[ -f $pidfile ]] && grep -qsF "$root/mcp-deployer/server.py" "/proc/$(<"$pidfile")/cmdline"; }
if ! running; then echo "Deployer not running"; rm -f "$pidfile"; exit 0; fi
kill "$(<"$pidfile")"
rm -f "$pidfile"
echo "Deployer stopped"
