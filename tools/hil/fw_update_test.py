#!/usr/bin/env python3
"""Hardware test of firmware updates: the right and the wrong cases, over SMP and P02's text commands.

    python3 tools/hil/fw_update_test.py --board nucleo --builds <folder> --images <folder>

<builds> holds the demo builds (tools/fw_update_demo/build_demo.sh), each with mcuboot/zephyr/zephyr.hex
and app/zephyr/zephyr.signed.{hex,bin}: v1 by_product, and v2 in each confirm mode, all with demo_key
and fuz's 20 s time limit (none with at_boot; see BUILDS). <images> holds what tools/hil/fw_update_images.py makes from v2. The
test flashes v1 itself (both slots erased first, as the demo app flashes) before the first case and
whenever a case does not start from v1 running and confirmed, so each case starts from a known board.

Each case prints PASS or FAIL; the board's text lines are printed with '|' in front. Needs smpclient
(pip install smpmgr) and the board's flash tool (see BOARDS in tools/fw_update_demo/p02.py). Exits
with 1 if any case fails.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fw_update_demo"))
from flash import Layout, Region, commands  # noqa: E402
from images import Slot, read_sha256  # noqa: E402
from p02 import BOARDS, Board, is_start, restart_behaviour, self_test_behaviour  # noqa: E402
from smp_link import Outcome, SmpLink  # noqa: E402
from smpclient.exceptions import SMPBadSequence  # noqa: E402

# The demo builds the test needs, by role; the folder is <board>_<this> (build_demo.sh)
BUILDS = {
    "v1_by_product": "v1.0.0_by_product_demo_key",
    "v2_by_product": "v2.0.0_by_product_demo_key",
    "v2_by_client": "v2.0.0_by_client_demo_key",
    "v2_by_any": "v2.0.0_by_any_demo_key",
    "v2_at_boot": "v2.0.0_at_boot_demo_key",
}
# The wrong images are not builds: tools/hil/fw_update_images.py makes them from v2_by_product in CI's
# build job and puts them in <images>: signed again for another board (other_board.bin), without a
# board target (no_board.bin) or with another key (other_key.bin); padded to more than slot 1
# (too_large.bin) or to more than mcumgr's limit for an upload (over_upload_limit.bin); and with its code
# padded to more than MCUboot's limit but less than mcumgr's (over_boot_limit.bin).


@dataclass(frozen=True)
class BootLines:
    """What the board's MCUboot prints, as far as the test reads it."""

    started: str  # at each start
    swap_started: str  # when a swap may have started (2.2 resets the board after it)
    swap_done: str | None  # after the swap, before the image starts (None: 2.2 does not check it)
    refused: str | None  # when it does not start the image marked for test (None: it prints nothing)


# Espressif's MCUboot port (the Nano) prints no swap lines and no refusal: its swap takes ~3 s
# between its start line and 'Loading image 0'
BOOT_LINES = {
    "nucleo": BootLines("Booting MCUboot", "Starting swap using offset algorithm", None, "Image in the secondary slot is not valid"),
    "nano": BootLines("MCUboot 2nd stage bootloader", "MCUboot 2nd stage bootloader", "Loading image 0", None),
}


def reset_command(board: Board, port: str) -> list[str]:
    """A hardware reset of the board, as close to a power cut as CI gets (the board keeps its power)."""
    if board.flasher.tool == "openocd":  # through the ST-Link
        return ["openocd", "-f", board.flasher.target, "-c", "init", "-c", "reset run", "-c", "shutdown"]
    if board.flasher.tool == "esptool":  # through the board's own port: into the ROM bootloader, then a reset
        esptool = [sys.executable, "-m", "esptool", "--chip", board.flasher.target, "-p", port]
        return esptool + ["--before", "default-reset", "--after", "hard-reset", "chip-id"]
    raise ValueError(f"no hardware reset for {board.key}")


GITHUB = os.environ.get("GITHUB_ACTIONS") == "true"  # running in CI
CONFIRM_TIMEOUT_S = 20  # fuz's CONFIG_FUZ_CONFIRM_TIMEOUT_MS in the demo builds
SELF_TEST_S = 5  # Logic's SelfTestDurationMs
# From a restart to P02 answering SMP again, MCUboot's swap or revert included
BOOT_S = 40


class Failed(Exception):
    pass


def expect(condition: bool, what: str) -> None:
    if not condition:
        raise Failed(what)


def version(slot: Slot) -> str:
    return ".".join(slot.version.split(".")[:3])


class Rig:
    """The board, its port and its builds."""

    def __init__(self, board: Board, port: str, builds: Path, images: Path) -> None:
        self.board = board
        self.boot_lines = BOOT_LINES[board.key]
        self.port = port
        self.builds = builds
        self.images = images
        raw = json.loads((images / "layout.json").read_text())
        self.layout = Layout(
            raw["flash_base"], Region(**raw["boot"]), Region(**raw["slot0"]), Region(**raw["slot1"])
        )
        self.link = SmpLink(port)
        self.lines: list[str] = []  # every text line P02 printed

    # --- the port ---------------------------------------------------------------------------------

    async def connect(self) -> None:
        """Opens the port; done when an image state read gets its own answer."""
        deadline = time.monotonic() + BOOT_S
        while True:
            self.link = SmpLink(self.port)  # a new one each time, as the demo app does
            try:
                await self.link.connect()
                # Opened while P02 starts, the answer to mcumgr's parameters can come after the client
                # gave up on it, and every answer after it is one request late (SMPBadSequence)
                await self.link.read_slots()
                return
            except Exception:
                with contextlib.suppress(Exception):
                    await self.poll()  # the lines that came meanwhile
                await self.disconnect()
                if time.monotonic() > deadline:
                    raise
                await asyncio.sleep(1)

    async def disconnect(self) -> None:
        try:
            await self.link.disconnect()
        except Exception:  # not connected
            pass

    async def poll(self) -> None:
        for line in await self.link.read_lines():
            print(f"    | {line}")
            self.lines.append(line)

    async def send(self, command: str) -> None:
        print(f"    > {command}")
        await self.link.write_line(command)

    async def wait_line(self, text: str, timeout_s: float, since: int) -> str:
        """The first line from `since` on that contains `text`."""
        deadline = time.monotonic() + timeout_s
        while True:
            await self.poll()
            for line in self.lines[since:]:
                if text in line:
                    return line
            if time.monotonic() > deadline:
                raise Failed(f"no line with {text!r} within {timeout_s:.0f} s")
            await asyncio.sleep(0.1)

    async def command(self, command: str, reply: str) -> None:
        """Sends a text command and waits for a line with `reply`."""
        since = len(self.lines)
        await self.send(command)
        await self.wait_line(reply, 3, since)

    async def quiet(self, seconds: float) -> None:
        """Reads the board's lines for a while (nothing expected)."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            await self.poll()
            await asyncio.sleep(0.1)

    async def hardware_reset(self) -> None:
        print(f"    resetting the board ({self.board.flasher.tool})")
        through_port = self.board.flasher.tool == "esptool"
        if through_port:  # esptool needs the port to itself
            await self.disconnect()
        subprocess.run(reset_command(self.board, self.port), check=True, capture_output=True)
        if through_port:
            await self.connect()

    # --- the board's state ------------------------------------------------------------------------

    async def slots(self, timeout_s: float = BOOT_S) -> list[Slot]:
        """The slots from SMP image state read; retried while the board restarts or swaps."""
        deadline = time.monotonic() + timeout_s
        while True:
            await self.poll()
            try:
                return await self.link.read_slots()
            except Exception as e:  # no answer while MCUboot swaps or P02 starts
                if time.monotonic() > deadline:
                    raise Failed(f"no answer to image state read within {timeout_s:.0f} s ({e})")
                if isinstance(e, SMPBadSequence):
                    # A request sent during the restart was kept by the Nano's USB and answered after it,
                    # too late: every answer is now one request late, so the link is opened again
                    print("    an answer came too late: connecting again")
                    await self.disconnect()
                    await self.connect()
                    continue
                await asyncio.sleep(1)

    async def running(self, timeout_s: float = BOOT_S) -> Slot:
        for slot in await self.slots(timeout_s):
            if slot.active:
                return slot
        raise Failed("no active slot reported")

    async def wait_running(self, want: str, confirmed: bool, timeout_s: float) -> Slot:
        """Waits until the board runs `want` (a version) with the given confirmed state."""
        deadline = time.monotonic() + timeout_s
        while True:
            slot = await self.running(max(1.0, deadline - time.monotonic()))
            if version(slot) == want and slot.confirmed == confirmed:
                return slot
            if time.monotonic() > deadline:
                raise Failed(f"runs {slot.version} (confirmed: {slot.confirmed}), expected {want} (confirmed: {confirmed})")
            await asyncio.sleep(1)

    async def wait_start(self, since: int, timeout_s: float = BOOT_S) -> None:
        """Waits for P02's start line (after a restart)."""
        deadline = time.monotonic() + timeout_s
        while not any(is_start(line) for line in self.lines[since:]):
            if time.monotonic() > deadline:
                raise Failed(f"P02 did not start again within {timeout_s:.0f} s")
            await self.poll()
            await asyncio.sleep(0.1)

    # --- getting the board to a known state -------------------------------------------------------

    async def flash_v1(self) -> None:
        print("    flashing v1 (both slots erased)")
        await self.disconnect()
        build = self.build("v1_by_product")
        for command in commands(self.board.flasher, build, self.layout, self.port):
            subprocess.run(command, check=True, capture_output=True)
        await self.connect()
        await self.wait_running("1.0.0", True, BOOT_S)

    async def start_from_v1(self) -> None:
        """v1 running and confirmed: flashed again if not (a case that kept v2, or failed)."""
        try:
            slot = await self.running(10)
            if version(slot) == "1.0.0" and slot.confirmed:
                return
        except Failed:
            pass
        await self.flash_v1()

    async def settings(self, *, selftest: str, restart: str) -> None:
        """Stores P02's self-test and restart request behaviour, and checks them in 'status'."""
        for command in (f"selftestmode {selftest}", f"restartmode {restart}", "store"):
            await self.send(command)
            await self.quiet(0.3)
        since = len(self.lines)
        await self.send("status")
        line = await self.wait_line("Restart request behaviour:", 3, since)
        expect(restart_behaviour(line) == restart, f"restart behaviour not stored: {line!r}")
        found = [self_test_behaviour(x) for x in self.lines[since:] if self_test_behaviour(x)]
        expect(found == [selftest], f"self-test behaviour not stored: {found}")

    # --- updates ----------------------------------------------------------------------------------

    def build(self, role: str) -> Path:
        return self.builds / f"{self.board.board}_{BUILDS[role]}"

    def image(self, name: str) -> bytes:
        if name in BUILDS:
            return (self.build(name) / "app" / "zephyr" / "zephyr.signed.bin").read_bytes()
        return (self.images / name).read_bytes()

    async def upload(self, image: bytes) -> Outcome:
        started = time.monotonic()
        outcome = await self.link.upload(image, lambda done, total: None)
        print(f"    {outcome.text} ({time.monotonic() - started:.0f} s)")
        await self.poll()
        return outcome

    async def mark_for_test(self, image: bytes) -> Outcome:
        outcome = await self.link.mark(read_sha256(image), permanent=False)
        print(f"    {outcome.text}")
        return outcome

    async def restart(self) -> Outcome:
        outcome = await self.link.reset()
        print(f"    {outcome.text}")
        return outcome

    async def start_test(self, name: str) -> int:
        """Uploads an image, marks it for test and restarts; returns where its lines start."""
        image = self.image(name)
        expect((await self.upload(image)).ok, "upload refused")
        expect((await self.mark_for_test(image)).ok, "image test refused")
        since = len(self.lines)
        expect((await self.restart()).ok, "restart refused")
        return since


# --- 1. updates: self-test, confirm, revert and the restart request -----------------------------
# Each starts from v1 by_product running and confirmed; the name says which image it tests and its
# confirm mode. (number, name, function)


async def upload_text_and_slot1(rig: Rig) -> None:
    """1.1: v2 by_product uploaded while 'status' is sent; slot 1 shows v2; confirming slot 1 before it ran is refused."""
    image = rig.image("v2_by_product")
    upload = asyncio.create_task(rig.link.upload(image, lambda done, total: None))
    await asyncio.sleep(3)
    since = len(rig.lines)
    await rig.send("status")
    outcome = await upload
    print(f"    {outcome.text}")
    expect(outcome.ok, "upload with 'status' sent during it refused")
    await rig.wait_line("Board target:", 3, since)
    slots = await rig.slots()
    second = [s for s in slots if s.slot == 1]
    expect(bool(second) and second[0].sha256 == read_sha256(image), f"slot 1 does not hold v2: {slots}")
    expect(version(second[0]) == "2.0.0", f"slot 1 reports {second[0].version}")
    outcome = await rig.link.mark(read_sha256(image), permanent=True)
    print(f"    {outcome.text}")
    expect(not outcome.ok, "slot 1 confirmed before it ran")


async def self_test_pass(rig: Rig) -> None:
    """1.2: v2 by_product, 'selftestmode pass': v2 starts as a test, confirms itself and is kept after a restart."""
    await rig.settings(selftest="pass", restart="auto-confirm")
    since = await rig.start_test("v2_by_product")
    await rig.wait_line("Self-test running (simulated): passes", BOOT_S, since)
    await rig.wait_line("Self-test passed", SELF_TEST_S + 3, since)
    await rig.wait_running("2.0.0", True, 5)
    await rig.command("confirm", "Firmware v2.0.0+0 is already confirmed")
    since = len(rig.lines)
    expect((await rig.restart()).ok, "restart refused")
    await rig.wait_start(since)
    await rig.wait_running("2.0.0", True, BOOT_S)


async def client_refused_during_test(rig: Rig) -> None:
    """1.3: v2 by_product: the client's image test and confirm are refused while v2 is a test; after P02's 'confirm' the client's is accepted, and v2 is kept after a restart."""
    await rig.settings(selftest="skip", restart="auto-confirm")
    since = await rig.start_test("v2_by_product")
    await rig.wait_line("Self-test skipped", BOOT_S, since)
    outcome = await rig.mark_for_test(rig.image("v1_by_product"))  # v1 is in slot 1 during the test
    expect(not outcome.ok and "accessdenied" in outcome.text, f"expected accessdenied: {outcome.text}")
    outcome = await rig.link.confirm_running()
    print(f"    {outcome.text}")
    expect(not outcome.ok and "accessdenied" in outcome.text, f"expected accessdenied: {outcome.text}")
    await rig.wait_running("2.0.0", False, 5)
    since = len(rig.lines)
    await rig.send("confirm")
    await rig.wait_line("confirmed: kept after the next reset", 3, since)
    await rig.wait_running("2.0.0", True, 5)
    outcome = await rig.link.confirm_running()
    print(f"    {outcome.text}")
    expect(outcome.ok, "the client's confirm refused after P02's")
    since = len(rig.lines)
    expect((await rig.restart()).ok, "restart refused")
    await rig.wait_start(since)
    await rig.wait_running("2.0.0", True, BOOT_S)


async def self_test_fail(rig: Rig) -> None:
    """1.4: v2 by_product, 'selftestmode fail': v2 reverts itself, v1 runs confirmed."""
    await rig.settings(selftest="fail", restart="auto-confirm")
    since = await rig.start_test("v2_by_product")
    await rig.wait_line("Self-test running (simulated): fails", BOOT_S, since)
    await rig.wait_line("Self-test failed", SELF_TEST_S + 3, since)
    await rig.wait_running("1.0.0", True, BOOT_S)


async def time_limit(rig: Rig) -> None:
    """1.5: v2 by_product, 'selftestmode skip' and no decision: fuz restarts after its time limit, v1 comes back."""
    await rig.settings(selftest="skip", restart="auto-confirm")
    since = await rig.start_test("v2_by_product")
    await rig.wait_line("Self-test skipped", BOOT_S, since)
    started = time.monotonic()
    await rig.wait_running("2.0.0", False, 5)
    await rig.wait_running("1.0.0", True, CONFIRM_TIMEOUT_S + BOOT_S)
    elapsed = time.monotonic() - started
    expect(elapsed > CONFIRM_TIMEOUT_S - 5, f"reverted after {elapsed:.0f} s, before the time limit")


async def revert_command(rig: Rig) -> None:
    """1.6: v2 by_product, 'selftestmode skip', then P02's 'revert': v1 comes back."""
    await rig.settings(selftest="skip", restart="auto-confirm")
    since = await rig.start_test("v2_by_product")
    await rig.wait_line("Self-test skipped", BOOT_S, since)
    await rig.send("revert")
    await rig.wait_running("1.0.0", True, BOOT_S)


async def hang_during_self_test(rig: Rig) -> None:
    """1.7: v2 by_product, 'selftestmode pass' and 'hang' before it passes: no decision, the watchdog's restart reverts."""
    await rig.settings(selftest="pass", restart="auto-confirm")
    since = await rig.start_test("v2_by_product")
    await rig.wait_line("Self-test running (simulated): passes", BOOT_S, since)
    await rig.send("hang")
    await rig.wait_running("1.0.0", True, BOOT_S)
    expect(not any("Self-test passed" in line for line in rig.lines[since:]), "the self-test passed after 'hang'")


async def client_confirms(rig: Rig) -> None:
    """1.8: v2 by_client: P02's self-test waits for the client; the client's confirm keeps v2, and then P02's says already confirmed."""
    await rig.settings(selftest="pass", restart="auto-confirm")
    since = await rig.start_test("v2_by_client")
    await rig.wait_line("only the client may confirm", BOOT_S + SELF_TEST_S, since)
    outcome = await rig.link.confirm_running()
    print(f"    {outcome.text}")
    expect(outcome.ok, "the client's confirm refused")
    await rig.wait_running("2.0.0", True, 5)
    await rig.command("confirm", "Firmware v2.0.0+0 is already confirmed")
    since = len(rig.lines)
    expect((await rig.restart()).ok, "restart refused")
    await rig.wait_start(since)
    await rig.wait_running("2.0.0", True, BOOT_S)


async def client_reverts(rig: Rig) -> None:
    """1.9: v2 by_client: the client restarts without confirming, v1 comes back."""
    await rig.settings(selftest="skip", restart="auto-confirm")
    since = await rig.start_test("v2_by_client")
    await rig.wait_line("Self-test skipped", BOOT_S, since)
    await rig.wait_running("2.0.0", False, 5)
    expect((await rig.restart()).ok, "restart refused")
    await rig.wait_running("1.0.0", True, BOOT_S)


async def restart_declined(rig: Rig) -> None:
    """1.10: v1 by_product, 'restartmode user-confirm' and no 'ready': the client gets busy, v1 runs on."""
    await rig.settings(selftest="skip", restart="user-confirm")
    since = len(rig.lines)
    outcome = await rig.restart()
    expect(not outcome.ok and "busy" in outcome.text, f"expected busy: {outcome.text}")
    await rig.wait_line("not confirmed in time", 3, since)
    await rig.quiet(1)
    expect(not any(is_start(line) for line in rig.lines[since:]), "P02 restarted")


async def restart_ready(rig: Rig) -> None:
    """1.11: v1 by_product, 'restartmode user-confirm' and 'ready': the board restarts."""
    await rig.settings(selftest="skip", restart="user-confirm")
    since = len(rig.lines)
    restart = asyncio.create_task(rig.link.reset())
    await rig.wait_line("Restart requested", 2, since)
    await rig.send("ready")
    outcome = await restart
    print(f"    {outcome.text}")
    expect(outcome.ok, "restart refused after 'ready'")
    await rig.wait_start(since)


async def confirm_confirmed(rig: Rig) -> None:
    """1.12: v1 by_product, confirmed: P02's 'confirm' says it is already confirmed, 'revert' that there is nothing to go back to."""
    await rig.command("confirm", "Firmware v1.0.0+0 is already confirmed")
    await rig.command("revert", "Firmware v1.0.0+0 is confirmed: nothing to go back to")
    await rig.wait_running("1.0.0", True, 5)


async def any_confirms(rig: Rig) -> None:
    """1.13: v2 by_any: the client's confirm during the test is accepted; then P02's says already confirmed."""
    await rig.settings(selftest="skip", restart="auto-confirm")
    since = await rig.start_test("v2_by_any")
    await rig.wait_line("Self-test skipped", BOOT_S, since)
    await rig.wait_running("2.0.0", False, 5)
    outcome = await rig.link.confirm_running()
    print(f"    {outcome.text}")
    expect(outcome.ok, "the client's confirm refused")
    await rig.wait_running("2.0.0", True, 5)
    await rig.command("confirm", "Firmware v2.0.0+0 is already confirmed")


async def any_product_confirms(rig: Rig) -> None:
    """1.14: v2 by_any, 'selftestmode pass': P02's self-test confirms v2; then the client's confirm is accepted, and v2 is kept after a restart."""
    await rig.settings(selftest="pass", restart="auto-confirm")
    since = await rig.start_test("v2_by_any")
    await rig.wait_line("Self-test passed", BOOT_S + SELF_TEST_S, since)
    await rig.wait_running("2.0.0", True, 5)
    outcome = await rig.link.confirm_running()
    print(f"    {outcome.text}")
    expect(outcome.ok, "the client's confirm refused after P02's")
    since = len(rig.lines)
    expect((await rig.restart()).ok, "restart refused")
    await rig.wait_start(since)
    await rig.wait_running("2.0.0", True, BOOT_S)


async def any_nobody_confirms(rig: Rig) -> None:
    """1.15: v2 by_any, 'selftestmode skip': nobody confirms, the client restarts, v1 comes back."""
    await rig.settings(selftest="skip", restart="auto-confirm")
    since = await rig.start_test("v2_by_any")
    await rig.wait_line("Self-test skipped", BOOT_S, since)
    await rig.wait_running("2.0.0", False, 5)
    expect((await rig.restart()).ok, "restart refused")
    await rig.wait_running("1.0.0", True, BOOT_S)


async def confirmed_at_boot(rig: Rig) -> None:
    """1.16: v2 at_boot: confirmed when it starts, so 'selftestmode fail' gives no revert, and 'revert' has nothing to go back to."""
    await rig.settings(selftest="fail", restart="auto-confirm")
    since = await rig.start_test("v2_at_boot")
    await rig.wait_start(since)
    await rig.wait_running("2.0.0", True, BOOT_S)
    await rig.quiet(SELF_TEST_S + 2)
    expect(not any("Self-test running" in line for line in rig.lines[since:]), "a self-test ran on a confirmed image")
    await rig.wait_running("2.0.0", True, 5)
    await rig.command("revert", "Firmware v2.0.0+0 is confirmed: nothing to go back to")
    await rig.command("confirm", "Firmware v2.0.0+0 is already confirmed")


# --- 2. interruptions ---------------------------------------------------------------------------


async def interrupted_upload(rig: Rig) -> None:
    """2.1: v2 by_product, the upload stopped halfway over what an earlier v2 left in slot 1: MCUboot does not start it, v1 runs on, and a new upload works."""
    # Slot 1 as on a board in use: v1 flashed (both slots erased), then v2 by_any tested and reverted, so
    # its remains are in slot 1. mcumgr erases slot 1 only sector by sector as it writes, so the remains
    # stay behind a stopped upload
    await rig.flash_v1()
    await rig.settings(selftest="skip", restart="auto-confirm")
    since = await rig.start_test("v2_by_any")
    await rig.wait_line("Self-test skipped", BOOT_S, since)
    expect((await rig.restart()).ok, "restart refused")
    await rig.wait_running("1.0.0", True, BOOT_S)

    image = rig.image("v2_by_product")
    halfway = asyncio.Event()

    def progress(done: int, total: int) -> None:
        if done > total // 2:
            halfway.set()

    upload = asyncio.create_task(rig.link.upload(image, progress))
    await asyncio.wait_for(halfway.wait(), 60)
    upload.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await upload
    print("    upload stopped halfway")
    await rig.disconnect()  # a new link: the answer to the stopped request may still come
    await rig.connect()

    # mcumgr's answer depends on the remains (it reads the hash from the end of the image, without
    # checking it), so only MCUboot's is checked: it must not start the half image
    marked = (await rig.mark_for_test(image)).ok
    since = len(rig.lines)
    expect((await rig.restart()).ok, "restart refused")
    await rig.wait_start(since)
    slot = await rig.running()  # at the first start, as in refused_at_restart_by_mcuboot
    expect(version(slot) == "1.0.0" and slot.confirmed, f"MCUboot started the half image: runs {slot.version}")
    refused_line = rig.boot_lines.refused
    if marked and refused_line:
        refused = any(refused_line in line for line in rig.lines[since:])
        expect(refused, "the half image was marked for test, but MCUboot did not say it refused it")

    expect((await rig.upload(image)).ok, "upload after the stopped one refused")
    second = [s for s in await rig.slots() if s.slot == 1]
    expect(bool(second) and second[0].sha256 == read_sha256(image), f"slot 1 does not hold v2: {second}")


async def reset_during_swap(rig: Rig) -> None:
    """2.2: v2 by_product, 'selftestmode pass': a hardware reset while MCUboot swaps; MCUboot finishes the swap, v2 starts as a test and confirms itself."""
    await rig.settings(selftest="pass", restart="auto-confirm")
    since = await rig.start_test("v2_by_product")
    boot = rig.boot_lines
    await rig.wait_line(boot.swap_started, BOOT_S, since)
    await rig.poll()
    reset_at = len(rig.lines)
    await rig.hardware_reset()
    await rig.wait_start(since)
    if boot.swap_done:
        # The lines right after the reset are lost while esptool has the port, so MCUboot's second start
        # is not seen: the swap must not have ended before the reset
        done = any(boot.swap_done in line for line in rig.lines[since:reset_at])
        expect(not done, "the reset came after the swap: MCUboot had finished it")
    else:
        lines = rig.lines[since:]
        first_start = next(i for i, line in enumerate(lines) if is_start(line))
        boots = sum(boot.started in line for line in lines[:first_start])
        expect(boots >= 2, "the reset came after the swap: MCUboot started only once before P02")
    await rig.wait_line("Self-test passed", BOOT_S, since)
    await rig.wait_running("2.0.0", True, 5)


# --- 3. wrong images: the board check, the upload limits and MCUboot refuse them ----------------


async def refused_after_upload_by_fuz(rig: Rig, name: str) -> None:
    image = rig.image(name)
    expect((await rig.upload(image)).ok, "upload refused (fuz checks the board after it)")
    slots = await rig.slots()
    expect(not any(s.sha256 == read_sha256(image) for s in slots), f"the image is still in slot 1: {slots}")
    await rig.command("status", "Second slot: empty")
    outcome = await rig.mark_for_test(image)
    # rc 8: IMG_MGMT_ERR_HASH_NOT_FOUND, no image with that hash
    expect(not outcome.ok and outcome.text.endswith("rc 8)"), f"expected rc 8: {outcome.text}")
    await rig.wait_running("1.0.0", True, 5)


async def refused_at_first_request_by_mcumgr(rig: Rig, name: str) -> None:
    started = time.monotonic()
    outcome = await rig.upload(rig.image(name))
    # rc 30: IMG_MGMT_ERR_INVALID_IMAGE_TOO_LARGE
    expect(not outcome.ok and re.search(r"\b30\b", outcome.text) is not None, f"expected rc 30: {outcome.text}")
    expect(time.monotonic() - started < 5, "refused only after the upload had started writing")
    await rig.wait_running("1.0.0", True, 5)


async def refused_at_restart_by_mcuboot(rig: Rig, name: str) -> None:
    """Uploads, marks for test and restarts; MCUboot must not start the image, so v1 runs at the first start."""
    since = await rig.start_test(name)
    await rig.wait_start(since)
    # Read at the first start, not waited for: fuz's time limit would also bring v1 back, had MCUboot started it
    slot = await rig.running()
    expect(version(slot) == "1.0.0" and slot.confirmed, f"MCUboot started it: runs {slot.version} (confirmed: {slot.confirmed})")


async def other_board(rig: Rig) -> None:
    """3.1: v2 by_product signed again for another board: erased after the upload, image test refused, v1 runs on."""
    await refused_after_upload_by_fuz(rig, "other_board.bin")


async def no_board(rig: Rig) -> None:
    """3.2: v2 by_product signed again without a board target: erased after the upload, image test refused, v1 runs on."""
    await refused_after_upload_by_fuz(rig, "no_board.bin")


async def too_large(rig: Rig) -> None:
    """3.3: v2 by_product padded to more than slot 1: the upload is refused at its first request."""
    await refused_at_first_request_by_mcumgr(rig, "too_large.bin")


async def over_upload_limit(rig: Rig) -> None:
    """3.4: v2 by_product padded to more than slot 1 minus MCUboot's trailer: the upload is refused at its first request."""
    await refused_at_first_request_by_mcumgr(rig, "over_upload_limit.bin")


async def other_key(rig: Rig) -> None:
    """3.5: v2 by_product signed again with another key: MCUboot does not start it, v1 runs on."""
    await rig.settings(selftest="skip", restart="auto-confirm")
    await refused_at_restart_by_mcuboot(rig, "other_key.bin")


async def over_boot_limit(rig: Rig) -> None:
    """3.6: v2 by_product with code too large for MCUboot but not for mcumgr: uploaded and marked for test, MCUboot does not start it, v1 runs on."""
    await rig.settings(selftest="skip", restart="auto-confirm")
    await refused_at_restart_by_mcuboot(rig, "over_boot_limit.bin")


# In number order; a case that keeps v2 makes the next one flash v1 again (~10 s)
CASES: list[tuple[str, Callable[[Rig], Awaitable[None]]]] = [
    ("1.1 v2 by_product: upload, text during it, slot 1", upload_text_and_slot1),
    ("1.2 v2 by_product: self-test passes", self_test_pass),
    ("1.3 v2 by_product: client refused during the test", client_refused_during_test),
    ("1.4 v2 by_product: self-test fails", self_test_fail),
    ("1.5 v2 by_product: time limit", time_limit),
    ("1.6 v2 by_product: revert command", revert_command),
    ("1.7 v2 by_product: hang during the self-test", hang_during_self_test),
    ("1.8 v2 by_client: client confirms", client_confirms),
    ("1.9 v2 by_client: client reverts", client_reverts),
    ("1.10 v1 by_product: restart declined", restart_declined),
    ("1.11 v1 by_product: restart after ready", restart_ready),
    ("1.12 v1 by_product: confirm a confirmed image", confirm_confirmed),
    ("1.13 v2 by_any: client confirms during the test", any_confirms),
    ("1.14 v2 by_any: P02 confirms first", any_product_confirms),
    ("1.15 v2 by_any: nobody confirms, the client restarts", any_nobody_confirms),
    ("1.16 v2 at_boot: confirmed at start", confirmed_at_boot),
    ("2.1 v2 by_product: upload stopped halfway", interrupted_upload),
    ("2.2 v2 by_product: reset during the swap", reset_during_swap),
    ("3.1 v2 by_product: other board", other_board),
    ("3.2 v2 by_product: no board target", no_board),
    ("3.3 v2 by_product: too large", too_large),
    ("3.4 v2 by_product: over the upload limit", over_upload_limit),
    ("3.5 v2 by_product: other key", other_key),
    ("3.6 v2 by_product: over MCUboot's limit", over_boot_limit),
]


async def run(args: argparse.Namespace) -> int:
    board = next(b for b in BOARDS if b.key == args.board)
    rig = Rig(board, args.port or board.port, args.builds, args.images)
    skipped = []
    if not (args.images / "other_key.bin").exists():
        skipped.append("3.5 v2 by_product: other key")  # an unsigned build: MCUboot checks no signature
    failures = []
    failed = False  # the case before
    ran = 0
    try:
        # Flashed before the first connect: the board may run something without SMP (ESP-IDF on the Nano)
        await rig.flash_v1()
        for name, case in CASES:
            if name in skipped or (args.only and not any(name.startswith(n + " ") for n in args.only)):
                continue
            ran += 1
            # In GitHub Actions, each case is a group that can be folded; PASS or FAIL comes after it, so it shows
            print(f"\n{'::group::' if GITHUB else ''}=== {name}: {case.__doc__.split(': ', 1)[1]}")
            started = time.monotonic()
            try:
                # After a failed case the board's state is unknown (e.g. slot 1 still marked for test): flash
                if failed:
                    await rig.flash_v1()
                else:
                    await rig.start_from_v1()
                await case(rig)
                result = f"PASS: {name} ({time.monotonic() - started:.0f} s)"
                failed = False
            except Exception as e:  # Failed, or the board stopped answering
                failures.append(name)
                failed = True
                result = f"FAIL: {name}: {e}"
            if GITHUB:
                print("::endgroup::")
            print(result)
    finally:
        await rig.disconnect()
    for name in skipped:
        print(f"SKIP: {name} (no signed build)")
    print(f"\n{ran - len(failures)} passed, {len(failures)} failed: {', '.join(failures) or '-'}")
    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--board", choices=[b.key for b in BOARDS], default="nucleo")
    parser.add_argument("--port", help="the board's port (default: its fixed name from tools/udev/99-p02.rules)")
    parser.add_argument("--builds", type=Path, required=True)
    parser.add_argument("--images", type=Path, required=True)
    parser.add_argument("--only", nargs="*", help="run only these cases, by number (e.g. 1.2 2.1)")
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
