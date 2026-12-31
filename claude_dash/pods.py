"""Kubernetes jobs your agents started: where each one is, how far along, and what it runs on.

Which clusters to look at is set in config.json:
    "kubernetes": [{"context": "my-cluster", "namespace": "my-namespace"}]
Jobs that belong to one piece of work can be shown as one, with the folder they write to:
    {"context": ..., "run_env": "RUN_ID", "run_folder": "/mnt/runs/{run}"}
run_env names the environment variable of the job that holds its run's name. run_folder is where
that run's folder is on this machine.
Only kubectl's reading commands are used: get, top and logs.
"""
import json
import re
import shutil
import subprocess
import time
from datetime import datetime

from . import jobs

KEEP_ENDED = 3600   # a finished job stays listed this long
LOG_LINES = 30
TAIL_LINES = 12
SHORT = 60          # a job this brief is a probe: no alert when it finishes
NAME = re.compile(r"\w[\w.\-]*")   # a run's name goes into a path, so nothing else is taken
UNITS = {"Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40, "k": 1e3, "M": 1e6, "G": 1e9, "T": 1e12}


def kubectl(target: dict, *command: str) -> str | None:
    where = ["--context", target["context"]] + (["-n", target["namespace"]] if target.get("namespace") else [])
    try:
        done = subprocess.run(["kubectl", *where, *command], capture_output=True, text=True, timeout=25)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def when(stamp: str | None) -> float | None:
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() if stamp else None
    except ValueError:
        return None


def cores(amount) -> float:
    """Kubernetes writes CPU as "3" or "1013m"."""
    text = str(amount or "0")
    try:
        return float(text[:-1]) / 1000 if text.endswith("m") else float(text)
    except ValueError:
        return 0.0


def gigabytes(amount) -> float:
    text = str(amount or "0")
    for unit, size in UNITS.items():
        if text.endswith(unit):
            try:
                return float(text[:-len(unit)]) * size / 2**30
            except ValueError:
                return 0.0
    try:
        return float(text) / 2**30
    except ValueError:
        return 0.0


def run_of(job: dict, target: dict) -> tuple[str, str]:
    """The run this job belongs to and that run's folder here, as the cluster's settings say."""
    variable = target.get("run_env")
    spec = ((job.get("spec") or {}).get("template") or {}).get("spec") or {}
    name = next((str(e["value"]) for c in spec.get("containers") or [] for e in c.get("env") or []
                 if variable and e.get("name") == variable and e.get("value")), "")
    if not NAME.fullmatch(name):
        return "", ""
    return name, (target.get("run_folder") or "").replace("{run}", name)


def state_of(job: dict) -> str:
    status = job.get("status") or {}
    held = {c.get("type") for c in status.get("conditions") or [] if c.get("status") == "True"}
    return ("failed" if "Failed" in held else "finished" if "Complete" in held
            else "running" if status.get("active") else "waiting")


def stuck_on(pod: dict | None) -> str:
    """Why a pod is not running yet, in Kubernetes' own word."""
    if not pod:
        return "No pod yet"
    status = pod.get("status") or {}
    for container in status.get("containerStatuses") or []:
        waiting = (container.get("state") or {}).get("waiting")
        if waiting:
            return waiting.get("reason") or "Waiting"
    for condition in status.get("conditions") or []:
        if condition.get("type") == "PodScheduled" and condition.get("status") != "True":
            return "Waiting for a node: " + (condition.get("message") or condition.get("reason") or "")[:100]
    return status.get("phase") or ""


def using(job: dict, top: tuple[str, str] | None) -> str:
    """One line: the GPU and machine it asked for, and the CPU and memory it has now."""
    spec = ((job.get("spec") or {}).get("template") or {}).get("spec") or {}
    asked = {"limits": {}, "requests": {}}
    for container in spec.get("containers") or []:
        for kind in asked:
            for name, amount in ((container.get("resources") or {}).get(kind) or {}).items():
                asked[kind].setdefault(name, []).append(amount)
    gpu = sum(int(n) for n in asked["limits"].get("nvidia.com/gpu", []) if str(n).isdigit())
    machine = (spec.get("nodeSelector") or {}).get("node.kubernetes.io/instance-type", "")
    parts = [f"{gpu} GPU" if gpu else "No GPU"] + ([machine] if machine else [])
    cpu = sum(cores(a) for a in asked["requests"].get("cpu", []))
    memory = sum(gigabytes(a) for a in asked["requests"].get("memory", []))
    if top:
        parts.append(f"{cores(top[0]):.1f}" + (f" of {cpu:g}" if cpu else "") + " CPU cores")
        parts.append(f"{gigabytes(top[1]):.1f}" + (f" of {memory:g}" if memory else "") + " GB")
    elif cpu:
        parts.append(f"{cpu:g} CPU cores asked")
    return " · ".join(parts)


def read(target: dict, now: float) -> list[dict] | None:
    """Every job of one cluster and namespace that is going or has just ended. None if it did not answer."""
    listed = kubectl(target, "get", "jobs,pods", "-o", "json")
    if listed is None:
        return None
    try:
        items = json.loads(listed)["items"]
    except (ValueError, KeyError):
        return None
    tops = {}
    for line in (kubectl(target, "top", "pod", "--no-headers") or "").splitlines():
        part = line.split()
        if len(part) >= 3:
            tops[part[0]] = (part[1], part[2])
    pods: dict[str, dict] = {}
    for item in items:
        if item.get("kind") == "Pod":
            for owner in item["metadata"].get("ownerReferences") or []:
                if owner.get("kind") == "Job":
                    newest = pods.get(owner["name"])
                    if not newest or (item["status"].get("startTime") or "") >= (newest["status"].get("startTime") or ""):
                        pods[owner["name"]] = item
    found = []
    for item in items:
        meta = item["metadata"]
        # A job that a schedule starts is housekeeping, not your work.
        if item.get("kind") != "Job" or any(o.get("kind") == "CronJob" for o in meta.get("ownerReferences") or []):
            continue
        state, status = state_of(item), item.get("status") or {}
        ended = None
        if state in ("finished", "failed"):
            ended = when(status.get("completionTime")) or max(
                (when(c.get("lastTransitionTime")) or 0 for c in status.get("conditions") or []), default=0) or now
            if now - ended > KEEP_ENDED:
                continue
        pod = pods.get(meta["name"])
        pod_name = pod["metadata"]["name"] if pod else ""
        doing, progress, tail = "", None, []
        if state == "running" and pod and (pod.get("status") or {}).get("phase") == "Running":
            log = kubectl(target, "logs", pod_name, f"--tail={LOG_LINES}") or ""
            doing, progress = jobs.last_line(log), jobs.progress(log)
            tail = [line[:300] for line in log.splitlines()[-TAIL_LINES:]]
        elif state in ("running", "waiting"):
            doing = stuck_on(pod)
        group, folder = run_of(item, target)
        found.append({
            "group": group, "folder": folder, "tail": tail,
            "id": f"{target['context']}/{meta.get('namespace', '')}/{meta['name']}", "name": meta["name"],
            "context": target["context"], "namespace": meta.get("namespace", ""), "pod": pod_name,
            "state": state, "started": when(status.get("startTime")) or when(meta.get("creationTimestamp")) or now,
            "ended": ended, "doing": doing, "progress": progress,
            "using": using(item, tops.get(pod_name) if state == "running" else None), "run": None})
    return found


class Pods:
    def __init__(self):
        self.jobs: list[dict] = []
        self.by_target: dict[str, list[dict]] = {}

    def refresh(self, targets: list[dict]) -> list[dict]:
        """Runs in a thread: kubectl can take seconds. Returns the jobs that have ended since last time."""
        if not targets or not shutil.which("kubectl"):
            self.jobs = []
            return []
        now = time.time()
        before = {job["id"]: job["state"] for job in self.jobs}
        for target in targets:
            key = f"{target['context']}/{target.get('namespace', '')}"
            found = read(target, now)
            if found is not None:  # a cluster that does not answer keeps what was last seen
                self.by_target[key] = found
        self.jobs = sorted((job for found in self.by_target.values() for job in found), key=lambda j: -j["started"])
        return [job for job in self.jobs if job["ended"] and before.get(job["id"]) in ("running", "waiting")]

    def view(self, runs: list[dict]) -> list[dict]:
        """The jobs, each with the run that most recently spoke of it, if any."""
        def mentions(run: dict, name: str) -> bool:
            return (name in (run.get("activity") or "") or any(name in step[1] for step in run.get("steps") or [])
                    or any(name in said["text"] for said in run["thread"][-6:]))
        latest = sorted(runs, key=lambda r: -r["updated"])
        # A command an agent left running that names the job is most likely waiting for it.
        going = [(run, command) for run in runs for command in (run.get("jobs") or {}).values() if not command["ended"]]
        def watchers(job: dict) -> list[dict]:
            return [{"run": run["id"], "id": command["id"], "what": command["what"] or command["command"].split("\n")[0][:80]}
                    for run, command in going
                    if job["name"] in command["command"] or (job["group"] and job["group"] in command["command"])]
        return [{**{k: v for k, v in job.items() if k != "tail"}, "watchers": watchers(job),
                 "run": next((r["id"] for r in latest if mentions(r, job["name"])), None)} for job in self.jobs]
