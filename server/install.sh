#!/usr/bin/env bash
# Install a private runtime from the committed source in this checkout.
set -euo pipefail
umask 077
if [[ $# != 1 || ! -d "$1" ]]; then
  echo "Usage: bash server/install.sh /path/to/existing/vault" >&2
  exit 2
fi
repo="$(cd "$(dirname "$0")/.." && pwd -P)"
vault="$(cd "$1" && pwd -P)"
rt="$HOME/.local/share/metalayer-oss"
py="${PYTHON:-python3}"
"$py" -c 'import sys; sys.exit("Python 3.12 or later is required") if sys.version_info < (3,12) else None'
command -v rg >/dev/null || { echo "Install ripgrep and try again." >&2; exit 1; }
git -C "$repo" cat-file -e HEAD:server/metalayer_server.py
"$py" - "$vault" "$rt" "$repo" <<'PY'
from pathlib import Path
import sys
vault, runtime, checkout = (Path(a).resolve() for a in sys.argv[1:])
if runtime == vault or vault in runtime.parents or checkout == vault or vault in checkout.parents:
    sys.exit("Choose a vault separate from the checkout and the runtime.")
if runtime.exists():
    sys.exit(f"Runtime already exists at {runtime}; existing files have been left intact.")
PY
mkdir -p "$(dirname "$rt")"
mkdir "$rt"
mkdir "$rt/app" "$rt/data" "$rt/logs" "$rt/app/data"
git -C "$repo" archive HEAD scripts server aliases.yaml | tar -x -C "$rt/app"
"$py" -m venv "$rt/venv"
"$rt/venv/bin/python" -m pip install -r "$rt/app/server/requirements.txt"
"$rt/venv/bin/python" - "$rt" "$vault" "$(command -v rg)" <<'PY'
from pathlib import Path
import os
import secrets
import sys
import yaml

rt, vault = map(Path, sys.argv[1:3])
config = yaml.safe_load((rt / 'app/server/config.example.yaml').read_text())
env_file = rt / 'secrets.env'
config.update(vault_path=str(vault), folder_name=vault.name, data_dir=str(rt / 'data'), env_file=str(env_file))
config['search']['rg_path'] = str(Path(sys.argv[3]).resolve())
keys = {name: os.environ.get(name, '') for name in ('VOYAGE_API_KEY', 'OPENROUTER_API_KEY')}
if any('\n' in value or '\r' in value for value in keys.values()):
    sys.exit('Expected single-line API keys.')
keys['METALAYER_TOKEN'] = secrets.token_urlsafe(32)
with env_file.open('x', encoding='utf-8') as f:
    f.writelines(f'{key}={value}\n' for key, value in keys.items())
with (rt / 'config.yaml').open('x', encoding='utf-8') as f:
    yaml.safe_dump(config, f, sort_keys=False)
PY
echo "Installed at $rt. Review config.yaml and secrets.env before starting."
echo "Start in the foreground: bash \"$rt/app/server/start.sh\""
