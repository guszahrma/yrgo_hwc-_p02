"""Signed MCUboot images and the demo builds they come from (standard library only).

Knows no product: reads an image's header and hash, a build directory's .config, and matches the
slots a board reports over SMP with the images it knows.
"""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass
from pathlib import Path

IMAGE_MAGIC = 0x96F3B83D
TLV_INFO_MAGIC = 0x6907  # the TLV area: hash, key hash, signature
TLV_PROT_INFO_MAGIC = 0x6908  # the protected TLV area, covered by the signature
TLV_KEYHASH = 0x01  # SHA256 of the public key that checks the signature
TLV_SHA256 = 0x10  # the image hash, which mcumgr reports for each slot
# The signature TLVs (RSA 2048, ECDSA P-256 or P-384, RSA 3072, Ed25519); none in an unsigned image
TLV_SIGNATURES = (0x20, 0x22, 0x23, 0x24)

# MCUboot's own test key, which the demo builds sign with (public: for demos only)
DEMO_KEY_FILE = "root-ec-p256.pem"
OTHER_KEY_FILE = "demo_other_key.pem"  # made by build_demo.sh

# fuz's confirm modes, by the Kconfig symbol that selects each
CONFIRM_MODES = ("at_boot", "by_product", "by_client", "by_any")


class ImageError(Exception):
    """The file is not a signed MCUboot image."""


@dataclass(frozen=True)
class ImageHeader:
    version: str  # "2.0.0", or "2.0.0.5" with a build number, as mcumgr shows it
    hdr_size: int
    img_size: int
    protect_tlv_size: int


def read_header(image: bytes) -> ImageHeader:
    """The image header (struct image_header in MCUboot's image.h)."""
    if len(image) < 32:
        raise ImageError("too short for an image header")
    magic, _load_addr, hdr_size, protect_tlv_size, img_size, _flags = struct.unpack_from(
        "<IIHHII", image, 0
    )
    if magic != IMAGE_MAGIC:
        raise ImageError(f"no image header (magic 0x{magic:08x})")
    major, minor, revision, build = struct.unpack_from("<BBHI", image, 20)
    version = f"{major}.{minor}.{revision}" + (f".{build}" if build else "")
    return ImageHeader(version, hdr_size, img_size, protect_tlv_size)


def read_tlvs(image: bytes) -> dict[int, bytes]:
    """The TLVs after the code (the unprotected area: hash, key hash, signature), by type."""
    header = read_header(image)
    off = header.hdr_size + header.img_size + header.protect_tlv_size
    if off + 4 > len(image):
        raise ImageError("no TLV area after the code")
    magic, total = struct.unpack_from("<HH", image, off)
    if magic != TLV_INFO_MAGIC:
        raise ImageError(f"no TLV area after the code (magic 0x{magic:04x})")
    end = min(off + total, len(image))
    tlvs = {}
    pos = off + 4
    while pos + 4 <= end:
        tlv_type, length = struct.unpack_from("<HH", image, pos)
        tlvs[tlv_type] = bytes(image[pos + 4 : pos + 4 + length])
        pos += 4 + length
    return tlvs


def read_sha256(image: bytes) -> bytes:
    """The image's SHA256 TLV: the hash mcumgr reports for the slot the image is in."""
    sha256 = read_tlvs(image).get(TLV_SHA256)
    if sha256 is None:
        raise ImageError("no SHA256 TLV")
    return sha256


def read_key_hash(image: bytes) -> bytes | None:
    """The key hash of a signed image, or None if the image has no signature."""
    tlvs = read_tlvs(image)
    if not any(t in tlvs for t in TLV_SIGNATURES):
        return None
    return tlvs.get(TLV_KEYHASH, b"")


def key_name(key_file: str | None, key_hash: bytes) -> str:
    """A short name for the key an image is signed with: demo_key or other_key (build_demo.sh's names),
    the key file's name, or its hash."""
    if key_file:
        name = Path(key_file).name
        known = {DEMO_KEY_FILE: "demo_key", OTHER_KEY_FILE: "other_key"}
        return known.get(name, Path(name).stem)
    return f"key {key_hash[:4].hex()}" if key_hash else "signed"


def read_kconfig(path: Path) -> dict[str, str]:
    """A build's .config as {"CONFIG_X": "value"}, quotes removed; unset options left out."""
    values = {}
    for line in path.read_text().splitlines():
        if line.startswith("CONFIG_") and "=" in line:
            name, value = line.split("=", 1)
            values[name] = value.strip('"')
    return values


def confirm_mode(kconfig: dict[str, str]) -> str | None:
    """The confirm mode a build was made with ("by_any"), or None without fuz."""
    for mode in CONFIRM_MODES:
        if kconfig.get(f"CONFIG_FUZ_CONFIRM_{mode.upper()}") == "y":
            return mode
    return None


@dataclass(frozen=True)
class Candidate:
    """A signed image the app can upload: a demo build, or a file added by hand."""

    path: Path
    version: str
    sha256: bytes
    size: int
    name: str  # the build directory's name, or the file's
    board: str | None = None  # CONFIG_BOARD, from the build's .config
    board_target: str | None = None  # CONFIG_BOARD_TARGET, from the build's .config
    mode: str | None = None  # the confirm mode, from the build's .config
    timeout_ms: int | None = None  # fuz's time limit for confirming, 0 = none
    signature: str = "none"  # "none", or the key it is signed with ("demo_key")

    @property
    def short_hash(self) -> str:
        return f"{self.sha256[:2].hex()}…{self.sha256[-2:].hex()}"


def load_candidate(path: Path) -> Candidate:
    """Reads a signed image; if it is in a build directory, also the build's .config."""
    image = path.read_bytes()
    header = read_header(image)
    key_hash = read_key_hash(image)
    candidate = Candidate(
        path=path,
        version=header.version,
        sha256=read_sha256(image),
        size=len(image),
        name=path.name,
        signature="none" if key_hash is None else key_name(None, key_hash),
    )
    # <build>/app/zephyr/zephyr.signed.bin: the app's .config is next to it
    config = path.parent / ".config"
    if config.is_file():
        kconfig = read_kconfig(config)
        timeout = kconfig.get("CONFIG_FUZ_CONFIRM_TIMEOUT_MS")
        build_dir = path.parents[2] if len(path.parents) > 2 else path.parent
        candidate = Candidate(
            path=candidate.path,
            version=candidate.version,
            sha256=candidate.sha256,
            size=candidate.size,
            name=build_dir.name,
            board=kconfig.get("CONFIG_BOARD"),
            board_target=kconfig.get("CONFIG_BOARD_TARGET"),
            mode=confirm_mode(kconfig),
            timeout_ms=int(timeout) if timeout is not None else None,
            signature=(
                "none"
                if key_hash is None
                else key_name(kconfig.get("CONFIG_MCUBOOT_SIGNATURE_KEY_FILE"), key_hash)
            ),
        )
    return candidate


def scan_builds(build_root: Path) -> list[Candidate]:
    """The signed images in <build_root>/*/app/zephyr/, sorted by name; unreadable ones skipped."""
    found = []
    for path in sorted(build_root.glob("*/app/zephyr/zephyr.signed.bin")):
        try:
            found.append(load_candidate(path))
        except (OSError, ImageError):
            continue
    return found


@dataclass(frozen=True)
class Slot:
    """One slot as a board reports it over SMP (image state read)."""

    slot: int
    version: str
    sha256: bytes
    active: bool = False
    confirmed: bool = False
    pending: bool = False
    permanent: bool = False
    bootable: bool = True


def matches(slot: Slot, candidates: list[Candidate]) -> list[Candidate]:
    """The known images in a slot, by its hash: several when demo builds share a hash.

    The hash covers the header and the code, not the signature: a build signed and the same build
    unsigned have one hash, and so do builds whose options do not change the code (by_any and
    by_product while fuz treats them alike). SMP reports only the hash, so which one is on the board
    cannot be told.
    """
    return [c for c in candidates if c.sha256 == slot.sha256]


def names(found: list[Candidate]) -> str:
    """The name of the image in a slot, or the names of all builds with its hash."""
    if not found:
        return "unknown build"
    if len(found) == 1:
        return found[0].name
    # Demo builds of one version: the common start once, then what tells them apart
    # (nucleo_g0b1re_v2.0.0: by_any, by_product, ...); other names in full
    start = os.path.commonprefix([c.name for c in found])
    end = start.rfind(f"_v{found[0].version}_")
    if end < 0:
        return ", ".join(c.name for c in found) + " (same hash)"
    start = start[: end + len(found[0].version) + 2]
    return f"{start}: " + ", ".join(c.name[len(start) + 1 :] for c in found) + " (same hash)"


def time_limit(found: list[Candidate]) -> int | None:
    """fuz's time limit of the image in a slot, if all builds that give it agree."""
    limits = {c.timeout_ms for c in found}
    return limits.pop() if len(limits) == 1 else None


def is_testing(slots: list[Slot]) -> bool:
    """Whether the running image is a test that has not been confirmed."""
    return any(s.active and not s.confirmed for s in slots)


def describe(slot: Slot, slots: list[Slot]) -> str:
    """What MCUboot will do with the slot, in a few words; slots: all the board's slots."""
    if slot.active and not slot.confirmed:
        return "running as a test, not confirmed"
    if slot.active:
        return "running, confirmed"
    if slot.pending and slot.permanent:
        return "installed permanently at the next restart"
    if slot.pending:
        return "tested at the next restart"
    if is_testing(slots):
        return "comes back on a revert"
    return "not started"


def bootloader(slots: list[Slot], candidates: list[Candidate], flashed: str | None = None) -> str:
    """What the running image says about the bootloader (MCUboot) on the board.

    flashed: the demo build the app last flashed on the board, if any; its MCUboot is then known,
    unless the board was flashed by other means since.

    MCUboot reports nothing about itself over SMP. It checks slot 0 at every start, so a running
    unsigned image shows that it checks no signature. A running signed image does not show that it
    does: an MCUboot without a signature check starts it too. 'west flash' writes a demo build's
    MCUboot and P02 together, so the build in slot 0 is a likely guess.
    """
    if flashed is not None:
        build = next((c for c in candidates if c.name == flashed), None)
        if build is not None:
            check = "checks no signature" if build.signature == "none" else f"checks signatures ({build.signature})"
            return f"Bootloader: {check},\nflashed by this app with {build.name}"
    running = next((s for s in slots if s.slot == 0), None)
    if running is None:
        return "Bootloader: unknown"
    found = matches(running, candidates)
    if not found:
        return "Bootloader: unknown (slot 0 is not a known build)"
    signatures = {c.signature for c in found}
    if len(signatures) > 1:
        # The same hash signed and unsigned: whether a signature is there cannot be told over SMP
        return "Bootloader: unknown (slot 0's hash fits demo builds\nboth signed and unsigned)"
    if signatures == {"none"}:
        return "Bootloader: checks no signature (it starts an unsigned image)"
    return (
        f"Bootloader: probably checks signatures ({found[0].signature}),\n"
        f"if it was flashed with {names(found)}"
    )
