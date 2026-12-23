# Claude Dash

One screen for all your Claude Code runs: what needs you, what is running and how
far along it is, and what has finished. You can approve, deny and reply from the
page, keep it floating on your screen, and get alerts on your Mac and iPhone.

## Install

You need `curl`, and Claude Code installed and signed in. The same command works on
a Mac and on a Linux VM, and installs everything else (including Python):

```bash
./dash install
```

It starts the dashboard in the background, starts it again after a reboot, and adds
hooks to `~/.claude/settings.json` (your old file is backed up next to it). Open the
link it prints. Restart any Claude runs that were already open so they are included.

After installing, `claude-dash` works from any folder and does the same as `./dash`.

| Command | What it does |
|---|---|
| `./dash link` | Show the address and access key |
| `./dash logs` | Show recent log messages |
| `./dash install` | Run again after updating or moving this folder |
| `./dash install --port 4100` | Use another port |
| `./dash phone` | Sign in on your phone |
| `./dash phone --off` | Sign out every phone and stop sharing |
| `./dash new-key` | Replace the access key and sign out every device |
| `claude-dash run` | Start the dashboard if it is stopped, and open it |
| `claude-dash quit` | Stop the dashboard and the pop-out window. They stay off, also after a restart |
| `./dash window quit` | Quit only the Mac pop-out window. It stays closed until you open it |
| `./dash window open` | Open the Mac pop-out window again |
| `./dash window` | Choose which dashboard the Mac pop-out shows, such as one on a VM |
| `./dash uninstall` | Remove the background service and hooks |

## On a VM

Copy this folder to the VM from your laptop, then run `./dash install` there:

```bash
rsync -av --exclude .venv ./ your-vm:claude-dashboard/
```

The dashboard only
accepts connections from the VM itself, so choose a private way in.

**From your laptop**, with nothing extra to install:

```bash
ssh -N -L 4001:localhost:4000 your-vm
```

Then open the link that `./dash link` prints on the VM, with `4000` changed to `4001`. (4001 avoids
a clash if the laptop has its own dashboard.)

On Azure, also check that **Auto-shutdown** is off for the VM, or your runs will stop with it.

## On your phone

Your phone reaches the dashboard through [Tailscale](https://tailscale.com), a private network
between your own devices. It works the same for a Mac or a VM, though a Mac must be awake.

1. Install Tailscale on the machine running the dashboard and on your phone. Sign in to the same account on both.
2. On the machine, run `./dash phone`. If Tailscale asks you to turn on HTTPS, follow its link, then run it again.
3. Scan the code it shows with your phone's camera. The dashboard opens, signed in.

The code works for 10 minutes and up to 3 sign-ins. After that the phone stays signed in for a year.

Turning on HTTPS puts the machine's name in a public list of certificates, so don't use a private name.
The dashboard itself stays private. Do not use `tailscale funnel` or open the port in Azure: either
would put it on the public internet.

### iPhone alerts

Needs iOS 16.4 or later.

1. In Safari, with the dashboard open: Share > **Add to Home Screen**.
2. Open Claude Dash from the home screen. If it asks, type the same code.
3. Open **Options** and tap **Turn on alerts**. A test alert should arrive.

Alerts arrive even when Tailscale is off on the phone. Opening the dashboard needs it on.

### If you lose your phone

Open **Options** on another device and press **Sign out** next to the phone. Its alerts stop too.
`./dash phone --off` signs out every phone and stops sharing the dashboard.

Tap an alert to open that run, then approve or reply there.

### Show laptop runs on the VM's dashboard

On the VM, run `./dash link --report`. On the laptop, use the address and report key:

```bash
./dash connect https://your-vm.your-network.ts.net REPORT_KEY
```

The report key can only send updates; it cannot start Claude. You can approve and answer
laptop runs from the dashboard, but follow-up replies must be typed on the laptop.

## Codex

Codex runs show up beside Claude's, each row marked `claude` or `codex`. After `./dash install`,
type `/hooks` in Codex once and approve the new hooks; Codex ignores them until you do.

- **Replying** types into the run's tmux pane. A Codex session that is closed carries on
  through `codex exec`. One that is open outside tmux can only be answered in its own terminal.
- **Permission prompts** are shown and alert you, but are answered in the terminal: Codex
  holds back its own prompt while a hook waits, so the dashboard never makes it wait.
- **New run** on the dashboard always starts Claude.

## Using it

- **Names:** a run in tmux is called what its pane is called. Any other run has the name on its tab.
  Until there is one, you see the folder name. Claude sets both from what you are working on, and
  typing `/rename` in Claude Code changes it.
- **tmux:** the number before a name is its session, window and pane: `0:2.1` is session 0, window 2, pane 1. Replies are typed into that pane,
  but only if Claude is what the pane is showing.
- **Alerts on or off:** Options turns them on or off for the device you are using.
- **Buttons:** point at a run to see Mute, Hide and Remove. On a phone, open the run first.
- **Muting:** Mute turns alerts off for the whole tmux session, including future runs in
  a session with the same name. Outside tmux it mutes that one run. Muted runs stay on screen.
- **Finished or waiting:** when Claude stops, the dashboard reads the end of its last message. If it
  asks you something, the run goes under "Needs you" with the question; otherwise it is "Finished".
  This can misjudge, so "Mark as done" clears a question that needs no answer.
- **Name:** each dashboard shows its machine's name, so two are easy to tell apart. Change it in Options.
- **Grouping:** choose status or machine in Options. Click a heading to fold it.
- **Hiding and removing:** Hide moves a run into a folded "Hidden" section; it still sends alerts
  unless you mute it. Remove takes a stopped run off the list until you next send it a prompt.
- **Agents:** a run that uses several agents has a foldable list with a bar for each one. If it ends
  its turn while agents are still working, it stays under "Running" until they report back.
- **Runs open elsewhere** (a plain terminal or the Claude app): your reply continues in a copy,
  because two programs must not write to one conversation.
- **Progress** is Claude's own task list. Short runs often have none, so they show a
  moving bar that only means "working".
- **Pop-out:** on a Mac, a small window opens when you leave the dashboard page and stays above every
  app until you close it. **Shrink** and **Expand** switch between one line per run and the full view; it
  keeps the view and place you chose. Drag it by its top line. Click a run to open it on the dashboard.
  To stop it opening by itself, use **Options** on the page.
- **Pop-out on other systems:** Options > Open pop-out uses the browser's own floating window. It needs
  Chrome or Edge, can't open by itself, and closes with the page.

| Alert | When |
|---|---|
| Permission or question | Unanswered for 5 seconds |
| Waiting for your decision | Claude stopped on a question. After a quick turn, you get 30 seconds to answer first |
| Finished | The turn took 30 seconds or more |
| Stopped with an error | Always, including crashes |
| May be stuck | No activity for 15 minutes |

Change these numbers in `~/.config/claude-dash/config.json`, then run `./dash install`.

## Privacy and safety

- The access key lets someone run Claude, and so commands, on the machine. Keep it private.
- A signed-in phone can do the same. It gets its own sign-in, never the access key, so you can sign it out
  alone. It can't let in other phones or replace the key.
- Alerts contain only the folder name and the status, encrypted, and travel through your
  browser's push service (Apple's for an iPhone). Code and prompts are never included.
- Prompts and replies shown on the page are stored for 7 days after the
  session closes in `~/.config/claude-dash`,
  readable only by you.

## How it works

Claude Code runs `hook.sh` at set moments, which posts the event to the dashboard. If the
dashboard is down, the hook gives up within a second and Claude carries on as normal.

| File | Purpose |
|---|---|
| `dash` | Installs dependencies and runs commands |
| `claude_dash/hook.sh`, `hooks.py` | Reporting from Claude Code, and setting that up |
| `claude_dash/runs.py` | Turns events into runs, progress and alerts |
| `claude_dash/questions.py` | Tells a finished run from one waiting for your decision |
| `claude_dash/approvals.py` | Requests waiting for your answer |
| `claude_dash/names.py` | Finds what each run is called |
| `claude_dash/phones.py` | Phone sign-in and Tailscale |
| `claude_dash/runner.py`, `tmux.py` | Starting runs and replying |
| `claude_dash/server.py`, `push.py`, `static/` | Web server, alerts and the page |
| `claude_dash/window.swift`, `window.py` | The Mac pop-out window, built on your Mac when you install |
| `claude_dash/service.py` | Background service: launchd on Mac, systemd on Linux |

Run the tests with `uv run pytest`. The tmux test runs only where tmux is installed.
