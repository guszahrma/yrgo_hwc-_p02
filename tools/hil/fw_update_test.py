#!/usr/bin/env python3
"""Hardware test of firmware updates: the right and the wrong cases, over SMP and P02's text commands.

    python3 tools/hil/fw_update_test.py --port /dev/tty_nucleo_g0b1re --builds <folder> --images <folder>

<builds> holds the demo builds (tools/fw_update_demo/build_demo.sh), each with mcuboot/zephyr/zephyr.hex
and app/zephyr/zephyr.signed.{hex,bin}: v1 and v2 by_product and v2 by_client, all with demo_key and
fuz's 20 s time limit (see BUILDS). <images> holds what tools/hil/fw_update_images.py makes from v2. The
test flashes v1 itself (OpenOCD, both slots erased first) whenever a case does not start from v1
running and confirmed, so the first case starts from a known board.

Each case prints PASS or FAIL; the board's text lines are printed with '|' in front. Needs smpclient
(pip install smpmgr) and OpenOCD. Exits with 1 if any case fails. Nucleo only so far.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fw_update_demo"))
from flash import Flasher, Layout, Region, commands  # noqa: E402
from images import Slot, read_sha256  # noqa: E402
from p02 import is_start, restart_behaviour, self_test_behaviour  # noqa: E402
from smp_link import Outcome, SmpLink  # noqa: E402

# The demo builds the test needs, by role (folder names from build_demo.sh)
BUILDS = {
    "v1": "nucleo_g0b1re_v1.0.0_by_product_demo_key",
    "v2": "nucleo_g0b1re_v2.0.0_by_product_demo_key",
    "v2_by_client": "nucleo_g0b1re_v2.0.0_by_client_demo_key",
}
FLASHER = Flasher("openocd", "board/st_nucleo_g0.cfg")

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

    def __init__(self, port: str, builds: Path, images: Path) -> None:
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
        deadline = time.monotonic() + BOOT_S
        while True:
            self.link = SmpLink(self.port)  # a new one each time, as the demo app does
            try:
                await self.link.connect()
                return
            except Exception:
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

    async def quiet(self, seconds: float) -> None:
        """Reads the board's lines for a while (nothing expected)."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            await self.poll()
            await asyncio.sleep(0.1)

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
        build = self.builds / BUILDS["v1"]
        for command in commands(FLASHER, build, self.layout, self.port):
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

    async def settings(self, selftest: str, restart: str = "auto-confirm") -> None:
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

    def image(self, name: str) -> bytes:
        if name in BUILDS:
            return (self.builds / BUILDS[name] / "app" / "zephyr" / "zephyr.signed.bin").read_bytes()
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


# --- the cases ----------------------------------------------------------------------------------
# Each starts from v1 running and confirmed. (number, name, function)


async def upload_text_and_slot1(rig: Rig) -> None:
    """1-3: upload v2 while 'status' is sent; slot 1 shows v2; confirming slot 1 before it ran is refused."""
    image = rig.image("v2")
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
    """4: 'selftestmode pass': v2 starts as a test, confirms itself and is kept after a restart."""
    await rig.settings("pass")
    since = await rig.start_test("v2")
    await rig.wait_line("Self-test running (simulated): passes", BOOT_S, since)
    await rig.wait_line("Self-test passed", SELF_TEST_S + 3, since)
    await rig.wait_running("2.0.0", True, 5)
    since = len(rig.lines)
    expect((await rig.restart()).ok, "restart refused")
    await rig.wait_start(since)
    await rig.wait_running("2.0.0", True, BOOT_S)


async def client_refused_during_test(rig: Rig) -> None:
    """5: by_product: the client's confirm is refused while v2 is a test; P02's 'confirm' keeps it."""
    await rig.settings("skip")
    since = await rig.start_test("v2")
    await rig.wait_line("Self-test skipped", BOOT_S, since)
    outcome = await rig.link.confirm_running()
    print(f"    {outcome.text}")
    expect(not outcome.ok and "accessdenied" in outcome.text, f"expected accessdenied: {outcome.text}")
    await rig.wait_running("2.0.0", False, 5)
    since = len(rig.lines)
    await rig.send("confirm")
    await rig.wait_line("confirmed: kept after the next reset", 3, since)
    await rig.wait_running("2.0.0", True, 5)


async def self_test_fail(rig: Rig) -> None:
    """6: 'selftestmode fail': v2 reverts itself, v1 runs confirmed."""
    await rig.settings("fail")
    since = await rig.start_test("v2")
    await rig.wait_line("Self-test running (simulated): fails", BOOT_S, since)
    await rig.wait_line("Self-test failed", SELF_TEST_S + 3, since)
    await rig.wait_running("1.0.0", True, BOOT_S)


async def time_limit(rig: Rig) -> None:
    """7: 'selftestmode skip' and no decision: fuz restarts after its time limit, v1 comes back."""
    await rig.settings("skip")
    since = await rig.start_test("v2")
    await rig.wait_line("Self-test skipped", BOOT_S, since)
    started = time.monotonic()
    await rig.wait_running("2.0.0", False, 5)
    await rig.wait_running("1.0.0", True, CONFIRM_TIMEOUT_S + BOOT_S)
    elapsed = time.monotonic() - started
    expect(elapsed > CONFIRM_TIMEOUT_S - 5, f"reverted after {elapsed:.0f} s, before the time limit")


async def revert_command(rig: Rig) -> None:
    """8: 'selftestmode skip', then P02's 'revert': v1 comes back."""
    await rig.settings("skip")
    since = await rig.start_test("v2")
    await rig.wait_line("Self-test skipped", BOOT_S, since)
    await rig.send("revert")
    await rig.wait_running("1.0.0", True, BOOT_S)


async def hang_during_self_test(rig: Rig) -> None:
    """9: 'selftestmode pass' and 'hang' before it passes: no decision, the watchdog's restart reverts."""
    await rig.settings("pass")
    since = await rig.start_test("v2")
    await rig.wait_line("Self-test running (simulated): passes", BOOT_S, since)
    await rig.send("hang")
    await rig.wait_running("1.0.0", True, BOOT_S)
    expect(not any("Self-test passed" in line for line in rig.lines[since:]), "the self-test passed after 'hang'")


async def client_confirms(rig: Rig) -> None:
    """10: v2 by_client: P02's self-test waits for the client; the client's confirm keeps v2."""
    await rig.settings("pass")
    since = await rig.start_test("v2_by_client")
    await rig.wait_line("only the client may confirm", BOOT_S + SELF_TEST_S, since)
    outcome = await rig.link.confirm_running()
    print(f"    {outcome.text}")
    expect(outcome.ok, "the client's confirm refused")
    since = len(rig.lines)
    expect((await rig.restart()).ok, "restart refused")
    await rig.wait_start(since)
    await rig.wait_running("2.0.0", True, BOOT_S)


async def client_reverts(rig: Rig) -> None:
    """11: v2 by_client: the client restarts without confirming, v1 comes back."""
    await rig.settings("skip")
    since = await rig.start_test("v2_by_client")
    await rig.wait_line("Self-test skipped", BOOT_S, since)
    await rig.wait_running("2.0.0", False, 5)
    expect((await rig.restart()).ok, "restart refused")
    await rig.wait_running("1.0.0", True, BOOT_S)


async def restart_declined(rig: Rig) -> None:
    """12: 'restartmode user-confirm' and no 'ready': the client gets busy, v1 runs on."""
    await rig.settings("skip", "user-confirm")
    since = len(rig.lines)
    outcome = await rig.restart()
    expect(not outcome.ok and "busy" in outcome.text, f"expected busy: {outcome.text}")
    await rig.wait_line("not confirmed in time", 3, since)
    await rig.quiet(1)
    expect(not any(is_start(line) for line in rig.lines[since:]), "P02 restarted")
    await rig.settings("skip")


async def restart_ready(rig: Rig) -> None:
    """13: 'restartmode user-confirm' and 'ready': the board restarts."""
    await rig.settings("skip", "user-confirm")
    since = len(rig.lines)
    restart = asyncio.create_task(rig.link.reset())
    await rig.wait_line("Restart requested", 2, since)
    await rig.send("ready")
    outcome = await restart
    print(f"    {outcome.text}")
    expect(outcome.ok, "restart refused after 'ready'")
    await rig.wait_start(since)
    await rig.settings("skip")


async def refused_by_board_check(rig: Rig, name: str) -> None:
    image = rig.image(name)
    expect((await rig.upload(image)).ok, "upload refused (fuz checks the board after it)")
    slots = await rig.slots()
    expect(not any(s.sha256 == read_sha256(image) for s in slots), f"the image is still in slot 1: {slots}")
    expect(not (await rig.mark_for_test(image)).ok, "image test accepted")
    await rig.wait_running("1.0.0", True, 5)


async def other_board(rig: Rig) -> None:
    """14: an image for another board: erased after the upload, image test refused, v1 runs on."""
    await refused_by_board_check(rig, "other_board.bin")


async def no_board(rig: Rig) -> None:
    """15: an image without a board target: erased after the upload, image test refused, v1 runs on."""
    await refused_by_board_check(rig, "no_board.bin")


async def other_key(rig: Rig) -> None:
    """16: an image signed with another key: MCUboot does not start it, v1 runs on."""
    await rig.settings("skip")
    since = await rig.start_test("other_key.bin")
    await rig.wait_start(since)
    await rig.wait_running("1.0.0", True, BOOT_S)


async def too_large(rig: Rig) -> None:
    """17: an image larger than slot 1: the upload is refused."""
    expect(not (await rig.upload(rig.image("too_large.bin"))).ok, "upload accepted")
    await rig.wait_running("1.0.0", True, 5)


# The order keeps the flashing down: the cases that keep v2 come last, each followed by a flash
CASES: list[tuple[str, Callable[[Rig], Awaitable[None]]]] = [
    ("17 too large", too_large),
    ("1-3 upload, text during it, slot 1", upload_text_and_slot1),
    ("14 other board", other_board),
    ("15 no board target", no_board),
    ("16 other key", other_key),
    ("6 self-test fails", self_test_fail),
    ("7 time limit", time_limit),
    ("8 revert command", revert_command),
    ("9 hang during the self-test", hang_during_self_test),
    ("11 by_client: client reverts", client_reverts),
    ("12 restart declined", restart_declined),
    ("13 restart after ready", restart_ready),
    ("4 self-test passes", self_test_pass),
    ("5 by_product: client refused during the test", client_refused_during_test),
    ("10 by_client: client confirms", client_confirms),
]


async def run(args: argparse.Namespace) -> int:
    rig = Rig(args.port, args.builds, args.images)
    skipped = []
    if not (args.images / "other_key.bin").exists():
        skipped.append("16 other key")  # an unsigned build: MCUboot checks no signature
    failures = []
    ran = 0
    await rig.connect()
    try:
        await rig.flash_v1()
        for name, case in CASES:
            if name in skipped or (args.only and not any(name.startswith(n + " ") for n in args.only)):
                continue
            ran += 1
            print(f"\n=== {name}: {case.__doc__.split(': ', 1)[1]}")
            started = time.monotonic()
            try:
                await rig.start_from_v1()
                await case(rig)
                print(f"PASS: {name} ({time.monotonic() - started:.0f} s)")
            except Exception as e:  # Failed, or the board stopped answering
                failures.append(name)
                print(f"FAIL: {name}: {e}")
    finally:
        await rig.disconnect()
    for name in skipped:
        print(f"SKIP: {name} (no signed build)")
    print(f"\n{ran - len(failures)} passed, {len(failures)} failed: {', '.join(failures) or '-'}")
    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", default="/dev/tty_nucleo_g0b1re")
    parser.add_argument("--builds", type=Path, required=True)
    parser.add_argument("--images", type=Path, required=True)
    parser.add_argument("--only", nargs="*", help="run only these cases, by number (e.g. 4 1-3)")
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
