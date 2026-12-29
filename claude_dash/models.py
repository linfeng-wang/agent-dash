"""The models and effort levels the page offers for each agent."""
import json
import mmap
import re
import shutil
import threading
from pathlib import Path

from . import config
from .approvals import Refused

EFFORTS = ["low", "medium", "high", "xhigh", "max"]
_codex: tuple[float, list[str]] = (0.0, [])


def codex() -> list[str]:
    """The models Codex itself lists, from the file it keeps them in."""
    global _codex
    path = config.CODEX_HOME / "models_cache.json"
    try:
        changed = path.stat().st_mtime
        if changed != _codex[0]:
            models = json.loads(path.read_text())["models"]
            _codex = (changed, [m["slug"] for m in models if m.get("visibility") == "list"])
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return _codex[1]


FAMILIES = ["fable", "opus", "sonnet", "haiku"]
_claude: dict = {"program": None, "versions": []}


def _scan(program: Path, oldest: int) -> list[str]:
    """Every model version the installed Claude Code names, newest first within each family.

    Names run into each other in the program, so nothing is assumed about what follows one.
    """
    with program.open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as text:
        found = set(re.findall(rb"claude-(%s)-(\d)(?:-(\d{1,2})(?!\d))?" % "|".join(FAMILIES).encode(), text))
    versions = sorted(((FAMILIES.index(f.decode()), -int(major), -int(minor or 0)), f.decode(), major.decode(), minor.decode())
                      for f, major, minor in found if int(major) >= oldest)
    return [f"claude-{family}-{major}" + (f"-{minor}" if minor else "") for _, family, major, minor in versions]


def claude_versions(cfg: dict) -> list[str]:
    """Read once per Claude Code version, in the background: the program is large."""
    found = shutil.which("claude")
    program = Path(found).resolve() if found else None
    if program and program != _claude["program"]:
        _claude["program"] = program

        def read():
            try:
                _claude["versions"] = _scan(program, cfg["claude_oldest"])
            except (OSError, ValueError):
                _claude["versions"] = []
        threading.Thread(target=read, daemon=True).start()
    return _claude["versions"] if program else []


def name(model: str) -> str:
    """claude-opus-5-6 is Opus 5.6. opus is whichever Opus is newest."""
    version = re.fullmatch(r"claude-([a-z]+)-(\d)(?:-(\d{1,2}))?", model)
    if version:
        return f"{version[1].capitalize()} {version[2]}" + (f".{version[3]}" if version[3] else "")
    return f"{model.capitalize()} (newest)" if model in FAMILIES else model


def offered(cfg: dict) -> dict:
    claude = [*cfg["claude_models"], *(v for v in claude_versions(cfg) if v not in cfg["claude_models"])]
    return {"claude": claude, "codex": codex(), "efforts": EFFORTS, "names": {m: name(m) for m in claude}}


def chosen(data: dict, agent: str, cfg: dict) -> dict:
    """The model and effort a request asks for. None means the agent's own default.

    Only offered values pass, because they end up typed into a terminal.
    """
    allowed = {"model": offered(cfg)[agent], "effort": EFFORTS}
    choice = {name: data[name] or None for name in allowed if name in data}
    for name, value in choice.items():
        if value and value not in allowed[name]:
            raise Refused(f"There is no {name} called {value}")
    if agent == "claude" and "ultra" in data:  # Codex has no such mode
        choice["ultra"] = data["ultra"] is True
    if agent == "codex" and "fast" in data:    # and Claude's fast mode is not offered here
        choice["fast"] = data["fast"] is True
    return choice
