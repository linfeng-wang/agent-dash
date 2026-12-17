"""Finds a run's tmux pane, and types replies into it."""
import asyncio
import re
import shutil


def parse(where: str, socket: str, title: str = "") -> dict | None:
    """Read what hook.sh reports: "%5:train:1.0:window name" and "named:host:pane title"."""
    match = re.fullmatch(r"(%\d+):([^:]*):(\d+)\.(\d+):(.*)", where or "")
    if not match:
        return None
    pane_id, session, window, pane, name = match.groups()
    named, host, title = (title.split(":", 2) + ["", "", ""])[:3]
    return {"title": title, "host": host, "named": named == "1", "pane_id": pane_id, "session": session, "window": int(window),
            "pane": int(pane), "window_name": name, "socket": socket}


async def _output(*command: str, stdin: str | None = None) -> str | None:
    """Run a command. Returns its output, or None if it failed."""
    process = await asyncio.create_subprocess_exec(
        *command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL)
    out, _ = await process.communicate((stdin or "").encode())
    return out.decode(errors="replace").strip() if process.returncode == 0 else None


async def claude_is_in_pane(where: dict, pid: int) -> bool:
    """True only if that Claude process is what the pane is showing right now.

    Without this check a reply could be typed into a shell and run as a command.
    """
    if not shutil.which("tmux"):
        return False
    info = await _output("tmux", "-S", where["socket"], "display-message", "-p",
                         "-t", where["pane_id"], "#{pane_tty} #{pane_in_mode}")
    process = await _output("ps", "-o", "tty=,stat=", "-p", str(pid))
    if not info or not process or len(process.split()) != 2:
        return False
    pane_tty, in_mode = info.rsplit(" ", 1)
    tty, state = process.split()
    in_front = "+" in state
    return in_mode == "0" and in_front and pane_tty.removeprefix("/dev/") == tty.removeprefix("/dev/")


async def type_into(where: dict, text: str) -> bool:
    """Paste text into the pane and press Enter."""
    # Control characters could press keys in the terminal, so drop them.
    text = "".join(c for c in text if c in "\n\t" or c.isprintable())
    tmux = ("tmux", "-S", where["socket"])
    if await _output(*tmux, "load-buffer", "-b", "claude-dash", "-", stdin=text) is None:
        return False
    if await _output(*tmux, "paste-buffer", "-p", "-d", "-b", "claude-dash",
                     "-t", where["pane_id"]) is None:
        return False
    await asyncio.sleep(0.3)  # let Claude take in the paste before Enter
    return await _output(*tmux, "send-keys", "-t", where["pane_id"], "Enter") is not None
