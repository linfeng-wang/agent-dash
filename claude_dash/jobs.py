"""Commands an agent left running in the background: are they alive, how far along, and on what."""
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

TAIL = 4000          # bytes of output read for the last line and the progress
KEEP_ENDED = 3600    # a finished job stays listed this long
PER_RUN = 20

# "45%", "45.5 %", then "120/500", "epoch 3 of 10".
PERCENT = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d+)?)\s?%")
COUNT = re.compile(r"(?<![\d./,])(\d[\d,]*)\s?(?:/|of)\s?(\d[\d,]*)(?![\d./])")
CONTROL = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def started(run: dict, args: dict, response) -> None:
    """Note a command the agent has just put in the background."""
    if not isinstance(response, dict) or not response.get("backgroundTaskId"):
        return
    jobs = run["jobs"]
    command = str(args.get("command") or "")
    jobs[response["backgroundTaskId"]] = {
        "id": response["backgroundTaskId"], "what": " ".join(str(args.get("description") or "").split())[:120],
        "command": command[:600], "output": response.get("backgroundOutputPath") or "",
        "started": time.time(), "ended": None, "doing": "", "progress": None, "using": ""}
    for old in sorted(jobs.values(), key=lambda j: j["started"])[:-PER_RUN]:
        del jobs[old["id"]]


def progress(text: str) -> float | None:
    """How far along the last line that says so is, from 0 to 1."""
    for line in reversed(text.splitlines()):
        percent = PERCENT.findall(line)
        if percent and float(percent[-1]) <= 100:
            return float(percent[-1]) / 100
        counts = [(int(a.replace(",", "")), int(b.replace(",", ""))) for a, b in COUNT.findall(line)]
        counts = [(a, b) for a, b in counts if 1 < b and a <= b]
        if counts:
            return counts[-1][0] / counts[-1][1]
    return None


def last_line(text: str) -> str:
    # A progress bar redraws one line with carriage returns; the last redraw is what shows.
    lines = [part.strip() for line in CONTROL.sub("", text).splitlines() for part in line.split("\r")]
    return next((line[:160] for line in reversed(lines) if line), "")


def read_tail(path: str) -> str:
    try:
        with open(path, "rb") as file:
            file.seek(max(0, os.path.getsize(path) - TAIL))
            return file.read().decode(errors="replace")
    except OSError:
        return ""


def processes() -> dict[int, tuple[int, float]]:
    """{pid: (parent, percent of one CPU)} for everything running."""
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid=,pcpu="], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    found = {}
    for line in out.splitlines():
        part = line.split()
        if len(part) == 3:
            try:
                found[int(part[0])] = (int(part[1]), float(part[2]))
            except ValueError:
                continue
    return found


def writers(paths: set[str]) -> dict[str, set[int]]:
    """The processes that have each output file open, which are the job itself."""
    found: dict[str, set[int]] = {path: set() for path in paths}
    proc = Path("/proc")
    if proc.is_dir():
        for entry in proc.iterdir():
            if entry.name.isdigit():
                for fd in ("1", "2"):
                    try:
                        target = os.readlink(entry / "fd" / fd)
                    except OSError:
                        continue
                    if target in found:
                        found[target].add(int(entry.name))
    elif shutil.which("lsof"):
        for path in paths:
            try:
                out = subprocess.run(["lsof", "-t", "--", path], capture_output=True, text=True, timeout=5).stdout
            except (OSError, subprocess.SubprocessError):
                continue
            found[path] = {int(pid) for pid in out.split() if pid.isdigit()}
    return found


def with_children(pids: set[int], table: dict[int, tuple[int, float]]) -> set[int]:
    family, grew = set(pids), True
    while grew:
        more = {pid for pid, (parent, _) in table.items() if parent in family} - family
        family, grew = family | more, bool(more)
    return family


def gpus() -> tuple[dict[int, tuple[str, int]], dict[str, tuple[str, str]]]:
    """({pid: (gpu id, MiB used)}, {gpu id: (name, percent busy)}); empty without an NVIDIA GPU."""
    if not shutil.which("nvidia-smi"):
        return {}, {}

    def ask(what: str, fields: str) -> list[list[str]]:
        try:
            out = subprocess.run(["nvidia-smi", f"--query-{what}={fields}", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            return []
        return [[cell.strip() for cell in line.split(",")] for line in out.splitlines() if line.strip()]

    cards = {row[0]: (row[1], row[2]) for row in ask("gpu", "uuid,name,utilization.gpu") if len(row) == 3}
    apps = {}
    for row in ask("compute-apps", "pid,gpu_uuid,used_memory"):
        if len(row) == 3 and row[0].isdigit() and row[2].isdigit():
            apps[int(row[0])] = (row[1], int(row[2]))
    return apps, cards


def using(family: set[int], table: dict, apps: dict, cards: dict) -> str:
    """One line: which GPU and how much CPU the job has now."""
    parts = []
    for card in sorted({apps[pid][0] for pid in family if pid in apps}):
        memory = sum(apps[pid][1] for pid in family if pid in apps and apps[pid][0] == card)
        name, busy = cards.get(card, ("GPU", "?"))
        parts.append(f"{name.removeprefix('NVIDIA ')} · {busy}% busy · {memory / 1024:.1f} GB")
    cores = sum(table[pid][1] for pid in family if pid in table) / 100
    parts.append(f"{cores:.1f} CPU cores" if cores >= 0.05 else "CPU idle")
    return ("" if any("busy" in part for part in parts) else "No GPU · ") + " · ".join(parts)


def refresh(runs: list[dict]) -> list[tuple[dict, dict]]:
    """Bring every job of these runs up to date. Runs in a thread: it reads files and asks ps.
    Returns each run and job that has just ended."""
    now = time.time()
    for run in runs:
        for job in [j for j in run["jobs"].values() if j["ended"] and now - j["ended"] > KEEP_ENDED]:
            del run["jobs"][job["id"]]
    going = [job for run in runs for job in run["jobs"].values() if not job["ended"] and job["output"]]
    if not going:
        return []
    ended = []
    open_by = writers({job["output"] for job in going})
    table = processes()
    apps, cards = gpus()
    for job in going:
        tail = read_tail(job["output"])
        job["doing"], job["progress"] = last_line(tail), progress(tail)
        pids = open_by.get(job["output"], set())
        if pids:
            job["using"] = using(with_children(pids, table), table, apps, cards)
        elif now - job["started"] > 5:  # nothing writes to it any more
            job["ended"], job["using"] = now, ""
            ended.append((next(run for run in runs if job["id"] in run["jobs"] and run["jobs"][job["id"]] is job), job))
    return ended
