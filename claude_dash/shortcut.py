"""The claude-dash command, so you can run ./dash from any folder."""
import os
import shlex
from pathlib import Path

COMMAND = Path.home() / ".local/bin/claude-dash"
MARK = "# Made by Claude Dash."
LAUNCHER = Path(__file__).parent.parent / "dash"


def _ours() -> bool:
    try:
        return MARK in COMMAND.read_text()
    except (OSError, ValueError):
        return False


def install() -> None:
    if COMMAND.exists() and not _ours():
        return  # something else has that name; leave it alone
    COMMAND.parent.mkdir(parents=True, exist_ok=True)
    COMMAND.write_text(f"#!/bin/sh\n{MARK} Runs it from any folder.\nexec {shlex.quote(str(LAUNCHER))} \"$@\"\n")
    COMMAND.chmod(0o755)
    if str(COMMAND.parent) not in os.environ.get("PATH", "").split(":"):
        print(f"To use the claude-dash command, add {COMMAND.parent} to your PATH.")


def uninstall() -> None:
    if _ours():
        COMMAND.unlink()
