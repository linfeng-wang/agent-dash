"""The Mac pop-out window: builds window.swift, keeps it running, and points it at a dashboard."""
import getpass
import hashlib
import json
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

from . import config, service

LABEL = "local.claude-dash-window"
SOURCE = Path(__file__).parent / "window.swift"
PROGRAM = config.HOME / "Claude Dash"
TARGET = config.HOME / "window.json"


def _build() -> bool:
    """Compile the window, unless this version has been compiled already."""
    version = config.HOME / "window-version"
    wanted = hashlib.sha256(SOURCE.read_bytes()).hexdigest()
    if PROGRAM.exists() and version.exists() and version.read_text() == wanted:
        return True
    # Asking for swiftc without Apple's developer tools would open an install dialog.
    if subprocess.run(["xcode-select", "-p"], capture_output=True).returncode or not shutil.which("swiftc"):
        print("The pop-out window needs Apple's command line tools. "
              "Run xcode-select --install, then ./dash install again.")
        return False
    print("Building the pop-out window...")
    result = subprocess.run(["swiftc", "-O", "-o", str(PROGRAM), str(SOURCE)], capture_output=True, text=True)
    if result.returncode:
        print(f"The pop-out window could not be built; everything else works.\n{result.stderr[-1500:]}")
        return False
    version.write_text(wanted)
    return True


def install(cfg: dict) -> None:
    """Start the window. It shows this Mac's dashboard unless you chose another."""
    if not service.MAC:
        return
    chosen = json.loads(TARGET.read_text()) if TARGET.exists() else {"mine": True}
    if chosen.get("mine"):
        chosen = {"url": f"http://localhost:{cfg['port']}", "key": cfg["token"], "mine": True}
        config.write_private(TARGET, json.dumps(chosen))
    if _build():
        service.start_job(LABEL, {"ProgramArguments": [str(PROGRAM), str(TARGET)],
                                  "KeepAlive": {"SuccessfulExit": False},
                                  "LimitLoadToSessionType": "Aqua", "ProcessType": "Interactive"})


def uninstall() -> None:
    if service.MAC:
        service.stop_job(LABEL)


def choose(_args) -> None:
    if not service.MAC:
        sys.exit("The pop-out window is for Macs. Run this on your Mac.")
    print("Paste the link of the dashboard to show, as printed by ./dash link.\n"
          "For a VM, use the port on this Mac, such as 4001. Leave it empty for this Mac's own dashboard.")
    link = getpass.getpass("Link (hidden as you type): ").strip()
    cfg = config.load()
    if link:
        url, _, key = link.partition("/#key=")
        if not key or not url.startswith(("http://", "https://")):
            sys.exit("The link should look like http://localhost:4001/#key=...")
        request = urllib.request.Request(f"{url}/api/push", headers={"Authorization": f"Bearer {key}"})
        try:
            urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=5).close()
        except urllib.error.HTTPError:
            sys.exit(f"The dashboard at {url} did not accept that key")
        except OSError:
            sys.exit(f"Could not reach a dashboard at {url}. Is your connection to it open?")
        config.write_private(TARGET, json.dumps({"url": url, "key": key}))
    else:
        TARGET.unlink(missing_ok=True)
    install(cfg)
    print("The pop-out window now shows that dashboard.")
