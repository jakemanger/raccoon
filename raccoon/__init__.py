"""Raccoon: a trash panda that cleans up your computer."""
import sys

__version__ = "0.1.0"

SYSTEMS = ("darwin", "linux", "win32")
UNKNOWN_SYSTEM = ("Raccoon runs on macOS, Linux and Windows. Its rules and its Trash handling are "
                  "written for those, and it won't guess on another system.\n"
                  "https://github.com/jakemanger/raccoon")


def main() -> None:
    """The `raccoon` command. Stops before loading anything on a system it doesn't know."""
    if not sys.platform.startswith(SYSTEMS):
        sys.exit(UNKNOWN_SYSTEM)
    from .cli import main as run
    run()
