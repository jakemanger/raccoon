"""Raccoon stops with a plain message on systems it wasn't written for."""
import sys
import unittest
from unittest import mock

import raccoon


class PlatformTest(unittest.TestCase):
    def test_other_systems_get_a_message_not_a_crash(self):
        for system in ("linux", "win32"):
            with mock.patch.object(sys, "platform", system), mock.patch("raccoon.cli.main") as run:
                with self.assertRaises(SystemExit) as stop:
                    raccoon.main()
            self.assertIn("only runs on macOS", str(stop.exception.code))
            run.assert_not_called()

    def test_macos_runs_the_program(self):
        with mock.patch.object(sys, "platform", "darwin"), mock.patch("raccoon.cli.main") as run:
            raccoon.main()
        run.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
