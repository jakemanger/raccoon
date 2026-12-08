"""raccoon.pyz, the one file the install scripts download, runs on its own and matches its checksum."""
import hashlib
import os
import subprocess
import sys
import tempfile
import unittest

import raccoon

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
import build_pyz  # noqa: E402


class PyzTest(unittest.TestCase):
    def test_the_one_file_runs_and_matches_its_checksum(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = build_pyz.build(tmp)
            run = subprocess.run([sys.executable, target, "--version"], capture_output=True, text=True,
                                 cwd=tmp, timeout=60)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(run.stdout.strip(), f"raccoon {raccoon.__version__}")
            with open(target + ".sha256", encoding="utf-8") as fh:
                digest, name = fh.read().split()
            with open(target, "rb") as fh:
                self.assertEqual(digest, hashlib.sha256(fh.read()).hexdigest())
            self.assertEqual(name, "raccoon.pyz")


if __name__ == "__main__":
    unittest.main()
