"""Keeps the dashboard running in the background: launchd on Mac, systemd on Linux."""
import getpass
import os
import plistlib
import subprocess
import sys
import time
from pathlib import Path

from . import config

MAC = sys.platform == "darwin"
LABEL = "local.claude-dash"
LOG = config.HOME / "dash.log"
AGENTS = Path.home() / "Library/LaunchAgents"
UNIT = Path.home() / ".config/systemd/user/claude-dash.service"
COMMAND = [sys.executable, "-m", "claude_dash", "serve"]


def _run(*command: str, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(command, capture_output=True, text=True)
    if check and result.returncode:
        sys.exit(f"This failed: {' '.join(command)}\n{result.stderr.strip()}")
    return result


def _environment() -> dict:
    env = {"PATH": os.environ["PATH"], "HOME": str(Path.home())}
    for name in ("CLAUDE_CONFIG_DIR", "CLAUDE_DASH_HOME"):
        if name in os.environ:
            env[name] = os.environ[name]
    return env


def start_job(label: str, settings: dict) -> None:
    """Run something in the background on a Mac, now and after every login."""
    stop_job(label)
    AGENTS.mkdir(parents=True, exist_ok=True)
    plist = AGENTS / f"{label}.plist"
    plist.write_bytes(plistlib.dumps({
        "Label": label, "RunAtLoad": True, "WorkingDirectory": str(Path.home()),
        "StandardOutPath": str(LOG), "StandardErrorPath": str(LOG), **settings}))
    _run("launchctl", "bootstrap", f"gui/{os.getuid()}", str(plist))


def stop_job(label: str) -> None:
    job = f"gui/{os.getuid()}/{label}"
    _run("launchctl", "bootout", job, check=False)
    # It closes in the background, and can't be installed again until it has.
    for _ in range(100):
        if _run("launchctl", "print", job, check=False).returncode:
            break
        time.sleep(0.25)
    (AGENTS / f"{label}.plist").unlink(missing_ok=True)


def install() -> None:
    uninstall()
    if MAC:
        start_job(LABEL, {"ProgramArguments": COMMAND, "KeepAlive": True,
                          "EnvironmentVariables": _environment()})
        return
    UNIT.parent.mkdir(parents=True, exist_ok=True)
    quoted = " ".join(f'"{part}"' for part in COMMAND)
    env = "\n".join(f'Environment="{k}={v}"' for k, v in _environment().items())
    quoted, env = quoted.replace("%", "%%"), env.replace("%", "%%")
    UNIT.write_text(
        f"[Unit]\nDescription=Claude Dash\n\n[Service]\nExecStart={quoted}\n{env}\n"
        f"WorkingDirectory=%h\nRestart=always\nRestartSec=3\n\n"
        f"[Install]\nWantedBy=default.target\n")
    _run("systemctl", "--user", "daemon-reload")
    _run("systemctl", "--user", "enable", "--now", "claude-dash")
    # Without this, Linux stops the service when you log out.
    if _run("loginctl", "enable-linger", getpass.getuser(), check=False).returncode:
        print(f"To keep it running after you log out, run:\n"
              f"  sudo loginctl enable-linger {getpass.getuser()}")


def uninstall() -> None:
    if MAC:
        stop_job(LABEL)
    elif UNIT.exists():
        _run("systemctl", "--user", "disable", "--now", "claude-dash", check=False)
        UNIT.unlink()
        _run("systemctl", "--user", "daemon-reload", check=False)


def show_logs() -> None:
    if MAC:
        print(LOG.read_text()[-8000:] if LOG.exists() else "No log yet")
    else:
        print(_run("journalctl", "--user", "-u", "claude-dash", "-n", "100", "--no-pager").stdout)
