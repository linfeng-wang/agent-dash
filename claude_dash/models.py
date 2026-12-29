"""The models and effort levels the page offers for each agent."""
import json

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


def offered(cfg: dict) -> dict:
    return {"claude": cfg["claude_models"], "codex": codex(), "efforts": EFFORTS}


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
