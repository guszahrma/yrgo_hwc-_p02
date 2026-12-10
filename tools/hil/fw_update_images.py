#!/usr/bin/env python3
"""Makes the images for the wrong cases of the firmware update hardware test, from a demo build.

    python3 tools/hil/fw_update_images.py --build zephyr/app/build/<v2 demo build> --out <folder>

Signs the demo build's unsigned zephyr.bin again with the build's own imgtool command (from its
build.ninja), changed for each case, and writes into <folder>:

    other_board.bin  board target TLV for another board, the Nano's or the Nucleo's (fuz's board check
                     erases it)
    no_board.bin     no board target TLV (fuz's board check erases it)
    other_key.bin    signed with a key of its own (MCUboot from a demo_key build does not start it);
                     only when the build is signed
    too_large.bin    the signed image padded to one sector more than slot 1 (mcumgr refuses the upload)
    over_upload_limit.bin
                     the signed image padded to half a sector under slot 1: over mcumgr's limit for an
                     upload (slot 1 minus MCUboot's trailer, fuz #43), so refused at its first request
    over_boot_limit.bin
                     signed again with its code padded to a quarter sector over the build's size check
                     (MCUboot's limit, tools/check_image_size.py), but under mcumgr's: the upload passes,
                     and MCUboot should not start it
    layout.json      where MCUboot and the slots are, for flashing on the runner (no devicetree there)

Run in the Zephyr environment (imgtool and the devicetree package), e.g. in CI's build job.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fw_update_demo"))
from check_image_size import load_edt, measure, partition  # noqa: E402
from flash import read_layout  # noqa: E402

# Board targets as Zephyr writes them (fuz compares all of it); other_board.bin gets one that is not the build's
BOARD_TARGETS = ("arduino_nano_esp32/esp32s3/procpu", "nucleo_g0b1re/stm32g0b1xx")
BOARD_TLV = "0xa0"  # fuz's CONFIG_FUZ_BOARD_TLV


def sign_command(build_ninja: str) -> list[str]:
    """The build's imgtool command that signs zephyr.bin into zephyr.signed.bin, as arguments."""
    for line in build_ninja.splitlines():
        for part in line.split(" && "):
            if "imgtool.py sign" in part and part.rstrip().endswith("zephyr.signed.bin"):
                return shlex.split(part)
    raise ValueError("no imgtool command for zephyr.signed.bin in build.ninja")


def changed(command: list[str], *, board: str | None, key: str | None, source: str, target: str) -> list[str]:
    """The command with another board target TLV (None: no TLV), another key (None: as built), and
    other input and output files."""
    result: list[str] = []
    args = command[:-2]  # without the input and output files
    i = 0
    while i < len(args):
        if args[i] == "--custom-tlv" and i + 1 < len(args) and args[i + 1] == BOARD_TLV:
            i += 3  # the board target TLV is added below, if wanted
            continue
        if args[i] == "--key" and key is not None:
            result += ["--key", key]
            i += 2
            continue
        result.append(args[i])
        i += 1
    if board is not None:
        result += ["--custom-tlv", BOARD_TLV, board]
    return result + [source, target]


def with_slot_size(command: list[str], size: int) -> list[str]:
    """The command with another --slot-size, the size imgtool checks the image against."""
    i = command.index("--slot-size")
    return command[: i + 1] + [str(size)] + command[i + 2 :]


def board_of(command: list[str]) -> str | None:
    return command[command.index(BOARD_TLV) + 1] if BOARD_TLV in command else None


def other_board(own: str | None) -> str:
    """A board target that is not the build's own."""
    return next(target for target in BOARD_TARGETS if target != own)


def has_key(command: list[str]) -> bool:
    return "--key" in command


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--build", type=Path, required=True, help="the v2 demo build's folder")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    app = args.build / "app"
    command = sign_command((app / "build.ninja").read_text())
    source = str(app / "zephyr" / "zephyr.bin")
    args.out.mkdir(parents=True, exist_ok=True)

    def sign(name: str, board: str | None, key: str | None = None, code: str = source) -> None:
        subprocess.run(changed(command, board=board, key=key, source=code, target=str(args.out / name)), check=True)

    sign("other_board.bin", other_board(board_of(command)))
    sign("no_board.bin", None)
    if has_key(command):
        imgtool = command[: command.index("sign")]  # python and imgtool.py, as the build runs it
        with tempfile.TemporaryDirectory() as folder:
            key = str(Path(folder) / "other_key.pem")
            subprocess.run(imgtool + ["keygen", "-k", key, "-t", "ecdsa-p256"], check=True)
            sign("other_key.bin", board_of(command), key)

    layout = read_layout(args.build)
    _, sector = partition(load_edt(app), "slot1_partition")
    signed = (app / "zephyr" / "zephyr.signed.bin").read_bytes()
    (args.out / "too_large.bin").write_bytes(signed + b"\xff" * (layout.slot1.size + sector - len(signed)))
    upload_limit = layout.slot1.size - sector  # mcumgr's: slot 1 minus MCUboot's trailer (one sector here)
    padded = signed + b"\xff" * (layout.slot1.size - sector // 2 - len(signed))
    (args.out / "over_upload_limit.bin").write_bytes(padded)

    # Larger code, so that MCUboot's header says the image does not fit (padding after the TLVs would not)
    measurement = measure(args.build)
    _, boot_limit = measurement.limit
    target = boot_limit + sector // 4
    if not target < upload_limit:
        raise SystemExit(f"no room between MCUboot's limit ({boot_limit} B) and mcumgr's ({upload_limit} B)")
    command = with_slot_size(command, 2 * layout.slot1.size)  # imgtool's own check would refuse it
    with tempfile.TemporaryDirectory() as folder:
        code = Path(folder) / "zephyr.bin"
        code.write_bytes(Path(source).read_bytes() + bytes(target - measurement.used))
        sign("over_boot_limit.bin", board_of(command), code=str(code))
    size = len((args.out / "over_boot_limit.bin").read_bytes())
    if not boot_limit < size < upload_limit:
        raise SystemExit(f"over_boot_limit.bin is {size} B, not between {boot_limit} B and {upload_limit} B")
    (args.out / "layout.json").write_text(json.dumps(dataclasses.asdict(layout), indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
