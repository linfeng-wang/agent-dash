"""Runs Claude from the dashboard, so you can reply, approve and deny there."""
import asyncio
import logging
import shutil
import uuid
from pathlib import Path

from claude_agent_sdk import (ClaudeAgentOptions, ClaudeSDKClient, PermissionResultAllow,
                              PermissionResultDeny, ResultMessage)

from . import tmux
from .approvals import Approvals, Refused
from .runs import Runs, one_line

log = logging.getLogger("claude-dash")


class Runner:
    def __init__(self, runs: Runs, approvals: Approvals, here: str, changed):
        self.runs, self.approvals = runs, approvals
        self.here, self.changed = here, changed
        self.clients: dict[str, ClaudeSDKClient] = {}
        self.jobs: dict[str, asyncio.Task] = {}

    def start(self, cwd: str, prompt: str) -> str:
        folder = Path(cwd).expanduser()
        if not folder.is_dir():
            raise Refused(f"There is no folder {folder} on {self.here}")
        run_id = str(uuid.uuid4())
        self._launch(run_id, str(folder.resolve()), prompt, session_id=run_id)
        return run_id

    async def reply(self, run: dict, prompt: str, pid: int | None) -> str:
        """Continue a finished run. Returns the id of the run that continues.

        pid is its Claude process if it is still open somewhere.
        """
        if run["host"] != self.here:
            raise Refused(f"This run lives on {run['host']}, so reply there")
        if run["id"] in self.jobs or run["status"] in ("running", "needs_you"):
            raise Refused("Claude is still working on this run")
        if not Path(run["cwd"]).is_dir():
            raise Refused(f"The folder {run['cwd']} no longer exists")
        if pid is None:
            self._launch(run["id"], run["cwd"], prompt, resume=run["id"])
            return run["id"]
        if run["tmux"] and await tmux.claude_is_in_pane(run["tmux"], pid):
            if not await tmux.type_into(run["tmux"], prompt):
                raise Refused("Could not type into the tmux pane")
            return run["id"]
        # Open somewhere we can't type into: two programs must not write to one
        # conversation, so carry on in a copy.
        copy_id = str(uuid.uuid4())
        copy = self.runs.get(copy_id, self.here, run["cwd"])
        copy["title"] = one_line("Copy: " + run["title"])
        copy["thread"] = [dict(m) for m in run["thread"]]
        self._launch(copy_id, run["cwd"], prompt, resume=run["id"],
                     session_id=copy_id, fork_session=True)
        return copy_id

    def _launch(self, run_id: str, cwd: str, prompt: str, **options) -> None:
        run = self.runs.get(run_id, self.here, cwd)
        run["managed"] = True
        self.runs.begin_turn(run, prompt)
        run["title"] = run["title"] or one_line(prompt)
        self.jobs[run_id] = asyncio.create_task(self._work(run, cwd, prompt, options))
        self.changed()

    async def _work(self, run: dict, cwd: str, prompt: str, options: dict) -> None:
        run_id = run["id"]

        async def can_use_tool(tool, args, _context):
            reply = await self.approvals.ask(run, tool, args)
            if not reply["allow"]:
                return PermissionResultDeny(message=reply["message"])
            if reply.get("answers"):
                args = {**args, "answers": reply["answers"]}
            return PermissionResultAllow(updated_input=args)

        try:
            async with ClaudeSDKClient(ClaudeAgentOptions(
                    cwd=cwd, can_use_tool=can_use_tool, cli_path=shutil.which("claude"),
                    setting_sources=["user", "project", "local"],
                    system_prompt={"type": "preset", "preset": "claude_code"},
                    **options)) as client:
                self.clients[run_id] = client
                await client.query(prompt)
                async for message in client.receive_response():
                    if isinstance(message, ResultMessage) and message.is_error:
                        reason = message.result or message.subtype
                        self.runs.fail(run, "Stopped: " + one_line(reason))
        except asyncio.CancelledError:
            self.runs.fail(run, "Stopped: the dashboard shut down")
            raise
        except Exception as error:  # shown on the page rather than lost in a log
            log.exception("run %s failed", run_id)
            self.runs.fail(run, "Could not run Claude: " + one_line(error))
        finally:
            self.clients.pop(run_id, None)
            self.jobs.pop(run_id, None)
            run["managed"], run["open"], run["request"] = False, False, None
            if run["status"] in ("running", "needs_you"):
                self.runs._set(run, "done", "Finished")
                run["alert"] = None
            self.changed()

    async def stop(self, run: dict) -> None:
        client = self.clients.get(run["id"])
        if not client:
            raise Refused("Only runs started from the dashboard can be stopped here")
        self.approvals.deny_all(run, "The user stopped the run.")
        await client.interrupt()

    async def close(self) -> None:
        jobs = list(self.jobs.values())
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
