#!/usr/bin/env bash
set -euo pipefail
umask 077
src="$(cd "$(dirname "$0")" && pwd -P)"
dest="$HOME/.local/share/metalayer-bridge"
mkdir -p "$(dirname "$dest")"
mkdir "$dest" # Refuse to replace an existing bridge.
mkdir "$dest/logs"
cp "$src/metalayer_forwarder.py" "$src/recommend_adapter.py" "$dest/"
cp "$src/config.example.json" "$dest/config.json"
touch "$dest/token"
chmod 600 "$dest/token"
echo "Set vault folder names in $dest/config.json and place the server's bearer token alone in $dest/token."
echo "Start the bridge with: python3 \"$dest/metalayer_forwarder.py\" --config \"$dest/config.json\""
