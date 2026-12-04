"""Tests of p02.py: the lines the demo app reads from P02."""

import unittest

from p02 import is_start, restart_behaviour, self_test_behaviour


class TestLines(unittest.TestCase):
    def test_start(self):
        self.assertTrue(is_start("Loading stored user settings..."))
        self.assertTrue(is_start("\rLoading stored user settings...  "))
        self.assertFalse(is_start("Loaded user settings:"))

    def test_self_test_behaviour(self):
        line = "Self-test behaviour after next update: skip (demo: confirm by hand, or the next reset reverts)"
        self.assertEqual(self_test_behaviour(line), "skip")
        self.assertEqual(self_test_behaviour("Self-test behaviour after next update: pass"), "pass")
        self.assertIsNone(self_test_behaviour("Blink State: on"))

    def test_restart_behaviour(self):
        line = "Restart request behaviour: user-confirm (demo: type 'ready' when a restart is requested)"
        self.assertEqual(restart_behaviour(line), "user-confirm")
        self.assertEqual(restart_behaviour("Restart request behaviour: auto-confirm (demo)"), "auto-confirm")
        self.assertIsNone(restart_behaviour("Restart requested: firmware not changed"))


if __name__ == "__main__":
    unittest.main()
