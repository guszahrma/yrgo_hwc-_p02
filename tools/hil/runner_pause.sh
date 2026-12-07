#!/usr/bin/env bash
# Runs a command with the self-hosted runners of some boards paused: waits for their running jobs to
# finish, stops the runners, runs the command, and starts the runners again when it exits.
#
#   tools/hil/runner_pause.sh <board>... -- <command> [arguments]
#                                       e.g. tools/hil/runner_pause.sh nucleo nano -- python3 app.py
#   tools/hil/runner_pause.sh --port <board>     prints the board's port
#   tools/hil/runner_pause.sh                    lists the boards and their runners
#
# <board> is nano, daisy or nucleo, the runner folder's name (arduino_nano_esp32, ...) or the port.
# Board, port, folder and service come from the runner guard's file (/etc/p02-runner-guard.conf).
# A board without a runner on this PC is skipped. The pause is a file per runner with this script's
# PID that the guard reads: while the PID lives, the guard leaves the runner stopped; if the script
# dies without cleaning up, the guard starts the runner again within 30 s.
set -u

CONFIG=${CONFIG:-/etc/p02-runner-guard.conf}
STATE_DIR=/run/p02-runner-guard
POLL_S=5

# Short names for the runner folders, as written on the command line
short_name() {
    case "$(basename "$1")" in
        arduino_nano_esp32) echo nano ;;
        daisy_seed) echo daisy ;;
        nucleo_g0b1re) echo nucleo ;;
        *) basename "$1" ;;
    esac
}

# Prints the boards in $CONFIG with whether each is attached and its runner is running
list_boards() {
    [[ -r "$CONFIG" ]] || {
        echo "  (no runners on this PC: $CONFIG not found)" >&2
        return
    }
    while read -r p d s _; do
        [[ -z "${p:-}" || "$p" == \#* ]] && continue
        local attached=detached runner=stopped
        [[ -e "$p" ]] && attached=attached
        systemctl is-active --quiet "$s" && runner=running
        pgrep -f "^$d/bin/Runner.Worker" > /dev/null && runner="running, job in progress"
        printf '  %-8s %-28s board %-8s runner %s\n' "$(short_name "$d")" "$p" "$attached" "$runner" >&2
    done < "$CONFIG"
}

usage() {
    cat >&2 << EOF
usage: $0 <board>... -- <command> [arguments]
       $0 --port <board>
Boards in $CONFIG:
EOF
    list_boards
}

# Finds a board's line in $CONFIG: sets port, dir and service, or returns 1
find_board() {
    port='' dir='' service=''
    [[ -r "$CONFIG" ]] || return 1
    local p d s
    while read -r p d s _; do
        [[ -z "${p:-}" || "$p" == \#* ]] && continue
        if [[ "$1" == "$(short_name "$d")" || "$1" == "$(basename "$d")" || "$1" == "$p" ]]; then
            port=$p dir=$d service=$s
            return 0
        fi
    done < "$CONFIG"
    return 1
}

if [[ $# -lt 1 || "$1" == -h || "$1" == --help ]]; then
    usage
    exit 2
fi

if [[ "$1" == --port ]]; then
    [[ $# -eq 2 ]] || {
        usage
        exit 2
    }
    if find_board "$2"; then
        echo "$port"
        exit 0
    fi
    echo "error: no runner for '$2'" >&2
    exit 1
fi

# The boards, up to --
boards=()
while [[ $# -gt 0 && "$1" != -- ]]; do
    boards+=("$1")
    shift
done
if [[ $# -lt 2 ]]; then
    usage
    exit 2
fi
shift # --

# The runners to pause: folder, service, port and whether it was running, one entry per board found
dirs=() services=() ports=() was_active=()
for board in "${boards[@]}"; do
    if ! find_board "$board"; then
        echo "No runner for '$board' on this PC: not paused"
        continue
    fi
    dirs+=("$dir")
    services+=("$service")
    ports+=("$port")
    if systemctl is-active --quiet "$service"; then was_active+=(true); else was_active+=(false); fi
done

if [[ ${#dirs[@]} -gt 0 ]]; then
    sudo -v || exit 1
fi

resume() {
    trap - EXIT INT TERM HUP
    local i
    for i in "${!dirs[@]}"; do
        # -n: no password prompt at the end; if sudo has expired, the guard resumes the runner
        if sudo -n rm -f "$STATE_DIR/$(basename "${dirs[$i]}").paused" 2> /dev/null; then
            if ${was_active[$i]} && [[ -e "${ports[$i]}" ]]; then
                sudo -n systemctl start "${services[$i]}" && echo "Runner started again: ${services[$i]}"
            fi
        else
            echo "Could not resume the $(short_name "${dirs[$i]}") runner without a password: the guard starts it within 30 s."
        fi
    done
}
trap resume EXIT
trap 'exit 130' INT TERM HUP

if [[ ${#dirs[@]} -gt 0 ]]; then
    sudo mkdir -p "$STATE_DIR"
fi
for i in "${!dirs[@]}"; do
    echo $$ | sudo tee "$STATE_DIR/$(basename "${dirs[$i]}").paused" > /dev/null
done

for i in "${!dirs[@]}"; do
    ${was_active[$i]} || continue
    # A running job has a Runner.Worker process started from the runner's folder (as in the guard)
    if pgrep -f "^${dirs[$i]}/bin/Runner.Worker" > /dev/null; then
        echo "A job is running on the $(short_name "${dirs[$i]}") runner: waiting for it to finish (Ctrl+C to give up)..."
        while pgrep -f "^${dirs[$i]}/bin/Runner.Worker" > /dev/null; do
            sleep "$POLL_S"
        done
    fi
    sudo systemctl stop "${services[$i]}"
    echo "Runner paused: ${services[$i]}"
done

# Not exec: this script must live on to resume the runners when the command exits
"$@"
