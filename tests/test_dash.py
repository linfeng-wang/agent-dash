import asyncio
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from claude_dash import config, hooks, push, questions, server, tmux

SID = "11111111-1111-1111-1111-111111111111"


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path / "dash")
    monkeypatch.setattr(config, "CONFIG", tmp_path / "dash/config.json")
    monkeypatch.setattr(config, "STATE", tmp_path / "dash/state.json")
    monkeypatch.setattr(config, "CLAUDE_HOME", tmp_path / "claude")
    return config.load()


@pytest.fixture
async def dash(cfg, aiohttp_client):
    dashboard = server.Dashboard(cfg)
    client = await aiohttp_client(dashboard.app())
    dashboard.client = client
    dashboard.owner = {"Authorization": f"Bearer {cfg['token']}"}
    dashboard.reporter = {"Authorization": f"Bearer {cfg['report_token']}", "X-Dash-Host": cfg["host_name"]}
    return dashboard


async def send(dash, name, headers=None, **fields):
    event = {"session_id": SID, "cwd": "/work/finance", "hook_event_name": name, **fields}
    r = await dash.client.post("/api/event", json=event, headers={**dash.reporter, **(headers or {})})
    assert r.status == 204
    return dash.runs.runs.get(SID)


async def tool(dash, tool_name, args, response=None, **extra):
    await send(dash, "PreToolUse", tool_name=tool_name, tool_input=args, **extra)
    return await send(dash, "PostToolUse", tool_name=tool_name, tool_input=args,
                      tool_response=response, **extra)


async def test_a_run_from_start_to_finish(dash):
    await send(dash, "SessionStart", source="startup")
    assert dash.runs.view() == []  # nothing to show before the first prompt
    run = await send(dash, "UserPromptSubmit", prompt="Tidy the code")
    assert (run["project"], run["title"], run["status"]) == ("finance", "Tidy the code", "running")
    for i in "12":
        await tool(dash, "TaskCreate", {"subject": f"t{i}"}, {"task": {"id": i, "subject": f"t{i}"}})
    await tool(dash, "TaskUpdate", {"taskId": "1", "status": "completed"})
    assert [t["status"] for t in run["tasks"].values()] == ["completed", "pending"]
    await send(dash, "PreToolUse", tool_name="Bash", tool_input={"command": "ls", "description": "List files"})
    assert run["activity"] == "List files"
    run["turn_started"] -= 60
    await send(dash, "Stop", last_assistant_message="All tidy", background_tasks=[])
    assert run["status"] == "done" and run["thread"][-1]["text"] == "All tidy"
    assert [k for _, k in dash.runs.tick({}, "x")] == ["finished"]
    assert dash.runs.tick({}, "x") == []  # only once


@pytest.mark.parametrize("message, expected", [
    ("All done. Tests pass.", ""),
    ("Fixed it.\n\nShall I commit this?", "Shall I commit this?"),
    ("Two options.\n\n**Which one do you want?**\n\n- A: edit `app.js`\n- B: leave it", "Which one do you want?"),
    ("Shall I edit app.js? If so, I'll start now.", "Shall I edit app.js?"),
    ("I checked the plan.\n\nPlease confirm the folder.", "Please confirm the folder."),
    ("Done. Let me know if you have any questions.", ""),
    ("Done. Anything else?", ""),
    ("Use **2 * 3** rows?", "Use 2 * 3 rows?"),
    ("Why did it fail? A bad date.\n\nI fixed it.\n\nTests pass.\n\nNothing is left.", ""),
    ("Run this:\n\n```\nls what?\n```", ""),
    ("", ""),
])
def test_telling_a_question_from_a_finish(message, expected):
    assert questions.find(message) == expected


async def test_stopping_on_a_question(dash):
    run = await send(dash, "UserPromptSubmit", prompt="go")
    run["turn_started"] -= 60
    await send(dash, "Stop", last_assistant_message="Ready.\n\nShall I deploy it?")
    assert (run["status"], run["question"]) == ("waiting", "Shall I deploy it?")
    assert [k for _, k in dash.runs.tick({}, "x")] == ["decision"]
    await send(dash, "SessionEnd", reason="other")
    assert run["status"] == "waiting"  # a run without a terminal still wants its answer
    assert (await dash.client.post(f"/api/runs/{SID}/done", json={}, headers=dash.owner)).status == 200
    assert (run["status"], run["question"]) == ("done", "")


@pytest.mark.parametrize("ask, status", [("Commit this?", "waiting"), (None, "done")])
async def test_the_claude_apps_own_closing_question_wins(dash, ask, status):
    await send(dash, "UserPromptSubmit", prompt="go")
    await tool(dash, "mcp__ccd_turn__wrap_up", {"recap": "x", **({"ask": ask} if ask else {})})
    run = await send(dash, "Stop", last_assistant_message="Did you know? It works?")
    assert (run["status"], run["question"]) == (status, ask or "")


async def start_agents(dash, *names, background=False):
    for i, name in enumerate(names):
        args = {"description": name, "subagent_type": "general-purpose", "run_in_background": background}
        await send(dash, "PreToolUse", tool_name="Agent", tool_input=args)
        run = await send(dash, "SubagentStart", agent_id=f"a{i}", agent_type="general-purpose")
    return run


async def test_each_agent_has_its_own_progress(dash):
    await send(dash, "UserPromptSubmit", prompt="go")
    run = await start_agents(dash, "Check tests", "Check docs")
    assert [a["name"] for a in run["agents"].values()] == ["Check tests", "Check docs"]
    assert run["activity"] == "2 agents working"
    one = {"agent_id": "a1", "agent_type": "general-purpose"}
    for i in "12":
        await tool(dash, "TaskCreate", {"subject": i}, {"task": {"id": i, "subject": i}}, **one)
    await tool(dash, "TaskUpdate", {"taskId": "1", "status": "completed"}, **one)
    agent = run["agents"]["a1"]
    assert [t["status"] for t in agent["tasks"].values()] == ["completed", "pending"]
    assert agent["steps"] == 3 and run["tasks"] == {}  # kept apart from the main task list
    await send(dash, "PreToolUse", tool_name="Read", tool_input={"file_path": "/x/a.md"}, **one)
    assert agent["activity"] == "Reading a.md" and run["activity"] == "2 agents working"
    await send(dash, "SubagentStop", **one)
    assert agent["status"] == "done" and run["activity"] == "1 agent working"
    await send(dash, "UserPromptSubmit", prompt="something else")
    assert list(run["agents"]) == ["a0"]  # finished agents belong to the earlier turn


async def test_a_run_is_not_finished_while_agents_work(dash):
    run = await send(dash, "UserPromptSubmit", prompt="go")
    run["turn_started"] -= 60
    began = run["turn_started"]
    await start_agents(dash, "Long job", background=True)
    await send(dash, "Stop", last_assistant_message="I'll report back.")
    assert (run["status"], run["activity"]) == ("running", "Waiting for 1 agent")
    assert dash.runs.tick({}, "x") == []
    await send(dash, "SubagentStop", agent_id="a0", agent_type="general-purpose")
    await send(dash, "UserPromptSubmit", prompt="<task-notification>done</task-notification>")
    assert run["turn_started"] == began and run["agents"]["a0"]["status"] == "done"
    await send(dash, "Stop", last_assistant_message="All done.")
    assert run["status"] == "done" and [k for _, k in dash.runs.tick({}, "x")] == ["finished"]


async def test_agents_finishing_without_a_follow_up(dash):
    run = await send(dash, "UserPromptSubmit", prompt="go")
    await start_agents(dash, "Job", background=True)
    await send(dash, "Stop", last_assistant_message="Started.")
    await send(dash, "SubagentStop", agent_id="a0", agent_type="general-purpose")
    run["updated"] -= 40
    assert [k for _, k in dash.runs.tick({}, "x")] == ["finished"] and run["status"] == "done"


async def test_quick_turns_finish_silently(dash):
    await send(dash, "UserPromptSubmit", prompt="hi")
    await send(dash, "Stop", last_assistant_message="hello")
    assert dash.runs.tick({}, "x") == []


async def test_crash_quiet_and_interrupt(dash, cfg):
    here = cfg["host_name"]
    run = await send(dash, "UserPromptSubmit", prompt="go")
    run["updated"] -= 16 * 60
    assert [k for _, k in dash.runs.tick({SID: {"pid": 1, "status": "busy"}}, here)] == ["quiet"]
    assert [k for _, k in dash.runs.tick({}, here)] == ["failed"]
    assert run["activity"] == "Stopped unexpectedly"
    run = await send(dash, "UserPromptSubmit", prompt="again")
    run["updated"] -= 10
    assert dash.runs.tick({SID: {"pid": 1, "status": "idle"}}, here) == []
    assert (run["status"], run["activity"]) == ("done", "Interrupted")


async def ask(dash, tool_name="Bash", args=None):
    event = {"session_id": SID, "cwd": "/work/finance", "hook_event_name": "PermissionRequest",
             "tool_name": tool_name, "tool_input": args or {"command": "git push"}}
    task = asyncio.create_task(dash.client.post("/api/ask", json=event, headers=dash.reporter))
    await asyncio.sleep(0.1)
    return task


@pytest.mark.parametrize("allow", [True, False])
async def test_answering_a_permission_prompt(dash, allow):
    run = await send(dash, "UserPromptSubmit", prompt="go")
    waiting = await ask(dash)
    assert run["status"] == "needs_you" and run["request"]["detail"] == "git push"
    assert dash.runs.tick({}, "x") == []  # you get a moment to answer first
    run["alert"]["at"] -= 10
    assert [k for _, k in dash.runs.tick({}, "x")] == ["permission"]
    body = {"request": run["request"]["id"], "allow": allow}
    r = await dash.client.post(f"/api/runs/{SID}/answer", json=body, headers=dash.owner)
    assert r.status == 200
    decision = (await (await waiting).json())["hookSpecificOutput"]["decision"]
    assert decision["behavior"] == ("allow" if allow else "deny")
    assert run["status"] == "running" and run["request"] is None
    r = await dash.client.post(f"/api/runs/{SID}/answer", json=body, headers=dash.owner)
    assert r.status == 409  # already answered


async def test_the_real_hook_script(dash, cfg, tmp_path, monkeypatch):
    monkeypatch.setattr(hooks, "SETTINGS", tmp_path / "s.json")
    monkeypatch.setattr(hooks, "SCRIPT", tmp_path / "dash/hook.sh")
    hooks.install(str(dash.client.make_url("")).rstrip("/"), cfg["report_token"], cfg["host_name"])
    # A stand-in tmux, to check the pane is looked up and reported.
    fake = tmp_path / "bin/tmux"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\necho '%7:train:3.0:caf\u00e9'\n")
    fake.chmod(0o755)
    env = {"PATH": f"{fake.parent}:{os.environ['PATH']}", "TMUX": "/tmp/sock,1,0", "TMUX_PANE": "%7"}

    async def hook(mode, **event):
        process = await asyncio.create_subprocess_exec(
            hooks.SCRIPT, mode, env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        process.stdin.write(json.dumps({"session_id": SID, "cwd": "/w/app", **event}).encode())
        process.stdin.close()
        return process

    process = await hook("always", hook_event_name="UserPromptSubmit", prompt="go")
    assert await process.wait() == 0
    run = dash.runs.runs[SID]
    assert (run["tmux"]["session"], run["tmux"]["window_name"], run["tmux"]["socket"]) == (
        "train", "caf\u00e9", "/tmp/sock")

    prompt = dict(hook_event_name="PermissionRequest", tool_name="Bash", tool_input={"command": "ls"})
    process = await hook("ask", **prompt)
    await asyncio.sleep(0.5)
    assert run["status"] == "needs_you"
    process.kill()  # what Claude does once you answer in the terminal
    await asyncio.sleep(1.5)
    assert run["status"] == "running" and run["request"] is None and run["alert"] is None

    process = await hook("ask", **prompt)
    await asyncio.sleep(0.5)
    dash.approvals.answer(run, run["request"]["id"], {"allow": False, "message": "no"})
    answer = json.loads(await process.stdout.read())
    assert answer["hookSpecificOutput"]["decision"] == {"behavior": "deny", "message": "no"}


async def test_answering_a_question(dash):
    run = await send(dash, "UserPromptSubmit", prompt="go")
    args = {"questions": [{"question": "Which?", "options": [{"label": "A"}, {"label": "B"}]}]}
    waiting = await ask(dash, "AskUserQuestion", args)
    await dash.client.post(f"/api/runs/{SID}/answer", headers=dash.owner, json={
        "request": run["request"]["id"], "allow": True, "answers": {"Which?": "B"}})
    decision = (await (await waiting).json())["hookSpecificOutput"]["decision"]
    assert decision["updatedInput"] == {**args, "answers": {"Which?": "B"}}


async def test_muting_a_tmux_session(dash, cfg):
    where = {"X-Dash-Tmux": "%5:scratch:2.1:my: window", "X-Dash-Socket": "/tmp/s"}
    run = await send(dash, "UserPromptSubmit", prompt="go", headers=where)
    assert run["tmux"] == {"pane_id": "%5", "session": "scratch", "window": 2, "pane": 1,
                           "window_name": "my: window", "socket": "/tmp/s"}
    key = dash.runs.view()[0]["mute_key"]
    assert key == f"tmux:{cfg['host_name']}/scratch"
    for muted, expected in ((True, []), (False, ["failed"])):
        await dash.client.post("/api/mute", json={"key": key, "muted": muted}, headers=dash.owner)
        await send(dash, "StopFailure", error="rate_limit")
        assert [k for _, k in dash.runs.tick({}, "x")] == expected


async def test_finished_runs_stay_while_the_session_is_open(dash):
    run = await send(dash, "UserPromptSubmit", prompt="go")
    await send(dash, "Stop", last_assistant_message="Done.")
    run["updated"] -= 10 * 24 * 3600
    dash.runs.tick({}, "x")
    assert SID in dash.runs.runs
    run["open"] = False
    dash.runs.tick({}, "x")
    assert SID not in dash.runs.runs


async def test_turning_alerts_off_for_one_device(dash, monkeypatch):
    async def deliver(_cfg, devices, _body):
        return devices
    monkeypatch.setattr(push, "send_all", deliver)
    for name in ("mac", "phone"):
        device = {"endpoint": f"https://push.example/{name}", "keys": {"p256dh": "x", "auth": "y"}}
        await dash.client.post("/api/push", json=device, headers=dash.owner)
    r = await dash.client.delete("/api/push", json={"endpoint": "https://push.example/mac"}, headers=dash.owner)
    assert r.status == 200
    assert [d["endpoint"] for d in dash.devices] == ["https://push.example/phone"]


async def test_the_mac_window_hears_about_the_page(dash):
    assert (await dash.client.get("/api/window")).status == 401
    window = await dash.client.get("/api/window", headers=dash.owner)
    assert await window.content.readline() == b"\n" and dash.windows
    for event in ("here", "left"):
        assert (await dash.client.post("/api/page", json={"event": event}, headers=dash.owner)).status == 200
        assert await window.content.readline() == f"{event}\n".encode()
    assert (await dash.client.post("/api/page", json={"event": "x"}, headers=dash.owner)).status == 409
    window.close()


async def test_a_run_opens_on_a_page_you_can_see(dash):
    await send(dash, "UserPromptSubmit", prompt="go")
    asking = asyncio.create_task(dash.client.post(f"/api/runs/{SID}/show", json={}, headers=dash.owner))
    while not dash.wanted:
        await asyncio.sleep(0.01)
    assert dash.wanted["run"] == SID
    await dash.client.post("/api/page", json={"event": "opened"}, headers=dash.owner)
    assert await (await asking).json() == {"shown": True}
    r = await dash.client.post(f"/api/runs/{SID}/show", json={}, headers=dash.owner)
    assert await r.json() == {"shown": False}


async def test_naming_the_machine(dash):
    async def name(new):
        r = await dash.client.post("/api/name", json={"name": new}, headers=dash.owner)
        assert r.status == 200
        page = await dash.client.get("/api/stream", headers=dash.owner)
        line = await page.content.readline()
        page.close()
        return json.loads(line[6:])["name"]
    assert await name("  My   Mac ") == "My Mac"
    assert config.load()["label"] == "My Mac"
    assert await name("") == dash.cfg["host_name"]


async def test_hiding_a_run(dash):
    run = await send(dash, "UserPromptSubmit", prompt="go")
    r = await dash.client.post(f"/api/runs/{SID}/hide", json={"hidden": True}, headers=dash.owner)
    assert r.status == 200 and dash.runs.view()[0]["hidden"]
    await send(dash, "StopFailure", error="x")
    assert [k for _, k in dash.runs.tick({}, "x")] == ["failed"]  # hidden is not muted


async def test_two_dashboards_can_share_a_browser(dash, cfg):
    cookies = []
    for token in ("other-dashboard", cfg["token"]):
        dash.cfg["token"] = token
        r = await dash.client.post("/api/login", json={"token": token})
        cookies += r.cookies.keys()
    assert len(set(cookies)) == 2
    assert (await dash.client.get("/api/push")).status == 200


async def test_only_the_owner_gets_in(dash):
    for path in ("/api/stream", "/api/push"):
        assert (await dash.client.get(path)).status == 401
    # A machine that only reports runs must not be able to start them.
    r = await dash.client.post("/api/runs", json={"cwd": "~", "prompt": "x"}, headers=dash.reporter)
    assert r.status == 401
    assert (await dash.client.post("/api/event", json={})).status == 401
    evil = {**dash.owner, "Origin": "https://evil.example"}
    assert (await dash.client.post("/api/mute", json={"key": "a", "muted": True}, headers=evil)).status == 403


async def test_state_survives_a_restart(dash, cfg):
    run = await send(dash, "UserPromptSubmit", prompt="go")
    run["managed"] = True
    dash.runs.muted.add("tmux:vm/scratch")
    dash.unsaved = True
    dash.save()
    again = server.Dashboard(cfg)
    assert again.runs.muted == {"tmux:vm/scratch"}
    assert again.runs.runs[SID]["activity"] == "Interrupted: the dashboard restarted"


async def test_alerts_contain_no_code_or_prompts(dash):
    run = await send(dash, "UserPromptSubmit", prompt="secret prompt")
    assert "secret" not in json.dumps([push.message(run, kind) for kind in push.MESSAGES])


def test_hooks_leave_other_settings_alone(cfg, tmp_path, monkeypatch):
    settings = tmp_path / "claude/settings.json"
    settings.parent.mkdir()
    before = {"model": "x", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "say done"}]}]}}
    settings.write_text(json.dumps(before))
    monkeypatch.setattr(hooks, "SETTINGS", settings)
    monkeypatch.setattr(hooks, "SCRIPT", tmp_path / "dash/hook.sh")
    backup = hooks.install("http://127.0.0.1:1", "key", "vm")
    assert json.loads(backup.read_text()) == before
    assert hooks.install("http://127.0.0.1:1", "key", "vm") is None  # running it twice adds nothing
    after = json.loads(settings.read_text())
    assert len(after["hooks"]["Stop"]) == 2 and after["model"] == "x"
    hooks.uninstall()
    assert json.loads(settings.read_text()) == before


def test_hook_script_is_harmless_when_the_dashboard_is_down(cfg, tmp_path, monkeypatch):
    monkeypatch.setattr(hooks, "SETTINGS", tmp_path / "s.json")
    monkeypatch.setattr(hooks, "SCRIPT", tmp_path / "dash/hook.sh")
    hooks.install("http://127.0.0.1:1", "key", "vm")
    for mode in ([], ["always"], []):
        start = time.time()
        r = subprocess.run([hooks.SCRIPT, *mode], input=b"{}", capture_output=True)
        assert (r.returncode, r.stdout, r.stderr) == (0, b"", b"") and time.time() - start < 2


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is not installed")
async def test_typing_into_a_real_tmux_pane(tmp_path):
    socket, out = str(tmp_path / "s"), tmp_path / "out"
    def run(*a):
        return subprocess.run(["tmux", "-S", socket, *a], capture_output=True, text=True, check=True).stdout.strip()
    run("new-session", "-d", "-s", "work", f"cat > {out}")
    try:
        pane = run("display-message", "-p", "-t", "work",
                   "#{pane_id}:#{session_name}:#{window_index}.#{pane_index}:#{window_name}")
        where = tmux.parse(pane, socket)
        assert where["session"] == "work"
        pid = int(run("display-message", "-p", "-t", "work", "#{pane_pid}"))
        await asyncio.sleep(0.5)
        assert await tmux.claude_is_in_pane(where, pid)
        assert not await tmux.claude_is_in_pane(where, os.getpid())
        assert await tmux.type_into(where, "line one\nline two")
        await asyncio.sleep(0.5)
        assert "line one\nline two\n" in out.read_text().replace("\r", "\n")
    finally:
        run("kill-server")
