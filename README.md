# Agent Dash

One web page for all your Claude Code and Codex runs, on your laptop and your phone.

- **See** what needs you, what is running and how far along it is, and what has finished.
- **Act** without opening the terminal: approve or deny a request, reply, and change the model
  or effort.
- **Read** answers as they were meant: tables, coloured code, diagrams and equations.
- **Get told** when a run needs you or finishes: alerts on your Mac and iPhone, and a small
  window that floats on your Mac's screen.

It runs on the machine where the agents run, a VM or your laptop. It reads their session files
and types your replies into their tmux panes. It was called Claude Dash before it tracked Codex.

## Start here: a new VM, your laptop and your phone

Do the steps in order. Steps 1 to 3 give you a working dashboard on your laptop. Steps 4 and 5
add your phone. Step 6 is only for Codex.

What you install, and why:

| Where | What | Why |
|---|---|---|
| VM | Claude Code, signed in | The dashboard shows its runs |
| VM | `git` and `curl` | To fetch this code and what the installer needs |
| VM | tmux (optional) | Replies from the dashboard are typed into tmux panes |
| VM | Codex (optional) | Only if you want Codex runs shown too |
| VM and phone | Tailscale | A private route from the phone to the VM |
| Laptop | Nothing | The `ssh` you already use is enough |

### 1. Prepare the VM

Sign in to the VM with `ssh`, then install what is missing (Ubuntu or Debian shown):

```bash
sudo apt update && sudo apt install -y git curl tmux
```

Install Claude Code, then run `claude` once and sign in:

```bash
curl -fsSL https://claude.ai/install.sh | bash
```

### 2. Install the dashboard on the VM

```bash
git clone https://github.com/linfeng-wang/agent-dash.git ~/agent-dash
```

```bash
cd ~/agent-dash && ./dash install
```

The installer adds Python and everything else, starts the dashboard, and starts it again after
every reboot. It prints a link that contains the access key. Restart any Claude runs that were
already open, because only runs started after the install are shown.

### 3. Open it on your laptop

The dashboard accepts connections only from the VM itself, so nobody on the internet can reach
it. Your laptop gets in through an `ssh` tunnel. On the laptop, run this and leave it running:

```bash
ssh -N -L 4001:localhost:4000 your-vm
```

Open the link from step 2 in your browser with `4000` changed to `4001`. To see the link again,
run `./dash link` on the VM.

- **"That key or code is not right":** you opened a different dashboard. If the laptop has its
  own Agent Dash, it sits on port 4000 and has a different key. Use the tunnel's port.
- **The page does not load:** another program holds that port. Pick another, such as 4010, in
  both the command and the address.
- **VS Code over SSH:** it can forward the port for you in its Ports panel. Open the local port
  that it shows, which may not be 4000.

### 4. Open it on your phone

A phone cannot use an `ssh` tunnel, so it uses Tailscale, a private network between your own
devices.

On the VM:

```bash
curl -fsSL https://tailscale.com/install.sh | sh
```

```bash
sudo tailscale up
```

Open the address that `tailscale up` prints and sign in. On the phone, install the Tailscale
app from the App Store or Play Store and sign in to the same account. Then, on the VM:

```bash
cd ~/agent-dash && ./dash phone
```

If Tailscale asks you to turn on HTTPS, follow its link and run the command again. Scan the
code with the phone's camera. The dashboard opens, signed in.

### 5. Turn on phone alerts

On an iPhone (iOS 16.4 or later), in Safari with the dashboard open: Share > **Add to Home
Screen**. Open Agent Dash from the home screen, open **Options** and tap **Turn on alerts**.
A test alert should arrive. On Android, open **Options** in Chrome and tap **Turn on alerts**.

### 6. Codex (optional)

If Codex is installed on the VM, type `/hooks` in Codex and approve every hook whose command
contains `claude-dash/hook.sh`. Then restart any Codex session that was already open.

The sections below give the details of each part.

## Install

You need `curl`, and Claude Code installed and signed in. The same command works on
a Mac and on a Linux VM, and installs everything else (including Python):

```bash
./dash install
```

It starts the dashboard in the background, starts it again after a reboot, and adds
hooks and a status line to `~/.claude/settings.json` (your old file is backed up next to it). Open the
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
rsync -av --exclude .venv ./ your-vm:agent-dash/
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
2. Open Agent Dash from the home screen. If it asks, type the same code.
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
- **Model and effort:** for a Codex open in tmux the dashboard types `/model` into the pane, which
  needs Codex 0.180 or later and lasts for that session. A closed session gets them through `codex exec`.
  The menus name what the agent says it is using, such as "Opus 5.5" and "medium", once it has
  answered. Claude's menu lists "Opus (newest)" and the like, then every Claude 5 version that your
  installed Claude Code names, such as "Opus 5.6" and "Opus 5.5". Your plan decides which of them
  you can use. `claude_oldest` in `config.json` sets the oldest generation listed.
- **Ultracode:** a switch next to the menus, for Claude only. On, Claude plans the work and hands it
  to many agents, which uses much more of your plan. It is typed into a tmux run as
  `/effort ultracode`, and set for a run the dashboard started. The switch shows what the dashboard
  last set, not a change you made in the terminal.
- **Fast:** a switch for Codex only. Codex answers faster and uses more of your plan. In a tmux run
  it is typed as `/fast`, which also makes it Codex's default, and the switch follows what Codex
  itself reports.
- **New run:** pick Claude or Codex. Either runs in the background, without a terminal or a tmux
  pane. To carry it on in a terminal, use `claude --resume` or `codex resume` in its folder.
- **New run** on the dashboard always starts Claude.

## Using it

- **Names:** a run in tmux is called what its pane is called. Any other run has the name on its tab.
  Until there is one, you see the folder name. Claude sets both from what you are working on, and
  typing `/rename` in Claude Code changes it.
- **tmux:** the number before a name is its session, window and pane: `0:2.1` is session 0, window 2, pane 1. Replies are typed into that pane,
  but only if Claude is what the pane is showing.
- **Model and effort:** the two menus under the reply box, and in New run, choose them for your next message.
  Left on "Model" or "Effort", nothing changes. For a Claude open in tmux the dashboard types `/model` or
  `/effort` into the pane, which also makes that choice Claude's default for new sessions. The model names
  for Claude are `claude_models` in `~/.config/claude-dash/config.json`; Codex's come from Codex itself.
- **Enlarging a diagram:** double-click a diagram to see it at the size of the window. Click it or
  press Escape to close it. On a phone, tap it once; drag to move around it and pinch to zoom.
- **Staying where you read:** new lines scroll into view only while you are at the bottom of a run.
  If you have scrolled up, the page stays put and `↓ Latest` takes you down.
- **Updates:** a page left open loads a new version of the dashboard by itself, unless you have
  something typed.
- **Equations:** LaTeX in an answer is drawn as an equation: `\( … \)` and `$ … $` inside a line,
  `\[ … \]` and `$$ … $$` set out by themselves, and a `latex` or `math` code block. A price such
  as `$5` is left alone. What KaTeX cannot read stays as text. Point at an equation to see its LaTeX.
- **Diagrams:** a `mermaid` code block in an answer is drawn as a picture, with blue boxes, amber
  decisions and notes, and green start and end points. Runs started from the dashboard
  are told to use one for any diagram; in a terminal run, ask for "a mermaid diagram". Diagrams drawn
  with text characters stay as they are.
- **Usage:** the line above the reply box shows what is left of your plan for that agent (the 5-hour and
  weekly allowances), when each one resets, and how full the run's context is. Codex writes these into its session file. Claude
  Code tells only its status line, so the install adds a silent status line that saves them; if you already
  had a status line, it still shows. The numbers appear after the run's next answer, and only for runs on
  the dashboard's own machine.
- **Your own name for a run:** **Rename** on a run, or a click on the name at the top of its chat, lets you type a name for it. It is shown in place
  of the name the dashboard works out; the tmux position beside it stays. The name stays with the
  tmux pane when you start a new session there. Leave it empty to go back to the automatic name.
- **Copying:** every message, yours and the agent's, has a **Copy** button beside its time. It copies
  the whole message as it was written. A code block keeps its own Copy button.
- **Stopping:** while a run works and the reply box is empty, the send button becomes a stop button
  (`■`). In a tmux pane it presses Escape, as you would in the terminal: the agent stops what it is
  doing, the session stays open, and you can send the corrected message. Enter never stops a run.
  Neither agent can pause and carry on, so stopping and replying is the way to change course.
- **Replying while it works:** the reply box is always there. An agent in a tmux pane takes your message in
  when it is ready. A run without a terminal can be answered once it stops.
- **Colours:** answers keep each agent's terminal look. Claude's inline code is blue; Codex's bold is red,
  its inline code green and its links blue.
- **Alerts on or off:** Options turns them on or off for the device you are using.
- **Buttons:** point at a run to see Mute, Hide and Remove. On a phone, open the run first.
- **Muting:** Mute turns alerts off for the whole tmux session, including future runs in
  a session with the same name. Outside tmux it mutes that one run. Muted runs stay on screen.
- **Finished or waiting:** when Claude stops, the dashboard reads the end of its last message. If it
  asks you something, the run goes under "Needs you" with the question; otherwise it is "Finished".
  This can misjudge, so "Mark as done" clears a question that needs no answer.
- **Name:** each dashboard shows its machine's name, so two are easy to tell apart. Change it in Options.
- **Grouping:** choose status or machine in Options. Click a heading to fold it.
- **Reading:** answers sit in a centred column of about 70 characters. An older answer longer than a
  screen is cut short with **Show more**. Tables may use the full width of the panel and keep their
  header in view. A thread that reaches back before today is divided by day, and each message's
  time shows when you point at it. **↓ Latest** appears when you scroll up.
- **What it did:** above each answer, one line such as "Ran 4 commands, edited 2 files" opens into
  the list of steps. Steps are recorded from the moment you install this version.
- **The list:** a run that waits on you has an orange edge, and finished runs are greyer. A finished
  run shows the last line of its answer. Times are short: `20m` is how long a run has worked, or
  how long ago it stopped.
- **The small window:** lists the runs that work or wait on you. Finished ones fold into one line
  that you can open. What is left of each agent's plan is at the bottom.
- **Resizing:** drag the line between the list and the chat. Double-click it to reset. Each browser
  remembers its own width.
- **Several Codex sessions:** Codex reports all its sessions through one shared helper, so the
  dashboard finds each session's pane by the pane's title, which Codex sets to the session's name.
  A session that has no name yet, or whose pane it cannot tell, shows no tmux position and takes
  no reply from the dashboard until it has one.
- **The question you are reading about:** when your question scrolls off the top, its first line
  stays there as a thin bar while you read the answer. Click it to go back to the question.
- **Runs and their folders:** add `"run_env"` and `"run_folder"` to a cluster in `config.json` and
  jobs that share a run are shown as one card. `run_env` names the job's environment variable that
  holds the run's name; `run_folder` is that run's folder on this machine, with `{run}` for the name:
  `{"context": "my-cluster", "run_env": "RUN_ID", "run_folder": "/mnt/runs/{run}"}`.
  Click the card to open a panel with the folder's path and contents, its Markdown notes (the one
  named `INSTRUCTION…` opens by itself; diagrams and equations are drawn), every job of the run,
  and the end of the log. The dashboard only reads, and only sends Markdown files from inside the folder.
- **Who is waiting for a job:** a command an agent left running that names a job shows on the job as
  "watched by", and the command shows "watching" with the job's name. It is matched by name.
- **Alerts for background work:** a Kubernetes job or background command that ends sends an alert
  with its own icon, titled "K8s job · name" or "Background · name". Work that lasted under a
  minute sends none, unless a Kubernetes job failed.
- **Auto mode:** in auto mode Claude reports a permission request while it decides by itself, then
  usually just runs the command. The dashboard shows a request only once the terminal shows the
  prompt, or after the request has waited 20 seconds (8 outside tmux), so those stay quiet.
- **Background commands:** a panel at the bottom of the list shows every command an agent left
  running in the background, each as its own card. Each has a description, how long it has run,
  the last line of its output, and the CPU and NVIDIA GPU it is using now. The bar shows real
  progress when the output says so (`45%`, `120/500`, `epoch 3 of 10`); otherwise it only moves.
  **Mention** puts an exact reference to the job (its task ID and output file) into the reply box
  of its run. Click the panel's heading to fold it. A finished job stays for an hour.
  It only sees commands Claude Code started with its own background option, on this machine.
- **Your messages:** **History** at the top of a chat opens a panel on the right with everything you
  have sent in that run, newest first. Click one to put it into the reply box. Search narrows the
  list, and **All runs** shows your messages from every run on the dashboard.
- **Your reply shows at once:** a reply sent to a run in tmux appears in the chat straight away.
  While the agent is still working it is marked "waiting for the agent to take it in"; the mark
  goes when the agent reads it. A slash command such as `/compact` is shown as sent.
- **Notes:** **Notes** under the reply box opens a panel for things to keep and commands to send
  later. **Use** puts a note into the reply box; nothing is ever sent by itself. **Save the reply
  box** parks what you have typed. Notes belong to the run you have open, or to all runs when
  **All runs** is ticked. The dashboard keeps them, so your phone and your laptop show the same
  notes, and a run's notes stay with its tmux pane. Enter saves a note and Shift+Enter adds a line (on a phone, Enter adds a line). The box grows as you type;
  drag its top edge to make it taller or shorter, and it keeps that height. Notes of a removed run move to all runs.
- **Up key:** in an empty reply box, Up brings back the last message you sent in that run. Up again
  goes further back and Down comes forward, as in a terminal.
- **K8s jobs:** the same panel, then headed "K8s jobs", lists first the jobs in clusters you name in
  `~/.config/claude-dash/config.json`, for example
  `"kubernetes": [{"context": "my-cluster", "namespace": "my-namespace"}]`, then `./dash install`.
  Each shows whether it is waiting, running, finished or failed, progress read from the pod's log,
  the last log line, the GPU and machine type it asked for, and the CPU and memory it uses now.
  Jobs started by a schedule are left out. It only reads: `kubectl get`, `top` and `logs`.
- **Finished, not yet opened:** a run that has just finished shows a filled dot and a bold name in
  the list. The mark goes when you open the run, on any device, or when its next turn starts.
- **Closed panes:** a run in tmux is listed only while its pane exists. When you close the pane or
  its window, the run leaves the list. Runs outside tmux are not affected.
- **One session per pane:** when you start a new session in a tmux pane, the stopped one that was
  there before leaves the list.
- **Clearing:** a run that is not working leaves the list by itself after 7 days without activity,
  even if its session is still open. Its next prompt lists it again.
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
| `claude_dash/models.py` | The models and effort levels offered |
| `claude_dash/usage.py`, `status.sh` | Plan allowance and context use, read from the agents' own files |
| `claude_dash/static/vendor/katex/` | KaTeX 0.19.4 (MIT) and its fonts, which draw equations. Loaded only when an answer has one |
| `claude_dash/static/vendor/mermaid.min.js` | Mermaid 13.0.0 (MIT), which draws diagrams. Loaded only when an answer has one |
| `claude_dash/server.py`, `push.py`, `static/` | Web server, alerts and the page |
| `claude_dash/window.swift`, `window.py` | The Mac pop-out window, built on your Mac when you install |
| `claude_dash/service.py` | Background service: launchd on Mac, systemd on Linux |

Run the tests with `uv run pytest`. The tmux test runs only where tmux is installed.
