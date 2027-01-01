import asyncio
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from claude_dash import config, folders, hooks, jobs, models, pods, names, phones, push, questions, runner, server, tmux, usage

SID = "11111111-1111-1111-1111-111111111111"


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path / "dash")
    monkeypatch.setattr(config, "CONFIG", tmp_path / "dash/config.json")
    monkeypatch.setattr(config, "STATE", tmp_path / "dash/state.json")
    monkeypatch.setattr(config, "CLAUDE_HOME", tmp_path / "claude")
    monkeypatch.setattr(config, "CODEX_HOME", tmp_path / "codex")
    monkeypatch.setattr(server, "GRACE", 0)       # requests are shown at once in most tests
    monkeypatch.setattr(server, "PANE_GRACE", 0)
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
    monkeypatch.setattr(hooks, "SCRIPT", tmp_path / "dash/hook.sh")
    hooks.install(str(dash.client.make_url("")).rstrip("/"), cfg["report_token"], cfg["host_name"])
    # A stand-in tmux, to check the pane is looked up and reported.
    fake = tmp_path / "bin/tmux"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\ncase \"$*\" in *pane_title*) echo '1:vm:\u2733 Fix: caf\u00e9';; "
                    "*) echo '%7:train:3.0:caf\u00e9';; esac\n")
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
    assert dash.runs.view()[0]["name"] == "Fix: caf\u00e9"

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
                           "window_name": "my: window", "socket": "/tmp/s",
                           "title": "", "host": "", "named": False}
    key = dash.runs.view()[0]["mute_key"]
    assert key == f"tmux:{cfg['host_name']}/scratch"
    for muted, expected in ((True, []), (False, ["failed"])):
        await dash.client.post("/api/mute", json={"key": key, "muted": muted}, headers=dash.owner)
        await send(dash, "StopFailure", error="rate_limit")
        assert [k for _, k in dash.runs.tick({}, "x")] == expected


async def test_idle_runs_are_cleared_after_a_week(dash):
    run = await send(dash, "UserPromptSubmit", prompt="go")
    run["updated"] -= 10 * 24 * 3600
    dash.runs.tick({}, "x")
    assert SID in dash.runs.runs  # still working, so it stays
    await send(dash, "Stop", last_assistant_message="Done.")
    run["updated"] -= 6 * 24 * 3600
    dash.runs.tick({}, "x")
    assert SID in dash.runs.runs  # finished, but not yet a week ago
    run["updated"] -= 2 * 24 * 3600
    dash.runs.tick({}, "x")
    assert run["open"] and SID not in dash.runs.runs  # cleared although its session is open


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


@pytest.mark.parametrize("pane, tab, expected", [
    ("0:vm:\u2802 Retrain the model", "Other", "Retrain the model"),
    ("1:vm:vm.local", "Tidy up", "my-window"),      # the pane has no title, but you named the window
    ("0:vm:vm", "Tidy up", "Tidy up"),
    ("0:vm:me@vm: ~/code", "", "finance"),
    ("0:vm:\u2733 Claude Code", "", "finance"),
    (None, "Tidy up", "Tidy up"),
    (None, "", "finance"),
])
def test_what_a_run_is_called(pane, tab, expected):
    where = tmux.parse("%1:train:0.0:my-window", "/s", pane) if pane else None
    assert names.of({"tmux": where, "tab": tab, "project": "finance"}) == expected


def test_reading_tab_titles(cfg):
    path = config.CLAUDE_HOME / "projects/p" / f"{SID}.jsonl"
    path.parent.mkdir(parents=True)
    tabs = names.Tabs()
    assert tabs.title(SID) == ""
    with path.open("a") as file:
        file.write('{"type":"user"}\n{"type":"ai-title","aiTitle":"Fix tests"}\n')
        file.flush()
        assert tabs.title(SID) == "Fix tests"
        file.write('{"type":"custom-title","custom')  # half written
        file.flush()
        assert tabs.title(SID) == "Fix tests"
        file.write('Title":"Mine"}\n')
        file.flush()
        assert tabs.title(SID) == "Mine"
    assert tabs.title(SID, "From the app") == "From the app"
    assert tabs.title("../../etc") == ""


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
    monkeypatch.setattr(hooks, "SCRIPT", tmp_path / "dash/hook.sh")
    (backup,) = hooks.install("http://127.0.0.1:1", "key", "vm")
    assert json.loads(backup.read_text()) == before
    assert hooks.install("http://127.0.0.1:1", "key", "vm") == []  # running it twice adds nothing
    after = json.loads(settings.read_text())
    assert len(after["hooks"]["Stop"]) == 2 and after["model"] == "x"
    hooks.uninstall()
    assert json.loads(settings.read_text()) == before


def test_hook_script_is_harmless_when_the_dashboard_is_down(cfg, tmp_path, monkeypatch):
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
        assert await tmux.press_escape(where)
        run("send-keys", "-t", "work", "Enter")   # the terminal passes the line on at Enter
        await asyncio.sleep(0.5)
        assert out.read_text().replace("\r", "\n").endswith("\x1b\n")
    finally:
        run("kill-server")


async def code_for(dash):
    return (await (await dash.client.post("/api/phones/code", json={}, headers=dash.owner)).json())["code"]


async def phone_login(dash, code):
    """Sign in as an iPhone. Returns its headers, or None if it was refused."""
    dash.client.session.cookie_jar.clear()
    r = await dash.client.post("/api/login", json={"token": code}, headers={
        "User-Agent": "Mozilla/5.0 (iPhone)", "X-Forwarded-Proto": "https"})
    if r.status != 200:
        return None
    cookie = next(iter(r.cookies.values()))
    assert cookie["secure"] and cookie["httponly"]
    dash.client.session.cookie_jar.clear()
    return {"Cookie": f"{cookie.key}={cookie.value}"}


async def test_signing_in_on_a_phone(dash, cfg, monkeypatch):
    monkeypatch.setattr(push, "send", lambda *a: "")
    assert await phone_login(dash, "AAAAAAAA") is None  # no code has been made
    code = await code_for(dash)
    phone = await phone_login(dash, f"{code[:4].lower()}-{code[4:]} ")
    other = await phone_login(dash, code)
    assert phone and other and cfg["token"] not in phone["Cookie"]
    assert [p["name"] for p in dash.phones.list] == ["iPhone", "iPhone"]
    assert (await dash.client.get("/api/push", headers=phone)).status == 200
    # A phone can't let in others, or replace the key.
    for path in ("code", "off"):
        assert (await dash.client.post(f"/api/phones/{path}", json={}, headers=phone)).status == 401
    assert (await dash.client.post("/api/new-key", json={}, headers=phone)).status == 401

    for who, endpoint in ((phone, "https://push/1"), (other, "https://push/2")):
        await dash.client.post("/api/push", headers=who, json={
            "endpoint": endpoint, "keys": {"p256dh": "x", "auth": "y"}})
    # It is still signed in after a restart, and its secret isn't in the file.
    dash.save()
    saved = config.STATE.read_text()
    assert phone["Cookie"].split("=", 1)[1] not in saved
    assert server.Dashboard(cfg).phones.list == dash.phones.list

    # Signing one out also stops its alerts, and leaves the other alone.
    await dash.client.delete(f"/api/phones/{dash.phones.list[0]['id']}", headers=dash.owner)
    assert (await dash.client.get("/api/push", headers=phone)).status == 401
    assert (await dash.client.get("/api/push", headers=other)).status == 200
    assert [d["endpoint"] for d in dash.devices] == ["https://push/2"]
    await dash.client.post("/api/phones/off", json={}, headers=dash.owner)
    assert (await dash.client.get("/api/push", headers=other)).status == 401 and dash.devices == []


async def test_signing_out_closes_an_open_page(dash):
    phone = await phone_login(dash, await code_for(dash))
    stream = await dash.client.get("/api/stream", headers=phone)
    assert b'"runs"' in await stream.content.readline()
    await dash.client.post("/api/phones/off", json={}, headers=dash.owner)
    rest = await asyncio.wait_for(stream.content.read(), 3)  # it ends, and sends nothing more
    assert b'"runs"' not in rest


async def test_when_a_code_stops_working(dash):
    tracker = dash.phones
    code = tracker.new_code()
    assert [bool(tracker.sign_in(code, "")) for _ in range(phones.CODE_USES + 1)] == [True] * phones.CODE_USES + [False]
    code = tracker.new_code()
    for _ in range(phones.WRONG_TRIES):
        assert tracker.sign_in("nope", "") is None
    assert tracker.sign_in(code, "") is None
    code = tracker.new_code()
    tracker.code["until"] = 0
    assert tracker.sign_in(code, "") is None


async def test_a_new_key(dash, cfg):
    phone = await phone_login(dash, await code_for(dash))
    old = dash.owner
    assert (await dash.client.post("/api/new-key", json={}, headers=old)).status == 200
    for who in (old, phone):
        assert (await dash.client.get("/api/push", headers=who)).status == 401
    new = {"Authorization": f"Bearer {config.load()['token']}"}
    assert (await dash.client.get("/api/push", headers=new)).status == 200


TAILSCALE = """#!/bin/sh
echo "$*" >> "{log}"
case "$*" in
  "status --json") echo '{{"BackendState": "{state}", "CertDomains": {certs}, "Self": {{"DNSName": "vm.tail1.ts.net."}}}}';;
  "serve status --json") echo '{shared}';;
esac
"""


def test_link_does_not_offer_this_machines_own_name_to_ssh(cfg, monkeypatch, capsys):
    """Another computer cannot resolve the name this machine calls itself."""
    from claude_dash import __main__ as cli
    monkeypatch.setattr(cli.phones, "address", lambda _cfg: None)
    cli.link(cfg)
    out = capsys.readouterr().out
    assert f"ssh -L {cfg['port']}:127.0.0.1:{cfg['port']} USER@HOST" in out
    assert cfg["host_name"] not in out


def test_link_names_the_tailscale_address_when_it_is_shared(cfg, monkeypatch, capsys):
    from claude_dash import __main__ as cli
    monkeypatch.setattr(cli.phones, "address", lambda _cfg: "https://vm.tail1.ts.net")
    cli.link(cfg)
    assert "https://vm.tail1.ts.net" in capsys.readouterr().out


def test_connect_keeps_this_machine_working_when_the_hooks_fail(cfg, monkeypatch):
    """A failed hook write must not leave the machine with no dashboard at all."""
    from claude_dash import __main__ as cli
    removed = []
    monkeypatch.setattr(cli, "answers", lambda *a: True)
    monkeypatch.setattr(cli.service, "uninstall", lambda: removed.append("service"))
    monkeypatch.setattr(cli.hooks, "install", lambda *a: (_ for _ in ()).throw(OSError("read-only")))
    with pytest.raises(OSError):
        cli.connect(type("Args", (), {"url": "https://vm.tail1.ts.net/", "report_key": "key"}))
    assert removed == []


HAS_CERT = '["vm.tail1.ts.net"]'   # what Tailscale reports once HTTPS is enabled
NO_CERT = "null"                   # what it reports while the feature is off


@pytest.mark.parametrize("state, shared, says, shares, certs", [
    ("Running", "{}", "https://vm.tail1.ts.net", True, HAS_CERT),
    ("Running", "http://127.0.0.1:4000", "https://vm.tail1.ts.net", False, HAS_CERT),  # already shared
    ("Running", "http://127.0.0.1:9999", "already shares something else", False, HAS_CERT),
    ("NeedsLogin", "{}", "set up Tailscale first", False, NO_CERT),
    # The network has no certificate yet, so a phone cannot open an https address.
    ("Running", "{}", "Enable HTTPS", False, NO_CERT),
])
def test_the_phone_command(cfg, tmp_path, monkeypatch, capsys, state, shared, says, shares, certs):
    if shared != "{}":
        shared = json.dumps({"Web": {"vm.tail1.ts.net:443": {"Handlers": {"/": {"Proxy": shared}}}}})
    fake, log = tmp_path / "bin/tailscale", tmp_path / "log"
    fake.parent.mkdir()
    fake.write_text(TAILSCALE.format(log=log, state=state, shared=shared, certs=certs))
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}:{os.environ['PATH']}")
    monkeypatch.setattr(phones, "_ask", lambda *a: {"code": "ABCDEFGH"})
    try:
        phones.command(type("Args", (), {"off": False}))
        output = capsys.readouterr().out
        assert "ABCD-EFGH" in output
    except SystemExit as stopped:
        output = str(stopped.code)
    assert says in output
    assert ("serve --bg 4000" in log.read_text()) == shares


async def test_an_alert_a_phone_can_read(cfg, aiohttp_server):
    """Send through a stand-in for Apple's service, then unlock it as the phone would."""
    import base64
    import http_ece
    from aiohttp import web
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key, auth, got = ec.generate_private_key(ec.SECP256R1()), os.urandom(16), {}

    async def receive(request):
        got.update(headers=request.headers, body=await request.read())
        return web.Response(status=got.get("status", 201))

    app = web.Application()
    app.router.add_post("/x", receive)
    service = await aiohttp_server(app)
    public = key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    device = {"endpoint": str(service.make_url("/x")), "by": "some-phone", "keys": {
        "p256dh": base64.urlsafe_b64encode(public).decode(), "auth": base64.urlsafe_b64encode(auth).decode()}}
    run = {"id": SID, "project": "finance", "turn_started": time.time() - 65}
    body = push.message(run, "permission")
    assert await push.send_all(cfg, [device], body) == [device]
    assert json.loads(http_ece.decrypt(got["body"], private_key=key, auth_secret=auth)) == body
    assert got["headers"]["Urgency"] == "high" and b"finance" not in got["body"]
    got["status"] = 403
    assert "403" in await asyncio.to_thread(push.send, cfg, device, body)
    assert await push.send_all(cfg, [device], body) == [device]
    got["status"] = 410  # the phone has turned alerts off
    assert await push.send_all(cfg, [device], body) == []


async def test_following_runs_around_tmux(dash, cfg, tmp_path, monkeypatch):
    fake = tmp_path / "bin/tmux"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\ncase \"$*\" in *pane_title*) printf '%%1:0:vm:Fix: it\\n%%2:0:vm:Plots\\n';; "
                    "*) printf '%%1:0:4.0:a: b\\n%%2:0:1.1:claude\\n';; esac\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}:{os.environ['PATH']}")
    sessions = config.CLAUDE_HOME / "sessions"
    sessions.mkdir(parents=True)
    def session(name, **fields):
        (sessions / f"{name}.json").write_text(json.dumps({"pid": os.getpid(), "status": "busy", **fields}))
    at = lambda: run["tmux"] and (run["tmux"]["window"], run["tmux"]["pane"], run["tmux"]["title"])

    # Its window moved from 2 to 4 since the last event.
    run = await send(dash, "UserPromptSubmit", prompt="go", headers={"X-Dash-Tmux": "%1:0:2.0:x", "X-Dash-Socket": "/s"})
    session("own", sessionId=SID, kind="interactive", tmux="0:@1.%1")
    await dash.follow_panes(server.live_sessions())
    assert at() == (4, 0, "Fix: it") and run["tmux"]["socket"] == "/s"

    # A background run has the place of the Claude that shows it, until that closes.
    session("own", sessionId=SID, kind="bg", jobId="job")
    session("viewer", sessionId="other", kind="interactive", tmux="0:@1.%2", parkedJobId="job")
    await dash.follow_panes(server.live_sessions())
    assert at() == (1, 1, "Plots")
    (sessions / "viewer.json").unlink()
    await dash.follow_panes(server.live_sessions())
    assert run["tmux"] is None


def test_quitting_and_opening_the_window(cfg, monkeypatch, capsys):
    from claude_dash import service, window
    jobs = []
    monkeypatch.setattr(service, "MAC", True)
    monkeypatch.setattr(window, "_build", lambda: True)
    monkeypatch.setattr(service, "start_job", lambda label, _settings: jobs.append("start"))
    monkeypatch.setattr(service, "stop_job", lambda label: jobs.append("stop"))
    action = lambda name: window.command(type("Args", (), {"action": name}))
    action("quit")
    window.install(config.load())  # what ./dash install does: it must stay closed
    assert jobs == ["stop"] and config.load()["window_off"]
    action("open")
    assert jobs == ["stop", "start"] and not config.load()["window_off"]


def test_the_command_for_any_folder(tmp_path, monkeypatch):
    from claude_dash import shortcut
    monkeypatch.setattr(shortcut, "COMMAND", tmp_path / "bin/claude-dash")
    shortcut.install()
    out = subprocess.run([shortcut.COMMAND, "--help"], capture_output=True, text=True, cwd=tmp_path).stdout
    assert "quit" in out and "run" in out
    shortcut.uninstall()
    assert not shortcut.COMMAND.exists()
    shortcut.COMMAND.write_text("someone else's")  # never replaced or removed
    shortcut.install()
    shortcut.uninstall()
    assert shortcut.COMMAND.read_text() == "someone else's"


CODEX = {"X-Dash-Agent": "codex"}


async def test_a_codex_run(dash, cfg, tmp_path):
    """Codex sends the same events as Claude, and says which process it is."""
    here = cfg["host_name"]
    mine = {**CODEX, "X-Dash-Pid": str(os.getpid())}
    run = await send(dash, "UserPromptSubmit", mine, prompt="Fix the tests", turn_id="t1")
    assert (run["agent"], run["pid"], dash.runs.view()[0]["agent"]) == ("codex", os.getpid(), "codex")
    assert dash.live()[SID]["pid"] == os.getpid()  # open, as its process is alive

    await send(dash, "PreToolUse", mine, tool_name="update_plan", tool_input={"plan": [
        {"step": "Find the bug", "status": "completed"}, {"step": "Fix it", "status": "in_progress"}]})
    await send(dash, "PostToolUse", mine, tool_name="update_plan", tool_input={"plan": [
        {"step": "Find the bug", "status": "completed"}, {"step": "Fix it", "status": "in_progress"}]})
    assert [t["subject"] for t in run["tasks"].values()] == ["Find the bug", "Fix it"]
    patch = "*** Begin Patch\n*** Update File: src/app.py\n@@\n-a\n+b\n*** Add File: notes.md\n+x\n*** End Patch"
    await send(dash, "PreToolUse", mine, tool_name="apply_patch", tool_input={"command": patch})
    assert run["activity"] == "Editing app.py and 1 more"

    # A permission prompt is shown, but only the terminal can answer it.
    await send(dash, "PreToolUse", mine, tool_name="Bash", tool_input={"command": "git push"})
    await send(dash, "PermissionRequest", mine, tool_name="Bash", tool_input={"command": "git push"})
    assert (run["status"], run["request"]["id"], run["request"]["detail"]) == ("needs_you", None, "git push")
    await send(dash, "PostToolUse", mine, tool_name="Bash", tool_input={"command": "git push"})
    assert (run["status"], run["request"]) == ("running", None)
    await send(dash, "PermissionRequest", mine, tool_name="Bash", tool_input={"command": "rm x"})
    await send(dash, "PreToolUse", mine, tool_name="Bash", tool_input={"command": "ls"})  # denied, and it moved on
    assert (run["status"], run["request"], run["activity"]) == ("running", None, "ls")

    await send(dash, "Stop", mine, last_assistant_message="All fixed")
    assert (run["status"], run["thread"][-1]["text"]) == ("done", "All fixed")
    await send(dash, "UserPromptSubmit", mine, prompt="more")
    await send(dash, "Interrupt", mine)
    assert (run["status"], run["activity"]) == ("done", "Interrupted")

    # Its name comes from Codex's own list of sessions; the pane title drops the folder.
    (tmp_path / "codex").mkdir()
    (tmp_path / "codex/session_index.jsonl").write_text(
        json.dumps({"id": SID, "thread_name": "Old"}) + "\n" + json.dumps({"id": SID, "thread_name": "Fix tests"}) + "\n")
    dash.name_tabs(dash.live())
    assert dash.runs.view()[0]["name"] == "Fix tests"
    run["tmux"] = tmux.parse("%1:0:5.0:node", "", "0:vm:\u2827 Add plugin | finance")
    assert dash.runs.view()[0]["name"] == "Add plugin"

    # A Codex that goes away without a word is noticed, as with Claude.
    await send(dash, "UserPromptSubmit", mine, prompt="again")
    run["pid"] = 2 ** 22 + 12345  # no such process
    assert SID not in dash.live()
    assert [k for _, k in dash.runs.tick(dash.live(), here)] == ["failed"]
    assert (run["open"], run["pid"]) == (False, None)


async def test_replying_to_codex(dash, cfg, tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    event = {"session_id": SID, "cwd": str(work), "hook_event_name": "UserPromptSubmit", "prompt": "go"}
    mine = {**dash.reporter, **CODEX, "X-Dash-Pid": str(os.getpid())}
    await dash.client.post("/api/event", json=event, headers=mine)
    await dash.client.post("/api/event", json={**event, "hook_event_name": "Stop"}, headers=mine)
    run = dash.runs.runs[SID]

    async def reply(text):
        r = await dash.client.post(f"/api/runs/{SID}/reply", json={"prompt": text}, headers=dash.owner)
        return r.status, await r.json()

    # Open, but not in a tmux pane we can type into.
    status, body = await reply("carry on")
    assert status == 409 and "outside tmux" in body["error"]

    # Open in tmux: typed into the pane.
    typed = []
    run["tmux"] = tmux.parse("%1:0:5.0:node", "", "")
    monkeypatch.setattr(tmux, "codex_is_in_pane", lambda where: asyncio.sleep(0, True))
    monkeypatch.setattr(tmux, "type_into", lambda where, text: asyncio.sleep(0, typed.append(text) or True))
    assert (await reply("carry on"))[0] == 200 and typed == ["carry on"]
    # Codex takes both through its /model command.
    monkeypatch.setattr(runner, "SETTLE", 0)
    (tmp_path / "codex").mkdir()
    (tmp_path / "codex/models_cache.json").write_text(json.dumps({"models": [
        {"slug": "gpt-9", "visibility": "list"}, {"slug": "secret", "visibility": "hide"}]}))
    assert models.codex() == ["gpt-9"]
    r = await dash.client.post(f"/api/runs/{SID}/reply", headers=dash.owner,
                               json={"prompt": "more", "model": "gpt-9", "effort": "low"})
    assert r.status == 200 and typed[1:] == ["/model gpt-9", "/model --reasoning=low", "more"]
    # Its /fast only flips, so it is typed when the speed Codex reports is not the one wanted.
    async def fast(wanted):
        del typed[:]
        await dash.client.post(f"/api/runs/{SID}/reply", headers=dash.owner, json={"prompt": "x", "fast": wanted})
        return typed
    assert await fast(False) == ["x"] and await fast(True) == ["/fast", "x"] and await fast(True) == ["x"]
    run["using"] = {"model": "gpt-9", "effort": "low", "fast": False}  # switched off in the terminal
    assert await fast(True) == ["/fast", "x"] and await fast(False) == ["/fast", "x"]

    # Closed: the same conversation carries on through codex exec.
    fake = tmp_path / "bin/codex"
    fake.parent.mkdir()
    fake.write_text(f"#!/bin/sh\necho \"$*\" > '{tmp_path}/args'\ncat > '{tmp_path}/prompt'\npwd > '{tmp_path}/where'\necho Done that\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}:{os.environ['PATH']}")
    run["pid"], run["open"] = None, False
    r = await dash.client.post(f"/api/runs/{SID}/reply", headers=dash.owner,
                               json={"prompt": "and the docs", "model": "gpt-9", "effort": "high"})
    assert r.status == 200
    assert (run["status"], run["managed"], run["thread"][-1]["text"]) == ("running", True, "and the docs")
    await dash.runner.jobs[SID]
    assert (tmp_path / "args").read_text().split() == [
        "exec", "resume", "--skip-git-repo-check", "-m", "gpt-9", "-c", 'model_reasoning_effort="high"',
        "-c", 'service_tier="default"', SID, "-"]
    assert (tmp_path / "prompt").read_text() == "and the docs"
    assert Path((tmp_path / "where").read_text().strip()).resolve() == work.resolve()
    assert (run["status"], run["managed"], run["thread"][-1]["text"]) == ("done", False, "Done that")


async def test_choosing_a_model_and_effort(dash, tmp_path, monkeypatch):
    event = {"session_id": SID, "cwd": str(tmp_path), "hook_event_name": "UserPromptSubmit", "prompt": "go"}
    await dash.client.post("/api/event", json=event, headers=dash.reporter)
    await dash.client.post("/api/event", json={**event, "hook_event_name": "Stop"}, headers=dash.reporter)
    run = dash.runs.runs[SID]
    run["tmux"], typed = tmux.parse("%1:0:5.0:node", "", ""), []
    monkeypatch.setattr(dash, "live", lambda: {SID: {"pid": os.getpid()}})
    monkeypatch.setattr(tmux, "claude_is_in_pane", lambda where, pid: asyncio.sleep(0, True))
    monkeypatch.setattr(tmux, "type_into", lambda where, text: asyncio.sleep(0, typed.append(text) or True))
    monkeypatch.setattr(runner, "SETTLE", 0)

    async def reply(**choice):
        r = await dash.client.post(f"/api/runs/{SID}/reply", json={"prompt": "next", **choice}, headers=dash.owner)
        return r.status

    # Only an offered name is ever typed into the terminal.
    assert await reply(model="opus; rm -rf ~") == 409 and await reply(effort="huge") == 409 and typed == []
    assert await reply(model="opus", effort="") == 200 and typed == ["/model opus", "next"]
    # The same choice again is not typed twice, and "as it is" types nothing.
    assert await reply(model="opus", effort="low") == 200 and typed[2:] == ["/effort low", "next"]
    assert (run["model"], run["effort"]) == ("opus", "low")
    # Ultracode is a switch. Claude turns it off when the effort changes, so it is typed after that.
    assert await reply(ultra=True) == 200 and typed[4:] == ["/effort ultracode", "next"] and run["ultra"]
    assert await reply(effort="high", ultra=True) == 200 and typed[6:] == ["/effort high", "/effort ultracode", "next"]
    assert await reply(ultra=True) == 200 and typed[9:] == ["next"]
    assert await reply(ultra=False) == 200 and typed[10:] == ["/effort ultracode off", "next"] and not run["ultra"]


def test_codex_hooks(cfg, tmp_path, monkeypatch):
    monkeypatch.setattr(hooks, "SCRIPT", tmp_path / "dash/hook.sh")
    codex = tmp_path / "codex/hooks.json"
    hooks.install("http://127.0.0.1:1", "key", "vm")
    assert not codex.exists()  # Codex isn't used on this machine
    codex.parent.mkdir()
    before = {"hooks": {"SessionStart": [{"matcher": "startup", "hooks": [{"type": "command", "command": "echo hi"}]}]}}
    codex.write_text(json.dumps(before))
    (backup,) = hooks.install("http://127.0.0.1:1", "key", "vm")
    assert json.loads(backup.read_text()) == before
    after = json.loads(codex.read_text())["hooks"]
    assert len(after["SessionStart"]) == 2 and after["SessionStart"][0] == before["hooks"]["SessionStart"][0]
    ours = after["PermissionRequest"][0]["hooks"][0]
    assert ours["command"].endswith("hook.sh' codex always") and ours["timeout"] == 5  # reported, never held
    assert after["SessionEnd"][0]["hooks"][0]["timeout"] == 3
    hooks.uninstall()
    assert json.loads(codex.read_text()) == before


def test_usage_and_context(cfg, tmp_path, monkeypatch):
    # Codex writes both allowances and its context into the session file.
    count = {"type": "token_count", "info": {"last_token_usage": {"total_tokens": 95_000}, "model_context_window": 475_000},
             "rate_limits": {"primary": {"used_percent": 37.0, "window_minutes": 300, "resets_at": time.time() + 60},
                             "secondary": {"used_percent": 6.0, "window_minutes": 10080, "resets_at": 1}}}
    folder = tmp_path / "codex/sessions/2026/12/29"
    folder.mkdir(parents=True)
    (folder / f"rollout-2026-12-29T11-15-15-{SID}.jsonl").write_text(
        json.dumps({"payload": {"type": "other"}}) + "\n" + json.dumps({"payload": count}) + "\nnot json\n")
    seen = usage.Usage()
    codex = {"id": SID, "agent": "codex", "open": True, "window": None}
    seen.refresh([codex])
    assert codex["context"] == 20
    # An allowance that has reset since it was read says nothing, so it is left out.
    assert [(limit["name"], limit["left"]) for limit in seen.view()["codex"]] == [("5 hours", 63)]

    # Claude tells only its status line, which status.sh keeps in a file.
    hooks.install("http://127.0.0.1:1", "key", "vm")
    told = {"session_id": "abc-1", "context_window": {"total_input_tokens": 250_000, "context_window_size": 1_000_000},
            "rate_limits": {"five_hour": {"used_percentage": 23.5, "resets_at": time.time() + 60},
                            "seven_day": {"used_percentage": 41.2}}}
    subprocess.run([str(config.HOME / "status.sh")], input=json.dumps(told).encode(), check=True)
    claude = {"id": "abc-1", "agent": "claude", "open": True, "window": None}
    seen.refresh([claude])
    assert claude["context"] == 25
    assert [(limit["name"], limit["left"]) for limit in seen.view()["claude"]] == [("5 hours", 76), ("week", 59)]

    # Without a status line the session file gives the tokens, and a hook gave the window's size.
    (tmp_path / "claude/projects/p").mkdir(parents=True)
    (tmp_path / "claude/projects/p/abc-2.jsonl").write_text(json.dumps({"type": "assistant", "message": {"usage": {
        "input_tokens": 2, "cache_read_input_tokens": 99_998, "cache_creation_input_tokens": 0}}}) + "\n")
    plain = {"id": "abc-2", "agent": "claude", "open": True, "window": 500_000}
    seen.refresh([plain])
    assert plain["context"] == 20


def test_the_status_line_keeps_yours(cfg, tmp_path, monkeypatch):
    settings = tmp_path / "claude/settings.json"
    settings.parent.mkdir()
    mine = {"statusLine": {"type": "command", "command": "echo mine", "padding": 2}}
    settings.write_text(json.dumps(mine))
    monkeypatch.setattr(hooks, "SCRIPT", tmp_path / "dash/hook.sh")
    hooks.install("http://127.0.0.1:1", "key", "vm")
    hooks.install("http://127.0.0.1:1", "key", "vm")  # twice must not lose yours
    line = json.loads(settings.read_text())["statusLine"]
    assert "status.sh" in line["command"] and line["padding"] == 2
    shown = subprocess.run(["sh", "-c", line["command"]], input=b'{"session_id": "abc"}', capture_output=True)
    assert shown.stdout == b"mine\n" and (tmp_path / "dash/status/abc.json").exists()
    hooks.uninstall()
    assert json.loads(settings.read_text()) == mine


async def test_an_answer_carries_the_steps_that_led_to_it(dash):
    run = await send(dash, "UserPromptSubmit", prompt="go")
    await send(dash, "PreToolUse", tool_name="Bash", tool_input={"command": "ls"})
    await send(dash, "PreToolUse", tool_name="Edit", tool_input={"file_path": "/w/app.py"})
    await send(dash, "PreToolUse", tool_name="TodoWrite", tool_input={})  # the task list shows these
    await send(dash, "PreToolUse", tool_name="Read", tool_input={"file_path": "/w/x.py"}, agent_id="a1")  # a subagent's
    await send(dash, "Stop", last_assistant_message="Done.")
    assert run["thread"][-1]["steps"] == [["command", "ls"], ["edit", "Editing app.py"]]
    await send(dash, "UserPromptSubmit", prompt="again")
    await send(dash, "Stop", last_assistant_message="Nothing to do.")
    assert "steps" not in run["thread"][-1] and "steps" not in run["thread"][-2]


async def test_a_new_session_replaces_the_old_one_in_its_pane(dash):
    def event(run_id, name, pane, **more):
        dash.runs.event({"session_id": run_id, "cwd": "/w", "hook_event_name": name, **more}, "vm",
                        {"pane_id": pane, "session": "0", "window": 0, "pane": 0, "window_name": "x"}, "codex")
    event("old", "UserPromptSubmit", "%6", prompt="go")
    event("busy", "UserPromptSubmit", "%7", prompt="go")
    event("new", "SessionStart", "%6")
    assert "old" in dash.runs.runs  # still working, so it is not the same work restarted
    event("old", "Stop", "%6", last_assistant_message="Done.")
    event("new", "UserPromptSubmit", "%6", prompt="again")
    assert sorted(dash.runs.runs) == ["busy", "new"]


async def test_starting_a_codex_run(dash, tmp_path, monkeypatch):
    script = tmp_path / "codex"
    script.write_text("""#!/bin/sh
echo "$@" > "$0.args"; cat > "$0.prompt"
echo '{"type":"thread.started","thread_id":"c0de"}'
echo '{"type":"item.completed","item":{"type":"agent_message","text":"All done."}}'
""")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setattr(models, "codex", lambda: ["gpt-9"])
    r = await dash.client.post("/api/runs", headers=dash.owner, json={
        "cwd": str(tmp_path), "prompt": "go", "agent": "codex", "model": "gpt-9", "effort": "low", "ultra": True})
    assert (await r.json())["id"] == "c0de"
    run = dash.runs.runs["c0de"]
    await dash.runner.jobs["c0de"]
    assert (run["agent"], run["model"], run["ultra"], run["status"]) == ("codex", "gpt-9", False, "done")
    assert [m["text"] for m in run["thread"]] == ["go", "All done."]
    assert (tmp_path / "codex.args").read_text().split()[:4] == ["exec", "--json", "--skip-git-repo-check", "-m"]
    assert (tmp_path / "codex.prompt").read_text() == "go"


async def test_a_name_of_your_own(dash, tmp_path):
    pane = {**dash.reporter, "X-Dash-Tmux": "%1:0:5.0:node", "X-Dash-Socket": "/s"}
    event = {"session_id": SID, "cwd": str(tmp_path), "hook_event_name": "UserPromptSubmit", "prompt": "go"}
    await dash.client.post("/api/event", json=event, headers=pane)
    name = lambda label: dash.client.post(f"/api/runs/{SID}/label", headers=dash.owner, json={"label": label})
    shown = lambda: next(r for r in dash.runs.view() if r["id"] == SID)
    assert (await name("  Petal   benchmark ")).status == 200
    assert shown()["name"] == "Petal benchmark" and shown()["tmux"]["window"] == 5   # the position stays
    # A new session in the same pane keeps the name.
    await dash.client.post("/api/event", json={**event, "hook_event_name": "Stop"}, headers=pane)
    other = "22222222-2222-2222-2222-222222222222"
    await dash.client.post("/api/event", json={**event, "session_id": other}, headers=pane)
    assert SID not in dash.runs.runs and dash.runs.runs[other]["label"] == "Petal benchmark"
    # Empty goes back to the automatic name.
    await dash.client.post(f"/api/runs/{other}/label", headers=dash.owner, json={"label": ""})
    assert next(r for r in dash.runs.view() if r["id"] == other)["name"] == tmp_path.name


async def test_codex_sessions_that_report_one_pane(dash, tmp_path, monkeypatch):
    """Codex runs every session's hooks from one helper, so both report the first session's pane."""
    first, second = SID, "22222222-2222-2222-2222-222222222222"
    (tmp_path / "codex").mkdir(exist_ok=True)
    (tmp_path / "codex/session_index.jsonl").write_text(
        json.dumps({"id": first, "thread_name": "Fix A"}) + "\n" + json.dumps({"id": second, "thread_name": "Fix B"}) + "\n")
    shared = {**dash.reporter, "X-Dash-Agent": "codex", "X-Dash-Pid": str(os.getpid()), "X-Dash-Socket": "/s",
              "X-Dash-Tmux": "%1:0:0.0:node", "X-Dash-Title": "0:vm:Fix A | proj"}
    event = {"session_id": first, "cwd": str(tmp_path), "hook_event_name": "UserPromptSubmit", "prompt": "a"}
    await dash.client.post("/api/event", json=event, headers=shared)
    await dash.client.post("/api/event", json={**event, "hook_event_name": "Stop"}, headers=shared)
    await dash.client.post("/api/event", json={**event, "session_id": second, "prompt": "b"}, headers=shared)
    runs = dash.runs.runs
    assert runs[first]["tmux"]["pane_id"] == "%1"   # still listed, on its own pane
    assert runs[second]["tmux"] is None             # not on the first session's pane

    def pane(pane_id, index, title):
        return {"pane_id": pane_id, "session": "0", "window": index, "pane": 0, "window_name": "node",
                "socket": "/s", "title": title, "host": "vm", "named": False}
    panes = {"%1": pane("%1", 0, "Fix A | proj"), "%2": pane("%2", 1, "⠋ Fix B | proj")}
    monkeypatch.setattr(tmux, "panes", lambda socket: asyncio.sleep(0, panes if socket == "/s" else {}))
    dash.name_tabs(dash.live())
    await dash.place_codex(dash.live())
    assert (runs[first]["tmux"]["pane_id"], runs[second]["tmux"]["pane_id"]) == ("%1", "%2")
    # A new session in the first pane: the pane's title moves on, and the old run steps off it.
    panes["%1"] = pane("%1", 0, "Something new | proj")
    await dash.place_codex(dash.live())
    assert runs[first]["tmux"]["pane_id"] == "%1"   # no other run claims it, so it stays
    third = "33333333-3333-3333-3333-333333333333"
    with (tmp_path / "codex/session_index.jsonl").open("a") as index:
        index.write(json.dumps({"id": third, "thread_name": "Something new"}) + "\n")
    await dash.client.post("/api/event", json={**event, "session_id": third, "prompt": "c"},
                           headers={**shared, "X-Dash-Title": "0:vm:Something new | proj"})
    dash.name_tabs(dash.live())
    await dash.place_codex(dash.live())
    assert first not in runs and runs[third]["tmux"]["pane_id"] == "%1"   # one session per pane


async def test_a_run_goes_when_its_pane_is_closed(dash, tmp_path, monkeypatch):
    def start(session, pane):
        return dash.client.post("/api/event", headers={**dash.reporter, "X-Dash-Tmux": pane, "X-Dash-Socket": "/s"}, json={
            "session_id": session, "cwd": str(tmp_path), "hook_event_name": "UserPromptSubmit", "prompt": "go"})
    other = "22222222-2222-2222-2222-222222222222"
    await start(SID, "%1:0:0.0:node")
    await start(other, "%2:0:1.0:node")
    await dash.client.post("/api/event", headers=dash.reporter, json={      # one that is not in tmux
        "session_id": "33333333-3333-3333-3333-333333333333", "cwd": str(tmp_path),
        "hook_event_name": "UserPromptSubmit", "prompt": "go"})
    # tmux does not answer: nothing is known, so nothing goes.
    monkeypatch.setattr(tmux, "pane_ids", lambda socket: asyncio.sleep(0, None))
    await dash.drop_closed_panes()
    assert len(dash.runs.runs) == 3
    monkeypatch.setattr(tmux, "pane_ids", lambda socket: asyncio.sleep(0, {"%2"}))
    await dash.drop_closed_panes()
    assert SID not in dash.runs.runs and other in dash.runs.runs and len(dash.runs.runs) == 2


async def test_a_finished_run_is_marked_until_opened(dash, tmp_path):
    event = {"session_id": SID, "cwd": str(tmp_path), "hook_event_name": "UserPromptSubmit", "prompt": "go"}
    send = lambda **more: dash.client.post("/api/event", json={**event, **more}, headers=dash.reporter)
    await send()
    assert not dash.runs.runs[SID]["unread"]
    await send(hook_event_name="Stop")
    assert dash.runs.view()[0]["unread"]
    assert (await dash.client.post(f"/api/runs/{SID}/seen", headers=dash.owner, json={})).status == 200
    assert not dash.runs.runs[SID]["unread"]
    await send(hook_event_name="Stop")          # nothing new has finished
    assert not dash.runs.runs[SID]["unread"]
    await send()
    await send(hook_event_name="Stop")
    await send()                                # a new turn clears the mark too
    assert not dash.runs.runs[SID]["unread"]


def test_kubernetes_jobs(monkeypatch):
    now = time.time()
    stamp = lambda ago: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - ago))
    def job(name, status, owners=()):
        return {"kind": "Job", "metadata": {"name": name, "namespace": "ns", "ownerReferences": list(owners)},
                "status": status, "spec": {"template": {"spec": {
                    "nodeSelector": {"node.kubernetes.io/instance-type": "Standard_NC8as_T4_v3"},
                    "containers": [{"resources": {"limits": {"nvidia.com/gpu": "1"}, "requests": {"cpu": "3", "memory": "24Gi"}}}]}}}}
    items = [
        job("train", {"active": 1, "startTime": stamp(600)}),
        job("old", {"completionTime": stamp(7200), "startTime": stamp(9000), "conditions": [{"type": "Complete", "status": "True"}]}),
        job("built", {"completionTime": stamp(60), "startTime": stamp(90), "conditions": [{"type": "Complete", "status": "True"}]}),
        job("queued", {"startTime": stamp(30)}),
        job("reaper", {"active": 1}, [{"kind": "CronJob", "name": "reaper"}]),
        {"kind": "Pod", "metadata": {"name": "train-abc", "ownerReferences": [{"kind": "Job", "name": "train"}]},
         "status": {"phase": "Running", "startTime": stamp(590)}},
        {"kind": "Pod", "metadata": {"name": "queued-xyz", "ownerReferences": [{"kind": "Job", "name": "queued"}]},
         "status": {"phase": "Pending", "containerStatuses": [{"state": {"waiting": {"reason": "ContainerCreating"}}}]}},
    ]
    def kubectl(target, *command):
        if command[0] == "get":
            return json.dumps({"items": items})
        if command[0] == "top":
            return "train-abc   1013m   2329Mi\n"
        return "T0 up to 10 epochs\nepoch 2/10 | batch 6,093/30,467 | loss 0.41\n"
    monkeypatch.setattr(pods, "kubectl", kubectl)
    monkeypatch.setattr(pods.shutil, "which", lambda name: "/bin/kubectl")
    seen = pods.Pods()
    seen.refresh([{"context": "c", "namespace": "ns"}])
    by_name = {j["name"]: j for j in seen.jobs}
    assert set(by_name) == {"train", "built", "queued"}        # not the old one, not the scheduled one
    train = by_name["train"]
    assert (train["state"], train["pod"], train["progress"]) == ("running", "train-abc", 6093 / 30467)
    assert train["doing"].startswith("epoch 2/10")
    assert train["using"] == "1 GPU · Standard_NC8as_T4_v3 · 1.0 of 3 CPU cores · 2.3 of 24 GB"
    assert (by_name["built"]["state"], by_name["queued"]["state"], by_name["queued"]["doing"]) == ("finished", "waiting", "ContainerCreating")
    # A cluster that stops answering keeps what was last seen.
    monkeypatch.setattr(pods, "kubectl", lambda target, *command: None)
    seen.refresh([{"context": "c", "namespace": "ns"}])
    assert len(seen.jobs) == 3
    run = {"id": "r1", "updated": 1, "activity": "", "steps": [["command", "kubectl logs job/train"]], "thread": []}
    assert [j["run"] for j in seen.view([run]) if j["name"] == "train"] == ["r1"]
    seen.refresh([])
    assert seen.jobs == []


def test_jobs_of_one_run_and_its_folder(monkeypatch, tmp_path):
    now = time.time()
    stamp = lambda ago: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - ago))
    def job(name, run, status):
        return {"kind": "Job", "metadata": {"name": name, "namespace": "ns"}, "status": status,
                "spec": {"template": {"spec": {"containers": [{"env": [{"name": "RUN_ID", "value": run}]}]}}}}
    items = [job("train-a1", "bench-r3", {"active": 1, "startTime": stamp(600)}),
             job("probe", "../etc", {"active": 1, "startTime": stamp(20)}),
             {"kind": "Pod", "metadata": {"name": "train-a1-x", "ownerReferences": [{"kind": "Job", "name": "train-a1"}]},
              "status": {"phase": "Running", "startTime": stamp(590)}}]
    def kubectl(target, *command):
        return json.dumps({"items": items}) if command[0] == "get" else "" if command[0] == "top" else "line one\nepoch 2/10\n"
    monkeypatch.setattr(pods, "kubectl", kubectl)
    monkeypatch.setattr(pods.shutil, "which", lambda name: "/bin/kubectl")
    target = {"context": "c", "namespace": "ns", "run_env": "RUN_ID", "run_folder": str(tmp_path / "{run}")}
    seen = pods.Pods()
    assert seen.refresh([target]) == []                      # nothing has ended yet
    train, probe = (next(j for j in seen.jobs if j["name"] == name) for name in ("train-a1", "probe"))
    assert (train["group"], train["folder"], train["tail"]) == ("bench-r3", str(tmp_path / "bench-r3"), ["line one", "epoch 2/10"])
    assert (probe["group"], probe["folder"]) == ("", "")      # a name that is not a plain name is not put in a path
    # A command an agent left running that names the job, or its run, is shown as watching it.
    run = {"id": "r1", "updated": 1, "activity": "", "steps": [], "thread": [], "jobs": {
        "b1": {"id": "b1", "what": "Wait for training", "command": "until kubectl get job train-a1; do sleep 60; done", "ended": None},
        "b2": {"id": "b2", "what": "Old", "command": "kubectl logs job/train-a1", "ended": now}}}
    shown = next(j for j in seen.view([run]) if j["name"] == "train-a1")
    assert shown["watchers"] == [{"run": "r1", "id": "b1", "what": "Wait for training"}] and "tail" not in shown
    # When it finishes, the next look reports it once.
    items[0] = job("train-a1", "bench-r3", {"completionTime": stamp(1), "startTime": stamp(600), "conditions": [{"type": "Failed", "status": "True"}]})
    assert [(j["name"], j["state"]) for j in seen.refresh([target])] == [("train-a1", "failed")]
    assert seen.refresh([target]) == []
    alert = push.work_message("K8s job", "train-a1", True, 3720, "", "c/ns/train-a1")
    assert alert == {"title": "K8s job · train-a1", "body": "Failed after 1 h 2 min", "run": "", "work": "c/ns/train-a1"}


async def test_a_run_folder_is_read_but_nothing_outside_it(dash, tmp_path):
    folder = tmp_path / "bench-r3"
    (folder / "logs").mkdir(parents=True)
    (folder / "results").mkdir()
    (folder / "INSTRUCTION.md").write_text("# Aim\nCompare the two.")
    (folder / "results" / "found.md").write_text("ok")
    (folder / "job.json").write_text("{}")
    (tmp_path / "secret.md").write_text("not yours")
    (folder / "link.md").symlink_to(tmp_path / "secret.md")
    dash.pods.jobs = [{"id": "c/ns/train", "name": "train", "folder": str(folder), "tail": ["epoch 2/10"]},
                      {"id": "c/ns/bare", "name": "bare", "folder": "", "tail": []}]
    get = lambda url, **query: dash.client.get(url, params=query, headers=dash.owner)
    found = await (await get("/api/jobs/folder", job="c/ns/train")).json()
    assert found["folder"] == str(folder) and found["tail"] == ["epoch 2/10"]
    assert found["entries"] == ["logs/", "results/", "INSTRUCTION.md", "job.json", "link.md"]
    assert [n["path"] for n in found["notes"]] == ["INSTRUCTION.md", "link.md", "results/found.md"]
    assert (await (await get("/api/jobs/note", job="c/ns/train", path="INSTRUCTION.md")).json())["text"].startswith("# Aim")
    for path in ("job.json", "../secret.md", "link.md", str(tmp_path / "secret.md"), "missing.md"):
        assert (await get("/api/jobs/note", job="c/ns/train", path=path)).status == 409, path
    assert (await get("/api/jobs/folder", job="c/ns/bare")).status == 409      # no folder set for it
    assert (await get("/api/jobs/folder", job="c/ns/gone")).status == 409
    assert (await dash.client.get("/api/jobs/folder", params={"job": "c/ns/train"})).status == 401   # not signed in


def test_how_far_a_job_is():
    assert jobs.progress("epoch 2/10 | batch 6,093/30,467") == 6093 / 30467
    assert jobs.progress("saved 2026/12/31") is None
    assert jobs.progress("epoch 1\nstep 120/500 loss 0.3\n") == 0.24
    assert jobs.progress("Training:  45%|████      | 9/20 [00:10<00:12]") == 0.45
    assert jobs.progress("epoch 3 of 10") == 0.3
    assert jobs.progress("saved to runs/2026/12/31, lr 1e-3") is None
    assert jobs.last_line("a\n\x1b[32m 10%|#\r 20%|##\n\n") == "20%|##"


async def test_a_background_job(dash, tmp_path):
    output = tmp_path / "b1.output"
    event = {"session_id": SID, "cwd": str(tmp_path), "hook_event_name": "UserPromptSubmit", "prompt": "train"}
    await dash.client.post("/api/event", json=event, headers=dash.reporter)
    await dash.client.post("/api/event", headers=dash.reporter, json={
        **event, "hook_event_name": "PostToolUse", "tool_name": "Bash",
        "tool_input": {"command": "python train.py", "description": "Train the model", "run_in_background": True},
        "tool_response": {"backgroundTaskId": "b1", "backgroundOutputPath": str(output)}})
    await dash.client.post("/api/event", headers=dash.reporter, json={      # an ordinary command is not a job
        **event, "hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"},
        "tool_response": {"stdout": "x"}})
    run = dash.runs.runs[SID]
    job = run["jobs"]["b1"]
    assert list(run["jobs"]) == ["b1"] and job["what"] == "Train the model" and not job["ended"]
    with output.open("w") as out:
        worker = subprocess.Popen(["sh", "-c", "echo 'step 3/10'; exec sleep 30"], stdout=out)
    try:
        await asyncio.sleep(0.5)
        jobs.refresh([run])
        assert (job["progress"], job["doing"], job["ended"]) == (0.3, "step 3/10", None)
        assert "CPU" in job["using"]
    finally:
        worker.kill()
        worker.wait()
    job["started"] -= 60
    jobs.refresh([run])
    assert job["ended"] and dash.runs.view()[0]["jobs"]["b1"]["ended"]
    job["ended"] -= 2 * 3600                       # an hour after it finished it leaves the list
    jobs.refresh([run])
    assert not run["jobs"]


def test_a_claude_pane_that_asks():
    assert tmux.asks(" Do you want to proceed?\n ❯ 1. Yes\n   2. Yes, and don't ask again\n   3. No\n")
    assert not tmux.asks("● Bash(kubectl get jobs)\n✻ Determining… (17s)\n❯ \n  ⏵⏵ auto mode on\n")


async def test_a_request_claude_decides_itself_stays_quiet(dash, tmp_path, monkeypatch):
    """In auto mode the hook ends within seconds, when Claude has decided, and nothing was asked of you."""
    monkeypatch.setattr(server, "PANE_GRACE", 30)
    shown = {"prompt": False}
    monkeypatch.setattr(tmux, "shows_prompt", lambda where: asyncio.sleep(0, shown["prompt"]))
    pane = {**dash.reporter, "X-Dash-Tmux": "%1:0:5.0:node", "X-Dash-Socket": "/s"}
    event = {"session_id": SID, "cwd": str(tmp_path), "hook_event_name": "UserPromptSubmit", "prompt": "go"}
    await dash.client.post("/api/event", json=event, headers=pane)
    ask = {**event, "hook_event_name": "PermissionRequest", "tool_name": "Bash", "tool_input": {"command": "kubectl get jobs"}}
    hook = asyncio.create_task(dash.client.post("/api/ask", json=ask, headers=pane))
    await asyncio.sleep(1.5)
    run = dash.runs.runs[SID]
    assert run["status"] == "running" and not run["request"]      # nothing on screen: not shown
    shown["prompt"] = True                                         # the terminal now asks
    await asyncio.sleep(1.5)
    assert run["status"] == "needs_you" and run["request"]["summary"]
    dash.approvals.answer(run, run["request"]["id"], {"allow": True})
    assert (await (await hook).json())["hookSpecificOutput"]["decision"]["behavior"] == "allow"


async def test_notes_are_kept_and_stay_with_the_pane(dash, tmp_path):
    pane = {**dash.reporter, "X-Dash-Tmux": "%1:0:5.0:node", "X-Dash-Socket": "/s"}
    event = {"session_id": SID, "cwd": str(tmp_path), "hook_event_name": "UserPromptSubmit", "prompt": "go"}
    await dash.client.post("/api/event", json=event, headers=pane)
    save = lambda text, run: dash.client.post("/api/notes", headers=dash.owner, json={"text": text, "run": run})
    assert (await save("  rerun with no cap\nkeep the deletion cap ", SID)).status == 200
    assert (await save("for every run", "")).status == 200 and (await save("orphan", "no-such-run")).status == 200
    assert (await save("   ", SID)).status == 409
    shown = lambda: [(n["text"], n["run"]) for n in dash.runs.notes_view()]
    assert shown() == [("orphan", ""), ("for every run", ""), ("rerun with no cap\nkeep the deletion cap", SID)]
    # A new session in the same pane keeps the run's notes.
    await dash.client.post("/api/event", json={**event, "hook_event_name": "Stop"}, headers=pane)
    other = "22222222-2222-2222-2222-222222222222"
    await dash.client.post("/api/event", json={**event, "session_id": other}, headers=pane)
    assert shown()[-1][1] == other
    # A run that is removed leaves its notes behind, for all runs.
    del dash.runs.runs[other]
    assert shown()[-1] == ("rerun with no cap\nkeep the deletion cap", "")
    # They are saved with the rest, and one can be deleted.
    dash.unsaved = True
    dash.save()
    assert len(json.loads(config.STATE.read_text())["notes"]) == 3
    gone = dash.runs.notes[0]["id"]
    assert (await dash.client.delete(f"/api/notes/{gone}", headers=dash.owner)).status == 200
    assert len(dash.runs.notes) == 2
    assert (await dash.client.post("/api/notes", json={"text": "x"})).status == 401


async def test_a_typed_reply_shows_at_once(dash, tmp_path, monkeypatch):
    monkeypatch.setattr(tmux, "claude_is_in_pane", lambda where, pid: asyncio.sleep(0, True))
    monkeypatch.setattr(tmux, "type_into", lambda where, text: asyncio.sleep(0, True))
    monkeypatch.setattr(dash, "live", lambda: {SID: {"pid": os.getpid()}})
    pane = {**dash.reporter, "X-Dash-Tmux": "%1:0:5.0:node", "X-Dash-Socket": "/s"}
    event = {"session_id": SID, "cwd": str(tmp_path), "hook_event_name": "UserPromptSubmit", "prompt": "go"}
    await dash.client.post("/api/event", json=event, headers=pane)
    reply = lambda text: dash.client.post(f"/api/runs/{SID}/reply", headers=dash.owner, json={"prompt": text})
    thread = lambda: [(m["who"], m["text"], bool(m.get("waiting"))) for m in dash.runs.runs[SID]["thread"]]
    # The agent is working: both replies show straight away, marked as waiting.
    assert (await reply("first  thing")).status == 200 and (await reply("second thing")).status == 200
    assert thread()[1:] == [("you", "first  thing", True), ("you", "second thing", True)]
    # Its answer to the earlier prompt goes above them.
    await dash.client.post("/api/event", json={**event, "hook_event_name": "Stop", "last_assistant_message": "Done."}, headers=pane)
    assert [m[1] for m in thread()] == ["go", "Done.", "first  thing", "second thing"]
    # It takes both in as one prompt: one message, no longer waiting, and no copy.
    await dash.client.post("/api/event", json={**event, "prompt": "first thing\nsecond thing"}, headers=pane)
    assert thread()[2:] == [("you", "first thing\nsecond thing", False)]
    # A slash command is never reported back, so it is shown as sent.
    await dash.client.post("/api/event", json={**event, "hook_event_name": "Stop", "last_assistant_message": "Ok."}, headers=pane)
    assert (await reply("/compact")).status == 200
    assert thread()[-1] == ("you", "/compact", False)


def test_the_session_a_codex_pane_shows():
    assert tmux.thread_shown("Fix the tests | finance") == "Fix the tests"
    assert tmux.thread_shown("⠋ Fix the tests | finance") == "Fix the tests"
    assert tmux.thread_shown("zsh") == "zsh"


def test_a_codex_pane_that_is_working():
    busy = ("• I am setting it up.\n    ▸ 17 tool calls · Running env RUNS_DIR=/x python - <<'PY'\n"
            "• Locating checkpoint path (4m 47s • esc to interrupt)\n› Ask Codex to do anything\n")
    assert tmux.working(busy)
    assert not tmux.working("• Done.\n› Ask Codex to do anything\n")
    # Thinking without a command in progress could still be a prompt, so the request stays.
    assert not tmux.working("• Thinking (12s • esc to interrupt)\n")


async def test_a_codex_request_that_ran_anyway_is_dropped(dash, tmp_path, monkeypatch):
    codex = {**dash.reporter, "X-Dash-Agent": "codex", "X-Dash-Tmux": "%1:0:5.0:node", "X-Dash-Socket": "/s"}
    event = {"session_id": SID, "cwd": str(tmp_path), "hook_event_name": "UserPromptSubmit", "prompt": "go"}
    await dash.client.post("/api/event", json=event, headers=codex)
    await dash.client.post("/api/event", headers=codex, json={
        **event, "hook_event_name": "PermissionRequest", "tool_name": "Bash", "tool_input": {"command": "make"}})
    run = dash.runs.runs[SID]
    assert run["status"] == "needs_you"
    monkeypatch.setattr(tmux, "shows_working", lambda where: asyncio.sleep(0, False))
    await dash.drop_passed_requests()
    assert run["status"] == "needs_you"   # a real prompt stays
    monkeypatch.setattr(tmux, "shows_working", lambda where: asyncio.sleep(0, True))
    await dash.drop_passed_requests()
    assert run["status"] == "running" and run["request"] is None


async def test_stopping_a_run_in_a_tmux_pane(dash, tmp_path, monkeypatch):
    event = {"session_id": SID, "cwd": str(tmp_path), "hook_event_name": "UserPromptSubmit", "prompt": "go"}
    await dash.client.post("/api/event", json=event, headers=dash.reporter)
    run, pressed = dash.runs.runs[SID], []
    stop = lambda: dash.client.post(f"/api/runs/{SID}/stop", headers=dash.owner, json={})
    # Without a pane that the dashboard can reach, there is nothing to press.
    assert (await stop()).status == 409 and run["status"] == "running"
    run["tmux"] = tmux.parse("%1:0:5.0:node", "", "")
    monkeypatch.setattr(dash, "live", lambda: {SID: {"pid": os.getpid()}})
    monkeypatch.setattr(tmux, "claude_is_in_pane", lambda where, pid: asyncio.sleep(0, True))
    monkeypatch.setattr(tmux, "press_escape", lambda where: asyncio.sleep(0, pressed.append(where) or True))
    assert (await stop()).status == 200 and len(pressed) == 1
    assert run["status"] == "done" and run["activity"] == "Interrupted"


def test_what_the_agents_say_they_use(cfg, tmp_path, monkeypatch):
    seen = usage.Usage()
    (config.HOME / "status").mkdir(parents=True, exist_ok=True)
    (config.HOME / "status" / f"{SID}.json").write_text(json.dumps(
        {"model": {"id": "claude-opus-5-5", "display_name": "Opus 5.5"}, "effort": {"level": "medium"}}))
    run = {"id": SID, "agent": "claude", "open": True, "window": None}
    seen.refresh([run])
    assert run["using"] == {"model": "Opus 5.5", "effort": "medium"}


def test_every_claude_version_is_offered(cfg, tmp_path, monkeypatch):
    program = tmp_path / "claude"
    program.write_bytes(b"x claude-opus-5-5 y claude-opus-5[1m] claude-opus-5-6\0claude-fable-5-2 claude-opus-4-8 "
                        b"claude-opus-4-20250514 claude-haiku-5-5-20261001 claude-mythos-5-2 claude-sonnet-5-6claude-x")
    assert models._scan(program, 5) == ["claude-fable-5-2", "claude-opus-5-6", "claude-opus-5-5", "claude-opus-5",
                                        "claude-sonnet-5-6", "claude-haiku-5-5"]
    assert [models.name(m) for m in ("claude-opus-5-6", "claude-opus-5", "opus", "gpt-9")] == [
        "Opus 5.6", "Opus 5", "Opus (newest)", "gpt-9"]
    monkeypatch.setattr(models, "claude_versions", lambda cfg: ["claude-opus-5-6"])
    offered = models.offered(cfg)
    assert offered["claude"][-1] == "claude-opus-5-6" and offered["names"]["claude-opus-5-6"] == "Opus 5.6"
    assert models.chosen({"model": "claude-opus-5-6"}, "claude", cfg) == {"model": "claude-opus-5-6"}
