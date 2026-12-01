#!/usr/bin/env bash
set -euo pipefail
umask 077
rt="$HOME/.local/share/metalayer-oss"
exec "$rt/venv/bin/python" -B - "$rt" <<'PY'
import os
from pathlib import Path
import sys
import yaml

rt = Path(sys.argv[1])
config = rt / 'config.yaml'
cfg = yaml.safe_load(config.read_text())
env_file = Path(cfg['env_file']).expanduser()
if env_file.stat().st_mode & 0o077:
    sys.exit("Make the secrets file readable only by its owner (chmod 600).")
for line in env_file.read_text().splitlines():
    if line.strip() and not line.lstrip().startswith('#') and '=' in line:
        name, value = line.split('=', 1)
        os.environ.setdefault(name.strip(), value.strip())
for key in ('VOYAGE_API_KEY', 'METALAYER_TOKEN', 'OPENROUTER_API_KEY'):
    if not os.getenv(key):
        sys.exit(f'Fill in {key} in {env_file} before starting.')
if cfg['host'] != '127.0.0.1':
    sys.exit('This launcher serves loopback only. Use an authenticated tunnel for remote access.')
os.environ.update(METALAYER_CONFIG=str(config), METALAYER_VAULT=str(Path(cfg['vault_path']).expanduser()))
app = rt / 'app'
os.chdir(app)
os.execv(sys.executable, [sys.executable, '-B', str(app / 'server/metalayer_server.py'), '--config', str(config)])
PY
