"""Raccoon: a trash panda that cleans up your Mac."""
import sys

__version__ = "0.2.0"

MAC_ONLY = ("Raccoon only runs on macOS for now. Its rules and its Trash handling are written "
            "for macOS, and it won't guess on another system.\n"
            "https://github.com/jakemanger/raccoon")


def main() -> None:
    """The `raccoon` command. Stops before loading anything on a system it doesn't know."""
    if sys.platform != "darwin":
        sys.exit(MAC_ONLY)
    from .cli import main as run
    run()
