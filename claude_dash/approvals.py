"""Questions waiting for your answer, whichever way the run was started."""
import asyncio
import uuid

from .runs import Runs, describe, detail


class Refused(Exception):
    """Something you asked for can't be done; the message is shown on the page."""


class Approvals:
    def __init__(self, runs: Runs, changed):
        self.runs, self.changed = runs, changed
        # run id -> {request id -> (request, future)}; Claude can ask several at once
        self.waiting: dict[str, dict] = {}

    async def ask(self, run: dict, tool: str, args: dict) -> dict:
        """Show a request and wait for your answer: {"allow": bool, ...}."""
        request = {"id": uuid.uuid4().hex, "tool": tool, "summary": describe(tool, args),
                   "detail": detail(tool, args), "questions": None}
        if tool == "AskUserQuestion":
            request.update(detail="", questions=args.get("questions"))
        elif tool == "ExitPlanMode":
            request["detail"] = args.get("plan") or request["detail"]
        answer = asyncio.get_running_loop().create_future()
        self.waiting.setdefault(run["id"], {})[request["id"]] = (request, answer)
        self._show_next(run)
        try:
            return await answer
        finally:
            self.waiting[run["id"]].pop(request["id"], None)
            self._show_next(run)

    def _show_next(self, run: dict) -> None:
        waiting = self.waiting.get(run["id"])
        if waiting:
            request = next(iter(waiting.values()))[0]
            if not run["request"] or run["request"]["id"] != request["id"]:
                self.runs.ask(run, request)
        else:
            self.waiting.pop(run["id"], None)
            if run["request"]:
                self.runs.answered(run)
        self.changed()

    def answer(self, run: dict, request_id: str, reply: dict) -> None:
        _, future = (self.waiting.get(run["id"]) or {}).get(request_id, (None, None))
        if future is None or future.done():
            raise Refused("That request has already been answered")
        future.set_result(reply)

    def deny_all(self, run: dict, reason: str) -> None:
        for _, future in list((self.waiting.get(run["id"]) or {}).values()):
            if not future.done():
                future.set_result({"allow": False, "message": reason})
