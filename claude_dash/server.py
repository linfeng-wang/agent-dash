"""The dashboard's web server."""
import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web

from . import config, folders, jobs, models, names, phones, pods, push, tmux, usage
from .approvals import Approvals, Refused
from .runner import Runner
from .runs import QUESTION_TOOLS, Runs

NOTE_LIMIT = 20_000   # characters in one note
NOTES_KEPT = 500
GRACE = 8        # seconds a permission request waits before it is shown, for a run outside tmux
PANE_GRACE = 20  # the same for a run in tmux, where the prompt on screen shows it sooner

STATIC = Path(__file__).parent / "static"


def built() -> int:
    """When the page's files last changed, so an open page can tell that it is out of date."""
    return max((int(path.stat().st_mtime) for path in STATIC.glob("*.*")), default=0)
# Only for ./dash on this machine, so a lost phone can't let another one in.
OWNER_ONLY = {"/api/phones/code", "/api/phones/off", "/api/new-key"}
PUBLIC = {"/", "/window", "/sw.js", "/manifest.json", "/api/login"}
log = logging.getLogger("claude-dash")


def live_sessions() -> dict[str, dict]:
    """Claude Code sessions open on this machine: {session id: {pid, status, name, pane, background}}."""
    found, jobs, shown_in = {}, {}, {}
    for path in (config.CLAUDE_HOME / "sessions").glob("*.json"):
        try:
            data = json.loads(path.read_text())
            os.kill(data["pid"], 0)
            # A "derived" name is only a placeholder, made from the folder.
            name = data.get("name") if data.get("nameSource") != "derived" else ""
            found[data["sessionId"]] = {"pid": data["pid"], "status": data.get("status"), "name": name or "",
                                        "pane": data.get("tmux"), "background": data.get("kind") == "bg"}
            if data.get("jobId"):
                jobs[data["jobId"]] = data["sessionId"]
            if data.get("parkedJobId"):
                shown_in[data["parkedJobId"]] = data.get("tmux")
        except (OSError, ValueError, KeyError, TypeError):
            continue  # finished, or a format we don't know
    # A background session isn't in tmux itself, but the Claude that shows it may be.
    for job, session in jobs.items():
        found[session]["pane"] = shown_in.get(job)
    return found


class Dashboard:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.runs = Runs(cfg)
        self.devices: list[dict] = []
        self.pages: set[asyncio.Event] = set()
        self.phones = phones.Phones()
        self.windows: set[asyncio.Queue] = set()  # Mac pop-out windows
        self.wanted: dict | None = None  # the run last clicked in one
        self.opened = asyncio.Event()
        self.approvals = Approvals(self.runs, self.changed)
        self.runner = Runner(self.runs, self.approvals, cfg["host_name"], self.changed)
        self.tabs = names.Tabs()
        self.jobs_checked = 0.0
        self.pods = pods.Pods()
        self.usage = usage.Usage()
        self.unsaved = False
        self.closing = False
        if config.STATE.exists():
            saved = json.loads(config.STATE.read_text())
            self.devices = saved["devices"]
            self.phones.list = saved.get("phones", [])
            self.runs.muted = set(saved["muted"])
            self.runs.notes = saved.get("notes", [])
            self.runs.restore(saved["runs"])

    def changed(self) -> None:
        self.unsaved = True
        for page in self.pages:
            page.set()

    def save(self) -> None:
        if self.unsaved:
            self.unsaved = False
            config.write_private(config.STATE, json.dumps(
                {"runs": self.runs.dump(), "devices": self.devices, "phones": self.phones.list,
                 "muted": sorted(self.runs.muted), "notes": self.runs.notes}))

    async def watch(self) -> None:
        """Every two seconds: look for trouble, send alerts, save."""
        while True:
            try:
                before = json.dumps([self.runs.view(), self.usage.view()])
                live = self.live()
                await asyncio.to_thread(self.name_tabs, live)
                await asyncio.to_thread(self.usage.refresh, [
                    r for r in self.runs.runs.values() if r["host"] == self.cfg["host_name"]])
                if time.time() - self.jobs_checked > 6:  # often enough for work that takes hours
                    self.jobs_checked = time.time()
                    for run, job in await asyncio.to_thread(jobs.refresh, [
                            r for r in self.runs.runs.values() if r["host"] == self.cfg["host_name"]]):
                        if job["ended"] - job["started"] >= pods.SHORT and not run["hidden"]:
                            await self.alert(push.work_message(
                                "Background", job["what"] or job["command"].split("\n")[0][:60], False,
                                job["ended"] - job["started"], run["id"], job["id"]))
                await self.follow_panes(live)
                await self.place_codex(live)
                await self.drop_closed_panes()
                await self.drop_passed_requests()
                due = self.runs.tick(live, self.cfg["host_name"])
                if json.dumps([self.runs.view(), self.usage.view()]) != before:
                    self.changed()
                for run, kind in due:
                    await self.alert(push.message(run, kind))
                self.save()
            except Exception:
                log.exception("check failed")
            await asyncio.sleep(2)

    async def watch_pods(self) -> None:
        """Kubernetes is asked apart from the rest, as it can be slow to answer."""
        while True:
            try:
                before = json.dumps(self.pods.jobs)
                for job in await asyncio.to_thread(self.pods.refresh, self.cfg.get("kubernetes") or []):
                    if job["state"] == "failed" or job["ended"] - job["started"] >= pods.SHORT:
                        await self.alert(push.work_message("K8s job", job["name"], job["state"] == "failed",
                                                           job["ended"] - job["started"], "", job["id"]))
                if json.dumps(self.pods.jobs) != before:
                    self.changed()
            except Exception:
                log.exception("kubernetes check failed")
            await asyncio.sleep(20)

    def live(self) -> dict[str, dict]:
        """Every Claude Code and Codex session open on this machine."""
        found = live_sessions()
        for run in self.runs.runs.values():
            if run["agent"] == "codex" and run["host"] == self.cfg["host_name"] and run["pid"]:
                try:
                    os.kill(run["pid"], 0)
                except OSError:
                    continue  # that Codex has closed
                found[run["id"]] = {"pid": run["pid"], "status": None, "name": "",
                                    "pane": None, "background": False}
        return found

    def name_tabs(self, live: dict[str, dict]) -> None:
        for run in list(self.runs.runs.values()):
            if run["host"] == self.cfg["host_name"]:
                title = (self.tabs.codex(run["id"]) if run["agent"] == "codex" else
                         self.tabs.title(run["id"], live.get(run["id"], {}).get("name", "")))
                run["tab"] = title or run["tab"]

    async def drop_closed_panes(self) -> None:
        """A run in tmux is listed only while its pane exists. Closing the pane or its window removes it."""
        here = [r for r in self.runs.runs.values() if r["tmux"] and r["host"] == self.cfg["host_name"]
                and not r["managed"] and r["id"] not in self.runner.jobs]
        there: dict[str, set[str] | None] = {}
        for run in here:
            socket = run["tmux"]["socket"]
            if socket not in there:
                there[socket] = await tmux.pane_ids(socket)
            # A tmux server that does not answer may be restarting, so only a clear answer counts.
            if there[socket] is not None and run["tmux"]["pane_id"] not in there[socket]:
                del self.runs.runs[run["id"]]

    async def drop_passed_requests(self) -> None:
        """Codex announces a permission request, then often runs the command without asking.

        It says nothing more until the command ends, so look at its pane: a command in
        progress means nobody is waiting for you.
        """
        for run in self.runs.runs.values():
            request = run["request"]
            if (run["agent"] == "codex" and request and request.get("passive") and run["tmux"]
                    and run["host"] == self.cfg["host_name"] and await tmux.shows_working(run["tmux"])):
                self.runs.answered(run)
                run["activity"] = request["summary"]

    async def follow_panes(self, live: dict[str, dict]) -> None:
        """Keep each run's place in tmux right as windows are moved, closed or renamed."""
        here = [r for r in self.runs.runs.values()
                if r["host"] == self.cfg["host_name"] and r["id"] in live and not r["managed"]]
        servers: dict[str, dict] = {}
        for run in here:
            session = live[run["id"]]
            if session["background"] and not session["pane"]:
                run["tmux"] = None  # no pane shows it any more
                continue
            # Claude writes "session:@window.%pane".
            pane_id = "%" + session["pane"].rpartition("%")[2] if session["pane"] else (run["tmux"] or {}).get("pane_id")
            if not pane_id:
                continue
            socket = (run["tmux"] or {}).get("socket", "")  # "" is the usual tmux server
            if socket not in servers:
                servers[socket] = await tmux.panes(socket)
            run["tmux"] = servers[socket].get(pane_id) or run["tmux"]

    async def alert(self, body: dict) -> None:
        sent_to = list(self.devices)
        kept = await push.send_all(self.cfg, sent_to, body)
        gone = [d for d in sent_to if d not in kept]
        if gone:
            self.devices = [d for d in self.devices if d not in gone]
            self.changed()

    # ---- who is allowed in -------------------------------------------------
    def _is(self, given: str | None, name: str) -> bool:
        return hmac.compare_digest((given or "").encode(), self.cfg[name].encode())

    def _who(self, request) -> str | None:
        """"owner", a phone's id, or None for someone who hasn't signed in."""
        given = [request.headers.get("Authorization", "").removeprefix("Bearer "), *request.cookies.values()]
        if any(self._is(secret, "token") for secret in given):
            return "owner"
        return next((p["id"] for p in map(self.phones.find, given) if p), None)

    @web.middleware
    async def guard(self, request: web.Request, handler):
        bearer = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if request.path in ("/api/event", "/api/ask"):
            allowed = self._is(bearer, "report_token")
        elif request.path in PUBLIC or request.path.startswith("/static/"):
            allowed = True
        elif request.path in OWNER_ONLY:
            allowed = self._is(bearer, "token")
        else:
            allowed = self._who(request) is not None
        if not allowed:
            return web.json_response({"error": "Please sign in"}, status=401)
        # Stop other websites from sending commands with your cookie.
        origin = request.headers.get("Origin")
        if request.method != "GET" and origin and urlsplit(origin).netloc != request.host:
            return web.json_response({"error": "Wrong origin"}, status=403)
        try:
            response = await handler(request)
        except Refused as error:
            return web.json_response({"error": str(error)}, status=409)
        except (KeyError, TypeError, AttributeError, json.JSONDecodeError):
            log.exception("bad request to %s", request.path)
            return web.json_response({"error": "Bad request"}, status=400)
        if not response.prepared:
            response.headers["Content-Security-Policy"] = (
                # Diagrams carry their own styles, so styles may be inline. Scripts may not.
                "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'")
            response.headers["Cache-Control"] = "no-cache"
        return response

    # ---- pages and API -----------------------------------------------------
    async def login(self, request):
        data = await request.json()
        secret = self.cfg["token"] if self._is(data["token"], "token") else (
            self.phones.sign_in(data["token"], request.headers.get("User-Agent", "")))
        if not secret:
            await asyncio.sleep(1)
            return web.json_response({"error": "That key or code is not right, or has run out"}, status=401)
        self.changed()
        response = web.json_response({"ok": True})
        https = request.headers.get("X-Forwarded-Proto", request.scheme) == "https"
        # Browsers share cookies between ports, so a Mac and a VM dashboard that are
        # both opened on localhost need different names.
        name = "claude_dash_" + hashlib.sha256(self.cfg["token"].encode()).hexdigest()[:8]
        response.set_cookie(name, secret, max_age=365 * 24 * 3600,
                            httponly=True, samesite="Strict", secure=https)
        return response

    async def event(self, request):
        self._record(request, await request.json())
        self.changed()
        return web.Response(status=204)

    def _record(self, request, event: dict) -> None:
        # Header bytes that aren't plain text arrive as surrogates; undo that.
        where, title = (request.headers.get(name, "").encode(errors="surrogateescape").decode(errors="replace")
                        for name in ("X-Dash-Tmux", "X-Dash-Title"))
        agent = "codex" if request.headers.get("X-Dash-Agent") == "codex" else "claude"
        pid = request.headers.get("X-Dash-Pid", "")
        pane = tmux.parse(where, request.headers.get("X-Dash-Socket", ""), title)
        if agent == "codex" and pane and self.shows_another_codex(pane, event.get("session_id", "")):
            pane = None
        self.runs.event(event, request.headers.get("X-Dash-Host", ""), pane,
                        agent, int(pid) if pid.isdigit() else None)

    def shows_another_codex(self, pane: dict, session: str) -> bool:
        """Codex runs the hooks of all its sessions from one shared helper, so each reports the pane
        of the first. The pane's title names the session it really shows."""
        mine = self.tabs.codex(session)
        shown = tmux.thread_shown(pane["title"])
        return bool(shown) and shown != mine and shown in self.tabs.codex_names.values()

    async def place_codex(self, live: dict[str, dict]) -> None:
        """Put each open Codex session on the pane whose title names it, and off a pane that names another."""
        runs = sorted((r for r in self.runs.runs.values() if r["agent"] == "codex" and r["id"] in live
                       and r["host"] == self.cfg["host_name"] and not r["managed"]),
                      key=lambda r: -r["updated"])
        if not runs:
            return
        sockets = {(r["tmux"] or {}).get("socket", "") for r in self.runs.runs.values()
                   if r["host"] == self.cfg["host_name"]} | {""}
        panes = [pane for socket in sorted(sockets) for pane in (await tmux.panes(socket)).values()]
        shown: dict[tuple, dict] = {}  # pane -> the run it shows; the latest run wins a shared name
        for run in runs:
            now = (run["tmux"] or {}).get("pane_id")
            named = [p for p in panes if run["tab"] and tmux.thread_shown(p["title"]) == run["tab"]
                     and (p["socket"], p["pane_id"]) not in shown]
            if named:
                pane = next((p for p in named if p["pane_id"] == now), named[0])
                shown[pane["socket"], pane["pane_id"]] = run
                if pane["pane_id"] != now:
                    run["tmux"] = pane
                    self.runs.takes_the_pane(run)
                run["tmux"] = pane
        titled = {(p["socket"], p["pane_id"]): p for p in panes}
        for run in runs:
            pane = run["tmux"] and (run["tmux"]["socket"], run["tmux"]["pane_id"])
            if pane and (shown.get(pane, run) is not run
                         or pane in titled and self.shows_another_codex(titled[pane], run["id"])):
                run["tmux"] = None  # that pane shows another session

    async def ask(self, request):
        """A permission prompt from any run. Holds the hook until you answer."""
        event = await request.json()
        run = self.runs.get(event["session_id"], request.headers.get("X-Dash-Host", ""),
                            event.get("cwd") or "")
        if run["managed"]:  # runner.py is already asking you
            return web.Response(status=204)
        self._record(request, event)
        if not await self.really_asks(request, run, event["tool_name"]):
            return web.Response(status=204)
        args = event.get("tool_input") or {}
        waiting = asyncio.create_task(self.approvals.ask(run, event["tool_name"], args))
        try:
            while not waiting.done():
                await asyncio.wait({waiting}, timeout=1)
                # The hook goes away once the prompt is answered in the terminal.
                if request.transport is None or request.transport.is_closing():
                    return web.Response(status=204)
        finally:
            waiting.cancel()  # does nothing if you have answered
        reply = waiting.result()
        decision = {"behavior": "allow" if reply["allow"] else "deny"}
        if not reply["allow"]:
            decision["message"] = reply["message"]
        elif reply.get("answers"):
            decision["updatedInput"] = {**args, "answers": reply["answers"]}
        return web.json_response({"hookSpecificOutput": {
            "hookEventName": "PermissionRequest", "decision": decision}})

    async def really_asks(self, request, run: dict, tool: str) -> bool:
        """In auto mode Claude reports a permission request while it decides by itself, then mostly
        just runs the command. So a request is shown only once the terminal shows the prompt, or
        once the hook has waited longer than that decision takes."""
        if tool in QUESTION_TOOLS:
            return True  # a question or a plan is always for you
        pane = run["tmux"] if run["host"] == self.cfg["host_name"] else None
        for _ in range(PANE_GRACE if pane else GRACE):
            if request.transport is None or request.transport.is_closing():
                return False  # Claude went ahead without asking
            if pane and await tmux.shows_prompt(pane):
                return True
            await asyncio.sleep(1)
        return not (request.transport is None or request.transport.is_closing())

    async def stream(self, request):
        """Keeps an open page up to date."""
        response = web.StreamResponse(headers={
            "Content-Type": "text/event-stream", "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no"})
        await response.prepare(request)
        page = asyncio.Event()
        page.set()
        me = self._who(request)
        for phone in self.phones.list:
            if phone["id"] == me:
                phone["seen"] = time.time()
        self.pages.add(page)
        try:
            while not self.closing:
                try:
                    await asyncio.wait_for(page.wait(), 20)
                    page.clear()
                    if not self._who(request):
                        break  # signed out since this page was opened
                    data = {"here": self.cfg["host_name"],
                            "name": self.cfg.get("label") or self.cfg["host_name"], "runs": self.runs.view(), "notes": self.runs.notes_view(),
                            "muted": sorted(self.runs.muted), "models": models.offered(self.cfg), "usage": self.usage.view(),
                            "pods": self.pods.view(list(self.runs.runs.values())),
                            "build": built(), "window": bool(self.windows), "wanted": self.wanted, "me": me,
                            "phones": [{k: p[k] for k in ("id", "name", "seen")} for p in self.phones.list]}
                    await response.write(f"data: {json.dumps(data)}\n\n".encode())
                    await asyncio.sleep(0.2)  # group bursts of changes
                except asyncio.TimeoutError:
                    await response.write(b": still here\n\n")
        except ConnectionError:
            pass
        finally:
            self.pages.discard(page)
        return response

    async def window(self, request):
        """Tells the Mac window when you arrive at and leave the dashboard page."""
        # macOS holds back small pieces of other content types.
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"})
        await response.prepare(request)
        events = asyncio.Queue()
        self.windows.add(events)
        self.changed()
        try:
            await response.write(b"\n")
            while not self.closing:
                try:
                    event = await asyncio.wait_for(events.get(), 20)
                except asyncio.TimeoutError:
                    event = ""  # shows the window we are still here
                if event is None:
                    break  # its key was replaced
                await response.write(f"{event}\n".encode())
        except ConnectionError:
            pass
        finally:
            self.windows.discard(events)
            self.changed()
        return response

    async def page(self, request):
        event = (await request.json())["event"]
        if event == "opened":
            self.opened.set()
        elif event in ("here", "left", "show"):
            for events in self.windows:
                events.put_nowait(event)
        else:
            raise Refused("Unknown event")
        return web.json_response({"ok": True})

    async def show(self, request):
        """Shows a run on a dashboard page you can already see, if there is one."""
        run = self._run(request)
        self.opened.clear()
        self.wanted = {"run": run["id"], "n": (self.wanted or {"n": 0})["n"] + 1}
        self.changed()
        try:
            await asyncio.wait_for(self.opened.wait(), 0.8)
        except asyncio.TimeoutError:
            return web.json_response({"shown": False})
        return web.json_response({"shown": True})

    def _run(self, request) -> dict:
        run = self.runs.runs.get(request.match_info["id"])
        if not run:
            raise Refused("That run is no longer listed")
        return run

    def _folder(self, request) -> dict:
        job = next((j for j in self.pods.jobs if j["id"] == request.query.get("job")), None)
        if not job:
            raise Refused("That job is no longer listed")
        if not job["folder"]:
            raise Refused("No run folder is set for this job's cluster")
        return job

    async def job_folder(self, request):
        """Where a job's run keeps its things, the notes there, and the end of its log."""
        job = self._folder(request)
        found = await asyncio.to_thread(folders.listing, job["folder"])
        if found is None:
            raise Refused(f"Its run folder is not on this machine: {job['folder']}")
        return web.json_response({"folder": job["folder"], "tail": job["tail"], **found})

    async def job_note(self, request):
        job = self._folder(request)
        text = await asyncio.to_thread(folders.text, job["folder"], request.query.get("path", ""))
        if text is None:
            raise Refused("That file cannot be shown")
        return web.json_response({"text": text})

    async def start(self, request):
        data = await request.json()
        prompt = data["prompt"].strip()
        if not prompt:
            raise Refused("Type what you want it to do")
        agent = "codex" if data.get("agent") == "codex" else "claude"
        choice = models.chosen(data, agent, self.cfg)
        started = await self.runner.start(data["cwd"].strip() or "~", prompt, choice, agent)
        return web.json_response({"id": started})

    async def reply(self, request):
        run, data = self._run(request), await request.json()
        prompt = data["prompt"].strip()
        if not prompt:
            raise Refused("Type a reply first")
        pid = self.live().get(run["id"], {}).get("pid")
        choice = models.chosen(data, run["agent"], self.cfg)
        return web.json_response({"id": await self.runner.reply(run, prompt, pid, choice)})

    async def answer(self, request):
        run, data = self._run(request), await request.json()
        self.approvals.answer(run, data["request"], {
            "allow": data["allow"] is True, "answers": data.get("answers"),
            "message": data.get("message") or "The user denied this from the dashboard."})
        return web.json_response({"ok": True})

    async def mute(self, request):
        data = await request.json()
        (self.runs.muted.add if data["muted"] else self.runs.muted.discard)(str(data["key"]))
        self.changed()
        return web.json_response({"ok": True})

    async def rename(self, request):
        """What this dashboard calls its own machine. Empty goes back to the computer's name."""
        self.cfg["label"] = " ".join((await request.json())["name"].split())[:40]
        config.save(self.cfg)
        self.changed()
        return web.json_response({"ok": True})

    async def stop(self, request):
        run = self._run(request)
        await self.runner.stop(run, self.live().get(run["id"], {}).get("pid"))
        return web.json_response({"ok": True})

    async def dismiss(self, request):
        run = self._run(request)
        if run["id"] in self.runner.jobs:
            raise Refused("Stop this run before removing it")
        del self.runs.runs[run["id"]]
        self.changed()
        return web.json_response({"ok": True})

    async def seen(self, request):
        """You have opened the run, so its finished mark goes."""
        self._run(request)["unread"] = False
        self.changed()
        return web.json_response({"ok": True})

    async def label(self, request):
        """A name of your own for a run. Empty goes back to the name the dashboard works out."""
        self._run(request)["label"] = " ".join(str((await request.json())["label"]).split())[:60]
        self.changed()
        return web.json_response({"ok": True})

    async def note(self, request):
        """Keep a note or a command for later. Nothing is ever sent from here by itself."""
        data = await request.json()
        text = str(data.get("text") or "").strip()[:NOTE_LIMIT]
        if not text:
            raise Refused("Type a note first")
        run = str(data.get("run") or "")
        self.runs.notes.append({"id": secrets.token_hex(6), "run": run if run in self.runs.runs else "",
                                "text": text, "at": time.time()})
        del self.runs.notes[:-NOTES_KEPT]
        self.changed()
        return web.json_response({"ok": True})

    async def note_remove(self, request):
        self.runs.notes = [n for n in self.runs.notes if n["id"] != request.match_info["id"]]
        self.changed()
        return web.json_response({"ok": True})

    async def hide(self, request):
        self._run(request)["hidden"] = (await request.json())["hidden"] is True
        self.changed()
        return web.json_response({"ok": True})

    async def done(self, request):
        run = self._run(request)
        if run["status"] == "waiting":
            self.runs.mark_done(run)
            self.changed()
        return web.json_response({"ok": True})

    async def push_key(self, _request):
        return web.json_response({"key": self.cfg["push_public_key"]})

    async def subscribe(self, request):
        device = await request.json()
        device = {"endpoint": device["endpoint"], "keys": {
            "p256dh": device["keys"]["p256dh"], "auth": device["keys"]["auth"]},
            "by": self._who(request)}
        self.devices = [d for d in self.devices if d["endpoint"] != device["endpoint"]]
        self.devices.append(device)
        self.changed()
        problem = await asyncio.to_thread(push.send, self.cfg, device, {
            "title": "Agent Dash", "body": push.MESSAGES["test"], "run": ""})
        return web.json_response({"ok": True, "problem": problem})

    async def unsubscribe(self, request):
        endpoint = (await request.json())["endpoint"]
        self.devices = [d for d in self.devices if d["endpoint"] != endpoint]
        self.changed()
        return web.json_response({"ok": True})

    # ---- phones ------------------------------------------------------------
    async def phone_code(self, _request):
        return web.json_response({"code": self.phones.new_code()})

    async def phone_remove(self, request):
        phone = request.match_info["id"]
        self.phones.remove(phone)
        self.devices = [d for d in self.devices if d.get("by") != phone]  # and no more alerts
        self.changed()
        self.save()
        return web.json_response({"ok": True})

    async def phones_off(self, _request):
        ids = {p["id"] for p in self.phones.list}
        self.phones.list, self.phones.code = [], None
        self.devices = [d for d in self.devices if d.get("by") not in ids]
        self.changed()
        self.save()
        return web.json_response({"ok": True})

    async def new_key(self, _request):
        """Replaces the access key, which signs out every browser and phone."""
        self.cfg["token"] = secrets.token_urlsafe(24)
        config.save(self.cfg)
        self.phones.list, self.phones.code, self.devices = [], None, []
        for events in self.windows:
            events.put_nowait(None)
        self.changed()
        self.save()
        return web.json_response({"ok": True})

    def app(self) -> web.Application:
        app = web.Application(middlewares=[self.guard], client_max_size=32 * 1024 ** 2)

        def page(name):
            async def serve(_request):
                return web.FileResponse(STATIC / name)
            return serve

        app.add_routes([
            web.get("/", page("index.html")),
            web.get("/window", page("index.html")),
            web.get("/sw.js", page("sw.js")),
            web.get("/manifest.json", page("manifest.json")),
            web.static("/static", STATIC),
            web.post("/api/login", self.login),
            web.post("/api/event", self.event),
            web.post("/api/ask", self.ask),
            web.post("/api/mute", self.mute),
            web.post("/api/name", self.rename),
            web.get("/api/stream", self.stream),
            web.post("/api/runs", self.start),
            web.post("/api/runs/{id}/reply", self.reply),
            web.post("/api/runs/{id}/answer", self.answer),
            web.post("/api/runs/{id}/stop", self.stop),
            web.post("/api/runs/{id}/hide", self.hide),
            web.post("/api/runs/{id}/label", self.label),
            web.post("/api/runs/{id}/seen", self.seen),
            web.post("/api/runs/{id}/done", self.done),
            web.delete("/api/runs/{id}", self.dismiss),
            web.post("/api/runs/{id}/show", self.show),
            web.post("/api/notes", self.note),
            web.delete("/api/notes/{id}", self.note_remove),
            web.get("/api/window", self.window),
            web.get("/api/jobs/folder", self.job_folder),
            web.get("/api/jobs/note", self.job_note),
            web.post("/api/page", self.page),
            web.post("/api/phones/code", self.phone_code),
            web.post("/api/phones/off", self.phones_off),
            web.delete("/api/phones/{id}", self.phone_remove),
            web.post("/api/new-key", self.new_key),
            web.get("/api/push", self.push_key),
            web.post("/api/push", self.subscribe),
            web.delete("/api/push", self.unsubscribe),
        ])

        async def background(_app):
            task, pods_task = asyncio.create_task(self.watch()), asyncio.create_task(self.watch_pods())
            yield
            task.cancel()
            pods_task.cancel()
            await self.runner.close()
            self.save()

        async def close_pages(_app):
            self.closing = True  # open pages would otherwise hold up a restart
            for events in self.windows:
                events.put_nowait("")
            self.changed()

        app.cleanup_ctx.append(background)
        app.on_shutdown.append(close_pages)
        return app


def serve(cfg: dict) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # Only this machine can connect directly. Phones come in through Tailscale,
    # which forwards to this address.
    web.run_app(Dashboard(cfg).app(), host="127.0.0.1", port=cfg["port"],
                access_log=None, shutdown_timeout=2)
