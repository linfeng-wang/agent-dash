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


async def panes(socket: str) -> dict[str, dict]:
    """Every pane of one tmux server as it is now: {pane id: where it is}."""
    if not shutil.which("tmux"):
        return {}
    command = ("tmux", *(("-S", socket) if socket else ()), "list-panes", "-a", "-F")
    try:
        async with asyncio.timeout(5):
            places = await _output(*command, "#{pane_id}:#{session_name}:#{window_index}.#{pane_index}:#{window_name}")
            titles = await _output(*command, "#{pane_id}:#{?automatic-rename,0,1}:#{host}:#{pane_title}")
    except TimeoutError:
        return {}
    title_of = dict(line.split(":", 1) for line in (titles or "").splitlines() if ":" in line)
    found = (parse(line, socket, title_of.get(line.split(":")[0], "")) for line in (places or "").splitlines())
    return {pane["pane_id"]: pane for pane in found if pane}


async def claude_is_in_pane(where: dict, pid: int) -> bool:
    """True only if that Claude process is what the pane is showing right now.

    Without this check a reply could be typed into a shell and run as a command.
    """
    if not shutil.which("tmux"):
        return False
    info = await _output("tmux", "-S", where["socket"], "display-message", "-p",
                         "-t", where["pane_id"], "#{pane_tty} #{pane_in_mode}")
    # Codex reports from a helper that has no terminal, so look up to the parent that has one.
    for _ in range(4):
        process = (await _output("ps", "-o", "ppid=,tty=,stat=", "-p", str(pid)) or "").split()
        if len(process) != 3 or process[1] not in ("?", "??", "-"):
            break
        pid = process[0]
    if not info or len(process) != 3:
        return False
    pane_tty, in_mode = info.rsplit(" ", 1)
    _, tty, state = process
    in_front = "+" in state
    return in_mode == "0" and in_front and pane_tty.removeprefix("/dev/") == tty.removeprefix("/dev/")


def working(screen: str) -> bool:
    """Whether a Codex pane shows a command in progress, which it does not while it waits for you."""
    last = "\n".join([line for line in screen.splitlines() if line.strip()][-15:])
    return "esc to interrupt" in last and re.search(r"\bRunning \S", last) is not None


async def shows_working(where: dict) -> bool:
    screen = await _output("tmux", "-S", where["socket"], "capture-pane", "-p", "-t", where["pane_id"])
    return working(screen or "")


async def press_escape(where: dict) -> bool:
    """Press Escape in the pane, which stops what the agent is doing and keeps the session."""
    return await _output("tmux", "-S", where["socket"], "send-keys", "-t", where["pane_id"], "Escape") is not None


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
