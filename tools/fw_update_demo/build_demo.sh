#!/usr/bin/env bash
# Builds demo builds for the firmware update demo app: P02 with MCUboot for one board target, with a
# chosen version, confirm mode and signature and fuz's 20 s time limit for confirming, each in its own
# build directory, zephyr/app/build/<board>_v<version>_<mode>[_<signature>][_boot_wdt], where the app
# finds it.
#
#   tools/fw_update_demo/build_demo.sh <board> <version> <mode> [<signature> [<bootloader>]]
#                                                     e.g. ... nucleo 2.0.0 by_any
#   tools/fw_update_demo/build_demo.sh all            every line in demo_builds.conf
#
# <board> is nucleo or nano; <mode> is at_boot, by_product, by_client or by_any (fuz's FUZ_CONFIRM);
# <signature> is none (the default: MCUboot checks only the hash), demo_key (ECDSA P-256 with MCUboot's
# public test key, and MCUboot checks the signature), p02_key (ECDSA P-256 with P02's own key,
# signing-key.pem at the repository root, or at the main worktree's root when run from another
# worktree) or other_key (signed with a key of its own, zephyr/app/build/demo_other_key.pem, made the
# first time; MCUboot from a demo_key or p02_key build refuses it).
# <bootloader> is plain (the default) or boot_wdt: MCUboot starts the board's watchdog (watchdog0)
# before it starts the image, so an image that hangs before P02 starts the watchdog is restarted and
# reverted too (an image for another board, for example).
# Sets up the Zephyr environment itself if it is not set up in this shell.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$here/../.." && pwd)"
list="$here/demo_builds.conf"

# The time limit for confirming in every demo build, ms (see AGENTS.md: Time limit for a decision)
TIMEOUT_MS=20000
# MCUboot's watchdog time limit in boot_wdt builds, ms: within the Nucleo's IWDG (~32 s at most), and
# long enough for P02 to start its own watchdog (MCUboot feeds it during a swap)
BOOT_WDT_MS=10000

usage() {
    sed -n '2,20p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2
    exit 2
}

build_one() {
    local board=$1 version=$2 mode=$3 signature=${4:-none} bootloader=${5:-plain}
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
        demo_key | p02_key | other_key)
            local key="$ZEPHYR_BASE/../bootloader/mcuboot/root-ec-p256.pem"
            if [[ "$signature" == p02_key ]]; then
                key="$root/signing-key.pem"
                if [[ ! -f "$key" ]]; then
                    # Not committed: a second worktree finds it in the main one
                    key="$(git -C "$root" rev-parse --path-format=absolute --git-common-dir)/../signing-key.pem"
                fi
                if [[ ! -f "$key" ]]; then
                    echo "error: p02_key: no signing-key.pem at the repository root (ask a maintainer for it)" >&2
                    return 1
                fi
            elif [[ "$signature" == other_key ]]; then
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
            echo "error: unknown signature '$signature' (none, demo_key, p02_key or other_key)" >&2
            return 1
            ;;
    esac
    case "$bootloader" in
        plain) ;;
        boot_wdt)
            extra+=(-Dmcuboot_CONFIG_WATCHDOG=y -Dmcuboot_CONFIG_BOOT_WATCHDOG_SETUP_AT_BOOT=y
                -Dmcuboot_CONFIG_BOOT_WATCHDOG_INSTALL_TIMEOUT_AT_BOOT=y
                -Dmcuboot_CONFIG_BOOT_WATCHDOG_TIMEOUT_MS="$BOOT_WDT_MS")
            suffix+="_boot_wdt"
            ;;
        *)
            echo "error: unknown bootloader '$bootloader' (plain or boot_wdt)" >&2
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
if [[ "$1" != all && ( $# -lt 3 || $# -gt 5 ) ]]; then usage; fi

if [[ -z "${ZEPHYR_BASE:-}" ]]; then
    # shellcheck source=../zephyr_env.sh
    source "$root/tools/zephyr_env.sh"
fi

if [[ "$1" == all ]]; then
    failed=()
    while read -r board version mode signature bootloader _; do
        [[ -z "${board:-}" || "$board" == \#* ]] && continue
        build_one "$board" "$version" "$mode" "${signature:-none}" "${bootloader:-plain}" ||
            failed+=("$board $version $mode ${signature:-none} ${bootloader:-plain}")
    done < "$list"
    if [[ ${#failed[@]} -gt 0 ]]; then
        printf 'error: failed: %s\n' "${failed[@]}" >&2
        exit 1
    fi
else
    build_one "$@"
fi
