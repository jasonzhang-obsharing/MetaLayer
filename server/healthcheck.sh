#!/usr/bin/env bash
set -euo pipefail
rt="$HOME/.local/share/metalayer-oss"
exec "$rt/venv/bin/python" - "$rt/config.yaml" <<'PY'
import json
import sys
import urllib.request
import yaml

with open(sys.argv[1]) as f:
    port = int(yaml.safe_load(f)['port'])
with urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=8) as r:
    result = json.load(r)
if result.get('status') != 'ok':
    sys.exit('MetaLayer reported an unhealthy state')
print('MetaLayer OK')
PY
