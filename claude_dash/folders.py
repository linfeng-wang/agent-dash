"""What is in a job's run folder: where things are, and the Markdown notes kept there.

Only reads. Only Markdown files are ever sent, and only from inside the folder.
"""
import os
from pathlib import Path

MAX_NOTES = 40
MAX_ENTRIES = 60
MAX_BYTES = 300_000


def _notes(root: Path) -> list[dict]:
    """Markdown files in the folder and one level down."""
    found = []
    def look(folder: Path, deeper: bool) -> None:
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name.lower())
        except OSError:
            return
        for entry in entries:
            if entry.name.startswith("."):
                continue
            try:
                if entry.is_file() and entry.name.lower().endswith(".md"):
                    stat = entry.stat()
                    found.append({"path": str(Path(entry.path).relative_to(root)), "size": stat.st_size,
                                  "changed": stat.st_mtime})
                elif deeper and entry.is_dir(follow_symlinks=False):
                    look(Path(entry.path), False)
            except OSError:
                continue
    look(root, True)
    # The folder's own notes first, then those one level down.
    return sorted(found, key=lambda n: ("/" in n["path"], n["path"].lower()))[:MAX_NOTES]


def listing(folder: str) -> dict | None:
    """None if the folder is not on this machine."""
    root = Path(folder)
    if not root.is_dir():
        return None
    try:
        entries = sorted((e.name + ("/" if e.is_dir() else "") for e in os.scandir(root) if not e.name.startswith(".")),
                         key=lambda name: (not name.endswith("/"), name.lower()))
    except OSError:
        return None
    return {"entries": entries[:MAX_ENTRIES], "more": max(0, len(entries) - MAX_ENTRIES), "notes": _notes(root)}


def text(folder: str, path: str) -> str | None:
    """One Markdown file of the folder. None for anything else, or anything outside it."""
    root = Path(folder).resolve()
    try:
        wanted = (root / path).resolve()
    except OSError:
        return None
    if not wanted.name.lower().endswith(".md") or not wanted.is_relative_to(root) or not wanted.is_file():
        return None
    try:
        with open(wanted, "rb") as file:
            return file.read(MAX_BYTES).decode("utf-8", "replace")
    except OSError:
        return None
