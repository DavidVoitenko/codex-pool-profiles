#!/bin/sh
set -eu
app_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

if [ -x "$app_dir/codex-pool" ]; then
    exec "$app_dir/codex-pool" "$@"
fi

launch_with_python() {
    python=$1
    shift
    if "$python" -I -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1; then
        export PYTHONPATH="$app_dir/src" PYTHONUTF8=1
        exec "$python" -P -m codex_pool_profiles "$@"
    fi
}

launch_with_python "$app_dir/.venv/bin/python" "$@"
launch_with_python python3 "$@"
if [ "$(uname -s)" = Darwin ]; then
    # Finder's PATH may have only Apple's older Python.
    launch_with_python /opt/homebrew/bin/python3 "$@"
    launch_with_python /usr/local/bin/python3 "$@"
fi
printf '%s\n' 'Install Python 3.11 or later to start from source.' >&2
exit 1
