#!/usr/bin/env bash
# Optional per-user services. Use "server" for the host, "bridge" for a laptop.
set -euo pipefail
umask 077
[[ "$(uname -s)" == Darwin ]] || { echo 'Requires macOS launchd.' >&2; exit 1; }
rt="$HOME/.local/share/metalayer-oss"
case "${1:-server}" in
  server) args=(/bin/bash "$rt/app/server/start.sh"); logs="$rt/logs" ;;
  watchdog) args=(/bin/bash "$rt/app/server/launchd/watchdog.sh"); logs="$rt/logs" ;;
  bridge) base="$HOME/.local/share/metalayer-bridge"
          args=(/usr/bin/env python3 -B "$base/metalayer_forwarder.py" --config "$base/config.json"); logs="$base/logs" ;;
  *) echo 'Usage: bash install-agent.sh [server|bridge|watchdog]' >&2; exit 2 ;;
esac
label="io.github.metalayer.oss.${1:-server}"
plist="$HOME/Library/LaunchAgents/$label.plist"
mkdir -p "$HOME/Library/LaunchAgents" "$logs"
python3 - "$plist" "$label" "$logs" "${args[@]}" <<'PY'
import plistlib
import sys
from pathlib import Path

dest, label, logs, *args = sys.argv[1:]
job = dict(Label=label, ProgramArguments=args, RunAtLoad=True, KeepAlive=True,
           ThrottleInterval=30, ProcessType='Standard',
           StandardOutPath=str(Path(logs) / 'stdout.log'), StandardErrorPath=str(Path(logs) / 'stderr.log'))
if label.endswith('.watchdog'):
    job.pop('KeepAlive')
    job['StartInterval'] = 300
with Path(dest).open('xb') as f:
    plistlib.dump(job, f)
PY
launchctl bootstrap "gui/$(id -u)" "$plist"
echo "Loaded $label"
