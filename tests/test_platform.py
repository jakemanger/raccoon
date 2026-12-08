"""Raccoon runs on the three systems it knows and stops with a plain message elsewhere."""
import sys
import unittest
from unittest import mock

import raccoon


class PlatformTest(unittest.TestCase):
    def test_other_systems_get_a_message_not_a_crash(self):
        for system in ("freebsd14", "sunos5", "cygwin"):
            with mock.patch.object(sys, "platform", system), mock.patch("raccoon.cli.main") as run:
                with self.assertRaises(SystemExit) as stop:
                    raccoon.main()
            self.assertIn("runs on macOS, Linux and Windows", str(stop.exception.code))
            run.assert_not_called()

    def test_known_systems_run_the_program(self):
        for system in ("darwin", "linux", "win32"):
            with mock.patch.object(sys, "platform", system), mock.patch("raccoon.cli.main") as run:
                raccoon.main()
            run.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
