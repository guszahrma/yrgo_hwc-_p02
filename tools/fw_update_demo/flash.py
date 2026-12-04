"""Flashing a demo build: the commands that erase both slots and write MCUboot and the app (knows no product).

The slots are erased first, so that MCUboot's trailer from an earlier update cannot bring an old image
back (see AGENTS.md: Flashing); the rest of the flash, such as the stored settings, is kept. The
addresses come from the build's own devicetree, so a changed layout needs no change here.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Region:
    offset: int  # from the start of the flash
    size: int


@dataclass(frozen=True)
class Layout:
    """Where a build puts MCUboot and the slots."""

    flash_base: int  # the flash's address in the CPU's memory map (0x08000000 on an STM32)
    boot: Region
    slot0: Region
    slot1: Region


@dataclass(frozen=True)
class Flasher:
    """How a board is flashed: OpenOCD with a board file, or esptool for a chip on the serial port."""

    tool: str  # "openocd" or "esptool"
    target: str  # OpenOCD's board file, or esptool's chip


def read_layout(build: Path) -> Layout:
    """The partitions from the app's devicetree (edt.pickle), as the build's image size check reads them."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from check_image_size import load_edt  # tools/: reads Zephyr's devicetree package from the build

    edt = load_edt(build / "app")

    def region(label: str) -> Region:
        node = edt.label2node.get(label)
        if node is None:
            raise ValueError(f"{build.name}: no {label} in the devicetree")
        return Region(node.regs[0].addr, node.regs[0].size)

    flash = edt.label2node["slot0_partition"].parent.parent  # partition -> partitions -> flash
    return Layout(flash.regs[0].addr, region("boot_partition"), region("slot0_partition"), region("slot1_partition"))


def files(build: Path) -> tuple[Path, Path]:
    """MCUboot and the signed app of a sysbuild build, as .hex (addresses inside) and .bin."""
    return build / "mcuboot" / "zephyr", build / "app" / "zephyr"


def commands(flasher: Flasher, build: Path, layout: Layout, port: str, python: str = sys.executable) -> list[list[str]]:
    """The commands, in order, that erase both slots and write MCUboot and the app, then start the board."""
    mcuboot, app = files(build)
    if flasher.tool == "openocd":
        absolute = layout.flash_base
        return [
            [
                "openocd",
                "-f", flasher.target,
                "-c", "init",
                "-c", "reset halt",
                "-c", f"flash erase_address 0x{absolute + layout.slot0.offset:X} 0x{layout.slot0.size:X}",
                "-c", f"flash erase_address 0x{absolute + layout.slot1.offset:X} 0x{layout.slot1.size:X}",
                "-c", f"program {mcuboot / 'zephyr.hex'} verify",
                "-c", f"program {app / 'zephyr.signed.hex'} verify reset exit",
            ]
        ]  # fmt: skip
    if flasher.tool == "esptool":
        # --after no-reset until the last command: a reset in between would start MCUboot on a half-written flash
        esptool = [python, "-m", "esptool", "--chip", flasher.target, "-p", port, "-b", "460800", "--before", "default-reset"]
        return [
            esptool + ["--after", "no-reset", "erase-region", f"0x{layout.slot0.offset:X}", f"0x{layout.slot0.size:X}"],
            esptool + ["--after", "no-reset", "erase-region", f"0x{layout.slot1.offset:X}", f"0x{layout.slot1.size:X}"],
            esptool + [
                "--after", "hard-reset", "write-flash",
                f"0x{layout.boot.offset:X}", str(mcuboot / "zephyr.bin"),
                f"0x{layout.slot0.offset:X}", str(app / "zephyr.signed.bin"),
            ],
        ]  # fmt: skip
    raise ValueError(f"unknown flash tool '{flasher.tool}'")
