"""One board's serial port, shared by SMP and text (smpclient; knows no product).

The board sends SMP frames and its own text on the same port. smpclient's serial transport sorts
the incoming bytes: frames go to the SMP requests, the rest is returned by read_lines(). Text and
frames are written from the same asyncio loop, and a frame is written in one go, so text cannot end
up inside a frame.
"""

from __future__ import annotations

import asyncio
import binascii
from collections.abc import Callable
from hashlib import sha256

from smp.error import MGMT_ERR
from smp.exceptions import SMPDecodeError
from smpclient import SMPClient
from smpclient.exceptions import SMPBadSequence, SMPUploadError
from smpclient.generics import error, success
from smpclient.requests.image_management import ImageStatesRead, ImageStatesWrite, ImageUploadWrite
from smpclient.requests.os_management import ResetWrite
from smpclient.transport.serial import SMPSerialTransport

from images import Slot

# How often a chunk of an upload is sent again when its answer does not come: SMP over a serial port
# has no retransmission of its own, so the client sends the chunk again (see AGENTS.md: Upload retries)
UPLOAD_RETRIES = 3
FIRST_CHUNK_TIMEOUT_S = 40.0  # as smpclient's upload(): the first request may erase flash first


class _Transport(SMPSerialTransport):
    """smpclient's serial transport, opened without touching DTR and RTS, and able to write text."""

    def __init__(self) -> None:
        # Without a write timeout, a board that takes no input blocks the write for ever
        super().__init__(write_timeout=2.0)
        # DTR high and RTS low: on the ESP32-S3's USB-Serial/JTAG, RTS high with DTR low resets the chip.
        # Linux raises both at open and pyserial then sets DTR before RTS, so with both low the Nano was
        # reset at every open (see AGENTS.md: Opening the port)
        self._conn.dtr = True
        self._conn.rts = False

    def drop_partial_frame(self) -> None:
        """Forgets a frame begun but not ended (its end was lost), and frames not yet read: the next
        answer would otherwise be added to it and not decode."""
        self._buffer.clear()
        self._buffer_state = SMPSerialTransport.BufferState.SERIAL
        while not self._smp_packet_queue.empty():
            self._smp_packet_queue.get_nowait()

    async def write_text(self, data: bytes) -> None:
        with self._serial_exception_to_disconnected():
            self._conn.write(data)
            await self._drain_tx()


class Outcome:
    """What the board answered: ok, and a line for the log."""

    def __init__(self, ok: bool, text: str) -> None:
        self.ok = ok
        self.text = text

    def __repr__(self) -> str:
        return f"Outcome({self.ok}, {self.text!r})"


def _answer(response: object, what: str) -> Outcome:
    if success(response):
        return Outcome(True, f"{what}: accepted")
    if error(response):
        return Outcome(False, f"{what}: refused ({_error_text(response)})")
    return Outcome(False, f"{what}: unexpected answer {response!r}")


def _error_text(response: object) -> str:
    # ErrorV1: rc (MGMT_ERR); ErrorV2: err.group and err.rc, the group's own code
    err = getattr(response, "err", None)
    if err is not None:
        return f"group {getattr(err, 'group', '?')}, rc {getattr(err, 'rc', '?')}"
    rc = getattr(response, "rc", "?")
    return f"rc {rc}{_mgmt_err_name(rc)}"


def _mgmt_err_name(rc: object) -> str:
    """mcumgr's name for a version 1 error code, e.g. ': busy' for 10 (MGMT_ERR_EBUSY), or ''."""
    try:
        return ": " + MGMT_ERR(rc).name.removeprefix("E").lower()
    except ValueError:
        return ""


class SmpLink:
    """One board's port. All methods run in the same asyncio loop."""

    def __init__(self, port: str, timeout_s: float = 2.5) -> None:
        self.port = port
        self._transport = _Transport()
        self._client = SMPClient(self._transport, port, timeout_s=timeout_s)
        self._partial = b""

    async def connect(self, timeout_s: float = 5.0) -> None:
        """Opens the port and reads the board's SMP buffer size (mcumgr's parameters)."""
        await self._client.connect(timeout_s)

    async def disconnect(self) -> None:
        await self._client.disconnect()

    async def read_lines(self) -> list[str]:
        """The complete text lines received since the last call (without SMP frames)."""
        data = self._partial + await self._transport.read_serial()
        *lines, self._partial = data.replace(b"\r", b"").split(b"\n")
        return [line.decode("utf-8", errors="replace") for line in lines]

    async def write_line(self, text: str) -> None:
        await self._transport.write_text(text.encode() + b"\r\n")

    async def read_slots(self) -> list[Slot]:
        response = await self._client.request(ImageStatesRead())
        if not success(response):
            raise RuntimeError(f"image state read: {_error_text(response)}")
        return [
            Slot(
                slot=s.slot,
                version=s.version,
                sha256=bytes(s.hash or b""),
                active=bool(s.active),
                confirmed=bool(s.confirmed),
                pending=bool(s.pending),
                permanent=bool(s.permanent),
                bootable=s.bootable is not False,
            )
            for s in response.images
        ]

    async def upload(self, image: bytes, progress: Callable[[int, int], None]) -> Outcome:
        """Writes the image to slot 1; progress(done, total) after each chunk.

        The steps of smpclient's upload(), with each chunk sent again when its answer does not come.
        mcumgr answers each chunk with the offset it expects next, also for a chunk it already has,
        so sending a chunk again is safe. A timeout after the last retry is raised to the caller.
        """
        offset = 0
        resent = 0
        while True:
            response, again = await self._upload_chunk(image, offset)
            resent += again
            if error(response):
                return Outcome(False, f"upload: refused ({_error_text(response)})")
            if response.off is None:
                return Outcome(False, "upload: no offset in the answer")
            offset = response.off
            progress(offset, len(image))
            if offset == len(image):
                break
        if response.match is False:
            return Outcome(False, "upload: the board's SHA256 of the image does not match")
        note = f", {resent} chunk(s) sent again" if resent else ""
        return Outcome(True, f"upload: {len(image)} B written to slot 1{note}")

    async def _upload_chunk(self, image: bytes, offset: int) -> tuple[object, int]:
        """The answer to the chunk at `offset`, and how often it was sent again."""
        first = offset == 0
        for attempt in range(UPLOAD_RETRIES + 1):
            request = ImageUploadWrite(
                off=offset,
                data=b"",
                image=1 if first else None,
                len=len(image) if first else None,
                sha=sha256(image).digest() if first else None,
                upgrade=False if first else None,
            )
            # smpclient's own sizing: as much data as the board's buffer takes
            request = self._client._maximize_upload_packet(request, image)
            timeout_s = FIRST_CHUNK_TIMEOUT_S if first else None
            try:
                return await self._client.request(request, timeout_s=timeout_s), attempt
            except (TimeoutError, binascii.Error, SMPDecodeError):  # no answer, or a damaged one
                if attempt == UPLOAD_RETRIES:
                    raise
                self._transport.drop_partial_frame()
            except SMPBadSequence:
                # The late answer to the try before: this try's own answer follows, and is dropped so
                # that the next answer belongs to the next request
                if attempt == UPLOAD_RETRIES:
                    raise
                try:
                    async with asyncio.timeout(self._client._timeout_s):
                        await self._transport.receive()
                except TimeoutError:
                    pass
        raise AssertionError("unreachable")

    async def mark(self, sha256: bytes, permanent: bool) -> Outcome:
        """Marks the image in slot 1 for a test at the next restart, or to install permanently."""
        response = await self._client.request(ImageStatesWrite(hash=sha256, confirm=permanent))
        return _answer(response, "install permanently" if permanent else "test at next restart")

    async def confirm_running(self) -> Outcome:
        """Confirms the running image (image state write, confirm without a hash)."""
        return _answer(await self._client.request(ImageStatesWrite(confirm=True)), "confirm as client")

    async def reset(self) -> Outcome:
        """Restarts the board (os reset)."""
        return _answer(await self._client.request(ResetWrite()), "restart")
