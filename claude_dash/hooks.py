"""Adds our hooks to Claude Code's and Codex's settings, leaving everything else alone."""
import json
import shutil
import time
from pathlib import Path

from . import config

SCRIPT = config.HOME / "hook.sh"
EVENTS = {
    "SessionStart": "always", "UserPromptSubmit": "always", "Stop": "always",
    "StopFailure": "always", "SessionEnd": "always",
    "SubagentStart": "always", "SubagentStop": "always",
    "PreToolUse": "", "PostToolUse": "", "PostToolUseFailure": "", "Notification": "",
    "PermissionRequest": "ask",
}
# Codex shows its own prompt only after a hook has ended, so its permission
# requests are reported and never held.
CODEX_EVENTS = {
    "SessionStart": "always", "UserPromptSubmit": "always", "Stop": "always", "SessionEnd": "always",
    "SubagentStart": "always", "SubagentStop": "always",
    "PreToolUse": "", "PostToolUse": "", "PermissionRequest": "always",
}


def files() -> list[tuple[Path, dict, str]]:
    """Each settings file, its events, and what goes before the mode in the command."""
    found = [(config.CLAUDE_HOME / "settings.json", EVENTS, "")]
    if config.CODEX_HOME.is_dir():  # only if Codex is used on this machine
        found.append((config.CODEX_HOME / "hooks.json", CODEX_EVENTS, "codex "))
    return found


def _read(path: Path) -> dict:
    return json.loads(path.read_text()) if path.exists() else {}


def _without_ours(settings: dict) -> dict:
    hooks = {}
    for event, groups in settings.get("hooks", {}).items():
        kept = []
        for group in groups:
            others = [h for h in group.get("hooks", []) if str(SCRIPT) not in h.get("command", "")]
            if others:
                kept.append({**group, "hooks": others})
        if kept:
            hooks[event] = kept
    settings = {k: v for k, v in settings.items() if k != "hooks"}
    return {**settings, "hooks": hooks} if hooks else settings


def _status_line(settings: dict, ours: bool) -> None:
    """Put our status line in front of yours, or give yours back."""
    STATUS = config.HOME / "status.sh"
    YOURS = config.HOME / "status-line"  # the status line you had before, which ours still shows
    now = settings.get("statusLine") or {}
    if str(STATUS) not in now.get("command", ""):
        if not ours:
            return
        if now.get("command"):  # keep yours, to run and to give back
            config.write_private(YOURS, json.dumps(now))
            config.write_private(YOURS.with_suffix(".sh"), now["command"] + "\n")
        else:
            YOURS.unlink(missing_ok=True)
            YOURS.with_suffix(".sh").unlink(missing_ok=True)
    yours = json.loads(YOURS.read_text()) if YOURS.exists() else None
    if ours:
        settings["statusLine"] = {**(yours or {}), "type": "command", "command": f"'{STATUS}'"}
    elif yours:
        settings["statusLine"] = yours
    else:
        settings.pop("statusLine", None)


def _write(path: Path, settings: dict) -> Path | None:
    """Save the settings, keeping a dated backup of the old ones."""
    if settings == _read(path):
        return None
    backup = None
    if path.exists():
        backup = path.with_name(f"{path.name}.backup-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(path, backup)
    # resolve(): the file may be a link into a dotfiles folder
    config.write_private(path.resolve(), json.dumps(settings, indent=2) + "\n")
    return backup


def install(url: str, report_token: str, host_name: str) -> list[Path]:
    """Returns the backups made of the settings that changed."""
    config.write_private(config.HOME / "target", f"DASH_URL='{url}'\n")
    config.write_private(config.HOME / "curl.conf", "\n".join([
        "silent", "fail", "connect-timeout = 1", "max-time = 3", 'noproxy = "*"',
        'header = "Content-Type: application/json"',
        f'header = "Authorization: Bearer {report_token}"',
        f'header = "X-Dash-Host: {host_name}"', ""]))
    shutil.copy(Path(__file__).with_name("hook.sh"), SCRIPT)
    shutil.copy(Path(__file__).with_name("status.sh"), config.HOME / "status.sh")
    SCRIPT.chmod(0o700)
    (config.HOME / "status.sh").chmod(0o700)
    (config.HOME / "unreachable").unlink(missing_ok=True)

    backups = []
    for path, events, agent in files():
        settings = _without_ours(_read(path))
        hooks = settings.setdefault("hooks", {})
        for event, mode in events.items():
            # Codex allows its SessionEnd hook three seconds at most.
            limit = 86400 if mode == "ask" else 3 if agent and event == "SessionEnd" else 5
            hooks.setdefault(event, []).append({"hooks": [{
                "type": "command", "command": f"'{SCRIPT}' {agent}{mode}".strip(), "timeout": limit}]})
        if not agent:
            _status_line(settings, ours=True)
        backups.append(_write(path, settings))
    return [b for b in backups if b]


def uninstall() -> list[Path]:
    backups = []
    for path, _events, agent in files():
        settings = _without_ours(_read(path))
        if not agent:
            _status_line(settings, ours=False)
        backups.append(_write(path, settings))
    return [b for b in backups if b]
