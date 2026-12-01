#!/usr/bin/env bash
# Invoked by the optional watchdog LaunchAgent. Only acts on the public server job.
set -eu
umask 077
rt="$HOME/.local/share/metalayer-oss"
marker="$rt/logs/healthcheck-failed"
job="gui/$(id -u)/io.github.metalayer.oss.server"
# An intentionally unloaded server should stay unloaded.
if ! launchctl print "$job" >/dev/null 2>&1; then
    printf 'ok\n' > "$marker"
    exit 0
fi
if /bin/bash "$rt/app/server/healthcheck.sh" >/dev/null 2>&1; then
    printf 'ok\n' > "$marker"
    exit 0
fi
if [[ -f "$marker" ]] && grep -qx failed "$marker"; then
    printf 'Restarting unresponsive MetaLayer server at %s\n' "$(date)"
    launchctl kickstart -k "$job"
    printf 'ok\n' > "$marker"
else
    printf 'failed\n' > "$marker"
fi
