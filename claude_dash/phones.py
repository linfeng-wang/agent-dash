"""Signing in on a phone: one code to type or scan, and a separate sign-in for each phone."""
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

from . import config, window

CODE_SECONDS = 10 * 60
CODE_USES = 3       # Safari and the home screen app sign in separately
WRONG_TRIES = 10    # then the code stops working
MAC_APP = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # none that look alike


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def device_name(agent: str) -> str:
    return next((n for n in ("iPhone", "iPad", "Android", "Mac", "Windows") if n in agent), "Device")


class Phones:
    def __init__(self):
        self.list: list[dict] = []   # {id, name, hash, seen}; the secret itself is never stored
        self.code: dict | None = None

    def new_code(self) -> str:
        code = "".join(secrets.choice(LETTERS) for _ in range(8))
        self.code = {"hash": _hash(code), "until": time.time() + CODE_SECONDS, "uses": CODE_USES, "wrong": 0}
        return code

    def sign_in(self, given: str, agent: str) -> str | None:
        """Swap a code for this phone's own secret."""
        code = self.code
        if not code or time.time() > code["until"]:
            return None
        if not secrets.compare_digest(_hash(re.sub(r"[\s-]", "", given).upper()), code["hash"]):
            code["wrong"] += 1
            if code["wrong"] >= WRONG_TRIES:
                self.code = None
            return None
        code["uses"] -= 1
        if not code["uses"]:
            self.code = None
        secret = secrets.token_urlsafe(24)
        self.list.append({"id": secrets.token_hex(4), "name": device_name(agent),
                          "hash": _hash(secret), "seen": time.time()})
        return secret

    def find(self, secret: str | None) -> dict | None:
        given = _hash(secret or "")
        return next((p for p in self.list if secrets.compare_digest(p["hash"], given)), None)

    def remove(self, phone_id: str) -> None:
        self.list = [p for p in self.list if p["id"] != phone_id]


# ---- ./dash phone and ./dash new-key ----------------------------------------------
def _ask(cfg: dict, path: str, body: dict) -> dict:
    """Call this machine's own dashboard."""
    request = urllib.request.Request(
        f"http://127.0.0.1:{cfg['port']}{path}", data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {cfg['token']}", "Content-Type": "application/json"})
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=5) as reply:
            return json.load(reply)
    except (urllib.error.URLError, OSError):
        sys.exit("The dashboard isn't running, or needs updating. Run ./dash install first.")


def _tailscale(*args: str, timeout: int = 20) -> subprocess.CompletedProcess | None:
    """Run Tailscale's command. None if it isn't installed."""
    # The Mac app doesn't always add the command to your path.
    tool = shutil.which("tailscale") or shutil.which(MAC_APP)
    if not tool:
        return None
    # Tells the Mac app's program to act as the command, not open the app.
    return subprocess.run([tool, *args], capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, "TAILSCALE_BE_CLI": "1"})


def _json(*args: str) -> dict:
    try:
        result = _tailscale(*args, "--json")
        return json.loads(result.stdout) or {} if result else {}
    except (ValueError, subprocess.TimeoutExpired):
        return {}


def _shared(name: str) -> str | None:
    """What Tailscale already shares at this machine's https address, if anything."""
    web = (_json("serve", "status").get("Web") or {}).get(f"{name}:443") or {}
    handlers = web.get("Handlers") or {}
    return ", ".join(str(h.get("Proxy") or path) for path, h in handlers.items()) or None


def _machine() -> str | None:
    """This machine's private name, if Tailscale is connected."""
    status = _json("status")
    if status.get("BackendState") != "Running":
        return None
    return ((status.get("Self") or {}).get("DNSName") or "").rstrip(".") or None


def address(cfg: dict) -> str | None:
    """The https address, when Tailscale already shares this dashboard. None if it does not."""
    name = _machine()
    if not name:
        return None
    return f"https://{name}" if _shared(name) == f"http://127.0.0.1:{cfg['port']}" else None


def _https_off() -> bool:
    """True when this network cannot give the machine an https name yet.

    A phone needs https, and Tailscale issues the certificate only after someone
    turns HTTPS Certificates on for the whole network. Until then `tailscale serve`
    refuses, so check it here and name the switch instead of printing its error.
    """
    status = _json("status")
    if status.get("BackendState") != "Running":
        return False                       # _machine() reports that case
    return not status.get("CertDomains")   # null or empty means the feature is off


def _share(cfg: dict) -> str | None:
    """Give the dashboard a private https address that only your Tailscale network can open."""
    name = _machine()
    if not name:
        return None
    if _https_off():
        sys.exit(NEEDS_HTTPS.format(name=name))
    ours = f"http://127.0.0.1:{cfg['port']}"
    shared = _shared(name)
    if shared and shared != ours:
        sys.exit(f"Tailscale already shares something else at https://{name} ({shared}).\n"
                 "To replace it, run `tailscale serve --https=443 off`, then ./dash phone again.")
    if not shared:
        try:
            result = _tailscale("serve", "--bg", str(cfg["port"]))
            problem = (result.stderr or result.stdout).strip() if result.returncode else ""
        except subprocess.TimeoutExpired as error:  # it waits while you turn the feature on
            problem = (error.stdout or b"").decode(errors="replace").strip() or "It took too long."
        if problem:
            sys.exit(f"Tailscale could not share the dashboard:\n\n{problem}\n\n"
                     "Do what it says, then run ./dash phone again.")
    return f"https://{name}"


NEEDS_HTTPS = """Your network cannot give this machine an https name yet, so a phone cannot open the
dashboard. Nothing was changed.

Turn the feature on once, for the whole network:

1. Open https://login.tailscale.com/admin/dns
2. Under HTTPS Certificates, select Enable HTTPS.
3. Run ./dash phone again.

The address will then be https://{name} and only your own devices can open it.
A phone cannot reach http://{name}:PORT instead, because the dashboard listens on
127.0.0.1 and Tailscale has to forward to it."""

HOW = """Your phone needs a private way to reach this machine, so set up Tailscale first. Nothing was changed.

1. On this machine, install it and sign in:  https://tailscale.com/download
2. Install the Tailscale app on your phone and sign in to the same account.
3. Run ./dash phone again.

If this is a work machine, check that your company allows it."""


def command(args) -> None:
    cfg = config.load()
    if args.off:
        _ask(cfg, "/api/phones/off", {})
        print("Every phone is signed out.")
        name = _machine()
        if name and _shared(name) == f"http://127.0.0.1:{cfg['port']}":
            result = _tailscale("serve", "--https=443", "off")
            print("Tailscale no longer shares this dashboard." if not result.returncode else
                  f"But Tailscale still shares it: {(result.stderr or result.stdout).strip()}")
        return
    url = _share(cfg)
    if not url:
        sys.exit(HOW)
    import segno
    code = _ask(cfg, "/api/phones/code", {})["code"]
    print("\nScan this with your phone's camera:\n")
    segno.make(f"{url}/#code={code}", error="l").terminal(compact=True)
    print(f"\nOr open {url} and type the code {code[:4]}-{code[4:]}")
    print("It works for 10 minutes. Don't share it: it lets a phone run Claude on this machine.")
    print("\nFor alerts on an iPhone: in Safari, Share > Add to Home Screen. Open Claude Dash from there,\n"
          "type the same code, then Options > Turn on alerts.")


def new_key(_args) -> None:
    cfg = config.load()
    _ask(cfg, "/api/new-key", {})
    cfg = config.load()
    window.install(cfg)
    print("The old key no longer works, and every browser and phone is signed out.")
    print(f"\nOpen the dashboard:  http://localhost:{cfg['port']}/#key={cfg['token']}")
    print("If a pop-out window on another Mac shows this dashboard, run ./dash window there.")
