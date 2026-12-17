"""Adds our hooks to Claude Code's settings, leaving everything else alone."""
import json
import shutil
import time
from pathlib import Path

from . import config

SETTINGS = config.CLAUDE_HOME / "settings.json"
SCRIPT = config.HOME / "hook.sh"
EVENTS = {
    "SessionStart": "always", "UserPromptSubmit": "always", "Stop": "always",
    "StopFailure": "always", "SessionEnd": "always",
    "SubagentStart": "always", "SubagentStop": "always",
    "PreToolUse": "", "PostToolUse": "", "PostToolUseFailure": "", "Notification": "",
    "PermissionRequest": "ask",
}


def _read() -> dict:
    return json.loads(SETTINGS.read_text()) if SETTINGS.exists() else {}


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


def _write(settings: dict) -> Path | None:
    """Save the settings, keeping a dated backup of the old ones."""
    if settings == _read():
        return None
    backup = None
    if SETTINGS.exists():
        backup = SETTINGS.with_name(f"settings.json.backup-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(SETTINGS, backup)
    # resolve(): settings.json may be a link into a dotfiles folder
    config.write_private(SETTINGS.resolve(), json.dumps(settings, indent=2) + "\n")
    return backup


def install(url: str, report_token: str, host_name: str) -> Path | None:
    config.write_private(config.HOME / "target", f"DASH_URL='{url}'\n")
    config.write_private(config.HOME / "curl.conf", "\n".join([
        "silent", "fail", "connect-timeout = 1", "max-time = 3", 'noproxy = "*"',
        'header = "Content-Type: application/json"',
        f'header = "Authorization: Bearer {report_token}"',
        f'header = "X-Dash-Host: {host_name}"', ""]))
    shutil.copy(Path(__file__).with_name("hook.sh"), SCRIPT)
    SCRIPT.chmod(0o700)
    (config.HOME / "unreachable").unlink(missing_ok=True)

    settings = _without_ours(_read())
    hooks = settings.setdefault("hooks", {})
    for event, mode in EVENTS.items():
        hooks.setdefault(event, []).append({"hooks": [{
            "type": "command", "command": f"'{SCRIPT}' {mode}".strip(),
            "timeout": 86400 if mode == "ask" else 5}]})
    return _write(settings)


def uninstall() -> Path | None:
    return _write(_without_ours(_read()))
