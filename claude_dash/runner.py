"""Runs Claude from the dashboard, so you can reply, approve and deny there.

Replies to Codex are typed into its tmux pane, or continue a closed session with codex exec.
"""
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
SETTLE = 1.5  # seconds Claude gets to take in a command before the next is typed
DIAGRAMS = "Your answers are read on a page that draws mermaid code blocks as diagrams, so use one for any diagram."


class Runner:
    def __init__(self, runs: Runs, approvals: Approvals, here: str, changed):
        self.runs, self.approvals = runs, approvals
        self.here, self.changed = here, changed
        self.clients: dict[str, ClaudeSDKClient] = {}
        self.jobs: dict[str, asyncio.Task] = {}
        self.codex: dict[str, asyncio.subprocess.Process] = {}

    def start(self, cwd: str, prompt: str, choice: dict) -> str:
        folder = Path(cwd).expanduser()
        if not folder.is_dir():
            raise Refused(f"There is no folder {folder} on {self.here}")
        run_id = str(uuid.uuid4())
        self.runs.get(run_id, self.here, str(folder.resolve())).update(choice)
        self._launch(run_id, str(folder.resolve()), prompt, session_id=run_id)
        return run_id

    async def reply(self, run: dict, prompt: str, pid: int | None, choice: dict) -> str:
        """Continue a finished run. Returns the id of the run that continues.

        pid is its Claude process if it is still open somewhere. choice is the model and
        effort to carry on with.
        """
        if run["host"] != self.here:
            raise Refused(f"This run lives on {run['host']}, so reply there")
        if run["status"] == "needs_you":  # typed text could answer the request by accident
            raise Refused("Answer its request first")
        if run["id"] in self.jobs or run["status"] == "running":
            # An agent in a terminal takes a message in while it works. One we run does not.
            in_pane = pid is not None and run["tmux"] and await tmux.claude_is_in_pane(run["tmux"], pid)
            if run["id"] in self.jobs or not in_pane:
                raise Refused(f"{run['agent'].capitalize()} is still working on this run")
            await self._type(run, {}, prompt)
            return run["id"]
        if not Path(run["cwd"]).is_dir():
            raise Refused(f"The folder {run['cwd']} no longer exists")
        if run["agent"] == "codex":
            return await self._reply_to_codex(run, prompt, pid, choice)
        if pid is None:
            run.update(choice)
            self._launch(run["id"], run["cwd"], prompt, resume=run["id"])
            return run["id"]
        if run["tmux"] and await tmux.claude_is_in_pane(run["tmux"], pid):
            await self._type(run, choice, prompt)
            return run["id"]
        # Open somewhere we can't type into: two programs must not write to one
        # conversation, so carry on in a copy.
        copy_id = str(uuid.uuid4())
        copy = self.runs.get(copy_id, self.here, run["cwd"])
        copy["title"] = one_line("Copy: " + run["title"])
        copy["thread"] = [dict(m) for m in run["thread"]]
        copy.update(choice)
        self._launch(copy_id, run["cwd"], prompt, resume=run["id"],
                     session_id=copy_id, fork_session=True)
        return copy_id

    async def _type(self, run: dict, choice: dict, prompt: str) -> None:
        """Type a new model or effort into the run's pane as the agent's own command, then the prompt.

        Claude also keeps the choice as its default for new sessions. Codex keeps it for the session.
        """
        codex = {"model": "/model {}", "effort": "/model --reasoning={}"}
        lines = [(codex[name] if run["agent"] == "codex" else f"/{name} {{}}").format(value)
                 for name, value in choice.items() if value and value != run[name]]
        for line in [*lines, prompt]:
            if not await tmux.type_into(run["tmux"], line):
                raise Refused("Could not type into the tmux pane")
            if line is not prompt:
                await asyncio.sleep(SETTLE)
        run.update({name: value for name, value in choice.items() if value})

    async def _reply_to_codex(self, run: dict, prompt: str, pid: int | None, choice: dict) -> str:
        if pid is None:  # closed: carry the same conversation on without a terminal
            if not shutil.which("codex"):
                raise Refused("Codex is not installed where the dashboard can find it")
            run.update(choice)
            run["managed"] = True
            self.runs.begin_turn(run, prompt)
            self.jobs[run["id"]] = asyncio.create_task(self._work_codex(run, prompt))
            self.changed()
        elif run["tmux"] and await tmux.claude_is_in_pane(run["tmux"], pid):
            await self._type(run, choice, prompt)
        else:
            raise Refused("This Codex run is open outside tmux, so reply in its own terminal")
        return run["id"]

    async def _work_codex(self, run: dict, prompt: str) -> None:
        """codex exec reports its progress through the same hooks as any other Codex."""
        try:
            chosen = [*(("-m", run["model"]) if run["model"] else ()),
                      *(("-c", f'model_reasoning_effort="{run["effort"]}"') if run["effort"] else ())]
            process = self.codex[run["id"]] = await asyncio.create_subprocess_exec(
                "codex", "exec", "resume", "--skip-git-repo-check", *chosen, run["id"], "-", cwd=run["cwd"],
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE)
            answer, errors = await process.communicate(prompt.encode())
            # Until you approve our hooks in Codex they stay silent, so take its answer from here.
            if run["thread"] and run["thread"][-1]["who"] == "you":
                self.runs._say(run, "claude", answer.decode(errors="replace").strip())
            if process.returncode and run["status"] in ("running", "needs_you"):
                last = (errors.decode(errors="replace").strip().splitlines() or ["no reason given"])[-1]
                self.runs.fail(run, "Could not run Codex: " + one_line(last))
        except asyncio.CancelledError:
            self.runs.fail(run, "Stopped: the dashboard shut down")
            raise
        except Exception as error:
            log.exception("run %s failed", run["id"])
            self.runs.fail(run, "Could not run Codex: " + one_line(error))
        finally:
            process = self.codex.pop(run["id"], None)
            if process and process.returncode is None:
                process.terminate()
            self.jobs.pop(run["id"], None)
            run["managed"], run["open"], run["request"], run["pid"] = False, False, None, None
            if run["status"] in ("running", "needs_you"):
                self.runs._set(run, "done", "Finished")
                run["alert"] = None
            self.changed()

    def _launch(self, run_id: str, cwd: str, prompt: str, **options) -> None:
        run = self.runs.get(run_id, self.here, cwd)
        run["managed"] = True
        self.runs.begin_turn(run, prompt)
        run["title"] = run["title"] or one_line(prompt)
        options |= {name: run[name] for name in ("model", "effort") if run[name]}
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
                    system_prompt={"type": "preset", "preset": "claude_code", "append": DIAGRAMS},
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
        if run["id"] in self.codex:
            self.codex[run["id"]].terminate()
            return
        if not client:
            raise Refused("Only runs started from the dashboard can be stopped here")
        self.approvals.deny_all(run, "The user stopped the run.")
        await client.interrupt()

    async def close(self) -> None:
        jobs = list(self.jobs.values())
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
