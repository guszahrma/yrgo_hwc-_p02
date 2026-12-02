"""Tests of flash.py: the commands that erase the slots and write MCUboot and the app."""

import unittest
from pathlib import Path

from flash import Flasher, Layout, Region, commands

NUCLEO = Layout(0x08000000, Region(0x0, 0xC000), Region(0xC000, 0x31800), Region(0x3E000, 0x32000))
NANO = Layout(0x0, Region(0x0, 0x10000), Region(0x20000, 0x14F000), Region(0x170000, 0x150000))
BUILD = Path("/b/demo")


class TestCommands(unittest.TestCase):
    def test_openocd_erases_the_slots_at_their_addresses(self):
        [command] = commands(Flasher("openocd", "board/st_nucleo_g0.cfg"), BUILD, NUCLEO, "/dev/x")
        text = " ".join(command)
        self.assertIn("flash erase_address 0x800C000 0x31800", text)
        self.assertIn("flash erase_address 0x803E000 0x32000", text)
        # The slots are erased before anything is written, and the board starts at the end
        self.assertLess(text.index("erase_address"), text.index("program"))
        self.assertTrue(command[-1].endswith("zephyr.signed.hex verify reset exit"))

    def test_esptool_resets_only_at_the_end(self):
        steps = commands(Flasher("esptool", "esp32s3"), BUILD, NANO, "/dev/nano", python="py")
        self.assertEqual([s[s.index("--after") + 1] for s in steps], ["no-reset", "no-reset", "hard-reset"])
        self.assertEqual(steps[0][-3:], ["erase-region", "0x20000", "0x14F000"])
        self.assertEqual(steps[1][-3:], ["erase-region", "0x170000", "0x150000"])
        self.assertEqual(
            steps[2][-5:],
            ["write-flash", "0x0", "/b/demo/mcuboot/zephyr/zephyr.bin", "0x20000", "/b/demo/app/zephyr/zephyr.signed.bin"],
        )
        self.assertIn("/dev/nano", steps[0])

    def test_unknown_tool(self):
        with self.assertRaises(ValueError):
            commands(Flasher("jlink", "x"), BUILD, NANO, "/dev/x")


if __name__ == "__main__":
    unittest.main()
