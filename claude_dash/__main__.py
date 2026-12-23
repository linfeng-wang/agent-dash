import argparse
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

from . import config, hooks, phones, service, shortcut, window


def answers(url: str, report_token: str) -> bool:
    """Check that a dashboard is reachable there and accepts our token."""
    request = urllib.request.Request(
        f"{url}/api/event", data=b"{}", headers={"Authorization": f"Bearer {report_token}"})
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(request, timeout=5).status == 204
    except (urllib.error.URLError, OSError):
        return False


def link(cfg: dict) -> None:
    port = cfg["port"]
    print(f"\nOpen the dashboard:  http://localhost:{port}/#key={cfg['token']}")
    print(f"Access key (for your phone):  {cfg['token']}")
    print("Keep the key private: it lets someone run Claude on this machine.")
    # The server listens on 127.0.0.1 only, so that address fails everywhere else,
    # and it fails in the browser with nothing in ./dash logs. Say so here.
    print(f"\nThat address only works on this machine, because the dashboard listens on 127.0.0.1:{port}.")
    print("  On a phone:          ./dash phone")
    shared = phones.address(cfg)
    if shared:
        print(f"  On your own devices: {shared}")
        print("                       Install Tailscale there and sign in to the same account.")
    print(f"  Over ssh:            ssh -L {port}:127.0.0.1:{port} USER@HOST")
    # This machine's own name is usually not what another computer calls it, so do not print it.
    print("                       Use the host you already reach this machine by, and not the name")
    print(f"                       it calls itself. Then open http://localhost:{port} there.")
    print("                       In VS Code over SSH, forward the port in the Ports panel instead,")
    print("                       and open the local port that it shows you, which may not be this one.")


def install(args) -> None:
    for tool in ("claude", "curl"):
        if not shutil.which(tool):
            sys.exit(f"Please install '{tool}' first, and check it runs in this terminal")
    cfg = config.load()
    if args.port:
        cfg["port"] = args.port
        config.save(cfg)
    service.install()
    url = f"http://127.0.0.1:{cfg['port']}"
    for _ in range(40):
        if answers(url, cfg["report_token"]):
            break
        time.sleep(0.25)
    else:
        service.uninstall()
        sys.exit(f"The dashboard did not start. Is port {cfg['port']} in use? "
                 "Try ./dash install --port 4100, or see ./dash logs")
    added(hooks.install(url, cfg["report_token"], cfg["host_name"]))
    window.install(cfg)
    shortcut.install()
    print("The dashboard is running, and will start by itself from now on.")
    link(cfg)


def added(backups) -> None:
    print("Claude Code will report its runs. Restart runs that are already open to include them.")
    if config.CODEX_HOME.is_dir():
        print("Codex will report its runs too, once you approve the new hooks: type /hooks in Codex.")
    for backup in backups:
        print(f"Your old settings were saved as {backup}")


def connect(args) -> None:
    url = args.url.rstrip("/")
    if "'" in url or not url.startswith(("http://", "https://")):
        sys.exit("The address should look like https://my-vm.example.ts.net")
    if not answers(url, args.report_key):
        sys.exit(f"Could not reach a dashboard at {url} with that report key")
    # Point the hooks at the other dashboard first. If that fails, this machine keeps
    # the service it already had, instead of losing both.
    backups = hooks.install(url, args.report_key, config.load()["host_name"])
    service.uninstall()
    added(backups)


def run(args) -> None:
    cfg = config.load()
    url = f"http://localhost:{cfg['port']}"
    if answers(f"http://127.0.0.1:{cfg['port']}", cfg["report_token"]):
        print(f"The dashboard is already running at {url}")
        window.install(cfg)  # in case only the window had stopped
    else:
        args.port = None
        install(args)
    if service.MAC:
        subprocess.run(["open", url])


def stop(_args) -> None:
    service.uninstall()
    window.uninstall()
    print("The dashboard and the pop-out window are stopped. Your Claude runs carry on, untracked.\n"
          "Run claude-dash run to start them again.")


def uninstall(_args) -> None:
    backups = hooks.uninstall()
    service.uninstall()
    window.uninstall()
    shortcut.uninstall()
    print("Removed the background service and the Claude Code and Codex hooks.")
    for backup in backups:
        print(f"Your previous settings were saved as {backup}")
    print(f"Run history and keys are still in {config.HOME}; delete that folder to remove them.")


def serve(_args) -> None:
    from .server import serve as run
    run(config.load())


def show_link(args) -> None:
    cfg = config.load()
    link(cfg)
    if args.report:
        print(f"\nReport key (for ./dash connect on another machine):  {cfg['report_token']}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="./dash")
    commands = parser.add_subparsers(required=True, metavar="command")

    def add(name, run, text, **more):
        command = commands.add_parser(name, help=text, **more)
        command.set_defaults(run=run)
        return command

    add("install", install, "install and start the dashboard on this machine").add_argument(
        "--port", type=int, help="default 4000")
    add("link", show_link, "show the address and access key").add_argument(
        "--report", action="store_true", help="also show the key other machines report with")
    other = add("connect", connect, "send this machine's runs to a dashboard elsewhere")
    other.add_argument("url")
    other.add_argument("report_key")
    add("phone", phones.command, "sign in on a phone").add_argument(
        "--off", action="store_true", help="sign out every phone and close the way in")
    add("new-key", phones.new_key, "replace the access key and sign out every device")
    add("run", run, "start the dashboard if it is stopped, and open it", aliases=["start"])
    add("quit", stop, "stop the dashboard and the pop-out window until you run it again", aliases=["stop"])
    add("window", window.command, "the Mac pop-out window: open it, quit it, or choose its dashboard").add_argument(
        "action", nargs="?", choices=["open", "quit", "choose"], default="choose",
        help="open or quit the window; with nothing, choose which dashboard it shows")
    add("logs", lambda _a: service.show_logs(), "show recent log messages")
    add("uninstall", uninstall, "remove the service and hooks")
    add("serve", serve, "run the dashboard in this terminal (used by the service)")
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
