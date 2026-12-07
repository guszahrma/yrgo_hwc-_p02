#!/usr/bin/env python3
"""P02's firmware update demo app: upload demo builds to the boards, test or install them, restart,
confirm or revert, and follow each board's serial output.

Start it with tools/fw_update_demo/run.sh, which pauses the boards' CI runners first. The design is in
AGENTS.md (Firmware update demo app), the plan in docs/plans/fw_update_demo/plan.md.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import queue
import shutil
import subprocess
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import flash
import p02
from images import Candidate, ImageError, Slot, bootloader, describe, is_testing, load_candidate, matches, names, scan_builds, time_limit
from smp_link import Outcome, SmpLink

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_BUILD_ROOT = ROOT / "zephyr" / "app" / "build"
FLASHED_FILE = "fw_update_demo_flashed.json"  # in the build root: the demo build last flashed per board

POLL_S = 0.05  # how often each board's port is read
REFRESH_AFTER_START_S = 1.0  # P02 prints its start lines before mcumgr is ready
REFRESH_AFTER_TEXT_S = 0.5  # time for P02 to handle a text command
RESTARTING_COMMANDS = ("ready", "revert")  # P02 commands that may restart the board at once


# --------------------------------------------------------------------------------------------------
# The worker thread: one asyncio loop with a task per board. It talks to the window only through
# the window's queue, as Tkinter must only be used from its own thread.


class BoardSession:
    def __init__(self, board: p02.Board, events: queue.Queue, loop: asyncio.AbstractEventLoop) -> None:
        self.board = board
        self.events = events
        self.loop = loop
        self.link: SmpLink | None = None
        self.connected = False
        # One SMP request at a time: smpclient matches each answer to the request that waits for it.
        # Text is not held back: P02 receives SMP frames while it prints (see AGENTS.md)
        self.busy = asyncio.Lock()
        # Set when an SMP request got no valid answer: a late answer may still come and would be read
        # as the answer to the next request, so the port is opened again, which drops it
        self.out_of_step = False
        # While a demo build is flashed, the port is let go: esptool needs it, and the board restarts
        self.flashing = False
        self.released = asyncio.Event()
        self.released.set()

    def post(self, kind: str, *data: object) -> None:
        self.events.put((kind, self.board.key, *data))

    def log(self, direction: str, text: str) -> None:
        self.post("log", direction, text)

    async def run(self) -> None:
        """Keeps the port open: connects, reads lines, and connects again after the board is lost."""
        while True:
            while self.flashing:
                await asyncio.sleep(0.2)
            self.link = SmpLink(self.board.port)
            try:
                await self.link.connect(timeout_s=3.0)
            except Exception:
                # connect() opens the port before it asks for mcumgr's parameters: close it, or each
                # retry leaves one more open
                try:
                    await self.link.disconnect()
                except Exception:
                    pass
                self.post("connected", False)
                await asyncio.sleep(2.0)
                continue
            self.released.clear()
            if self.flashing:
                await self._let_go()
                continue
            self.connected = True
            self.post("connected", True)
            self.log("·", f"connected to {self.board.port}")
            # Not awaited: the loop must stay free to let go of the port when a flash waits for it
            self._spawn(self.refresh())
            await self.send_text("status", log=False)
            try:
                while True:
                    if self.out_of_step:
                        raise RuntimeError("an SMP answer did not come in time")
                    if self.flashing:
                        self.log("·", "port let go for flashing")
                        break
                    for line in await self.link.read_lines():
                        self.log("←", line)
                        if p02.is_start(line):
                            self.post("started", time.monotonic())
                            self.loop.call_later(REFRESH_AFTER_START_S, self._spawn, self.refresh())
                        behaviour = p02.self_test_behaviour(line)
                        if behaviour:
                            self.post("self_test", behaviour)
                        restart = p02.restart_behaviour(line)
                        if restart:
                            self.post("restart_behaviour", restart)
                    await asyncio.sleep(POLL_S)
            except Exception as e:
                self.log("·", f"lost the port ({e}); connecting again")
            finally:
                self.connected = False
                self.out_of_step = False
                self.post("connected", False)
                await self._let_go()
            await asyncio.sleep(1.0)

    async def _let_go(self) -> None:
        try:
            await self.link.disconnect()
        except Exception:
            pass
        self.released.set()

    def _spawn(self, coro) -> None:
        asyncio.ensure_future(coro)

    async def refresh(self) -> None:
        async with self.busy:
            await self._refresh()

    async def _refresh(self) -> None:
        if not (self.link and self.connected) or self.out_of_step:
            return
        try:
            slots = await self.link.read_slots()
        except Exception as e:
            self.log("SMP", f"image state read: no answer ({e})")
            self.out_of_step = True
            return
        self.post("slots", slots)

    async def send_text(self, text: str, log: bool = True) -> None:
        if not (self.link and self.connected):
            self.log("·", f"not connected: '{text}' not sent")
            return
        if log:
            self.log("→", text)
        await self.link.write_line(text)
        # A command such as 'confirm' changes the slots without SMP: read them again once P02 has
        # handled it. Not after one that may restart the board: nothing answers while it restarts,
        # and the slots are read when P02's start lines appear
        if text not in RESTARTING_COMMANDS:
            self.loop.call_later(REFRESH_AFTER_TEXT_S, self._spawn, self.refresh())

    async def set_self_test(self, behaviour: str) -> None:
        """Sets P02's self-test behaviour, keeps it after a reset, and reads it back from 'status'."""
        for command in (f"selftestmode {behaviour}", "store", "status"):
            await self.send_text(command)

    async def set_restart(self, behaviour: str) -> None:
        """Sets P02's restart request behaviour, keeps it after a reset, and reads it back from 'status'."""
        for command in (f"restartmode {behaviour}", "store", "status"):
            await self.send_text(command)

    async def smp(self, what: str, action, restarts: bool = False) -> Outcome | None:
        """Runs an SMP action, logs what it asked and what the board answered, then reads the slots.

        restarts: the action restarts the board when accepted. The slots are then read once P02's
        start lines appear, not at once: during MCUboot's swap nothing answers.
        """
        if not (self.link and self.connected):
            self.log("·", f"not connected: {what} not sent")
            return None
        async with self.busy:
            if not self.connected:  # the port was let go for flashing while this waited
                self.log("·", f"not connected: {what} not sent")
                return None
            self.log("SMP →", what)
            try:
                outcome = await action(self.link)
            except Exception as e:
                outcome = Outcome(False, f"{what}: no answer ({e})")
                self.out_of_step = True
            self.log("SMP ←", outcome.text)
            if not (restarts and outcome.ok):
                await self._refresh()
        return outcome

    async def upload(self, candidate: Candidate) -> None:
        image = candidate.path.read_bytes()
        last = [0.0]

        def progress(done: int, total: int) -> None:
            now = time.monotonic()
            if now - last[0] > 0.2 or done == total:
                last[0] = now
                self.post("progress", done, total)

        started = time.monotonic()
        outcome = await self.smp(
            f"upload {candidate.name} (v{candidate.version}, {candidate.size} B)",
            lambda link: link.upload(image, progress),
        )
        if outcome and outcome.ok:
            self.log("·", f"upload took {time.monotonic() - started:.1f} s")
        self.post("progress", 0, 0)


    async def flash(self, candidate: Candidate) -> None:
        """Erases both slots and writes the demo build's MCUboot and app, with the port let go meanwhile."""
        build = candidate.path.parents[2]  # <build>/app/zephyr/zephyr.signed.bin
        try:
            layout = flash.read_layout(build)
        except Exception as e:
            self.log("flash", f"{build.name}: cannot read its partitions ({e})")
            return
        steps = flash.commands(self.board.flasher, build, layout, self.board.port)
        async with self.busy:
            self.flashing = True
            try:
                await self.released.wait()
                self.log("flash →", f"{build.name}: erase both slots, write MCUboot and P02")
                ok = True
                for step in steps:
                    self.log("flash", " ".join(step))
                    ok = await self._run(step)
                    if not ok:
                        break
                self.log("flash ←", f"{build.name}: {'done' if ok else 'failed'}")
                if ok:
                    self.post("flashed", build.name)
            finally:
                self.flashing = False

    async def _run(self, command: list[str]) -> bool:
        try:
            process = await asyncio.create_subprocess_exec(
                *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
            )
        except OSError as e:
            self.log("flash", f"cannot start {command[0]}: {e}")
            return False
        assert process.stdout is not None
        # esptool redraws its progress with \r: show each step, not every percent
        async for raw in process.stdout:
            for line in raw.decode(errors="replace").split("\r"):
                if line.strip():
                    self.log("flash", line.rstrip())
        return await process.wait() == 0


class Worker:
    def __init__(self, boards: list[p02.Board], events: queue.Queue) -> None:
        self.loop = asyncio.new_event_loop()
        self.sessions = {b.key: BoardSession(b, events, self.loop) for b in boards}
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        for session in self.sessions.values():
            self.loop.create_task(session.run())
        self.loop.run_forever()

    def do(self, board: str, coro_fn) -> None:
        """Runs coro_fn(session) in the worker's loop; an exception it raises is shown in the log."""
        session = self.sessions[board]
        future = asyncio.run_coroutine_threadsafe(coro_fn(session), self.loop)

        def report(done) -> None:
            if not done.cancelled() and done.exception() is not None:
                e = done.exception()
                session.log("·", f"failed: {type(e).__name__}: {e}")

        future.add_done_callback(report)


# --------------------------------------------------------------------------------------------------
# The window


class BoardCard(ttk.LabelFrame):
    def __init__(self, master, app: App, board: p02.Board) -> None:
        super().__init__(master, text=board.title, padding=10)
        self.app = app
        self.board = board
        self.slots: list[Slot] = []
        self.all_candidates: list[Candidate] = []  # every known image; candidates: those in the dropdown
        self.candidates: list[Candidate] = []
        self.started_at: float | None = None  # when P02 last printed its start lines

        self.status = ttk.Label(self, text=f"{board.port} · not connected", foreground="#6b7280")
        self.status.grid(row=0, column=0, columnspan=4, sticky="w")

        slots = ttk.Frame(self)
        slots.grid(row=1, column=0, columnspan=4, sticky="we", pady=(8, 4))
        self.slot_labels = []
        for i in range(2):
            label = ttk.Label(
                slots, text=f"Slot {i}: –", justify="left", relief="groove", padding=6, width=34, wraplength=260
            )
            label.grid(row=0, column=i, sticky="nswe", padx=(0, 6))
            self.slot_labels.append(label)
        # MCUboot reports nothing about itself: a conclusion from the image in slot 0
        self.bootloader = ttk.Label(slots, text="Bootloader: –", justify="left")
        self.bootloader.grid(row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))

        self.self_test = ttk.Label(self, text="Self-test behaviour: –")
        self.self_test.grid(row=2, column=0, columnspan=2, sticky="w")
        self.restart_behaviour = ttk.Label(self, text="Restart request: –")
        self.restart_behaviour.grid(row=2, column=2, columnspan=2, sticky="w")

        self.countdown = ttk.Label(self, text="No test running", font=("TkDefaultFont", 12, "bold"))
        self.countdown.grid(row=3, column=0, columnspan=4, sticky="w", pady=(6, 0))

        ttk.Label(self, text="Demo build").grid(row=4, column=0, columnspan=2, sticky="w", pady=(8, 0))
        # Off: other boards' builds too, to show what happens with an image for the wrong board
        self.own_only = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            self, text="Only this board's", variable=self.own_only, command=self.refilter
        ).grid(row=4, column=2, columnspan=2, sticky="e", pady=(8, 0))
        self.choice = ttk.Combobox(self, state="readonly", width=48)
        self.choice.grid(row=5, column=0, columnspan=4, sticky="we")

        # P02's own commands, as text on the serial port
        product = ttk.LabelFrame(self, text="P02 (text commands)", padding=8)
        product.grid(row=6, column=0, columnspan=4, sticky="we", pady=(8, 0))
        for i, (label, command) in enumerate(
            (
                ("Status", lambda: self.text("status")),
                ("Confirm as P02", lambda: self.text("confirm")),
                ("Revert as P02", lambda: self.text("revert")),
                ("Hang", lambda: self.text("hang")),
            )
        ):
            ttk.Button(product, text=label, command=command).grid(row=0, column=i, sticky="we", padx=2, pady=2)
        # Stored with 'store', so it also acts after the restart that starts the update
        ttk.Label(product, text="Self-test after an update (stored):").grid(
            row=1, column=0, columnspan=4, sticky="w", pady=(6, 0)
        )
        for i, behaviour in enumerate(("pass", "fail", "skip")):
            ttk.Button(product, text=behaviour.capitalize(), command=lambda b=behaviour: self.set_self_test(b)).grid(
                row=2, column=i, sticky="we", padx=2, pady=2
            )
        # Also stored; with user-confirm, P02 waits for 'ready' after the client's restart request
        # and answers busy without it (fuz's time limit, 1.5 s)
        ttk.Label(product, text="Restart request (stored):").grid(
            row=3, column=0, columnspan=4, sticky="w", pady=(6, 0)
        )
        for i, behaviour in enumerate(("auto-confirm", "user-confirm")):
            ttk.Button(product, text=behaviour.capitalize(), command=lambda b=behaviour: self.set_restart(b)).grid(
                row=4, column=i, sticky="we", padx=2, pady=2
            )
        ttk.Button(product, text="Ready for restart", command=lambda: self.text("ready")).grid(
            row=4, column=2, sticky="we", padx=2, pady=2
        )

        # What the client (this app) does over SMP
        client = ttk.LabelFrame(self, text="Client (SMP)", padding=8)
        client.grid(row=7, column=0, columnspan=4, sticky="we", pady=(8, 0))
        self.progress = ttk.Progressbar(client, maximum=1.0)
        self.progress.grid(row=2, column=0, columnspan=3, sticky="we", pady=4)
        for i, (label, command) in enumerate(
            (
                ("Upload to slot 1", self.upload),
                ("Test", lambda: self.mark(False)),
                ("Install permanently", lambda: self.mark(True)),
                ("Restart", self.restart),
                ("Confirm as client", self.confirm_client),
                ("Revert as client", self.revert_client),
            )
        ):
            ttk.Button(client, text=label, command=command).grid(
                row=3 + i // 3, column=i % 3, sticky="we", padx=2, pady=2
            )

        # Writing MCUboot and P02 with the board's own tool, not through P02
        tool = board.flasher.tool
        flashing = ttk.LabelFrame(self, text=f"Flash ({'OpenOCD' if tool == 'openocd' else tool})", padding=8)
        flashing.grid(row=8, column=0, columnspan=4, sticky="we", pady=(8, 0))
        ttk.Button(flashing, text="Flash MCUboot and P02", command=self.flash).grid(row=0, column=0, padx=2, pady=2)
        ttk.Label(flashing, text="erases both slots; stored settings kept", foreground="#6b7280").grid(
            row=0, column=1, sticky="w", padx=6
        )

    # Actions: always offered; the board's answer shows in the log

    def selected(self) -> Candidate | None:
        index = self.choice.current()
        return self.candidates[index] if 0 <= index < len(self.candidates) else None

    def upload(self) -> None:
        candidate = self.selected()
        if candidate is None:
            self.app.note(self.board.key, "choose the firmware to upload first")
            return
        self.app.worker.do(self.board.key, lambda s: s.upload(candidate))

    def flash(self) -> None:
        candidate = self.selected()
        if candidate is None or candidate.board != self.board.board:
            self.app.note(self.board.key, f"choose a demo build for {self.board.board} first")
            return
        if not messagebox.askokcancel(
            "Flash",
            f"Flash {candidate.name} on the {self.board.title}?\n\n"
            "Both slots are erased, then its MCUboot and P02 are written. Stored settings are kept.",
            parent=self,
        ):
            return
        self.app.worker.do(self.board.key, lambda s: s.flash(candidate))

    def mark(self, permanent: bool) -> None:
        candidate = self.selected()
        if candidate is None:
            self.app.note(self.board.key, "choose the uploaded firmware first: its hash is marked")
            return
        what = f"{'install permanently' if permanent else 'test'} {candidate.name} ({candidate.short_hash})"
        self.app.worker.do(
            self.board.key, lambda s: s.smp(what, lambda link: link.mark(candidate.sha256, permanent))
        )

    def restart(self) -> None:
        self.app.worker.do(
            self.board.key, lambda s: s.smp("restart (os reset)", lambda link: link.reset(), restarts=True)
        )

    def confirm_client(self) -> None:
        self.app.worker.do(self.board.key, lambda s: s.smp("confirm as client", lambda link: link.confirm_running()))

    def revert_client(self) -> None:
        self.app.worker.do(
            self.board.key,
            lambda s: s.smp(
                "revert as client: restart without confirm (os reset)", lambda link: link.reset(), restarts=True
            ),
        )

    def set_self_test(self, behaviour: str) -> None:
        self.app.worker.do(self.board.key, lambda s: s.set_self_test(behaviour))

    def set_restart(self, behaviour: str) -> None:
        self.app.worker.do(self.board.key, lambda s: s.set_restart(behaviour))

    def text(self, command: str) -> None:
        self.app.worker.do(self.board.key, lambda s: s.send_text(command))

    # Updates from the worker

    def set_candidates(self, candidates: list[Candidate]) -> None:
        self.all_candidates = candidates
        self.refilter()

    def refilter(self) -> None:
        # This board's demo builds first, then files of unknown board, then (if shown) other boards'
        candidates = self.all_candidates
        own = [c for c in candidates if c.board == self.board.board]
        unknown = [c for c in candidates if c.board is None]
        other = [] if self.own_only.get() else [c for c in candidates if c.board not in (None, self.board.board)]
        previous = self.selected()
        self.candidates = own + unknown + other
        self.choice["values"] = [self.app.candidate_text(c) for c in self.candidates]
        if previous in self.candidates:
            self.choice.current(self.candidates.index(previous))
        else:
            self.choice.set("")

    def set_connected(self, connected: bool) -> None:
        self.status.configure(
            text=f"{self.board.port} · {'connected' if connected else 'not connected'}",
            foreground="#1e6b45" if connected else "#6b7280",
        )

    def set_slots(self, slots: list[Slot]) -> None:
        self.slots = slots
        if not is_testing(slots):
            self.started_at = None
        elif self.started_at is None:
            # The start lines were missed (the port came back after them): count from now
            self.started_at = time.monotonic()
        for i, label in enumerate(self.slot_labels):
            slot = next((s for s in slots if s.slot == i), None)
            if slot is None:
                # With swap using offset, mcumgr reads slot 1 one sector in, except during a test.
                # After a confirmed swap the previous image is at the start, so it is not reported.
                label.configure(
                    text=f"Slot {i}: not reported by mcumgr\nempty, or the previous image\n(see 'status')",
                    background="",
                )
                continue
            label.configure(
                text=f"Slot {i}: v{slot.version}\n{names(matches(slot, self.app.candidates))}\n{describe(slot, slots)}",
                background="#fff3d6" if slot.active and not slot.confirmed else "",
            )
        self.bootloader.configure(text=bootloader(slots, self.app.candidates, self.app.flashed.get(self.board.key)))

    def set_progress(self, done: int, total: int) -> None:
        self.progress["value"] = done / total if total else 0

    def tick(self) -> None:
        """Updates the countdown of a test image: the demo build's time limit from its last start."""
        if not is_testing(self.slots):
            self.countdown.configure(text="No test running", foreground="")
            return
        running = next(s for s in self.slots if s.active)
        limit = time_limit(matches(running, self.app.candidates))
        if not limit or self.started_at is None:
            self.countdown.configure(text="Test running: no time limit known", foreground="#7a4b00")
            return
        left = limit / 1000 - (time.monotonic() - self.started_at)
        if left > 0:
            self.countdown.configure(text=f"Test running: {left:4.1f} s left to confirm", foreground="#7a4b00")
        else:
            self.countdown.configure(text="Time limit passed: fuz restarts, MCUboot reverts", foreground="#b3261e")


class App:
    def __init__(self, root: tk.Tk, boards: list[p02.Board], build_root: Path) -> None:
        self.root = root
        self.build_root = build_root
        self.events: queue.Queue = queue.Queue()
        self.candidates: list[Candidate] = []
        self.added: list[Path] = []
        # The demo build this app last flashed on each board: its MCUboot is the one on the board
        self.flashed: dict[str, str] = self.load_flashed()

        root.title("P02 · Firmware update demo")
        root.columnconfigure(1, weight=1)
        root.rowconfigure(1, weight=1)

        # Candidate firmware
        left = ttk.LabelFrame(root, text="1 · Candidate firmware", padding=10)
        left.grid(row=0, column=0, sticky="nswe", padx=8, pady=8)
        buttons = ttk.Frame(left)
        buttons.pack(fill="x")
        ttk.Button(buttons, text="Scan builds", command=self.rescan).pack(side="left")
        ttk.Button(buttons, text="Add file…", command=self.add_file).pack(side="left", padx=(6, 0))
        self.tree = ttk.Treeview(left, columns=("version", "mode", "signature", "size", "hash"), height=14)
        self.tree.heading("#0", text="Demo build")
        self.tree.heading("version", text="Version")
        self.tree.heading("mode", text="Confirm mode")
        self.tree.heading("signature", text="Signature")
        self.tree.heading("size", text="Size")
        self.tree.heading("hash", text="SHA256")
        self.tree.column("#0", width=270)
        for column, width in (("version", 60), ("mode", 90), ("signature", 80), ("size", 70), ("hash", 90)):
            self.tree.column(column, width=width)
        self.tree.pack(fill="both", expand=True, pady=(6, 0))

        # Boards
        middle = ttk.Frame(root)
        middle.grid(row=0, column=1, sticky="nswe", padx=8, pady=8)
        self.cards: dict[str, BoardCard] = {}
        for i, board in enumerate(boards):
            card = BoardCard(middle, self, board)
            card.grid(row=0, column=i, sticky="nswe", padx=(0, 8))
            self.cards[board.key] = card

        # Serial log
        bottom = ttk.LabelFrame(root, text="3 · Serial log", padding=6)
        bottom.grid(row=1, column=0, columnspan=2, sticky="nswe", padx=8, pady=(0, 8))
        bottom.columnconfigure(0, weight=1)
        bottom.rowconfigure(0, weight=1)
        self.log = tk.Text(bottom, height=16, wrap="none", font=("TkFixedFont", 9), background="#14171d", foreground="#e4e7ec")
        self.log.grid(row=0, column=0, columnspan=3, sticky="nswe")
        scroll = ttk.Scrollbar(bottom, command=self.log.yview)
        scroll.grid(row=0, column=3, sticky="ns")
        self.log.configure(yscrollcommand=scroll.set, state="disabled")
        for key, colour in (("nucleo", "#f2b84b"), ("nano", "#7fd1a8"), ("daisy", "#c7a6f2")):
            self.log.tag_configure(key, foreground=colour)
        self.log.tag_configure("time", foreground="#8b93a1")
        self.log.tag_configure("smp", foreground="#8fb2e6")
        self.target = ttk.Combobox(bottom, state="readonly", values=[b.key for b in boards], width=8)
        self.target.current(0)
        self.target.grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.entry = ttk.Entry(bottom)
        self.entry.grid(row=1, column=1, sticky="we", padx=6, pady=(6, 0))
        self.entry.bind("<Return>", lambda _e: self.send())
        self.entry.bind("<<Copy>>", lambda _e: (self.copy_entry(), "break")[1])
        bottom.columnconfigure(1, weight=1)
        ttk.Button(bottom, text="Send", command=self.send).grid(row=1, column=2, pady=(6, 0))
        copying = ttk.Frame(bottom)
        copying.grid(row=2, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Button(copying, text="Copy selection", command=self.copy_selection).pack(side="left")
        ttk.Button(copying, text="Copy whole log", command=self.copy_all).pack(side="left", padx=(6, 0))
        # Ctrl+C and the right-click menu copy the same way as the buttons (see copy()); a click gives
        # the log the keyboard focus, which a disabled Text does not take by itself
        self.log.bind("<Button-1>", lambda _e: self.log.focus_set(), add="+")
        self.log.bind("<<Copy>>", lambda _e: (self.copy_selection(), "break")[1])
        menu = tk.Menu(self.log, tearoff=False)
        menu.add_command(label="Copy", command=self.copy_selection)
        menu.add_command(label="Copy whole log", command=self.copy_all)
        self.log.bind("<Button-3>", lambda e: menu.tk_popup(e.x_root, e.y_root))

        self.rescan()
        self.worker = Worker(boards, self.events)
        self.root.after(50, self.poll)
        self.root.after(200, self.tick)

    def copy_selection(self) -> None:
        if self.log.tag_ranges("sel"):
            self.copy(self.log.get("sel.first", "sel.last"))
        else:
            self.note(None, "nothing selected in the log")

    def copy_entry(self) -> None:
        if self.entry.selection_present():
            self.copy(self.entry.selection_get())

    def copy_all(self) -> None:
        self.copy(self.log.get("1.0", "end-1c"))

    def copy(self, text: str) -> None:
        # Tk serves the clipboard itself: the text can be pasted in Linux programs while the app runs
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        # WSLg passes the clipboard on to Windows only when its owner changes, so a second copy from
        # the app never got there: write Windows' clipboard directly (UTF-16, or clip.exe
        # reads the text in the console's code page)
        clip = shutil.which("clip.exe")
        if clip:
            try:
                subprocess.run([clip], input=text.encode("utf-16-le"), timeout=5, check=True)
            except (OSError, subprocess.SubprocessError) as e:
                self.note(None, f"copy to the Windows clipboard failed ({e})")

    def candidate_text(self, c: Candidate) -> str:
        return f"{c.name} · v{c.version}" + (f" · {c.mode}" if c.mode else "") + f" · {c.signature}"

    def rescan(self) -> None:
        candidates = scan_builds(self.build_root)
        for path in self.added:
            try:
                candidates.append(load_candidate(path))
            except (OSError, ImageError) as e:
                self.note(None, f"{path}: {e}")
        self.candidates = candidates
        self.tree.delete(*self.tree.get_children())
        for c in candidates:
            self.tree.insert(
                "", "end", text=c.name, values=(c.version, c.mode or "–", c.signature, f"{c.size / 1024:.1f} KB", c.short_hash),
            )
        for card in self.cards.values():
            card.set_candidates(candidates)
            card.set_slots(card.slots)

    def add_file(self) -> None:
        name = filedialog.askopenfilename(
            title="Signed image", filetypes=[("Signed images", "*.signed.bin *.bin"), ("All files", "*")]
        )
        if name:
            self.added.append(Path(name))
            self.rescan()

    def send(self) -> None:
        text = self.entry.get().strip()
        if text:
            self.worker.do(self.target.get(), lambda s: s.send_text(text))
            self.entry.delete(0, "end")

    def load_flashed(self) -> dict[str, str]:
        try:
            return json.loads((self.build_root / FLASHED_FILE).read_text())
        except (OSError, ValueError):
            return {}

    def save_flashed(self) -> None:
        try:
            (self.build_root / FLASHED_FILE).write_text(json.dumps(self.flashed, indent=2) + "\n")
        except OSError as e:
            self.note(None, f"cannot save {FLASHED_FILE}: {e}")

    def note(self, board: str | None, text: str) -> None:
        self.append(board, "·", text)

    def append(self, board: str | None, direction: str, text: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", time.strftime("%H:%M:%S "), "time")
        self.log.insert("end", f"{(board or 'app'):<7}", board or "")
        self.log.insert("end", f"{direction:<6}", "smp" if direction.startswith(("SMP", "flash")) else "")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def poll(self) -> None:
        try:
            while True:
                kind, board, *data = self.events.get_nowait()
                card = self.cards[board]
                if kind == "log":
                    self.append(board, data[0], data[1])
                elif kind == "connected":
                    card.set_connected(data[0])
                elif kind == "slots":
                    card.set_slots(data[0])
                elif kind == "started":
                    card.started_at = data[0]
                elif kind == "self_test":
                    card.self_test.configure(text=f"Self-test behaviour: {data[0]}")
                elif kind == "restart_behaviour":
                    card.restart_behaviour.configure(text=f"Restart request: {data[0]}")
                elif kind == "progress":
                    card.set_progress(*data)
                elif kind == "flashed":
                    self.flashed[board] = data[0]
                    self.save_flashed()
                    card.set_slots(card.slots)
        except queue.Empty:
            pass
        self.root.after(50, self.poll)

    def tick(self) -> None:
        for card in self.cards.values():
            card.tick()
        self.root.after(200, self.tick)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--boards", default=",".join(b.key for b in p02.BOARDS), help="e.g. nucleo or nucleo,nano")
    parser.add_argument("--build-root", type=Path, default=DEFAULT_BUILD_ROOT, help="where the demo builds are")
    args = parser.parse_args()
    keys = args.boards.split(",")
    boards = [b for b in p02.BOARDS if b.key in keys]
    if not boards:
        parser.error(f"no known board in '{args.boards}'")
    root = tk.Tk()
    App(root, boards, args.build_root)
    root.mainloop()


if __name__ == "__main__":
    main()
