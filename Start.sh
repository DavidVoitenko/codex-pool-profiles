#!/bin/sh
set -eu
app_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

if [ -x "$app_dir/codex-pool" ]; then
    exec "$app_dir/codex-pool" "$@"
fi

export PYTHONPATH="$app_dir/src" PYTHONUTF8=1
if [ -x "$app_dir/.venv/bin/python" ]; then
    exec "$app_dir/.venv/bin/python" -P -m codex_pool_profiles "$@"
fi
if command -v python3 >/dev/null 2>&1; then
    exec python3 -P -m codex_pool_profiles "$@"
fi
printf '%s\n' 'Install Python 3.11 or later to start from source.' >&2
exit 1
