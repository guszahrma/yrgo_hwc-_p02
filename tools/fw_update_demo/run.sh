#!/usr/bin/env bash
# Starts the firmware update demo app with the Nucleo's and the Nano's CI runners paused, so that no
# job takes the ports while the app holds them; the runners come back when the app closes.
#
#   tools/fw_update_demo/run.sh [app options]      e.g. tools/fw_update_demo/run.sh --boards nucleo
#
# Asks for your sudo password (pausing a runner needs root). Uses the repository's .venv, which has
# smpclient (tools/zephyr_setup.sh installs it).
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$here/../.." && pwd)"
python="$root/.venv/bin/python3"

if [[ ! -x "$python" ]]; then
    echo "error: $python not found: run tools/zephyr_setup.sh first" >&2
    exit 1
fi

pause="$root/tools/hil/runner_pause.sh"
if [[ ! -x "$pause" ]]; then
    echo "warning: $pause not found: the CI runners are not paused" >&2
    exec "$python" "$here/app.py" "$@"
fi
exec "$pause" nucleo nano -- "$python" "$here/app.py" "$@"
