#!/usr/bin/env python3
"""Build raccoon.pyz, the whole program in one file that any Python 3.9 or newer runs.

    python3 tools/build_pyz.py [--out dist]

Also writes raccoon.pyz.sha256, which the install scripts check the download against.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import tempfile
import zipapp

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

MAIN = '''\
import sys

if sys.version_info < (3, 9):
    sys.exit("Raccoon needs Python 3.9 or newer.")

from raccoon import main

if __name__ == "__main__":
    main()
'''


def build(out: str) -> str:
    os.makedirs(out, exist_ok=True)
    target = os.path.join(out, "raccoon.pyz")
    with tempfile.TemporaryDirectory() as tmp:
        shutil.copytree(os.path.join(ROOT, "raccoon"), os.path.join(tmp, "raccoon"),
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        with open(os.path.join(tmp, "__main__.py"), "w", encoding="utf-8") as fh:
            fh.write(MAIN)
        zipapp.create_archive(tmp, target, interpreter="/usr/bin/env python3", compressed=True)
    with open(target, "rb") as fh:
        digest = hashlib.sha256(fh.read()).hexdigest()
    with open(target + ".sha256", "w", encoding="utf-8", newline="\n") as fh:
        fh.write(f"{digest}  raccoon.pyz\n")
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default=os.path.join(ROOT, "dist"))
    target = build(parser.parse_args().out)
    print(f"{target} ({os.path.getsize(target) // 1024} KB)")


if __name__ == "__main__":
    main()
