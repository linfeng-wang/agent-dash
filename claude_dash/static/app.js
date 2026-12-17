"use strict";
const $ = (id) => document.getElementById(id);
let state = { here: "", runs: [], muted: [] };
let selected = null;   // id of the run shown in the side panel
let floating = null;   // the pop-out window
let stream = null;

// Builds an element. Text is always set as text, so run output can't inject HTML.
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (name in node) node[name] = value;
    else node.setAttribute(name, value);
  }
  node.append(...children.filter((c) => c !== null && c !== undefined));
  return node;
}

function toast(text) {
  $("toast").textContent = text;
  $("toast").hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { $("toast").hidden = true; }, 5000);
}

async function api(path, body, method = "POST") {
  let response;
  try {
    response = await fetch(path, {
      method, headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    toast("Can't reach the dashboard");
    return null;
  }
  const data = await response.json().catch(() => ({}));
  if (response.status === 401 && path !== "/api/login") showLogin();
  if (!response.ok) { toast(data.error || "Something went wrong"); return null; }
  return data;
}

// ---- one row per run -------------------------------------------------------
function ago(seconds) {
  if (seconds < 60) return `${Math.max(0, Math.floor(seconds))}s`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ${Math.floor(seconds % 3600 / 60)}m`;
  return `${Math.floor(seconds / 86400)} days`;
}

function timing(run) {
  const now = Date.now() / 1000;
  return run.turn_ended ? `${ago(now - run.turn_ended)} ago` : ago(now - run.turn_started);
}

function place(run) {
  const parts = [];
  if (run.tmux) parts.push(`tmux: ${run.tmux.session} › ${run.tmux.window} ${run.tmux.window_name} › pane ${run.tmux.pane}`);
  if (run.host !== state.here) parts.push(`on ${run.host}`);
  return parts.join(" · ");
}

const isActive = (run) => ["running", "needs_you"].includes(run.status);
const canDecide = (run) => run.request && run.request.id && !run.request.questions;

// What is happening, in a few words.
function stateText(run) {
  if (run.quiet) return `Possibly stuck: ${run.activity}`;
  if (run.status === "done" && run.activity.startsWith("Finished")) return `✓ ${run.activity}`;
  return run.activity;
}

function muteButton(run) {
  const what = run.tmux ? `tmux session ${run.tmux.session}` : "this run";
  const label = `${run.muted ? "Turn on" : "Turn off"} alerts for ${what}`;
  return el("button", { className: run.muted ? "quiet-button on" : "quiet-button", title: label, "aria-label": label,
    onclick: () => api("/api/mute", { key: run.mute_key, muted: !run.muted }) }, run.muted ? "Muted" : "Mute");
}

// Hiding folds a run away. Removing takes it off the list until its next prompt.
function tidyButtons(run) {
  return [
    el("button", { className: "quiet-button", "aria-label": `${run.hidden ? "Show" : "Hide"} ${run.project}`,
      onclick: () => api(`/api/runs/${run.id}/hide`, { hidden: !run.hidden }) }, run.hidden ? "Show" : "Hide"),
    isActive(run) ? null : el("button", { className: "quiet-button", "aria-label": `Remove ${run.project}`,
      onclick: () => remove(run.id) }, "Remove"),
  ];
}

async function remove(id) {
  if (await api(`/api/runs/${id}`, undefined, "DELETE") && selected === id) select(null);
}

// A moving bar only says "working": without a task list there is no honest
// percentage to show. Redraws don't restart the movement.
function movingBar() {
  const bar = el("div", { className: "working" });
  bar.style.setProperty("--start", `-${Date.now() % 1800}ms`);
  return bar;
}

function meter(value, max, label, text) {
  return el("div", { className: "progress" }, el("progress", { max, value, "aria-label": label }),
    el("span", { className: "count" }, text));
}

const doneOf = (tasks) => tasks.filter((t) => t.status === "completed").length;

function progress(run) {
  const tasks = Object.values(run.tasks);
  if (tasks.length) {
    return meter(doneOf(tasks), tasks.length, "Tasks done", `${doneOf(tasks)} of ${tasks.length} tasks`);
  }
  const agents = Object.values(run.agents);
  if (agents.length > 1) {
    const ended = agents.filter((a) => a.status !== "running").length;
    return meter(ended, agents.length, "Agents done", `${ended} of ${agents.length} agents`);
  }
  return isActive(run) ? el("div", { className: "progress" }, movingBar()) : null;
}

// ---- agents working inside a run ---------------------------------------------
const unfolded = {};   // which agent lists you have opened or closed

function agentLine(agent) {
  const tasks = Object.values(agent.tasks);
  const running = agent.status === "running";
  const time = ago((agent.ended || Date.now() / 1000) - agent.started);
  const bar = tasks.length
    ? el("progress", { max: tasks.length, value: running ? doneOf(tasks) : tasks.length, "aria-label": "Tasks done" })
    : running ? movingBar() : el("progress", { max: 1, value: 1, "aria-label": "Done" });
  const count = tasks.length ? `${doneOf(tasks)} of ${tasks.length} tasks` : `${agent.steps} step${agent.steps === 1 ? "" : "s"}`;
  return el("li", { className: `agent ${agent.status}` },
    el("div", { className: "line" }, el("span", { className: "agent-name", title: agent.type }, agent.name),
      el("span", { className: "count" }, `${count} · ${time}`)),
    bar,
    el("span", { className: "state" }, agent.status === "done" ? "✓ Finished" : agent.activity));
}

function agentList(run, where, startOpen) {
  const agents = Object.values(run.agents);
  if (!agents.length) return null;
  const working = agents.filter((a) => a.status === "running").length;
  const key = `${where}/${run.id}`;
  const box = el("details", { className: "agents", open: unfolded[key] ?? startOpen },
    el("summary", {}, `${agents.length} agent${agents.length > 1 ? "s" : ""}`,
      el("span", { className: "dim" }, working ? `, ${working} working` : ", all finished")),
    el("ul", {}, ...agents.map(agentLine)));
  box.addEventListener("toggle", () => { unfolded[key] = box.open; });
  return box;
}

// ---- one card per run ----------------------------------------------------------
function row(run, open) {
  const where = place(run);
  return el("article", { className: `run ${run.status}${run.quiet ? " stuck" : ""}${run.id === selected ? " selected" : ""}` },
    el("div", { className: "head" },
      el("span", { className: "name" }, run.project),
      el("span", { className: "time" }, timing(run)),
      el("div", { className: "tools" }, muteButton(run), ...tidyButtons(run))),
    el("button", { className: "open", onclick: () => open(run.id) },
      el("span", { className: "title" }, run.title),
      el("span", { className: "state" }, stateText(run)),
      el("span", { className: "dim" }, [where, isActive(run) ? "" : run.open ? "session open" : "session closed"]
        .filter(Boolean).join(" · "))),
    progress(run),
    agentList(run, "list", isActive(run)),
    canDecide(run) ? el("div", { className: "answer" }, el("pre", {}, run.request.detail), decide(run)) : null,
    run.status === "waiting" ? el("div", { className: "answer" }, el("p", {}, run.question),
      el("div", { className: "bar" },
        el("button", { className: "primary", onclick: () => { open(run.id); $("text").focus(); } }, "Reply"),
        markDone(run))) : null);
}

function markDone(run) {
  return el("button", { onclick: () => api(`/api/runs/${run.id}/done`, {}) }, "Mark as done");
}

// Why the run is not working right now, shown at the end of the chat.
function outcome(run) {
  if (run.status === "running") return [`${run.activity}…`];
  if (run.status === "waiting") {
    return [el("b", {}, "Waiting for your decision"), el("p", {}, run.question), markDone(run)];
  }
  if (run.status === "done" && run.activity.startsWith("Finished")) {
    return [`✓ ${run.activity}. Nothing is waiting on you.`];
  }
  return run.status === "needs_you" ? [] : [run.activity];
}

function decide(run) {
  const send = (allow) => api(`/api/runs/${run.id}/answer`, { request: run.request.id, allow });
  return el("div", { className: "bar" },
    el("button", { className: "primary", onclick: () => send(true) }, "Approve"),
    el("button", { onclick: () => send(false) }, "Deny"));
}

// Small choices remembered in this browser only.
const prefs = {
  get(name, fallback) {
    try { return JSON.parse(localStorage.getItem(name)) ?? fallback; } catch { return fallback; }
  },
  set(name, value) {
    try { localStorage.setItem(name, JSON.stringify(value)); } catch { /* private window */ }
  },
};

const STATUS = [
  ["Needs you", (r) => ["needs_you", "waiting"].includes(r.status)],
  ["Running", (r) => r.status === "running"],
  ["Finished", (r) => ["done", "failed", "idle"].includes(r.status)],
];
const order = (run) => STATUS.findIndex(([, test]) => test(run));

// Returns [name, runs] pairs, by machine or by status.
function groups(runs) {
  if ($("group").value !== "machine") {
    return STATUS.map(([name, test]) => [name, runs.filter(test)]).filter(([, found]) => found.length);
  }
  const hosts = [...new Set(runs.map((r) => r.host))].sort((a, b) =>
    (b === state.here) - (a === state.here) || a.localeCompare(b));
  return hosts.map((host) => [host || "Unknown machine",
    runs.filter((r) => r.host === host).sort((a, b) => order(a) - order(b))]);
}

function counts(runs) {
  return STATUS.map(([name, test]) => [name.toLowerCase(), runs.filter(test).length])
    .filter(([, n]) => n).map(([name, n]) => `${n} ${name}`).join(", ");
}

// A section you can fold away; it stays that way after a refresh.
function section(name, note, runs, startOpen = true) {
  const key = `open:${name}`;
  const box = el("details", { open: prefs.get(key, startOpen) },
    el("summary", {}, name, el("span", { className: "dim" }, ` ${note}`)),
    ...runs.map((r) => row(r, select)));
  box.addEventListener("toggle", () => prefs.set(key, box.open));
  return box;
}

function rows() {
  if (!state.runs.length) {
    return [el("p", { className: "empty" },
      "No runs yet. Start Claude Code anywhere on this machine and it will show up here.")];
  }
  const byMachine = $("group").value === "machine";
  const hidden = state.runs.filter((r) => r.hidden);
  const out = groups(state.runs.filter((r) => !r.hidden)).map(([name, runs]) =>
    section(name, byMachine ? counts(runs) : `(${runs.length})`, runs));
  if (hidden.length) out.push(section("Hidden", counts(hidden), hidden, false));
  return out;
}

// ---- the pop-out: the same runs, only smaller ----------------------------------
const RECENT = 10 * 60;

function miniRow(run, open) {
  return el("article", { className: `run ${run.status}${run.quiet ? " stuck" : ""}` },
    el("button", { className: "open", title: [run.title, place(run)].filter(Boolean).join("\n"),
      onclick: () => open(run.id) },
      el("span", { className: "line" }, el("span", { className: "name" }, run.project),
        el("span", { className: "time" }, timing(run))),
      el("span", { className: "state" }, run.status === "waiting" ? run.question : stateText(run))),
    progress(run),
    agentList(run, "mini", false),
    canDecide(run) ? el("div", { className: "answer" }, el("pre", {}, run.request.detail), decide(run)) : null,
    el("div", { className: "tidy" }, ...tidyButtons(run)));
}

function miniRows(open) {
  const shown = state.runs.filter((r) => !r.hidden);
  // Finished runs stay while their session is open, and for a while after it closes.
  const current = shown.filter((r) => r.open || !r.turn_ended || Date.now() / 1000 - r.turn_ended < RECENT);
  const out = [];
  for (const [name, runs] of groups(current)) {
    out.push(el("h3", {}, name), ...runs.map((run) => miniRow(run, open)));
  }
  const rest = [];
  if (shown.length > current.length) rest.push(`${shown.length - current.length} closed earlier`);
  const hidden = state.runs.filter((r) => r.hidden);
  const waiting = hidden.filter(STATUS[0][1]).length;
  if (hidden.length) rest.push(`${hidden.length} hidden${waiting ? `, ${waiting} needs you` : ""}`);
  if (rest.length || !out.length) out.push(el("p", { className: "dim" }, rest.join(" · ") || "Nothing running"));
  return out;
}

function mutedSessions() {
  // Muted tmux sessions with no run listed still need a way to be turned back on.
  const shown = new Set(state.runs.map((r) => r.mute_key));
  const rest = state.muted.filter((key) => key.startsWith("tmux:") && !shown.has(key));
  if (!rest.length) return [];
  return [el("h3", {}, "Muted tmux sessions"), ...rest.map((key) => el("div", { className: "bar" },
    el("span", {}, key.slice(5)),
    el("button", { onclick: () => api("/api/mute", { key, muted: false }) }, "Turn on alerts")))];
}

// ---- side panel ------------------------------------------------------------
let drawnRequest = null;

function drawRequest(run) {
  const key = run.request ? `${run.id}/${run.request.id}` : null;
  if (key === drawnRequest) return;   // keep half-made choices
  drawnRequest = key;
  const box = $("request");
  box.replaceChildren();
  if (!run.request) return;
  const request = run.request;
  if (!request.id) {
    box.append(el("div", { className: "ask" }, `${request.summary}. Answer it where you started this run.`));
  } else if (request.questions) {
    box.append(questionForm(run, request));
  } else {
    box.append(el("div", { className: "ask" }, el("b", {}, request.summary),
      el("pre", {}, request.detail), decide(run)));
  }
}

function questionForm(run, request) {
  const form = el("form", { className: "ask" });
  request.questions.forEach((q, i) => {
    const type = q.multiSelect ? "checkbox" : "radio";
    form.append(el("fieldset", {}, el("legend", {}, q.question),
      ...(q.options || []).map((o) => el("label", { className: "choice" },
        el("input", { type, name: `q${i}`, value: o.label }),
        el("span", {}, o.label, o.description ? el("span", { className: "dim" }, ` ${o.description}`) : null))),
      el("input", { name: `other${i}`, placeholder: "Or type your own answer", "aria-label": "Your own answer" })));
  });
  form.append(el("button", { className: "primary" }, "Answer"));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const data = new FormData(form);
    const answers = {};
    request.questions.forEach((q, i) => {
      answers[q.question] = data.get(`other${i}`).trim() || data.getAll(`q${i}`).join(", ");
    });
    if (Object.values(answers).some((a) => !a)) return toast("Answer every question first");
    api(`/api/runs/${run.id}/answer`, { request: request.id, allow: true, answers });
  });
  return form;
}

let drawnThread = null;
let drawnRun = null;
const drafts = {};   // run id -> unsent reply, so a draft never goes to the wrong run

function clock(seconds) {
  const when = new Date(seconds * 1000);
  const time = when.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return when.toDateString() === new Date().toDateString() ? time
    : `${when.toLocaleDateString([], { day: "numeric", month: "short" })}, ${time}`;
}

function fitReply() {
  const text = $("text");
  text.style.height = "auto";
  text.style.height = `${Math.min(text.scrollHeight + 2, 200)}px`;
}

function drawPanel() {
  const run = state.runs.find((r) => r.id === selected);
  $("panel").hidden = !run;
  if (!run) { drawnRun = null; return; }
  const chat = $("chat");
  const switched = drawnRun !== run.id;
  // Follow new messages, unless you have scrolled up to read.
  const follow = switched || chat.scrollHeight - chat.scrollTop - chat.clientHeight < 80;
  if (switched) {
    drawnRun = run.id;
    $("text").value = drafts[run.id] || "";
  }
  $("title").textContent = run.title;
  $("where").textContent = [run.cwd, place(run)].filter(Boolean).join(" · ");
  $("stop").hidden = !(run.managed && ["running", "needs_you"].includes(run.status));
  $("dismiss").hidden = isActive(run);

  const tasks = Object.values(run.tasks);
  const marks = { completed: "✓", in_progress: "▸", pending: "○" };
  $("taskbox").hidden = !tasks.length;
  $("tasksum").textContent = `Tasks: ${tasks.filter((t) => t.status === "completed").length} of ${tasks.length} done`;
  $("tasks").replaceChildren(...tasks.map((t) =>
    el("li", { className: t.status }, `${marks[t.status] || "○"} ${t.subject}`)));

  $("agents").replaceChildren(...[agentList(run, "chat", true)].filter(Boolean));

  const thread = `${run.id}/${run.thread.length}/${run.thread.at(-1)?.at}`;
  if (thread !== drawnThread) {
    drawnThread = thread;
    $("thread").replaceChildren(...run.thread.map((m) => el("article", { className: `message ${m.who}` },
      el("header", {}, m.who === "you" ? "You" : "Claude", el("time", {}, clock(m.at))),
      el("div", { className: "text" }, ...(m.who === "you" ? [m.text] : markdown(m.text))))));
  }
  drawRequest(run);

  const elsewhere = run.host !== state.here;
  $("outcome").className = run.status;
  $("outcome").replaceChildren(...outcome(run));
  $("reply").hidden = ["running", "needs_you"].includes(run.status);
  $("reply").querySelector(".box").hidden = elsewhere;
  $("hint").textContent = elsewhere ? `This run is on ${run.host}, so reply there.`
    : !run.open || !run.pid ? ""
    : run.tmux ? "Your reply is typed into its tmux pane."
    : "This run is still open elsewhere, so your reply continues in a copy.";
  fitReply();
  if (follow) chat.scrollTop = chat.scrollHeight;
}

function select(id) {
  selected = id;
  history.replaceState(null, "", id ? `#run=${id}` : "/");
  draw();
}

function draw() {
  $("list").replaceChildren(...rows(), ...mutedSessions());
  drawPanel();
  $("here").textContent = state.here;
  $("folders").replaceChildren(...[...new Set(state.runs.filter((r) => r.host === state.here).map((r) => r.cwd))]
    .map((value) => el("option", { value })));
  const waiting = state.runs.filter(STATUS[0][1]).length;
  document.title = waiting ? `(${waiting}) Claude Dash` : "Claude Dash";
  if (floating) {
    floating.document.title = document.title;
    floating.document.body.replaceChildren(...miniRows((id) => { select(id); window.focus(); }));
  }
}

// ---- floating window -------------------------------------------------------
async function popOut() {
  if (floating) return floating.close();
  // Just big enough for what is in it now; you can drag it to any size.
  const ruler = el("div", { className: "mini ruler" }, ...miniRows(() => {}));
  document.body.append(ruler);
  const size = { width: 290, height: Math.min(Math.max(ruler.offsetHeight + 16, 64), 420) };
  ruler.remove();
  if ("documentPictureInPicture" in window) {
    floating = await documentPictureInPicture.requestWindow({ ...size, preferInitialWindowPlacement: true });
  } else {
    floating = window.open("", "claude-dash", `popup,width=${size.width},height=${size.height}`);
    if (!floating) return toast("Your browser blocked the window");
    toast("This browser can't keep the window on top. Chrome and Edge can.");
  }
  const page = floating.document;
  const style = page.createElement("link");
  style.rel = "stylesheet";
  style.href = new URL("/static/style.css", location.href).href;
  page.head.append(style);
  page.body.className = "mini";
  $("popout").textContent = "Close pop-out";
  floating.addEventListener("pagehide", () => { floating = null; $("popout").textContent = "Pop out"; });
  draw();
}

// ---- alerts ----------------------------------------------------------------
async function currentSubscription() {
  const worker = await navigator.serviceWorker.ready;
  return worker.pushManager.getSubscription();
}

async function setUpAlerts() {
  if (!("serviceWorker" in navigator) || !("PushManager" in window)) {
    $("alerts").onclick = () => toast(/iPhone|iPad/.test(navigator.userAgent)
      ? "First tap Share, then Add to Home Screen, and open Claude Dash from there"
      : "This browser doesn't support alerts here");
    return;
  }
  try {
    await navigator.serviceWorker.register("/sw.js");
  } catch {
    $("alerts").onclick = () => toast("This browser blocked alerts. Try Chrome, Edge or Safari");
    return;
  }
  navigator.serviceWorker.addEventListener("message", (e) => e.data.run && select(e.data.run));
  const showState = async () => {
    const on = Notification.permission === "granted" && Boolean(await currentSubscription());
    $("alerts").textContent = on ? "Turn off alerts" : "Turn on alerts";
    $("alerts").onclick = on ? turnOff : turnOn;
  };

  async function turnOn() {
    if (await Notification.requestPermission() !== "granted") {
      return toast("Alerts are blocked. Allow them in your browser or phone settings");
    }
    const { key } = await api("/api/push", undefined, "GET") || {};
    if (!key) return;
    const raw = atob(key.replace(/-/g, "+").replace(/_/g, "/"));
    const worker = await navigator.serviceWorker.ready;
    try {
      const device = await worker.pushManager.subscribe({
        userVisibleOnly: true, applicationServerKey: Uint8Array.from(raw, (c) => c.charCodeAt(0)),
      });
      // If the dashboard never heard about it, don't claim that alerts are on.
      if (!await api("/api/push", device.toJSON())) await device.unsubscribe();
    } catch (error) {
      toast(`Could not turn on alerts: ${error.message}`);
    }
    await showState();
  }

  async function turnOff() {
    const device = await currentSubscription();
    if (device) {
      // Telling the dashboard first means no more are sent, whatever the browser does.
      if (!await api("/api/push", { endpoint: device.endpoint }, "DELETE")) return;
      await device.unsubscribe();
    }
    toast("Alerts are off on this device");
    await showState();
  }

  await showState();
}

// ---- starting up -----------------------------------------------------------
function showLogin() {
  stream?.close();
  $("app").hidden = true;
  $("login").hidden = false;
}

function connect() {
  $("login").hidden = true;
  $("app").hidden = false;
  stream = new EventSource("/api/stream");
  stream.onmessage = (event) => {
    $("offline").hidden = true;
    state = JSON.parse(event.data);
    draw();
  };
  stream.onerror = async () => {
    $("offline").hidden = false;
    if (stream.readyState === EventSource.CLOSED) {   // refused, so check why
      const check = await fetch("/api/push").catch(() => null);
      if (check && check.status === 401) showLogin();
      else setTimeout(connect, 3000);
    }
  };
}

async function signIn(token) {
  if (await api("/api/login", { token })) { connect(); setUpAlerts(); }
}

$("login").addEventListener("submit", (e) => { e.preventDefault(); signIn($("key").value.trim()); });
$("back").onclick = () => select(null);
$("stop").onclick = () => api(`/api/runs/${selected}/stop`, {});
$("dismiss").onclick = () => remove(selected);
$("group").value = prefs.get("group", "status");
$("group").onchange = () => { prefs.set("group", $("group").value); draw(); };
$("popout").onclick = () => popOut().catch((e) => toast(`Could not pop out: ${e.message}`));
$("new").onclick = () => $("start").showModal();
$("cancel").onclick = () => $("start").close();
$("startform").addEventListener("submit", async (event) => {
  event.preventDefault();
  const started = await api("/api/runs", { cwd: $("cwd").value, prompt: $("prompt").value });
  if (started) { $("start").close(); $("prompt").value = ""; select(started.id); }
});
$("reply").addEventListener("submit", async (event) => {
  event.preventDefault();
  const run = selected;
  const prompt = $("text").value;
  if (!prompt.trim() || $("reply").inert) return;
  $("reply").inert = true;   // no double sends
  const sent = await api(`/api/runs/${run}/reply`, { prompt });
  $("reply").inert = false;
  if (!sent) return;
  delete drafts[run];
  if (selected === run) { $("text").value = ""; select(sent.id); }
});
$("text").addEventListener("input", () => { drafts[selected] = $("text").value; fitReply(); });
$("text").addEventListener("keydown", (e) => {
  // Enter sends and Shift+Enter adds a line. On a phone, Enter adds a line.
  const phone = matchMedia("(pointer: coarse)").matches;
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing && !phone) {
    e.preventDefault();
    $("reply").requestSubmit();
  }
});
setInterval(() => { if (!$("app").hidden && !document.activeElement?.closest(".run")) draw(); }, 15000);

(async () => {
  // "./dash link" puts the key after the #, which browsers never send over the network.
  const link = new URLSearchParams(location.hash.slice(1));
  selected = link.get("run");
  if (link.get("key")) {
    history.replaceState(null, "", "/");
    return signIn(link.get("key"));
  }
  const check = await fetch("/api/push").catch(() => null);
  if (check && check.status === 401) return showLogin();
  connect();
  setUpAlerts();
})();
