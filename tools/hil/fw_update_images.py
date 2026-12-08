#!/usr/bin/env python3
"""Makes the images for the wrong cases of the firmware update hardware test, from a demo build.

    python3 tools/hil/fw_update_images.py --build zephyr/app/build/<v2 demo build> --out <folder>

Signs the demo build's unsigned zephyr.bin again with the build's own imgtool command (from its
build.ninja), changed for each case, and writes into <folder>:

    other_board.bin  board target TLV for another board (fuz's board check erases it)
    no_board.bin     no board target TLV (fuz's board check erases it)
    other_key.bin    signed with a key of its own (MCUboot from a demo_key build does not start it);
                     only when the build is signed
    too_large.bin    the signed image padded to one sector more than slot 1 (mcumgr refuses the upload)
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fw_update_demo"))
from flash import read_layout  # noqa: E402

# A board target that is not the Nucleo's, as Zephyr writes it (fuz compares all of it)
OTHER_BOARD = "arduino_nano_esp32/esp32s3/procpu"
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

    def sign(name: str, board: str | None, key: str | None = None) -> None:
        subprocess.run(changed(command, board=board, key=key, source=source, target=str(args.out / name)), check=True)

    sign("other_board.bin", OTHER_BOARD)
    sign("no_board.bin", None)
    if has_key(command):
        imgtool = command[: command.index("sign")]  # python and imgtool.py, as the build runs it
        with tempfile.TemporaryDirectory() as folder:
            key = str(Path(folder) / "other_key.pem")
            subprocess.run(imgtool + ["keygen", "-k", key, "-t", "ecdsa-p256"], check=True)
            board = command[command.index(BOARD_TLV) + 1]
            sign("other_key.bin", board, key)

    layout = read_layout(args.build)
    sector = 2048  # the Nucleo's flash sector; any size over the slot will do
    signed = (app / "zephyr" / "zephyr.signed.bin").read_bytes()
    (args.out / "too_large.bin").write_bytes(signed + b"\xff" * (layout.slot1.size + sector - len(signed)))
    (args.out / "layout.json").write_text(json.dumps(dataclasses.asdict(layout), indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
