"""Turns Claude Code and Codex hook events into the list of runs the page shows."""
import json
import re
import time
from pathlib import Path

from . import jobs, names, questions

TEXT_LIMIT = 4000
MESSAGE_LIMIT = 10000
THREAD_LIMIT = 20
AGENT_LIMIT = 60
KEEP_SECONDS = 7 * 24 * 3600
# These tools are Claude asking you something, not doing work.
QUESTION_TOOLS = {"AskUserQuestion": "Asked you a question",
                  "ExitPlanMode": "Wants you to approve a plan"}


def clip(text, limit=TEXT_LIMIT) -> str:
    text = str(text or "").strip()
    return text if len(text) <= limit else text[:limit] + "\n… (cut short)"


def one_line(text, limit=140) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _patch(args: dict) -> str:
    """Codex edits files with one patch, which names each file it touches."""
    files = re.findall(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", str(args.get("command") or ""), re.M)
    if not files:
        return "Editing files"
    more = f" and {len(files) - 1} more" if len(files) > 1 else ""
    return f"Editing {Path(files[0].strip()).name}{more}"


def describe(tool: str, args: dict) -> str:
    """A short, human description of a tool call."""
    args = args if isinstance(args, dict) else {}
    name = Path(str(args.get("file_path") or args.get("notebook_path") or "")).name
    known = {
        "Bash": args.get("description") or args.get("command"),
        "Read": f"Reading {name}",
        "Edit": f"Editing {name}",
        "Write": f"Writing {name}",
        "NotebookEdit": f"Editing {name}",
        "Grep": f"Searching for {args.get('pattern')}",
        "Glob": f"Finding {args.get('pattern')}",
        "WebFetch": f"Reading {args.get('url')}",
        "WebSearch": f"Searching the web: {args.get('query')}",
        "Agent": f"Starting agent: {args.get('description')}",
        "Task": f"Starting agent: {args.get('description')}",
        "TaskCreate": "Planning tasks",
        "TaskUpdate": "Updating tasks",
        "TodoWrite": "Updating tasks",
        "update_plan": "Updating tasks",
        "apply_patch": _patch(args),
        **QUESTION_TOOLS,
    }
    return one_line(known.get(tool) or f"Using {tool}")


STEP_LIMIT = 80
KINDS = {"Bash": "command", "shell": "command", "Read": "read", "Edit": "edit", "Write": "edit",
         "NotebookEdit": "edit", "apply_patch": "edit", "Grep": "search", "Glob": "search",
         "WebSearch": "search", "WebFetch": "read", "Agent": "agent", "Task": "agent"}
QUIET_TOOLS = {"TaskCreate", "TaskUpdate", "TodoWrite", "update_plan"}  # the task list shows these


def detail(tool: str, args: dict) -> str:
    """Exactly what you would be approving."""
    if tool in ("Bash", "apply_patch") and isinstance(args, dict):
        return clip(args.get("command"))
    return clip(json.dumps(args, indent=2, ensure_ascii=False))


def mute_key(run: dict) -> str:
    """What the bell silences: the whole tmux session, or else just this run."""
    if run["tmux"]:
        return f"tmux:{run['host']}/{run['tmux']['session']}"
    return f"run:{run['id']}"


class Runs:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.muted: set[str] = set()
        # What you wrote down to keep or to send later: {"id", "run", "text", "at"}. "run" is "" for all runs.
        self.notes: list[dict] = []
        self.runs: dict[str, dict] = {}

    # ---- saving -----------------------------------------------------------
    def dump(self) -> dict:
        return self.runs

    def restore(self, runs: dict) -> None:
        self.runs = runs
        for run in runs.values():
            # These may be missing if an older version saved the run.
            for name, value in (("jobs", {}), ("unread", False), ("label", ""), ("hidden", False), ("question", ""), ("wrapped_up", False),
                                ("tab", ""), ("agents", {}), ("agent_names", []), ("agents_left", False),
                                ("agent", "claude"), ("model", None), ("effort", None),
                                ("context", None), ("window", None), ("steps", []),
                                    ("ultra", False), ("using", None), ("fast", None)):
                run.setdefault(name, value.copy() if isinstance(value, (list, dict)) else value)
            # Runs started from the dashboard cannot outlive it.
            if run["managed"]:
                run["managed"] = False
                run["request"] = None
                if run["status"] in ("running", "needs_you"):
                    self._set(run, "failed", "Interrupted: the dashboard restarted")

    # ---- helpers ----------------------------------------------------------
    def get(self, run_id: str, host: str = "", cwd: str = "", agent: str = "claude") -> dict:
        if run_id not in self.runs:
            now = time.time()
            self.runs[run_id] = {
                "id": run_id, "host": host, "cwd": cwd, "agent": agent,
                "project": Path(cwd).name or cwd or "unknown", "tab": "", "title": "",
                "status": "idle", "activity": "", "tasks": {}, "thread": [],
                "request": None, "managed": False, "open": True, "quiet": False,
                "turn_started": now, "turn_ended": None, "updated": now,
                "alert": None, "pid": None, "tool_seen": False, "tmux": None,
                "jobs": {},  # commands it left running in the background, by id
                "unread": False,  # finished since you last opened it
                "label": "",  # a name you typed on the dashboard, shown instead of the one it worked out
                "hidden": False, "question": "", "wrapped_up": False,
                "agents": {}, "agent_names": [], "agents_left": False,
                "model": None, "effort": None,  # chosen on the dashboard; None is the agent's default
                "ultra": False,  # ultracode, as the dashboard last set it
                "fast": None,  # Codex's fast mode, as the dashboard last set it
                "using": None,  # {"model", "effort"} as the agent itself last reported them
                "context": None, "window": None,  # percent of the context window in use, and its size
                "steps": [],  # [kind, what] for each tool used since your last message
            }
        return self.runs[run_id]

    def _set(self, run: dict, status: str, activity: str | None = None) -> None:
        if status in ("done", "failed", "waiting") and run["status"] in ("running", "needs_you"):
            run["unread"] = True  # it has just finished; stays marked until you open it
        elif status == "running":
            run["unread"] = False
        run["status"] = status
        if activity is not None:
            run["activity"] = activity
        if status in ("done", "failed", "idle", "waiting"):
            run["turn_ended"] = run["turn_ended"] or time.time()

    def _say(self, run: dict, who: str, text: str, waiting: bool = False) -> None:
        if text:
            said = {"who": who, "text": clip(text, MESSAGE_LIMIT), "at": time.time()}
            if waiting:
                said["waiting"] = True
            if who != "you" and run["steps"]:
                said["steps"], run["steps"] = run["steps"], []  # what it did to get to this answer
            # Messages the agent has not taken in yet stay below what it says meanwhile.
            ahead = next((i for i, m in enumerate(run["thread"]) if m.get("waiting")), len(run["thread"]))
            run["thread"].insert(len(run["thread"]) if waiting else ahead, said)
            del run["thread"][:-THREAD_LIMIT]

    def typed(self, run: dict, text: str) -> None:
        """A reply typed into the run's pane from the dashboard. The agent reports it only once it
        takes it in, which can be minutes if it is working, so it is shown straight away."""
        # A slash command is never reported back as a message, so it does not wait for one.
        self._say(run, "you", text, waiting=not text.lstrip().startswith("/"))
        run["updated"] = time.time()

    def _alert(self, run: dict, kind: str, delay: float = 0) -> None:
        run["alert"] = {"kind": kind, "at": time.time() + delay}

    def begin_turn(self, run: dict, prompt: str) -> None:
        # Claude Code also sends its own messages (wrapped in tags) as prompts, such
        # as "an agent has finished". Those carry on the same piece of work.
        from_you = not prompt.lstrip().startswith("<")
        carries_on = run["agents_left"] and not from_you
        started = run["turn_started"] if carries_on else time.time()
        if not carries_on:
            if run["tasks"] and all(t["status"] == "completed" for t in run["tasks"].values()):
                run["tasks"] = {}
            run["agents"] = {i: a for i, a in run["agents"].items() if a["status"] == "running"}
        if prompt and from_you:
            run["title"] = run["title"] or one_line(prompt)
            run["steps"] = []
            # What the dashboard typed is in the chat already. The agent may take several in as one.
            flat = " ".join(prompt.split())
            for said in [m for m in run["thread"] if m.get("waiting")]:
                if " ".join(said["text"].split()) in flat:
                    run["thread"].remove(said)
                else:
                    del said["waiting"]  # it was not taken in as typed; leave it as sent
            self._say(run, "you", prompt)
        run.update(turn_started=started, turn_ended=None, request=None,
                   alert=None, quiet=False, open=True, tool_seen=False,
                   question="", wrapped_up=False, agents_left=False)
        self._set(run, "running", "Thinking")

    def ask(self, run: dict, request: dict) -> None:
        """Show that Claude is blocked on you, and alert if you don't react."""
        run["request"] = request
        self._set(run, "needs_you", request["summary"])
        kind = "question" if request["tool"] in QUESTION_TOOLS else "permission"
        self._alert(run, kind, self.cfg["needs_you_delay_seconds"])

    def answered(self, run: dict) -> None:
        run.update(request=None, alert=None, updated=time.time())
        self._set(run, "running", "Working")

    def fail(self, run: dict, reason: str) -> None:
        self._stop_agents(run)
        run["request"] = None
        self._set(run, "failed", reason)
        self._alert(run, "failed")

    # ---- hook events ------------------------------------------------------
    def event(self, e: dict, host: str, tmux: dict | None = None,
              agent: str = "claude", pid: int | None = None) -> None:
        run_id, name = e.get("session_id"), e.get("hook_event_name")
        if not run_id or not name:
            return
        # A closed run that was dismissed should not come back as an empty row.
        if name == "SessionEnd" and run_id not in self.runs:
            return
        run = self.get(run_id, host, e.get("cwd") or "", agent)
        run["tmux"] = tmux or run["tmux"]
        if name in ("SessionStart", "UserPromptSubmit") and run["tmux"]:
            self.takes_the_pane(run)
        run["window"] = (e.get("context_window") or {}).get("context_window_size") or run["window"]
        if run["agent"] == "codex" and pid and name != "SessionEnd":
            run["pid"] = pid  # Codex keeps no list of open sessions, so its hook says who it is
        from_subagent = bool(e.get("agent_id"))
        handler = getattr(self, "_on_" + name.lower(), None)
        if not handler:
            return
        run["updated"] = time.time()
        run["quiet"] = False
        if from_subagent:
            self._agent_event(run, e, name)
            # Background agents can keep going after the main turn has ended.
            if run["status"] not in ("running", "needs_you"):
                return
        handler(run, e)

    def takes_the_pane(self, run: dict) -> None:
        """A pane holds one session. An earlier one there that has stopped is the same work, older."""
        pane = run["tmux"].get("pane_id")
        for other in list(self.runs.values()):
            if (other is not run and pane and other["host"] == run["host"]
                    and (other["tmux"] or {}).get("pane_id") == pane
                    and other["status"] not in ("running", "needs_you")):
                run["label"] = run["label"] or other["label"]  # your name stays with the pane
                for note in self.notes:                         # and so do your notes
                    if note["run"] == other["id"]:
                        note["run"] = run["id"]
                del self.runs[other["id"]]

    def _on_sessionstart(self, run, e):
        run["open"] = True

    def _on_userpromptsubmit(self, run, e):
        # A reply sent from the dashboard has already begun its turn.
        if run["managed"] and run["status"] == "running" and not run["tool_seen"]:
            return
        self.begin_turn(run, e.get("prompt") or "")

    def _on_pretooluse(self, run, e):
        run["tool_seen"] = True
        tool, args = e.get("tool_name") or "", e.get("tool_input") or {}
        if run["request"] and run["request"].get("passive"):
            self.answered(run)  # it has moved on, so the prompt was answered in the terminal
        if tool in ("Agent", "Task"):
            # The agent's own events carry an id but not this name.
            run["agent_names"].append([args.get("subagent_type") or "general-purpose",
                                       one_line(args.get("description"), 80)])
        if e.get("agent_id") and tool not in QUESTION_TOOLS:
            return  # shown on the agent's own line instead
        if tool not in QUIET_TOOLS and tool not in QUESTION_TOOLS and len(run["steps"]) < STEP_LIMIT:
            run["steps"].append([KINDS.get(tool, "tool"), one_line(describe(tool, args), 140)])
        if run["managed"]:
            if not run["request"]:
                self._set(run, "running", describe(tool, args))
        elif tool in QUESTION_TOOLS:
            self.ask(run, {"id": None, "tool": tool, "summary": QUESTION_TOOLS[tool],
                           "detail": "", "questions": None})
        elif not run["request"]:
            self._set(run, "running", describe(tool, args))

    def _on_posttooluse(self, run, e):
        tool, args = e.get("tool_name") or "", e.get("tool_input") or {}
        request = run["request"]
        # Requests with an id are cleared by approvals.py.
        if request and not request["id"] and request["tool"] == tool:
            self.answered(run)
        if tool == "Bash":
            jobs.started(run, args, e.get("tool_response"))
        if tool.endswith("__wrap_up"):
            # The Claude app has Claude state its closing question, if any, here.
            run["wrapped_up"], run["question"] = True, one_line(args.get("ask"), 300)
        if tool in ("Agent", "Task") and isinstance(e.get("tool_response"), dict):
            agent = run["agents"].get(e["tool_response"].get("agentId"))
            if agent and args.get("description"):
                agent["name"] = one_line(args["description"], 80)
        owner = run["agents"].get(e.get("agent_id"), run)
        if tool == "TaskUpdate" and str(args.get("taskId")) not in owner["tasks"]:
            owner = run  # an agent ticking off a task on the main list
        self._track_tasks(owner, tool, args, e.get("tool_response"))

    _on_posttoolusefailure = _on_posttooluse

    def _on_permissionrequest(self, run, e):
        """Codex only. Claude's prompts come through approvals.py, which can answer them."""
        tool, args = e.get("tool_name") or "", e.get("tool_input") or {}
        if run["agent"] != "codex":
            return
        self.ask(run, {"id": None, "tool": tool, "summary": describe(tool, args), "passive": True,
                       "detail": detail(tool, args), "questions": None})

    def handle_interrupt(self, run):
        """You stopped the run from the dashboard."""
        self._on_interrupt(run, {})

    def _on_interrupt(self, run, e):
        if run["status"] in ("running", "needs_you"):
            self._stop_agents(run)
            run["request"], run["alert"] = None, None
            self._set(run, "done", "Interrupted")

    def _track_tasks(self, owner, tool, args, response):
        tasks = owner["tasks"]
        if tool == "update_plan":  # Codex
            owner["tasks"] = {str(i): {"subject": t.get("step", ""), "status": t.get("status")}
                              for i, t in enumerate(args.get("plan") or []) if isinstance(t, dict)}
        elif tool == "TodoWrite":
            owner["tasks"] = {str(i): {"subject": t.get("content", ""), "status": t.get("status")}
                            for i, t in enumerate(args.get("todos") or [])}
        elif tool == "TaskCreate" and isinstance(response, dict):
            task = response.get("task") or {}
            if task.get("id"):
                tasks[str(task["id"])] = {"subject": task.get("subject", ""), "status": "pending"}
        elif tool == "TaskUpdate":
            task_id, status = str(args.get("taskId")), args.get("status")
            if status == "deleted":
                tasks.pop(task_id, None)
            elif task_id in tasks:
                tasks[task_id]["status"] = status or tasks[task_id]["status"]
                tasks[task_id]["subject"] = args.get("subject") or tasks[task_id]["subject"]

    # ---- agents working inside a run ----------------------------------------
    def _agent_event(self, run, e, name) -> None:
        agents, now = run["agents"], time.time()
        agent = agents.get(e["agent_id"])
        if not agent:
            kind = e.get("agent_type") or "agent"
            # Agents start in the order they were asked for.
            named = next((n for n in run["agent_names"] if n[0] == kind), None)
            if named:
                run["agent_names"].remove(named)
            agent = agents[e["agent_id"]] = {
                "name": (named and named[1]) or kind, "type": kind, "status": "running",
                "activity": "Starting", "steps": 0, "tasks": {}, "started": now, "ended": None}
            finished = [i for i, a in agents.items() if a["status"] != "running"]
            for old in finished[:max(0, len(agents) - AGENT_LIMIT)]:
                del agents[old]
        if name == "SubagentStop":
            agent.update(status="done", activity="Finished", ended=now)
        elif name == "PreToolUse":
            # Also covers an agent that is sent back to work after finishing.
            agent.update(status="running", ended=None, steps=agent["steps"] + 1,
                         activity=describe(e.get("tool_name") or "", e.get("tool_input") or {}))
        working = self.agents_working(run)
        if run["status"] == "running" and re.match(
                r"Starting agent|Waiting for \d|\d+ agents? working", run["activity"]):
            run["activity"] = (f"{working} agent{'s' if working > 1 else ''} working"
                               if working else "Reading what the agents found")

    _on_subagentstart = _on_subagentstop = lambda self, run, e: None

    @staticmethod
    def agents_working(run) -> int:
        return sum(a["status"] == "running" for a in run["agents"].values())

    @staticmethod
    def _stop_agents(run) -> None:
        for agent in run["agents"].values():
            if agent["status"] == "running":
                agent.update(status="stopped", activity="Stopped", ended=time.time())

    def _on_notification(self, run, e):
        # Covers prompts that have no hook of their own, such as MCP questions.
        kinds = ("elicitation_dialog", "elicitation_url_dialog")
        if e.get("notification_type") in kinds and not run["request"]:
            self.ask(run, {"id": None, "tool": "", "summary": "Needs your input",
                           "detail": "", "questions": None})

    def _on_stop(self, run, e):
        self._say(run, "claude", e.get("last_assistant_message"))
        run["request"], run["alert"] = None, None
        if not run["wrapped_up"]:
            run["question"] = one_line(questions.find(e.get("last_assistant_message")), 300)
        jobs = len(e.get("background_tasks") or [])
        enough = self.cfg["finished_alert_min_seconds"]
        agents = self.agents_working(run)
        if run["question"]:
            self._set(run, "waiting", "Waiting for your decision")
        elif agents:
            # Claude carries on by itself once they report back.
            run["agents_left"] = True
            self._set(run, "running", f"Waiting for {agents} agent{'s' if agents > 1 else ''}")
            return
        else:
            self._set(run, "done", f"Finished, {jobs} background job(s) still going"
                      if jobs else "Finished")
        took = run["turn_ended"] - run["turn_started"]
        if run["question"]:
            # After a quick turn you are probably still there, so wait a little.
            self._alert(run, "decision", max(0, enough - took))
        elif took >= enough:
            self._alert(run, "finished")

    def mark_done(self, run: dict) -> None:
        """You have seen the question and don't need to answer it."""
        run["question"], run["alert"] = "", None
        self._set(run, "done", "Finished")

    def _on_stopfailure(self, run, e):
        self.fail(run, "Stopped: " + one_line(e.get("error") or "unknown error"))

    def _on_sessionend(self, run, e):
        run["open"], run["pid"] = False, None
        self._stop_agents(run)
        if run["status"] in ("running", "needs_you") and not run["managed"]:
            run["request"], run["alert"] = None, None
            self._set(run, "done", "Closed before finishing")
        # "other" is how runs started without a terminal always end.
        elif run["status"] == "waiting" and e.get("reason") != "other":
            self.mark_done(run)

    # ---- regular checks ---------------------------------------------------
    def tick(self, live: dict[str, dict], here: str) -> list[tuple[dict, str]]:
        """Spot crashed and quiet runs. Returns the alerts that are now due."""
        now, due = time.time(), []
        for run in list(self.runs.values()):
            # A week without activity clears a run that is not working, even if its session is
            # still open: its next prompt lists it again. The longer limit clears working runs
            # on other machines that vanished silently.
            working = run["status"] in ("running", "needs_you")
            if now - run["updated"] > KEEP_SECONDS * (8 if working else 1):
                del self.runs[run["id"]]
                continue
            if run["host"] == here and not run["managed"]:
                if run["id"] in live:
                    run["pid"] = live[run["id"]]["pid"]
                    # Pressing Esc in the terminal ends a turn without any event.
                    if (run["status"] == "running" and live[run["id"]]["status"] == "idle"
                            and not run["agents_left"] and now - run["updated"] > 5):
                        self._stop_agents(run)
                        self._set(run, "done", "Interrupted")
                elif run["pid"]:  # it was alive, and left without saying goodbye
                    run["pid"], run["open"] = None, False
                    if run["status"] in ("running", "needs_you"):
                        self.fail(run, "Stopped unexpectedly")
            if (run["agents_left"] and run["status"] == "running"
                    and not self.agents_working(run) and now - run["updated"] > 30):
                run["agents_left"] = False  # the agents finished and Claude had no more to do
                self._set(run, "done", "Finished")
                self._alert(run, "finished")
            if (run["status"] == "running" and not run["quiet"]
                    and now - run["updated"] > self.cfg["quiet_minutes"] * 60):
                run["quiet"] = True
                self._alert(run, "quiet")
            if run["alert"] and run["alert"]["at"] <= time.time():
                if mute_key(run) not in self.muted:
                    due.append((run, run["alert"]["kind"]))
                run["alert"] = None
        return due

    def notes_view(self) -> list[dict]:
        """Newest first. A note whose run is no longer listed is kept, for all runs."""
        return sorted(({**note, "run": note["run"] if note["run"] in self.runs else ""} for note in self.notes),
                      key=lambda note: -note["at"])

    def view(self) -> list[dict]:
        """What the page is sent. Runs without a prompt yet are left out."""
        shown = [{**r, "name": names.of(r), "mute_key": mute_key(r), "muted": mute_key(r) in self.muted}
                 for r in self.runs.values() if r["title"]]
        return sorted(shown, key=lambda r: -r["updated"])
