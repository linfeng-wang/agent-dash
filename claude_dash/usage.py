"""How much of the plan and of the context window is used, read from each agent's own files."""
import json
import re
import time
from pathlib import Path

from . import config



def _status(run_id: str) -> Path:
    """What Claude Code last told its status line about this run, kept by status.sh."""
    return config.HOME / "status" / f"{run_id}.json"


def _last(path: Path, wanted, size: int = 400_000):
    """The newest entry in a session file that wanted() accepts. Reads only the end of the file."""
    with path.open("rb") as file:
        file.seek(max(0, path.stat().st_size - size))
        lines = file.read().splitlines()
    for line in reversed(lines):
        try:
            found = wanted(json.loads(line))
        except (ValueError, AttributeError, TypeError, KeyError):
            continue  # a cut-off first line, or an entry of another kind
        if found:
            return found
    return None


def _window(minutes: int) -> str:
    return {300: "5 hours", 10080: "week"}.get(minutes) or (
        f"{round(minutes / 1440)} days" if minutes >= 2880 else f"{round(minutes / 60)} hours")


def _limit(name: str, used: float, resets) -> dict:
    return {"name": name, "left": max(0, round(100 - used)), "resets": resets}


def codex(path: Path) -> tuple[list | None, int | None]:
    """(what is left of each allowance, percent of the context window in use)."""
    def count(entry):
        return entry["payload"] if entry["payload"]["type"] == "token_count" else None
    found = _last(path, count)
    if not found:
        return None, None
    windows = [(found.get("rate_limits") or {}).get(name) for name in ("primary", "secondary")]
    limits = [_limit(_window(w["window_minutes"]), w["used_percent"], w.get("resets_at")) for w in windows if w]
    info = found.get("info") or {}
    size = info.get("model_context_window")
    context = round(100 * info["last_token_usage"]["total_tokens"] / size) if size else None
    return limits or None, context


def claude_tokens(path: Path) -> int | None:
    """The tokens Claude's last answer had in its context."""
    def tokens(entry):
        if entry["type"] != "assistant" or entry.get("isSidechain"):
            return None
        used = entry["message"]["usage"]
        return sum(used.get(name) or 0 for name in (
            "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")) or None
    return _last(path, tokens)


def claude_status(run_id: str) -> tuple[list | None, int | None]:
    """The same two, from what Claude Code last told its status line about this run."""
    try:
        told = json.loads(_status(run_id).read_text())
    except (OSError, ValueError):
        return None, None
    names = {"five_hour": "5 hours", "seven_day": "week"}
    limits = []
    for key, value in (told.get("rate_limits") or {}).items():
        if isinstance(value, dict) and value.get("used_percentage") is not None:
            name = names.get(key) or key.removeprefix("seven_day_").replace("_", " ") + " week"
            limits.append(_limit(name, value["used_percentage"], value.get("resets_at")))
    # Of the whole window. Claude's own percentage is of the part before it compacts.
    window = told.get("context_window") or {}
    tokens, size = window.get("total_input_tokens"), window.get("context_window_size")
    return limits or None, round(100 * tokens / size) if tokens and size else None


def codex_using(path: Path) -> dict | None:
    """The model and effort Codex gave its last turn."""
    turn = _last(path, lambda entry: entry["payload"] if entry.get("type") == "turn_context" else None)
    if not turn:
        return None
    # The speed it runs at is written elsewhere in the file, each time it changes.
    with path.open("rb") as file:
        file.seek(max(0, path.stat().st_size - 400_000))
        tiers = re.findall(rb'"service_tier":"(\w+)"', file.read())
    return {"model": turn.get("model"), "effort": turn.get("effort"),
            "fast": tiers[-1] in (b"priority", b"fast") if tiers else None}


def claude_using(run_id: str) -> dict | None:
    """The same, as Claude Code names them: "Opus 5.5", not "opus"."""
    try:
        told = json.loads(_status(run_id).read_text())
        return {"model": told["model"]["display_name"], "effort": (told.get("effort") or {}).get("level")}
    except (OSError, ValueError, KeyError, TypeError):
        return None


class Usage:
    def __init__(self):
        self.names: dict[str, str] = {}     # "opus" -> "Opus 5.5", learned from what Claude reports
        self.limits: dict[str, dict] = {}   # agent -> {"limits": [...], "at": when read}
        self.files: dict[str, Path] = {}    # run id -> its session file
        self.read: dict[str, float] = {}    # run id -> when the files were last changed
        self.looked: set[str] = set()       # closed runs are looked at once
        self.tidied = 0.0

    def _file(self, run: dict) -> Path | None:
        if run["id"] not in self.files and re.fullmatch(r"[\w-]+", run["id"]):
            found = (config.CODEX_HOME / "sessions").glob(f"*/*/*/rollout-*{run['id']}.jsonl") \
                if run["agent"] == "codex" else (config.CLAUDE_HOME / "projects").glob(f"*/{run['id']}.jsonl")
            for path in found:
                self.files[run["id"]] = path
        return self.files.get(run["id"])

    def refresh(self, runs: list[dict]) -> None:
        """Bring these runs' context figures, and each agent's allowances, up to date."""
        if time.time() - self.tidied > 3600:  # what Claude said about runs long gone
            self.tidied = time.time()
            for old in (config.HOME / "status").glob("*.json"):
                if time.time() - old.stat().st_mtime > 7 * 24 * 3600:
                    old.unlink(missing_ok=True)
        for run in runs:
            if run["id"] in self.looked and not run["open"]:
                continue
            self.looked.add(run["id"])
            try:
                path = self._file(run)
                status = _status(run["id"])
                changed = max((p.stat().st_mtime for p in (path, status) if p and p.exists()), default=0)
                if not changed or changed == self.read.get(run["id"]):
                    continue
                self.read[run["id"]] = changed
                if run["agent"] == "codex":
                    limits, context = codex(path) if path else (None, None)
                    run["using"] = (codex_using(path) if path else None) or run.get("using")
                else:
                    limits, context = claude_status(run["id"])
                    run["using"] = claude_using(run["id"]) or run.get("using")
                    if run["using"] and run["using"]["model"]:
                        self.names[run["using"]["model"].split()[0].lower()] = run["using"]["model"]
                    if context is None and path:   # no status line: the size of the window is a guess
                        tokens = claude_tokens(path)
                        size = run["window"] or (1_000_000 if (tokens or 0) > 200_000 else 200_000)
                        context = round(100 * tokens / size) if tokens else None
                run["context"] = context
                if limits and changed >= self.limits.get(run["agent"], {}).get("at", 0):
                    self.limits[run["agent"]] = {"limits": limits, "at": changed}
            except (OSError, ValueError, KeyError, TypeError):
                continue

    def view(self) -> dict:
        """Allowances that have not reset since they were read."""
        now = time.time()
        return {agent: [limit for limit in seen["limits"] if not limit["resets"] or limit["resets"] > now]
                for agent, seen in self.limits.items()}
