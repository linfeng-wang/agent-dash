"""The dashboard's web server."""
import asyncio
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web

from . import config, push, tmux
from .approvals import Approvals, Refused
from .runner import Runner
from .runs import Runs

STATIC = Path(__file__).parent / "static"
PUBLIC = {"/", "/window", "/sw.js", "/manifest.json", "/api/login"}
log = logging.getLogger("claude-dash")


def live_sessions() -> dict[str, dict]:
    """Claude Code sessions open on this machine: {session id: {pid, status}}."""
    found = {}
    for path in (config.CLAUDE_HOME / "sessions").glob("*.json"):
        try:
            data = json.loads(path.read_text())
            os.kill(data["pid"], 0)
            found[data["sessionId"]] = {"pid": data["pid"], "status": data.get("status")}
        except (OSError, ValueError, KeyError, TypeError):
            continue  # finished, or a format we don't know
    return found


class Dashboard:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.runs = Runs(cfg)
        self.devices: list[dict] = []
        self.pages: set[asyncio.Event] = set()
        self.windows: set[asyncio.Queue] = set()  # Mac pop-out windows
        self.wanted: dict | None = None  # the run last clicked in one
        self.opened = asyncio.Event()
        self.approvals = Approvals(self.runs, self.changed)
        self.runner = Runner(self.runs, self.approvals, cfg["host_name"], self.changed)
        self.unsaved = False
        self.closing = False
        if config.STATE.exists():
            saved = json.loads(config.STATE.read_text())
            self.devices = saved["devices"]
            self.runs.muted = set(saved["muted"])
            self.runs.restore(saved["runs"])

    def changed(self) -> None:
        self.unsaved = True
        for page in self.pages:
            page.set()

    def save(self) -> None:
        if self.unsaved:
            self.unsaved = False
            config.write_private(config.STATE, json.dumps(
                {"runs": self.runs.dump(), "devices": self.devices,
                 "muted": sorted(self.runs.muted)}))

    async def watch(self) -> None:
        """Every two seconds: look for trouble, send alerts, save."""
        while True:
            try:
                before = json.dumps(self.runs.view())
                due = self.runs.tick(live_sessions(), self.cfg["host_name"])
                if json.dumps(self.runs.view()) != before:
                    self.changed()
                for run, kind in due:
                    await self.alert(push.message(run, kind))
                self.save()
            except Exception:
                log.exception("check failed")
            await asyncio.sleep(2)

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

    @web.middleware
    async def guard(self, request: web.Request, handler):
        bearer = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if request.path in ("/api/event", "/api/ask"):
            allowed = self._is(bearer, "report_token")
        elif request.path in PUBLIC or request.path.startswith("/static/"):
            allowed = True
        else:
            allowed = any(self._is(given, "token") for given in (bearer, *request.cookies.values()))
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
            response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
            response.headers["Cache-Control"] = "no-cache"
        return response

    # ---- pages and API -----------------------------------------------------
    async def login(self, request):
        data = await request.json()
        if not self._is(data["token"], "token"):
            await asyncio.sleep(1)
            return web.json_response({"error": "That key is not right"}, status=401)
        response = web.json_response({"ok": True})
        https = request.headers.get("X-Forwarded-Proto", request.scheme) == "https"
        # Browsers share cookies between ports, so a Mac and a VM dashboard that are
        # both opened on localhost need different names.
        name = "claude_dash_" + hashlib.sha256(self.cfg["token"].encode()).hexdigest()[:8]
        response.set_cookie(name, self.cfg["token"], max_age=365 * 24 * 3600,
                            httponly=True, samesite="Strict", secure=https)
        return response

    async def event(self, request):
        self._record(request, await request.json())
        self.changed()
        return web.Response(status=204)

    def _record(self, request, event: dict) -> None:
        # Header bytes that aren't plain text arrive as surrogates; undo that.
        where = request.headers.get("X-Dash-Tmux", "").encode(errors="surrogateescape")
        self.runs.event(event, request.headers.get("X-Dash-Host", ""), tmux.parse(
            where.decode(errors="replace"), request.headers.get("X-Dash-Socket", "")))

    async def ask(self, request):
        """A permission prompt from any run. Holds the hook until you answer."""
        event = await request.json()
        run = self.runs.get(event["session_id"], request.headers.get("X-Dash-Host", ""),
                            event.get("cwd") or "")
        if run["managed"]:  # runner.py is already asking you
            return web.Response(status=204)
        self._record(request, event)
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

    async def stream(self, request):
        """Keeps an open page up to date."""
        response = web.StreamResponse(headers={
            "Content-Type": "text/event-stream", "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no"})
        await response.prepare(request)
        page = asyncio.Event()
        page.set()
        self.pages.add(page)
        try:
            while not self.closing:
                try:
                    await asyncio.wait_for(page.wait(), 20)
                    page.clear()
                    data = {"here": self.cfg["host_name"],
                            "name": self.cfg.get("label") or self.cfg["host_name"], "runs": self.runs.view(),
                            "muted": sorted(self.runs.muted),
                            "window": bool(self.windows), "wanted": self.wanted}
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

    async def start(self, request):
        data = await request.json()
        prompt = data["prompt"].strip()
        if not prompt:
            raise Refused("Type what you want Claude to do")
        return web.json_response({"id": self.runner.start(data["cwd"].strip() or "~", prompt)})

    async def reply(self, request):
        run, data = self._run(request), await request.json()
        prompt = data["prompt"].strip()
        if not prompt:
            raise Refused("Type a reply first")
        pid = live_sessions().get(run["id"], {}).get("pid")
        return web.json_response({"id": await self.runner.reply(run, prompt, pid)})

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
        await self.runner.stop(self._run(request))
        return web.json_response({"ok": True})

    async def dismiss(self, request):
        run = self._run(request)
        if run["id"] in self.runner.jobs:
            raise Refused("Stop this run before removing it")
        del self.runs.runs[run["id"]]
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
            "p256dh": device["keys"]["p256dh"], "auth": device["keys"]["auth"]}}
        self.devices = [d for d in self.devices if d["endpoint"] != device["endpoint"]]
        self.devices.append(device)
        self.changed()
        await push.send_all(self.cfg, [device], {
            "title": "Claude Dash", "body": push.MESSAGES["test"], "run": ""})
        return web.json_response({"ok": True})

    async def unsubscribe(self, request):
        endpoint = (await request.json())["endpoint"]
        self.devices = [d for d in self.devices if d["endpoint"] != endpoint]
        self.changed()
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
            web.post("/api/runs/{id}/done", self.done),
            web.delete("/api/runs/{id}", self.dismiss),
            web.post("/api/runs/{id}/show", self.show),
            web.get("/api/window", self.window),
            web.post("/api/page", self.page),
            web.get("/api/push", self.push_key),
            web.post("/api/push", self.subscribe),
            web.delete("/api/push", self.unsubscribe),
        ])

        async def background(_app):
            task = asyncio.create_task(self.watch())
            yield
            task.cancel()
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
