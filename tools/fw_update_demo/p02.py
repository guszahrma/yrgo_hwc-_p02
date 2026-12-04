"""What the demo app knows about P02: its boards and the lines it prints (standard library only)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from flash import Flasher


@dataclass(frozen=True)
class Board:
    key: str  # as on the command line of build_demo.sh and runner_pause.sh
    title: str
    port: str  # the fixed name from tools/udev/99-p02.rules
    board: str  # CONFIG_BOARD of its demo builds
    flasher: Flasher  # as CI flashes it (.github/workflows/ci.yml)


BOARDS = (
    Board("nucleo", "Nucleo-G0B1RE", "/dev/tty_nucleo_g0b1re", "nucleo_g0b1re", Flasher("openocd", "board/st_nucleo_g0.cfg")),
    Board(
        "nano", "Arduino Nano ESP32", "/dev/tty_arduino_nano_esp32", "arduino_nano_esp32", Flasher("esptool", "esp32s3")
    ),
)

# Printed by Logic's constructor each time P02 starts (Logic::loadStoredUserSettings())
STARTED = "Loading stored user settings..."

_SELF_TEST = re.compile(r"^Self-test behaviour after next update: (pass|fail|skip)\b")
_RESTART = re.compile(r"^Restart request behaviour: (auto-confirm|user-confirm)\b")


def is_start(line: str) -> bool:
    """Whether the line says that P02 has just started (after any restart)."""
    return line.strip() == STARTED


def self_test_behaviour(line: str) -> str | None:
    """The self-test behaviour from a line of 'status' or P02's start, or None."""
    found = _SELF_TEST.match(line.strip())
    return found.group(1) if found else None


def restart_behaviour(line: str) -> str | None:
    """The restart request behaviour from a line of 'status' or P02's start, or None."""
    found = _RESTART.match(line.strip())
    return found.group(1) if found else None
