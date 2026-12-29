"""Settings and secrets, kept outside the repo in ~/.config/claude-dash."""
import base64
import json
import os
import secrets
import socket
from pathlib import Path

HOME = Path(os.environ.get("CLAUDE_DASH_HOME", Path.home() / ".config" / "claude-dash"))
CONFIG = HOME / "config.json"
STATE = HOME / "state.json"
CLAUDE_HOME = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude"))
CODEX_HOME = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))

DEFAULTS = {
    "port": 4000,
    "finished_alert_min_seconds": 30,  # quick turns finish silently
    "needs_you_delay_seconds": 5,      # no alert if you answer straight away
    "quiet_minutes": 15,
    "push_contact": "mailto:claude-dash@example.com",
    "claude_models": ["fable", "opus", "sonnet", "haiku"],
    "claude_oldest": 5,  # versions before Claude 5 are left out of the model menu,  # offered on the page
}


def write_private(path: Path, text: str) -> None:
    """Write atomically, readable only by this user."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def _vapid_keys() -> dict:
    from cryptography.hazmat.primitives import serialization as s
    from cryptography.hazmat.primitives.asymmetric import ec

    def b64(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    key = ec.generate_private_key(ec.SECP256R1())
    public = key.public_key().public_bytes(
        s.Encoding.X962, s.PublicFormat.UncompressedPoint)
    private = key.private_numbers().private_value.to_bytes(32, "big")
    return {"push_public_key": b64(public), "push_private_key": b64(private)}


def load() -> dict:
    """Load the config, creating it (with fresh secrets) on first use."""
    cfg = json.loads(CONFIG.read_text()) if CONFIG.exists() else {}
    full = {**DEFAULTS, "host_name": socket.gethostname().split(".")[0], **cfg}
    # Two tokens: "token" opens the dashboard and can run Claude;
    # "report_token" can only send run updates.
    for name in ("token", "report_token"):
        full.setdefault(name, secrets.token_urlsafe(24))
    if "push_private_key" not in full:
        full.update(_vapid_keys())
    if full != cfg:
        save(full)
    return full


def save(cfg: dict) -> None:
    write_private(CONFIG, json.dumps(cfg, indent=2))
