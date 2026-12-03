#!/usr/bin/env bash
# Opens tio on a board that has a self-hosted runner, with the runner paused: waits for a running job
# to finish, stops the runner, runs tio, and starts the runner again when tio exits.
#
#   tools/hil/runner_tio.sh <board> [tio options]     e.g. tools/hil/runner_tio.sh daisy
#
# <board> is nano, daisy or nucleo, the runner folder's name (arduino_nano_esp32, ...) or the port.
# The pausing is done by runner_pause.sh, which says how.
set -u

pause="$(dirname "$0")/runner_pause.sh"

usage() {
    echo "usage: $0 <board or port> [tio options]" >&2
    "$pause" 2>&1 | sed -n '/^Boards/,$p' >&2
    echo "Quit tio with Ctrl+T, q; the runner starts again." >&2
}

if [[ $# -lt 1 || "$1" == -h || "$1" == --help ]]; then
    usage
    exit 2
fi

board=$1
shift
if ! port=$("$pause" --port "$board"); then
    echo >&2
    usage
    exit 1
fi

exec "$pause" "$board" -- tio "$@" "$port"
