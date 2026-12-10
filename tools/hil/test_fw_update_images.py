"""Tests of fw_update_images.py's imgtool command (standard library only)."""

import unittest

from fw_update_images import board_of, changed, has_key, other_board, sign_command, with_slot_size

NINJA = (
    "  POST_BUILD = cd /b/app/zephyr && /usr/bin/cmake -E copy zephyr_final.map zephyr.map && "
    "/v/bin/python3 /m/scripts/imgtool.py sign --version 2.0.0+0 --header-size 0x200 --slot-size 204800 "
    "--align 8 --key /m/root-ec-p256.pem --custom-tlv 0xa0 nucleo_g0b1re/stm32g0b1xx "
    "/b/app/zephyr/zephyr.bin /b/app/zephyr/zephyr.signed.bin && "
    "/v/bin/python3 /m/scripts/imgtool.py sign --version 2.0.0+0 --key /m/root-ec-p256.pem "
    "/b/app/zephyr/zephyr.hex /b/app/zephyr/zephyr.signed.hex\n"
)


class SignCommand(unittest.TestCase):
    def test_finds_the_bin_command(self):
        command = sign_command(NINJA)
        self.assertEqual(command[:3], ["/v/bin/python3", "/m/scripts/imgtool.py", "sign"])
        self.assertEqual(command[-2:], ["/b/app/zephyr/zephyr.bin", "/b/app/zephyr/zephyr.signed.bin"])
        self.assertTrue(has_key(command))

    def test_no_command(self):
        with self.assertRaises(ValueError):
            sign_command("  POST_BUILD = cd /b && true\n")


class Changed(unittest.TestCase):
    command = sign_command(NINJA)

    def test_other_board(self):
        result = changed(self.command, board="other/board", key=None, source="in.bin", target="out.bin")
        self.assertEqual(result[-5:], ["--custom-tlv", "0xa0", "other/board", "in.bin", "out.bin"])
        self.assertNotIn("nucleo_g0b1re/stm32g0b1xx", result)
        self.assertIn("/m/root-ec-p256.pem", result)

    def test_no_board(self):
        result = changed(self.command, board=None, key=None, source="in.bin", target="out.bin")
        self.assertNotIn("--custom-tlv", result)
        self.assertEqual(result[-2:], ["in.bin", "out.bin"])

    def test_other_key(self):
        result = changed(self.command, board="b", key="other.pem", source="in.bin", target="out.bin")
        self.assertEqual(result[result.index("--key") + 1], "other.pem")
        self.assertNotIn("/m/root-ec-p256.pem", result)

    def test_slot_size(self):
        result = with_slot_size(self.command, 409600)
        self.assertEqual(result[result.index("--slot-size") + 1], "409600")
        self.assertEqual(len(result), len(self.command))

    def test_board_of(self):
        self.assertEqual(board_of(self.command), "nucleo_g0b1re/stm32g0b1xx")
        self.assertIsNone(board_of(changed(self.command, board=None, key=None, source="i", target="o")))


class OtherBoard(unittest.TestCase):
    def test_not_the_builds_own(self):
        self.assertEqual(other_board("nucleo_g0b1re/stm32g0b1xx"), "arduino_nano_esp32/esp32s3/procpu")
        self.assertEqual(other_board("arduino_nano_esp32/esp32s3/procpu"), "nucleo_g0b1re/stm32g0b1xx")

    def test_no_board_target(self):
        self.assertIn(other_board(None), ("arduino_nano_esp32/esp32s3/procpu", "nucleo_g0b1re/stm32g0b1xx"))


if __name__ == "__main__":
    unittest.main()
