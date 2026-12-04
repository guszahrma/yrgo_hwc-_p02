"""One board's serial port, shared by SMP and text (smpclient; knows no product).

The board sends SMP frames and its own text on the same port. smpclient's serial transport sorts
the incoming bytes: frames go to the SMP requests, the rest is returned by read_lines(). Text and
frames are written from the same asyncio loop, and a frame is written in one go, so text cannot end
up inside a frame.
"""

from __future__ import annotations

from collections.abc import Callable

from smp.error import MGMT_ERR
from smpclient import SMPClient
from smpclient.exceptions import SMPUploadError
from smpclient.generics import error, success
from smpclient.requests.image_management import ImageStatesRead, ImageStatesWrite
from smpclient.requests.os_management import ResetWrite
from smpclient.transport.serial import SMPSerialTransport

from images import Slot


class _Transport(SMPSerialTransport):
    """smpclient's serial transport, opened without touching DTR and RTS, and able to write text."""

    def __init__(self) -> None:
        # Without a write timeout, a board that takes no input blocks the write for ever
        super().__init__(write_timeout=2.0)
        # DTR/RTS low before opening: on the ESP32-S3's USB-Serial/JTAG they drive reset and boot mode
        self._conn.dtr = False
        self._conn.rts = False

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
        """Writes the image to slot 1; progress(done, total) after each chunk."""
        try:
            async for offset in self._client.upload(image, slot=1):
                progress(offset, len(image))
        except SMPUploadError as e:  # the board refused a chunk; a timeout is raised to the caller
            return Outcome(False, f"upload: refused ({e})")
        return Outcome(True, f"upload: {len(image)} B written to slot 1")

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
