"""Tests of images.py: image headers and hashes, build directories, slots (fake files)."""

import dataclasses
import struct
import tempfile
import unittest
from pathlib import Path

from images import (
    IMAGE_MAGIC,
    TLV_INFO_MAGIC,
    TLV_PROT_INFO_MAGIC,
    TLV_SHA256,
    ImageError,
    Slot,
    bootloader,
    confirm_mode,
    describe,
    is_testing,
    load_candidate,
    matches,
    names,
    read_header,
    read_key_hash,
    read_sha256,
    scan_builds,
    time_limit,
)

HASH = bytes(range(32))


def fake_image(version=(2, 0, 0, 0), code=b"\xaa" * 100, protected=b"", tlvs=None) -> bytes:
    """A signed image: header, code, an optional protected TLV area and the TLV area."""
    hdr_size = 32
    prot = b""
    if protected:
        prot = struct.pack("<HH", TLV_PROT_INFO_MAGIC, 4 + len(protected)) + protected
    if tlvs is None:
        tlvs = [(0x01, b"\x11" * 32), (TLV_SHA256, HASH)]  # a key hash first, then the hash
    body = b"".join(struct.pack("<HH", t, len(v)) + v for t, v in tlvs)
    info = struct.pack("<HH", TLV_INFO_MAGIC, 4 + len(body)) + body
    major, minor, revision, build = version
    header = struct.pack("<IIHHII", IMAGE_MAGIC, 0, hdr_size, len(prot), len(code), 0)
    header += struct.pack("<BBHI", major, minor, revision, build) + b"\0" * 4
    return header + code + prot + info


class TestImage(unittest.TestCase):
    def test_version(self):
        self.assertEqual(read_header(fake_image()).version, "2.0.0")
        self.assertEqual(read_header(fake_image(version=(1, 2, 3, 4))).version, "1.2.3.4")

    def test_hash_after_other_tlvs(self):
        self.assertEqual(read_sha256(fake_image()), HASH)

    def test_hash_after_a_protected_area(self):
        self.assertEqual(read_sha256(fake_image(protected=b"\x50\x00\x04\x00abcd")), HASH)

    def test_not_an_image(self):
        with self.assertRaises(ImageError):
            read_header(b"\0" * 64)
        with self.assertRaises(ImageError):
            read_header(b"\0" * 8)

    def test_unsigned(self):
        # A key hash alone is not a signature
        self.assertIsNone(read_key_hash(fake_image()))

    def test_signed(self):
        image = fake_image(tlvs=[(0x01, b"\x11" * 32), (TLV_SHA256, HASH), (0x22, b"\x30" * 72)])
        self.assertEqual(read_key_hash(image), b"\x11" * 32)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "other.bin"
            path.write_bytes(image)
            self.assertEqual(load_candidate(path).signature, "key 11111111")
            demo = write_build(Path(tmp), "demo", 'CONFIG_MCUBOOT_SIGNATURE_KEY_FILE="/x/root-ec-p256.pem"\n', image)
            self.assertEqual(load_candidate(demo).signature, "demo key")
            other = write_build(Path(tmp), "other", 'CONFIG_MCUBOOT_SIGNATURE_KEY_FILE="/b/demo_other_key.pem"\n', image)
            self.assertEqual(load_candidate(other).signature, "demo_other_key")
            self.assertEqual(load_candidate(write_build(Path(tmp), "none", "", fake_image())).signature, "unsigned")

    def test_bootloader(self):
        unsigned = fake_image()
        signed = fake_image(tlvs=[(0x01, b"\x11" * 32), (0x10, bytes(32)), (0x22, b"\x30" * 72)])
        with tempfile.TemporaryDirectory() as tmp:
            a = load_candidate(write_build(Path(tmp), "v1", "", unsigned))
            b = load_candidate(
                write_build(Path(tmp), "v1_demo_key", 'CONFIG_MCUBOOT_SIGNATURE_KEY_FILE="/x/root-ec-p256.pem"\n', signed)
            )
        self.assertIn("checks no signature", bootloader([Slot(0, "1.0.0", HASH, active=True)], [a, b]))
        guess = bootloader([Slot(0, "1.0.0", bytes(32), active=True)], [a, b])
        self.assertIn("probably checks signatures (demo key)", guess)
        self.assertIn("v1_demo_key", guess)
        self.assertIn("unknown", bootloader([Slot(0, "1.0.0", b"\x99" * 32)], [a, b]))
        self.assertIn("unknown", bootloader([], [a, b]))

    def test_same_image(self):
        # Signed and unsigned, or two confirm modes with the same code: one hash, several builds
        unsigned = fake_image()
        signed = fake_image(tlvs=[(0x01, b"\x11" * 32), (0x10, HASH), (0x22, b"\x30" * 72)])
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            limit = "CONFIG_FUZ_CONFIRM_TIMEOUT_MS=20000\n"
            builds = [
                load_candidate(write_build(root, "nucleo_v2.0.0_by_any", limit, unsigned)),
                load_candidate(write_build(root, "nucleo_v2.0.0_by_product", limit, unsigned)),
                load_candidate(
                    write_build(
                        root,
                        "nucleo_v2.0.0_by_product_demo_key",
                        limit + 'CONFIG_MCUBOOT_SIGNATURE_KEY_FILE="/x/root-ec-p256.pem"\n',
                        signed,
                    )
                ),
            ]
        slot = Slot(0, "2.0.0", HASH, active=True)
        found = matches(slot, builds)
        self.assertEqual(len(found), 3)
        self.assertEqual(
            names(found), "nucleo_v2.0.0: by_any, by_product, by_product_demo_key (same hash)"
        )
        self.assertEqual(time_limit(found), 20000)
        self.assertIn("unknown", bootloader([slot], builds))
        # Only the unsigned ones: the conclusion holds
        self.assertIn("checks no signature", bootloader([slot], builds[:2]))
        self.assertEqual(names(found[:1]), "nucleo_v2.0.0_by_any")
        plain = load_candidate_named(builds[0], "nucleo")
        self.assertEqual(names([plain, builds[1]]), "nucleo, nucleo_v2.0.0_by_product (same hash)")
        self.assertEqual(names([]), "unknown build")

    def test_no_hash(self):
        with self.assertRaises(ImageError):
            read_sha256(fake_image(tlvs=[(0x01, b"\x11" * 32)]))


def load_candidate_named(candidate, name: str):
    """The same image under another build's name (a build whose name has no version)."""
    return dataclasses.replace(candidate, name=name)


def write_build(root: Path, name: str, config: str, image: bytes) -> Path:
    zephyr = root / name / "app" / "zephyr"
    zephyr.mkdir(parents=True)
    (zephyr / ".config").write_text(config)
    path = zephyr / "zephyr.signed.bin"
    path.write_bytes(image)
    return path


class TestBuilds(unittest.TestCase):
    def test_confirm_mode(self):
        self.assertEqual(confirm_mode({"CONFIG_FUZ_CONFIRM_BY_ANY": "y"}), "by_any")
        self.assertIsNone(confirm_mode({"CONFIG_FUZ": "y"}))

    def test_scan_reads_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = (
                'CONFIG_BOARD="nucleo_g0b1re"\n'
                'CONFIG_BOARD_TARGET="nucleo_g0b1re/stm32g0b1xx"\n'
                "CONFIG_FUZ_CONFIRM_BY_CLIENT=y\n"
                "# CONFIG_FUZ_CONFIRM_BY_PRODUCT is not set\n"
                "CONFIG_FUZ_CONFIRM_TIMEOUT_MS=20000\n"
            )
            write_build(root, "nucleo_g0b1re_v2.0.0_by_client", config, fake_image())
            write_build(root, "broken", "", b"not an image")
            (found,) = scan_builds(root)
            self.assertEqual(found.name, "nucleo_g0b1re_v2.0.0_by_client")
            self.assertEqual(found.board, "nucleo_g0b1re")
            self.assertEqual(found.board_target, "nucleo_g0b1re/stm32g0b1xx")
            self.assertEqual(found.mode, "by_client")
            self.assertEqual(found.timeout_ms, 20000)
            self.assertEqual(found.version, "2.0.0")
            self.assertEqual(found.sha256, HASH)

    def test_file_without_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p02.signed.bin"
            path.write_bytes(fake_image())
            candidate = load_candidate(path)
            self.assertEqual(candidate.name, "p02.signed.bin")
            self.assertIsNone(candidate.mode)
            self.assertIsNone(candidate.board)


class TestSlots(unittest.TestCase):
    def test_match_by_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p02.signed.bin"
            path.write_bytes(fake_image())
            candidate = load_candidate(path)
        self.assertEqual(matches(Slot(0, "2.0.0", HASH), [candidate]), [candidate])
        self.assertEqual(matches(Slot(0, "2.0.0", b"\0" * 32), [candidate]), [])

    def test_describe_a_test(self):
        running = Slot(0, "2.0.0", HASH, active=True)
        previous = Slot(1, "1.0.0", b"\1" * 32, confirmed=True)
        slots = [running, previous]
        self.assertTrue(is_testing(slots))
        self.assertEqual(describe(running, slots), "running as a test, not confirmed")
        self.assertEqual(describe(previous, slots), "comes back on a revert")

    def test_describe_marked(self):
        running = Slot(0, "1.0.0", HASH, active=True, confirmed=True)
        new = Slot(1, "2.0.0", b"\1" * 32, pending=True)
        self.assertFalse(is_testing([running, new]))
        self.assertEqual(describe(new, [running, new]), "tested at the next restart")
        permanent = Slot(1, "2.0.0", b"\1" * 32, pending=True, permanent=True)
        self.assertEqual(describe(permanent, [running, permanent]), "installed permanently at the next restart")


if __name__ == "__main__":
    unittest.main()
