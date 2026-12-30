"""What to call a run: its tmux pane's title, or else the title on its tab."""
import json
import re

from . import config

# Claude puts a small moving symbol in front of the title while it works.
SYMBOL = re.compile(r"^[\u2800-\u28ff\u2720-\u274b\u25d0-\u25d3\u00b7\u2217\u23fa*]+\s*")
# Titles that say nothing about the work: a shell's "me@host: ~/code", a path, a program.
PLAIN = re.compile(r"\S+@\S+(:.*)?|[~/].*|-?(zsh|bash|fish|sh|tmux|node|python[\d.]*|claude( code)?|codex)|[\d.]+", re.I)


def useful(title: str, host: str = "") -> str:
    """The title without its symbol, or "" if it says nothing about the work."""
    title = SYMBOL.sub("", title or "").strip()
    same_as_host = host and title.lower().split(".")[0] == host.lower().split(".")[0]
    return "" if same_as_host or PLAIN.fullmatch(title) else title


def of(run: dict) -> str:
    if run.get("label"):
        return run["label"]  # the name you gave it on the dashboard
    tmux = run["tmux"] or {}
    # Codex ends its pane title with the folder: "Fix the tests | finance".
    title = tmux.get("title", "").removesuffix(f" | {run['project']}")
    return (useful(title, tmux.get("host", ""))
            or (tmux.get("named") and tmux["window_name"])  # a window you named yourself
            or run["tab"] or run["project"])


class Tabs:
    """Reads tab titles from Claude Code's and Codex's own files on this machine."""

    def __init__(self):
        self.codex_read, self.codex_names = None, {}
        self.read: dict[str, int] = {}  # run id -> how much of its transcript has been read
        self.found: dict[str, dict] = {}

    def title(self, run_id: str, session_name: str = "") -> str:
        """The title for this run, reading only what was added since last time."""
        if session_name:
            return session_name
        if not re.fullmatch(r"[\w-]+", run_id):
            return ""
        titles = self.found.setdefault(run_id, {})
        for path in (config.CLAUDE_HOME / "projects").glob(f"*/{run_id}.jsonl"):
            try:
                with path.open("rb") as file:
                    file.seek(self.read.get(run_id, 0))
                    for line in file:
                        if not line.endswith(b"\n"):
                            break  # still being written
                        self.read[run_id] = self.read.get(run_id, 0) + len(line)
                        if b'-title"' in line[:400]:
                            entry = json.loads(line)
                            for kind, field in (("custom-title", "customTitle"), ("ai-title", "aiTitle")):
                                if entry.get("type") == kind:
                                    titles[kind] = str(entry.get(field) or "")
            except (OSError, ValueError, AttributeError):
                continue
        return titles.get("custom-title") or titles.get("ai-title") or ""  # yours wins

    def codex(self, run_id: str) -> str:
        """The name Codex gave this session, from its list of sessions."""
        path = config.CODEX_HOME / "session_index.jsonl"
        try:
            changed = path.stat().st_mtime_ns
            if changed != self.codex_read:
                names = {}
                for line in path.read_text(errors="replace").splitlines():
                    entry = json.loads(line)
                    names[entry["id"]] = str(entry.get("thread_name") or "")  # the last one wins
                self.codex_read, self.codex_names = changed, names
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return self.codex_names.get(run_id, "")
