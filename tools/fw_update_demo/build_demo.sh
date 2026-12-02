#!/usr/bin/env bash
# Builds demo builds for the firmware update demo app: P02 with MCUboot for one board target, with a
# chosen version, confirm mode and signature and fuz's 20 s time limit for confirming, each in its own
# build directory, zephyr/app/build/<board>_v<version>_<mode>[_<signature>], where the app finds it.
#
#   tools/fw_update_demo/build_demo.sh <board> <version> <mode> [<signature>]   e.g. ... nucleo 2.0.0 by_any
#   tools/fw_update_demo/build_demo.sh all            every line in demo_builds.conf
#
# <board> is nucleo or nano; <mode> is at_boot, by_product, by_client or by_any (fuz's FUZ_CONFIRM);
# <signature> is none (the default: MCUboot checks only the hash), demo_key (ECDSA P-256 with MCUboot's
# public test key, and MCUboot checks the signature) or other_key (signed with a key of its own,
# zephyr/app/build/demo_other_key.pem, made the first time; MCUboot from a demo_key build refuses it).
# Sets up the Zephyr environment itself if it is not set up in this shell.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$here/../.." && pwd)"
list="$here/demo_builds.conf"

# The time limit for confirming in every demo build, ms (see AGENTS.md: Time limit for a decision)
TIMEOUT_MS=20000

usage() {
    sed -n '2,14p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2
    exit 2
}

build_one() {
    local board=$1 version=$2 mode=$3 signature=${4:-none}
    local target extra=() suffix=""
    case "$board" in
        nucleo) target=nucleo_g0b1re ;;
        nano)
            target=arduino_nano_esp32/esp32s3/procpu
            extra=(-DBOARD_ROOT="$root/zephyr")
            ;;
        *)
            echo "error: unknown board '$board' (nucleo or nano)" >&2
            return 1
            ;;
    esac
    case "$mode" in
        at_boot | by_product | by_client | by_any) ;;
        *)
            echo "error: unknown confirm mode '$mode' (at_boot, by_product, by_client or by_any)" >&2
            return 1
            ;;
    esac
    case "$signature" in
        none) ;;
        demo_key | other_key)
            local key="$ZEPHYR_BASE/../bootloader/mcuboot/root-ec-p256.pem"
            if [[ "$signature" == other_key ]]; then
                key="$root/zephyr/app/build/demo_other_key.pem"
                if [[ ! -f "$key" ]]; then
                    mkdir -p "$(dirname "$key")"
                    python3 "$ZEPHYR_BASE/../bootloader/mcuboot/scripts/imgtool.py" keygen -k "$key" -t ecdsa-p256
                fi
            fi
            key="$(realpath "$key")"
            extra+=(-DSB_CONFIG_BOOT_SIGNATURE_TYPE_ECDSA_P256=y -DSB_CONFIG_BOOT_SIGNATURE_KEY_FILE=\""$key"\")
            suffix="_$signature"
            ;;
        *)
            echo "error: unknown signature '$signature' (none, demo_key or other_key)" >&2
            return 1
            ;;
    esac
    if [[ ! "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        echo "error: version '$version' is not <major>.<minor>.<patch>" >&2
        return 1
    fi

    local dir="zephyr/app/build/${target%%/*}_v${version}_${mode}${suffix}"
    echo "=== $dir"
    (cd "$root" && west build -p always --sysbuild -b "$target" -s zephyr/app -d "$dir" -- \
        "${extra[@]}" \
        -Dapp_CONFIG_MCUBOOT_IMGTOOL_SIGN_VERSION=\""$version"\" \
        -Dapp_CONFIG_FUZ_CONFIRM_"${mode^^}"=y \
        -Dapp_CONFIG_FUZ_CONFIRM_TIMEOUT_MS="$TIMEOUT_MS")
}

[[ $# -ge 1 ]] || usage
if [[ "$1" != all && $# -ne 3 && $# -ne 4 ]]; then usage; fi

if [[ -z "${ZEPHYR_BASE:-}" ]]; then
    # shellcheck source=../zephyr_env.sh
    source "$root/tools/zephyr_env.sh"
fi

if [[ "$1" == all ]]; then
    failed=()
    while read -r board version mode signature _; do
        [[ -z "${board:-}" || "$board" == \#* ]] && continue
        build_one "$board" "$version" "$mode" "${signature:-none}" || failed+=("$board $version $mode ${signature:-none}")
    done < "$list"
    if [[ ${#failed[@]} -gt 0 ]]; then
        printf 'error: failed: %s\n' "${failed[@]}" >&2
        exit 1
    fi
else
    build_one "$@"
fi
