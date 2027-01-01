"use strict";
const $ = (id) => document.getElementById(id);
let state = { here: "", name: "", runs: [], muted: [] };
let selected = null;   // id of the run shown in the side panel
let floating = null;   // the browser's own pop-out, where the Mac window isn't installed
const isWindow = location.pathname === "/window";   // this page is inside the Mac window
if (isWindow) document.documentElement.classList.add("see-through");
const isPhone = /iPhone|iPad|Android/.test(navigator.userAgent);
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

// Small choices remembered in this browser only.
const prefs = {
  get(name, fallback) {
    try { return JSON.parse(localStorage.getItem(name)) ?? fallback; } catch { return fallback; }
  },
  set(name, value) {
    try { localStorage.setItem(name, JSON.stringify(value)); } catch { /* private window */ }
  },
};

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

// How long a run has worked, or how long ago it stopped, in as few letters as possible.
function timing(run) {
  const seconds = Math.max(0, Date.now() / 1000 - (run.turn_ended || run.turn_started));
  return seconds < 60 ? `${Math.floor(seconds)}s` : seconds < 3600 ? `${Math.floor(seconds / 60)}m`
    : seconds < 86400 ? `${Math.floor(seconds / 3600)}h` : `${Math.floor(seconds / 86400)}d`;
}

function place(run) {
  const parts = [];
  if (run.tmux) parts.push(`tmux ${run.tmux.session}, window ${run.tmux.window} ${run.tmux.window_name}, pane ${run.tmux.pane}`);
  if (run.host !== state.here) parts.push(`on ${run.host}`);
  return parts.join(" · ");
}

// Which program it is, the name you scan for, then its place in tmux. Only the name is cut short.
function nameOf(run) {
  const at = run.tmux;
  return el("span", { className: "name" },
    el("span", { className: `by ${run.agent}` }, run.agent), el("span", { className: "what" }, run.name),
    at ? el("span", { className: "at" }, el("span", {}, at.session), `:${at.window}.${at.pane}`) : null);
}

// The folder, next to its name.
function hint(run) {
  const parts = [];
  if (run.name !== run.project) parts.push(run.project);
  if (run.host !== state.here) parts.push(run.host);
  return parts.join(" · ");
}

// This machine goes by the name you gave it in Options.
const machine = (host) => (host === state.here ? state.name || host : host) || "Unknown machine";

const agentName = (run) => (run.agent === "codex" ? "Codex" : "Claude");
const isActive = (run) => ["running", "needs_you"].includes(run.status);
const canDecide = (run) => run.request && run.request.id && !run.request.questions;

const aboutAgents = (text) => /agents? working$|^Waiting for \d/.test(text);   // the agent list says this
const isDone = (run) => run.status === "done" && run.activity.startsWith("Finished");

// What is happening, in a few words. A finished run needs none.
function stateLine(run) {
  let text = run.activity;
  if (canDecide(run)) {
    // Always the whole command: you are about to approve it.
    const { tool, detail } = run.request;
    const verb = tool === "Bash" ? "Wants to run" : tool === "ExitPlanMode" ? "Has a plan" : `Wants to use ${tool}`;
    return el("div", { className: "state" }, `${verb} `, el("code", {}, detail));
  }
  if (run.status === "waiting") text = run.question;
  else if (run.quiet) text = `Possibly stuck: ${run.activity}`;
  else if (isDone(run) || (Object.keys(run.agents).length && aboutAgents(text))) return null;
  const tasks = Object.values(run.tasks);
  return el("div", { className: "state" }, text,
    tasks.length && isActive(run) ? el("span", { className: "count" }, `${doneOf(tasks)} of ${tasks.length}`) : null);
}

function tool(text, label, onclick, className = "") {
  return el("button", { className: `quiet ${className}`, title: label, "aria-label": label, onclick }, text);
}

// Hiding folds a run away. Removing takes it off the list until its next prompt.
function rename(run) {
  const label = prompt("Name for this run. Leave it empty to go back to the automatic name.", run.label || "");
  if (label !== null) api(`/api/runs/${run.id}/label`, { label });
}
// The name at the top of the chat renames the run too.
$("title").title = "Click to rename this run";
$("title").onclick = () => {
  const run = state.runs.find((r) => r.id === selected);
  if (run) rename(run);
};

function tools(run, withMute) {
  const what = run.tmux ? `tmux session ${run.tmux.session}` : "this run";
  return el("div", { className: "tools" },
    withMute ? tool(run.muted ? "Unmute" : "Mute", `${run.muted ? "Turn on" : "Turn off"} alerts for ${what}`,
      () => api("/api/mute", { key: run.mute_key, muted: !run.muted })) : null,
    tool("Rename", run.label ? "Change or clear the name you gave this run" : "Give this run a name of your own", () => rename(run)),
    tool(run.hidden ? "Show" : "Hide", `${run.hidden ? "Show" : "Hide"} ${run.name}`,
      () => api(`/api/runs/${run.id}/hide`, { hidden: !run.hidden })),
    isActive(run) ? null : tool("Remove", `Remove ${run.name}`, () => remove(run.id)));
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

const doneOf = (tasks) => tasks.filter((t) => t.status === "completed").length;
const meter = (value, max, label) => el("progress", { max, value, "aria-label": label });

function progress(run) {
  if (!isActive(run) && run.status !== "waiting") return null;
  const tasks = Object.values(run.tasks);
  if (tasks.length) {
    const done = doneOf(tasks);
    return isActive(run) || done < tasks.length ? meter(done, tasks.length, `${done} of ${tasks.length} tasks done`) : null;
  }
  if (!isActive(run)) return null;
  const agents = Object.values(run.agents);
  if (agents.length > 1) {
    const ended = agents.filter((a) => a.status !== "running").length;
    return meter(ended, agents.length, `${ended} of ${agents.length} agents finished`);
  }
  return movingBar();
}

// ---- agents working inside a run ---------------------------------------------
const unfolded = {};   // which agent lists you have opened or closed

function agentLine(agent) {
  const tasks = Object.values(agent.tasks);
  const running = agent.status === "running";
  const bar = !running ? meter(1, 1, agent.status) : tasks.length ? meter(doneOf(tasks), tasks.length, "Tasks done") : movingBar();
  const text = !running ? agent.status : tasks.length ? `${doneOf(tasks)} of ${tasks.length}` : "working";
  return el("li", { className: `agent ${agent.status}`, title: agent.activity },
    el("span", { className: "agent-name" }, agent.name), bar, el("span", { className: "count" }, text),
    running ? el("span", { className: "doing" }, agent.activity) : null);
}

function agentList(run, where, startOpen) {
  const agents = Object.values(run.agents);
  if (!agents.length) return null;
  const working = agents.filter((a) => a.status === "running").length;
  const key = `${where}/${run.id}`;
  const box = el("details", { className: "agents", open: unfolded[key] ?? startOpen },
    el("summary", {}, working && agents.length > 1 ? `${working} of ${agents.length} agents working`
      : `${agents.length} agent${agents.length > 1 ? "s" : ""}${working ? " working" : ", all finished"}`),
    el("ul", {}, ...agents.map(agentLine)));
  box.addEventListener("toggle", () => { unfolded[key] = box.open; });
  return box;
}

// ---- one row per run -----------------------------------------------------------
// Shown when you point at a run, as a long name may be cut short.
const about = (run) => [`${agentName(run)}: ${run.name}`, `Started with: ${run.title}`, run.cwd, place(run)].filter(Boolean).join("\n");
const look = (run) => `${run.status}${run.quiet ? " stuck" : ""}${isDone(run) ? " finished" : ""}`;

function row(run, open, mini = false) {
  return el("article", { className: `run ${look(run)}${run.unread ? " unread" : ""}${!mini && run.id === selected ? " selected" : ""}`,
      title: about(run) },
    el("span", { className: "dot" }),
    el("button", { className: "open", onclick: () => open(run.id) },
      nameOf(run), mini ? null : el("span", { className: "hint" }, hint(run))),
    tools(run, !mini),
    el("span", { className: "time" }, run.muted && !mini ? `Muted · ${timing(run)}` : timing(run)),
    stateLine(run),
    isDone(run) ? lastLine(run) : null,
    agentList(run, mini ? "mini" : "list", mini && Object.values(run.agents).some((a) => a.status === "running")),
    progress(run),
    canDecide(run) ? decide(run) : null);
}

// The last line of a finished run's answer, so the list can be read without opening runs.
function lastLine(run) {
  const said = run.thread.at(-1);
  if (!said || said.who === "you") return null;
  // Prose only: code and diagrams say little in one line.
  const line = said.text.replace(/^\s*(```|~~~)[\s\S]*?(^\s*\1.*$|(?![\s\S]))/gm, "").split("\n").map((l) => l.trim())
    .filter((l) => l && !/^[|\s:-]+$|^[-*_]{3,}$/.test(l)).at(-1);
  if (!line) return null;
  return el("div", { className: "last" }, line.replace(/^([#>]+|[-*+]|\d+[.)])\s+/, "")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1").replace(/\*+|`/g, "").replace(/^\|\s*|\s*\|$/g, ""));
}

function markDone(run) {
  return el("button", { onclick: () => api(`/api/runs/${run.id}/done`, {}) }, "Mark as done");
}

// Why the run is not working right now, shown at the end of the chat.
function outcome(run) {
  if (run.status === "running") return aboutAgents(run.activity) ? [] : [`${run.activity}…`];
  if (run.status === "waiting") {
    return [el("b", {}, "Waiting for your decision"), el("p", {}, run.question), markDone(run)];
  }
  if (run.status === "done" && run.activity.startsWith("Finished")) {
    return ["Finished. Nothing is waiting on you."];
  }
  return run.status === "needs_you" ? [] : [run.activity];
}

function decide(run) {
  const send = (allow) => api(`/api/runs/${run.id}/answer`, { request: run.request.id, allow });
  return el("div", { className: "bar answer" },
    el("button", { className: "primary", onclick: () => send(true) }, "Approve"),
    el("button", { className: "plain", onclick: () => send(false) }, "Deny"));
}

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
  return hosts.map((host) => [machine(host),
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
    section(name, byMachine ? counts(runs) : runs.length, runs));
  if (hidden.length) out.push(section("Hidden", counts(hidden), hidden, false));
  return out;
}

// ---- the pop-out: the same runs, only smaller ----------------------------------
const RECENT = 10 * 60;
const WIDTH = { expanded: 296, small: 250 };
// The Mac window remembers the view itself and passes it in the address.
let view = (isWindow ? new URLSearchParams(location.search).get("view") : prefs.get("view")) === "small" ? "small" : "expanded";
const tellMac = (message) => window.webkit?.messageHandlers?.dash?.postMessage(message);

function setView(next) {
  view = next;
  if (isWindow) tellMac({ view }); else prefs.set("view", view);
  draw();
  if (floating) {
    const frame = floating.outerHeight - floating.innerHeight;
    floating.resizeTo(WIDTH[view], Math.min(floating.document.querySelector(".mini").offsetHeight, 560) + frame);
  }
}

// One line: what it is, whether it needs you, and how far along.
function smallRow(run, open) {
  return el("button", { className: `line ${look(run)}`, title: about(run),
    onclick: () => open(run.id) },
    el("span", { className: "dot" }), nameOf(run), progress(run) || el("span"));
}

let showFinished = false;   // in the small window, finished runs are one line until you open it
const draw_ = () => draw();

function miniPage(open) {
  const shown = state.runs.filter((r) => !r.hidden);
  // Finished runs stay while their session is open, and for a while after it closes.
  const current = shown.filter((r) => r.open || !r.turn_ended || Date.now() / 1000 - r.turn_ended < RECENT)
    .sort((a, b) => order(a) - order(b));
  const small = view === "small";
  const draw = (run) => (small ? smallRow(run, open) : row(run, open, true));
  // Runs that work or wait on you are listed. Finished ones fold into one line.
  const active = current.filter((r) => order(r) < 2);
  const finished = current.filter((r) => order(r) >= 2);
  const hosts = [...new Set(active.map((r) => r.host))].sort((a, b) => (b === state.here) - (a === state.here));
  const list = hosts.length > 1
    ? hosts.flatMap((host) => [...(host === state.here ? [] : [el("h3", {}, machine(host))]), ...active.filter((r) => r.host === host).map(draw)])
    : active.map(draw);
  if (finished.length) {
    list.push(el("button", { className: "fold", "aria-expanded": String(showFinished),
      onclick: () => { showFinished = !showFinished; draw_(); } },
      `${showFinished ? "▾" : "▸"} ${finished.length} finished`), ...(showFinished ? finished.map(draw) : []));
  }
  // What is left of each agent's plan, so you need not open the dashboard to know.
  const left = Object.entries(state.usage || {}).filter(([, limits]) => limits.length).map(([agent, limits]) =>
    el("div", { className: "left" }, el("span", { className: `by ${agent}` }, agent), ...limits.map((limit) =>
      gauge(limit.name, limit.left, `${limit.left}%`, limit.left < 15,
        `${limit.left}% of the ${limit.name} allowance left${limit.resets ? `. Resets ${clock(limit.resets)}` : ""}`))));
  const hidden = state.runs.filter((r) => r.hidden && STATUS[0][1](r)).length;
  return el("div", { className: `mini ${view}` },
    el("div", { className: "grip" }, el("span", { className: "grow machine" }, machine(state.here)),
      isWindow ? el("button", { className: "close", onclick: () => tellMac({ close: true }) }, "Close") : null,
      el("button", { onclick: () => setView(small ? "expanded" : "small") }, small ? "Expand" : "Shrink")),
    offline ? el("p", { className: "note" }, "Reconnecting…") : null,
    ...list,
    list.length ? null : el("p", { className: "note" }, "Nothing running"),
    ...left,
    hidden ? el("p", { className: "note" }, `${hidden} hidden need${hidden > 1 ? "" : "s"} you`) : null);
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
let drawnUsing = null;
const drafts = {};   // run id -> unsent reply, so a draft never goes to the wrong run

function clock(seconds) {
  const when = new Date(seconds * 1000);
  const time = when.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return when.toDateString() === new Date().toDateString() ? time
    : `${when.toLocaleDateString([], { day: "numeric", month: "short" })}, ${time}`;
}

// A menu whose first line means "leave it as it is".
// label is what the menu shows when nothing is chosen: the model or effort in use, when known.
function fill(menu, label, values, value) {
  const names = state.models?.names || {};
  menu.replaceChildren(el("option", { value: "" }, label),
    ...values.map((v) => el("option", { value: v }, names[v] || v)));
  menu.value = values.includes(value) ? value : "";
  menu.hidden = !values.length;
}

// Double-click a diagram to see it at the size of the window. A click or Escape closes it.
function enlarge(picture) {
  const drawing = picture.querySelector("svg")?.cloneNode(true);
  if (!drawing) return;
  drawing.removeAttribute("width");
  drawing.removeAttribute("height");
  drawing.style.maxWidth = "none";   // the rest of its style carries the diagram's colours
  const close = () => { view.remove(); document.removeEventListener("keydown", onKey); };
  const onKey = (event) => { if (event.key === "Escape") close(); };
  const view = el("div", { id: "zoom", className: "picture", onclick: close, title: "Click or press Escape to close" });
  view.append(drawing);
  document.addEventListener("keydown", onKey);
  document.body.append(view);
}
const touch = matchMedia("(hover: none)").matches;   // a phone: one tap is enough
document.addEventListener(touch ? "click" : "dblclick", (event) => {
  const picture = event.target.closest?.(".picture");
  if (!picture || picture.id === "zoom") return;
  getSelection()?.removeAllRanges();   // a double-click also selects a word
  enlarge(picture);
});

// Draws LaTeX as equations. KaTeX loads with the first one. What it can't read stays as text.
let katexLoading = null;
async function drawMath() {
  const waiting = [...document.querySelectorAll(".math:not(.drawn)")];
  if (!waiting.length) return;
  katexLoading ??= new Promise((done, failed) => {
    document.head.append(el("link", { rel: "stylesheet", href: "/static/vendor/katex/katex.min.css" }),
      el("script", { src: "/static/vendor/katex/katex.min.js", onload: done, onerror: failed }));
  });
  try { await katexLoading; } catch { return; }
  for (const node of waiting) {
    node.classList.add("drawn");
    try {
      const drawn = el("span");
      katex.render(node.dataset.tex, drawn, { displayMode: node.classList.contains("display"), throwOnError: true });
      node.title = node.textContent;   // the LaTeX, for copying
      node.replaceChildren(drawn);
    } catch { /* not LaTeX after all */ }
  }
}

// Draws mermaid blocks as pictures. The library is large, so it loads with the first diagram.
const pictures = new Map();   // source -> finished drawing
let mermaidLoading = null;
async function drawDiagrams() {
  const waiting = [...document.querySelectorAll(".diagram:not(.drawn)")];
  const show = (box, source) => {
    box.classList.add("drawn");
    box.querySelector("pre").replaceWith(el("div", { className: "picture", innerHTML: pictures.get(source) }));
  };
  for (const box of waiting.filter((b) => pictures.has(b.querySelector("pre").textContent))) {
    show(box, box.querySelector("pre").textContent);
  }
  const rest = waiting.filter((b) => !b.classList.contains("drawn"));
  if (!rest.length) return;
  mermaidLoading ??= new Promise((done, failed) => {
    document.head.append(el("script", { src: "/static/vendor/mermaid.min.js", onload: done, onerror: failed }));
  }).then(() => {
    const ink = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    // One scheme for every diagram: blue boxes, amber decisions and notes, green ends. See style.css.
    mermaid.initialize({ startOnLoad: false, securityLevel: "strict", htmlLabels: false, theme: "base",
      themeVariables: { background: ink("--bg"), textColor: ink("--ink"), lineColor: ink("--d-line"),
        primaryColor: ink("--d-box"), primaryBorderColor: ink("--d-box-edge"), primaryTextColor: ink("--ink"),
        secondaryColor: ink("--d-ask"), secondaryBorderColor: ink("--d-ask-edge"), secondaryTextColor: ink("--ink"),
        tertiaryColor: ink("--d-end"), tertiaryBorderColor: ink("--d-end-edge"), tertiaryTextColor: ink("--ink"),
        noteBkgColor: ink("--d-ask"), noteBorderColor: ink("--d-ask-edge"), noteTextColor: ink("--ink"),
        clusterBkg: ink("--soft"), clusterBorder: ink("--rest"), edgeLabelBackground: ink("--bg"),
        fontFamily: getComputedStyle(document.body).fontFamily, fontSize: "14px" } });
  });
  try { await mermaidLoading; } catch { return; }   // the code stays readable
  for (const box of rest) {
    const source = box.querySelector("pre")?.textContent;
    if (!source || !box.isConnected) continue;
    // Claude is often still writing, or wrote something mermaid can't read: keep the code then.
    if (!pictures.has(source) && await mermaid.parse(source, { suppressErrors: true })) {
      pictures.set(source, (await mermaid.render(`diagram${pictures.size}`, source)).svg);
    }
    if (pictures.has(source) && box.isConnected) show(box, source);
  }
}

const timeOf = (at) => new Date(at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
function dayOf(at) {
  const when = new Date(at * 1000);
  const days = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(when).setHours(0, 0, 0, 0)) / 86400000);
  return days === 0 ? "Today" : days === 1 ? "Yesterday"
    : when.toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });
}

// What the agent did before an answer, as one quiet line that opens into the list.
function stepsLine(steps) {
  const count = (kind, distinct) => (distinct ? new Set(steps.filter((s) => s[0] === kind).map((s) => s[1])).size
    : steps.filter((s) => s[0] === kind).length);
  const say = (n, one, many) => (n ? `${one} ${n} ${n === 1 ? many[0] : many[1]}` : null);
  const parts = [say(count("command"), "ran", ["command", "commands"]), say(count("edit", true), "edited", ["file", "files"]),
    say(count("read", true), "read", ["file", "files"]), say(count("search"), "searched", ["time", "times"]),
    say(count("agent"), "started", ["agent", "agents"]), say(count("tool"), "used", ["other tool", "other tools"])]
    .filter(Boolean).join(", ");
  return el("details", { className: "steps" }, el("summary", {}, parts[0].toUpperCase() + parts.slice(1)),
    el("ul", {}, ...steps.map(([, what]) => el("li", {}, what))));
}

// Copies a whole message as it was written, Markdown included.
function copyButton(text) {
  const button = el("button", { type: "button", className: "quiet copy", onclick: async () => {
    await navigator.clipboard.writeText(text);
    button.textContent = "Copied";
    setTimeout(() => { button.textContent = "Copy"; }, 1500);
  } }, "Copy");
  return button;
}

const unfoldedAnswers = new Set();   // long answers you opened stay open
function message(run, m, latest) {
  const key = `${run.id}/${m.at}`;
  const node = el("article", { className: `message ${m.who} from-${run.agent}${m.waiting ? " waiting" : ""}`,
      "aria-label": `${m.who === "you" ? "You" : agentName(run)}, ${clock(m.at)}` },
    m.steps?.length ? stepsLine(m.steps) : null,
    el("div", { className: "text" }, ...(m.who === "you" ? [m.text] : markdown(m.text))),
    el("time", {}, timeOf(m.at), m.waiting ? " · waiting for the agent to take it in" : "", copyButton(m.text)));
  // An older answer that fills more than a screen is cut short, so the latest stays in view.
  node.fold = () => {
    if (latest || m.who === "you" || node.querySelector(".text").scrollHeight < 620) return;
    const more = el("button", { type: "button", className: "quiet more", onclick: () => {
      const open = node.classList.toggle("open");
      more.textContent = open ? "Show less" : "Show more";
      unfoldedAnswers[open ? "add" : "delete"](key);
    } }, unfoldedAnswers.has(key) ? "Show less" : "Show more");
    node.classList.add("long");
    node.classList.toggle("open", unfoldedAnswers.has(key));
    node.querySelector("time").before(more);
  };
  return node;
}

// When an allowance starts again: the time if that is today, otherwise the day too.
function resetAt(at) {
  const when = new Date(at * 1000);
  const time = when.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return when.toDateString() === new Date().toDateString() ? time
    : `${when.toLocaleDateString([], { weekday: "short" })} ${time}`;
}

// A bar for one allowance or for the context window.
function gauge(name, filled, words, low, title) {
  const bar = el("i");
  bar.style.setProperty("--v", `${Math.min(100, filled)}%`);
  return el("span", { className: `meter${low ? " low" : ""}`, title }, name, bar, ...[words].flat());
}

function fitReply() {
  const text = $("text");
  text.style.height = "auto";
  text.style.height = `${Math.min(text.scrollHeight + 2, 200)}px`;
}

function drawPanel() {
  const run = state.runs.find((r) => r.id === selected);
  $("panel").hidden = !run;
  $("nothing").hidden = Boolean(run);
  if (!run) { drawnRun = null; return; }
  // Opening a run you have not looked at since it finished takes its mark off.
  if (run.unread && document.visibilityState === "visible" && markingSeen !== run.id) {
    markingSeen = run.id;
    api(`/api/runs/${run.id}/seen`, {}).finally(() => { markingSeen = null; });
  }
  const chat = $("chat");
  const switched = drawnRun !== run.id;
  // Follow new messages only while you are at the bottom. If you have scrolled up to read, stay put.
  const follow = switched || atBottom;
  // Where you are reading: the first message in view, and how far down the screen it starts.
  const edge = () => chat.getBoundingClientRect().top;
  const reading = [...$("thread").children].findIndex((node) => node.getBoundingClientRect().bottom > edge());
  const offset = reading < 0 ? 0 : $("thread").children[reading].getBoundingClientRect().top - edge();
  if (switched) {
    drawnRun = run.id;
    $("text").value = drafts[run.id] || "";
    $("ultra").checked = run.ultra;
  }
  // The menus name what the agent says it is using, until you pick something else.
  const using = `${run.id}/${run.using?.model}/${run.using?.effort}/${run.using?.fast}/${state.models?.claude?.length}`;
  if (using !== drawnUsing) {
    drawnUsing = using;
    $("fast").checked = Boolean(run.using?.fast ?? run.fast);
    fill($("model"), run.using?.model || "Model", state.models?.[run.agent] || [], switched ? run.model : $("model").value);
    fill($("effort"), run.using?.effort || "Effort", state.models?.efforts || [], switched ? run.effort : $("effort").value);
  }
  $("ultrarow").hidden = run.agent !== "claude";
  $("fastrow").hidden = run.agent !== "codex";
  $("text").placeholder = `Reply to ${agentName(run)}`;
  $("title").textContent = run.name;
  $("where").textContent = [run.project, place(run)].filter(Boolean).join(" · ");
  $("where").title = run.cwd;
  $("panel").querySelector(".tools")?.replaceWith(tools(run, true));

  const tasks = Object.values(run.tasks);
  const marks = { completed: "✓", in_progress: "▸", pending: "○" };
  $("taskbox").hidden = !tasks.length;
  $("tasksum").textContent = `${doneOf(tasks)} of ${tasks.length} tasks done`;
  $("tasks").replaceChildren(...tasks.map((t) =>
    el("li", { className: t.status }, `${marks[t.status] || "○"} ${t.subject}`)));

  $("agents").replaceChildren(...[agentList(run, "chat", true)].filter(Boolean));

  const thread = `${run.id}/${run.thread.length}/${run.thread.at(-1)?.at}`;
  if (thread !== drawnThread) {
    drawnThread = thread;
    // The answer you may be reading is no longer the latest: don't fold it under you.
    if (!follow && drawnLatest) unfoldedAnswers.add(drawnLatest);
    drawnLatest = `${run.id}/${run.thread.at(-1)?.at}`;
    const nodes = [];
    // Days are marked once a thread reaches back before today.
    const marked = run.thread.length && dayOf(run.thread[0].at) !== "Today";
    run.thread.forEach((m, i) => {
      if (marked && (!i || dayOf(m.at) !== dayOf(run.thread[i - 1].at))) nodes.push(el("div", { className: "day" }, dayOf(m.at)));
      nodes.push(message(run, m, i === run.thread.length - 1));
    });
    $("thread").replaceChildren(...nodes);
    nodes.forEach((node) => node.fold?.());
    drawDiagrams();
    drawMath();
  }
  drawRequest(run);

  const elsewhere = run.host !== state.here;
  $("outcome").className = run.status;
  $("outcome").replaceChildren(...outcome(run));
  const working = run.status === "running";
  // What is left of the plan for this agent, and how full this run's context is.
  const left = (state.usage?.[run.agent] || []).map((limit) => gauge(limit.name, limit.left,
    [`${limit.left}%`, el("span", { className: "wordy" }, limit.resets ? " left · resets " : " left"),
      limit.resets ? resetAt(limit.resets) : ""],
    limit.left < 15, limit.resets ? `Resets ${clock(limit.resets)}` : ""));
  if (run.context !== null && run.context !== undefined) {
    left.push(gauge("context", run.context, `${run.context}% used`, run.context > 85, "How full this run's context is"));
  }
  $("usage").replaceChildren(...left);
  $("reply").querySelector(".box").hidden = elsewhere;
  $("reply").classList.toggle("fixed", elsewhere);
  const inPane = run.open && run.pid && run.tmux;
  $("hint").textContent = elsewhere ? `This run is on ${run.host}, so reply there.`
    : run.status === "needs_you" ? "Answer the request above first."
    : working ? (inPane ? `${agentName(run)} is working. It takes your message in when it is ready.`
      : `${agentName(run)} is working. You can reply when it stops.`)
    : !run.open || !run.pid ? ""
    : !run.tmux ? "This run is still open elsewhere, so your reply continues in a copy."
    : "";
  // Where a choice outlasts the run, the pickers say so when you point at them.
  $("model").title = $("effort").title = run.agent !== "codex" && inPane && !elsewhere && !working
    ? "A model or effort you pick also becomes Claude's default." : "";
  fitReply();
  sendOrStop();
  const same = $("thread").children[reading];
  if (follow) chat.scrollTop = chat.scrollHeight;
  else if (same) chat.scrollTop += same.getBoundingClientRect().top - edge() - offset;
  if (follow) atBottom = true;
  showLatest();
}

let markingSeen = null;  // the run whose "finished" mark is being taken off
let atBottom = true;     // whether you are reading the newest lines
let drawnLatest = null;
function showLatest() {
  const chat = $("chat");
  atBottom = chat.scrollHeight - chat.scrollTop - chat.clientHeight < 40;
  $("latest").hidden = chat.scrollHeight - chat.scrollTop - chat.clientHeight < 400;
  showAsked();
}

// Once your question has scrolled off the top, its first line stays there while you read the answer.
let askedNode = null;
function showAsked() {
  const top = $("chat").getBoundingClientRect().top;
  askedNode = null;
  for (const node of $("thread").children) {
    const box = node.getBoundingClientRect();
    if (box.top >= top) break;
    if (node.classList.contains("you")) askedNode = box.bottom <= top ? node : null;
  }
  const line = askedNode?.querySelector(".text").textContent.split("\n").find((text) => text.trim()) || "";
  $("asked").hidden = !line;
  if (line) $("asked").replaceChildren(el("span", {}, line.trim()));
}
$("asked").onclick = () => askedNode?.scrollIntoView({ block: "start" });
$("chat").addEventListener("scroll", showLatest, { passive: true });
$("latest").onclick = () => $("chat").scrollTo({ top: $("chat").scrollHeight, behavior: "smooth" });

// Drag the line between the list and the chat to share the width differently.
(() => {
  const line = $("divider");
  const set = (px) => (px ? $("app").style.setProperty("--side", `${px}px`) : $("app").style.removeProperty("--side"));
  set(prefs.get("side", 0));
  line.addEventListener("pointerdown", (down) => {
    line.setPointerCapture(down.pointerId);
    line.classList.add("dragging");
    let px = 0;
    const move = (e) => { px = Math.round(Math.max(240, Math.min(e.clientX, innerWidth - 380))); set(px); };
    line.addEventListener("pointermove", move);
    line.addEventListener("pointerup", () => {
      line.removeEventListener("pointermove", move);
      line.classList.remove("dragging");
      if (px) prefs.set("side", px);
    }, { once: true });
  });
  line.addEventListener("dblclick", () => { prefs.set("side", 0); set(0); });
})();

function select(id) {
  selected = id;
  history.replaceState(null, "", id ? `#run=${id}` : "/");
  draw();
}

// ---- your messages: everything you have sent, to put back into the reply box ----
function drawHistory() {
  if ($("history").hidden) return;
  const find = $("historyfind").value.trim().toLowerCase();
  const runs = $("historyall").checked ? state.runs : state.runs.filter((run) => run.id === selected);
  const seen = new Set();
  const said = runs.flatMap((run) => run.thread.filter((m) => m.who === "you").map((m) => ({ run, m })))
    .sort((a, b) => b.m.at - a.m.at)
    .filter(({ m }) => !seen.has(m.text) && seen.add(m.text) && (!find || m.text.toLowerCase().includes(find)));
  $("historylist").replaceChildren(...(said.length ? said.map(({ run, m }) =>
    el("button", { type: "button", title: "Put this into the reply box", onclick: () => {
      const box = $("text");
      box.value = box.value.trim() ? `${box.value.replace(/\s+$/, "")}\n${m.text}` : m.text;
      box.dispatchEvent(new Event("input"));
      box.focus();
      if (matchMedia("(max-width: 820px)").matches) $("history").hidden = true;
    } }, el("span", { className: "said" }, m.text),
      el("span", { className: "meta" }, `${new Date(m.at * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}${$("historyall").checked ? ` · ${run.name}` : ""}`)))
    : [el("p", { className: "dim" }, find ? "Nothing matches." : "Nothing sent yet.")]));
}
$("historybtn").onclick = () => { $("history").hidden = !$("history").hidden; if (!$("history").hidden) $("notes").hidden = true; prefs.set("history", !$("history").hidden); drawHistory(); };
$("historyclose").onclick = () => { $("history").hidden = true; prefs.set("history", false); };
$("historyfind").addEventListener("input", drawHistory);
$("historyall").addEventListener("change", drawHistory);
if (prefs.get("history", false) && !matchMedia("(max-width: 820px)").matches) $("history").hidden = false;

// ---- notes: things to keep, and commands to send later. Kept by the dashboard, so every device has them ----
function drawNotes() {
  const all = state.notes || [];
  const mine = all.filter((note) => note.run === selected).length;
  $("notesbtn").textContent = mine ? `Notes ${mine}` : "Notes";
  $("notesbtn").classList.toggle("has", mine > 0);
  if ($("notes").hidden) return;
  const shown = all.filter((note) => note.run === selected || $("notesall").checked);
  const stamp = (at) => new Date(at * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  const runOf = (note) => (note.run ? (state.runs.find((r) => r.id === note.run) || {}).name || "another run" : "all runs");
  $("noteslist").replaceChildren(...(shown.length ? shown.map((note) =>
    el("article", {}, el("p", { className: "said" }, note.text),
      el("div", { className: "bar" },
        el("button", { type: "button", className: "quiet use", title: "Put this into the reply box", onclick: () => {
          const box = $("text");
          box.value = box.value.trim() ? `${box.value.replace(/\s+$/, "")}\n${note.text}` : note.text;
          box.dispatchEvent(new Event("input"));
          box.focus();
          if (matchMedia("(max-width: 820px)").matches) $("notes").hidden = true;
        } }, "Use"),
        el("button", { type: "button", className: "quiet", onclick: () => api(`/api/notes/${note.id}`, undefined, "DELETE") }, "Delete"),
        el("span", { className: "meta" }, `${note.run === selected ? "" : `${runOf(note)} · `}${stamp(note.at)}`))))
    : [el("p", { className: "dim" }, $("notesall").checked ? "Nothing saved yet." : "Nothing saved for this run yet.")]));
}
// With "All runs" ticked a new note is for all runs; otherwise it belongs to the run you have open.
const saveNote = (text) => api("/api/notes", { text, run: $("notesall").checked ? "" : selected || "" });
// The note box: taller by default, grows as you type, and its top edge drags. Your height is remembered.
const noteBox = $("notestext");
const noteHeight = (px) => Math.round(Math.max(64, Math.min(px, innerHeight * 0.7)));
if (prefs.get("notesheight", 0)) noteBox.style.height = `${noteHeight(prefs.get("notesheight", 0))}px`;
noteBox.addEventListener("input", () => {
  if (noteBox.scrollHeight > noteBox.clientHeight) noteBox.style.height = `${noteHeight(noteBox.scrollHeight + 4)}px`;
});
// As in the reply box: Enter saves and Shift+Enter adds a line. On a phone, Enter adds a line.
noteBox.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing && !matchMedia("(pointer: coarse)").matches) {
    e.preventDefault();
    if (noteBox.value.trim()) $("notesnew").requestSubmit();
  }
});
$("notesgrip").addEventListener("pointerdown", (down) => {
  const grip = $("notesgrip"), from = noteBox.getBoundingClientRect().height;
  try { grip.setPointerCapture(down.pointerId); } catch { /* the drag still works while the pointer is on the handle */ }
  grip.classList.add("held");
  const move = (e) => { noteBox.style.height = `${noteHeight(from + down.clientY - e.clientY)}px`; };
  const up = () => {
    grip.classList.remove("held");
    grip.removeEventListener("pointermove", move);
    prefs.set("notesheight", Math.round(noteBox.getBoundingClientRect().height));
  };
  grip.addEventListener("pointermove", move);
  grip.addEventListener("pointerup", up, { once: true });
  grip.addEventListener("pointercancel", up, { once: true });
});

$("notesbtn").onclick = () => {
  $("notes").hidden = !$("notes").hidden;
  if (!$("notes").hidden) $("history").hidden = true;   // one side panel at a time
  drawNotes();
};
$("notesclose").onclick = () => { $("notes").hidden = true; };
$("notesall").addEventListener("change", drawNotes);
$("notesnew").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!$("notestext").value.trim()) return toast("Type a note first");
  if (await saveNote(noteBox.value)) {
    noteBox.value = "";
    noteBox.style.height = prefs.get("notesheight", 0) ? `${noteHeight(prefs.get("notesheight", 0))}px` : "";   // back to your size
  }
});
$("notesfrombox").onclick = async () => {
  const box = $("text");
  if (!box.value.trim()) return toast("The reply box is empty");
  if (await saveNote(box.value)) {
    box.value = "";
    delete drafts[selected];
    box.dispatchEvent(new Event("input"));
  }
};

// ---- background work: commands and agents that carry on while you do something else ----
// Puts an exact reference to a job into the reply box of its run.
function mention(run, text) {
  select(run.id);
  const box = $("text");
  box.value = `${box.value.replace(/\s+$/, "")}${box.value.trim() ? " " : ""}${text} `;
  box.dispatchEvent(new Event("input"));
  box.focus();
}

function jobRow(run, job) {
  const now = Date.now() / 1000;
  const what = job.what || job.command.split("\n")[0];
  const percent = job.progress == null ? "" : `${Math.round(job.progress * 100)}% · `;
  const when = job.ended ? `finished ${ago(now - job.ended)} ago` : `${percent}running ${ago(now - job.started)}`;
  return el("article", { className: `job${job.ended ? " ended" : ""}`, title: job.command },
    el("button", { className: "open", onclick: () => select(run.id) }, el("span", { className: "what" }, what)),
    el("button", { className: "quiet mention", title: "Put an exact reference to this in your reply",
      onclick: () => mention(run, `the background job "${what}" (task ID ${job.id}, output file ${job.output})`) }, "Mention"),
    job.ended ? meter(1, 1, "Finished") : job.progress == null ? movingBar() : meter(job.progress, 1, `${percent}done`),
    el("span", { className: "of" }, `${run.name} · ${when}`),
    job.doing ? el("span", { className: "doing", title: job.doing }, job.doing) : null,
    job.using && !job.ended ? el("span", { className: "using" }, job.using) : null);
}

// A Kubernetes job, or every job of one run as one card. It belongs to no agent run for certain, so
// Mention goes to the run you have open, or to the run that last spoke of it.
function podRow(job, all) {
  const now = Date.now() / 1000;
  const run = state.runs.find((r) => r.id === (selected || job.run)) || state.runs.find((r) => r.id === job.run);
  const percent = job.progress == null ? "" : `${Math.round(job.progress * 100)}% · `;
  const when = job.ended ? `${job.state} ${ago(now - job.ended)} ago`
    : job.state === "waiting" ? `waiting ${ago(now - job.started)}` : `${percent}running ${ago(now - job.started)}`;
  const text = `the Kubernetes job ${job.name} (context ${job.context}, namespace ${job.namespace}${job.pod ? `, pod ${job.pod}` : ""}${job.folder ? `, run folder ${job.folder}` : ""})`;
  const going = all.filter((j) => !j.ended).length;
  const of = job.group ? `${all.length === 1 ? "1 job" : `${all.length} jobs${going > 1 ? `, ${going} going` : ""}`} · ${job.name} · ${when}`
    : `pod on ${job.context} · ${when}`;
  const watchers = [...new Map(all.flatMap((j) => j.watchers || []).map((w) => [w.id, w])).values()];
  return el("article", { className: `job ${job.state}${job.ended ? " ended" : ""}`, title: `${job.context} / ${job.namespace}` },
    el("button", { className: "open", disabled: !job.folder && !job.run, title: job.folder ? "Open this run's folder: paths, notes and log" : "",
      onclick: () => (job.folder ? openFolder(job) : select(job.run)) }, el("span", { className: "what" }, job.group || job.name)),
    el("button", { className: "quiet mention", title: run ? "Put an exact reference to this in your reply" : "Copy an exact reference to this",
      onclick: (event) => {
        if (run) return mention(run, text);
        navigator.clipboard.writeText(text);
        event.target.textContent = "Copied";
      } }, run ? "Mention" : "Copy"),
    job.ended ? meter(job.state === "failed" ? 0 : 1, 1, job.state) : job.progress == null ? movingBar() : meter(job.progress, 1, `${percent}done`),
    el("span", { className: "of" }, of),
    job.doing ? el("span", { className: "doing", title: job.doing }, job.doing) : null,
    job.using ? el("span", { className: "using" }, job.using) : null,
    ...watchers.map((w) => el("button", { className: "watch", title: "A command an agent left running names this job. Click to open that agent.",
      onclick: () => select(w.run) }, `watched by “${w.what}”`)));
}

// The jobs of one run, the one that matters first: going before ended, then the newest.
const sameRun = (job) => job.group || job.id;
const leadFirst = (jobs) => [...jobs].sort((a, b) => Boolean(a.ended) - Boolean(b.ended) || b.started - a.started);

function drawJobs() {
  // Going first, then the newest first.
  const order = (rows) => rows.sort((a, b) => a.ended - b.ended || b.started - a.started);
  const groups = new Map();
  for (const job of state.pods || []) groups.set(sameRun(job), [...(groups.get(sameRun(job)) || []), job]);
  const pods = order([...groups.values()].map((jobs) => {
    const lead = leadFirst(jobs)[0];
    return { ended: Boolean(lead.ended), started: lead.started, row: podRow(lead, jobs) };
  }));
  const watching = new Map((state.pods || []).flatMap((job) => (job.watchers || []).map((w) => [w.id, job])));
  const commands = order(state.runs.filter((run) => !run.hidden && run.host === state.here).flatMap((run) =>
    Object.values(run.jobs || {}).map((job) => {
      const row = jobRow(run, job), pod = watching.get(job.id);
      if (pod && !job.ended) row.append(el("button", { className: "watch", disabled: !pod.folder,
        onclick: () => openFolder(pod) }, `watching ${pod.name}${pod.ended ? `, which has ${pod.state}` : ""}`));
      return { ended: Boolean(job.ended), started: job.started, row };
    })));
  const going = (rows) => rows.filter((row) => !row.ended).length;
  const count = (name, rows) => `${name} · ${going(rows) ? `${going(rows)} running` : "none running"}`;
  $("jobs").hidden = !pods.length && !commands.length;
  $("jobsum").textContent = pods.length ? count("K8s jobs", pods) : count("Background commands", commands);
  const heading = (text) => el("h4", {}, text);
  $("joblist").replaceChildren(
    ...pods.map((item) => item.row),
    ...(pods.length && commands.length ? [heading(count("Background commands", commands))] : []),
    ...commands.map((item) => item.row));
  drawFolderJobs();
}

// ---- a run's folder: where its things are, its notes, and the end of its log ----
let folderOf = null;   // the job whose run is open

async function openFolder(job) {
  folderOf = { key: sameRun(job), id: job.id };
  $("foldername").textContent = job.group || job.name;
  $("folder").hidden = false;
  $("foldernotes").replaceChildren(el("p", { className: "dim" }, "Reading the folder…"));
  drawFolderJobs();
  const found = await api(`/api/jobs/folder?job=${encodeURIComponent(job.id)}`, undefined, "GET");
  if (!folderOf || folderOf.id !== job.id) return;
  if (!found) return $("foldernotes").replaceChildren(el("p", { className: "dim" }, "The folder could not be read."));
  const stamp = (at) => new Date(at * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  const note = (file, open) => {
    const body = el("div", { className: "text" });
    const box = el("details", {}, el("summary", {}, file.path, el("span", { className: "meta" }, `changed ${stamp(file.changed)}`)), body);
    box.addEventListener("toggle", async () => {
      if (!box.open || body.childNodes.length) return;
      body.textContent = "Reading…";
      const read = await api(`/api/jobs/note?job=${encodeURIComponent(job.id)}&path=${encodeURIComponent(file.path)}`, undefined, "GET");
      body.replaceChildren(...(read ? markdown(read.text) : ["It could not be read."]));
      drawDiagrams();
      drawMath();
    });
    box.open = open;
    return box;
  };
  // The instructions open by themselves; the rest wait for a click.
  const first = found.notes.findIndex((file) => /^instruction/i.test(file.path));
  $("foldernotes").replaceChildren(
    el("h4", {}, "Where things are"),
    el("div", { className: "path" }, el("span", {}, found.folder), copyButton(found.folder)),
    el("div", { className: "entries" }, found.entries.join("   ") + (found.more ? `   and ${found.more} more` : "")),
    el("h4", {}, found.notes.length ? "Notes in the folder" : "No Markdown notes in the folder"),
    ...found.notes.map((file, at) => note(file, at === first)),
    ...(found.tail.length ? [el("h4", {}, "End of the log"), el("pre", { className: "tail" }, found.tail.join("\n"))] : []));
}

// The jobs of the open run, kept up to date while the panel is open.
function drawFolderJobs() {
  if ($("folder").hidden || !folderOf) return;
  const jobs = leadFirst((state.pods || []).filter((job) => sameRun(job) === folderOf.key));
  $("folderjobs").replaceChildren(el("h4", {}, jobs.length ? "Jobs of this run" : "Its jobs are no longer listed"),
    ...jobs.map((job) => podRow({ ...job, group: "", folder: "" }, [job])));
}
$("folderclose").onclick = () => { $("folder").hidden = true; folderOf = null; };
$("jobs").open = prefs.get("jobs", true);
$("jobs").addEventListener("toggle", () => prefs.set("jobs", $("jobs").open));

function draw() {
  if (isWindow) return drawWindow();
  $("list").replaceChildren(...rows(), ...mutedSessions());
  drawJobs();
  drawPanel();
  drawHistory();
  drawNotes();
  $("here").textContent = $("machine").textContent = machine(state.here);
  if (document.activeElement !== $("rename")) $("rename").value = machine(state.here);
  $("folders").replaceChildren(...[...new Set(state.runs.filter((r) => r.host === state.here).map((r) => r.cwd))]
    .map((value) => el("option", { value })));
  const waiting = state.runs.filter(STATUS[0][1]).length;
  document.title = `${waiting ? `(${waiting}) ` : ""}${machine(state.here)} · Agent Dash`;
  if (floating) {
    floating.document.title = document.title;
    floating.document.body.replaceChildren(miniPage((id) => { select(id); window.focus(); }));
  }
  const phones = state.phones || [];
  $("phones").hidden = !phones.length;
  $("phones").replaceChildren(el("p", { className: "dim" }, "Signed-in phones"), ...phones.map((phone) =>
    el("div", { className: "bar" },
      el("span", { className: "grow" }, phone.name, el("span", { className: "dim" },
        phone.id === state.me ? " this one" : ` opened ${ago(Date.now() / 1000 - phone.seen)} ago`)),
      tool("Sign out", `Sign out ${phone.name}`, () => api(`/api/phones/${phone.id}`, undefined, "DELETE")))));
  $("autorow").hidden = !state.window;
  followWindow();
}

// ---- the Mac window --------------------------------------------------------
let offline = false;
let pointer = null;   // where the mouse is; the window isn't active, so macOS gives no hover

function drawWindow() {
  $("app").hidden = true;
  $("login").hidden = true;
  $("mini").hidden = false;
  const top = $("mini").firstChild?.scrollTop;
  $("mini").replaceChildren(miniPage((id) => tellMac({ open: id })));
  $("mini").firstChild.scrollTop = top || 0;
  pointAt(pointer);
  tellMac({ width: WIDTH[view], height: $("mini").firstChild.scrollHeight });
}

// Called by the Mac window as the mouse moves over it.
function pointAt(at) {
  pointer = at;
  document.querySelectorAll(".pointed").forEach((node) => node.classList.remove("pointed"));
  if (!at) return;
  document.body.classList.add("pointed");
  document.elementFromPoint(at.x, at.y)?.closest(".run")?.classList.add("pointed");
}

// Tells the Mac window when you are on this page and when you leave it.
let present = false;

function tellWindow(event) {
  if (!state.window || isPhone || isWindow) return;
  fetch("/api/page", { method: "POST", keepalive: true, headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ event }) }).catch(() => {});
}

function arrived() {
  if (document.visibilityState !== "visible" || !document.hasFocus() || !prefs.get("autopop", true)) return;
  present = true;
  tellWindow("here");
}

function left() {
  if (present) tellWindow("left");
  present = false;
}

// Phones quietly cut the connection of an app in the background.
document.addEventListener("visibilitychange", () => {
  if (isPhone && stream && document.visibilityState === "visible") { stream.close(); connect(); }
});
window.addEventListener("focus", arrived);
window.addEventListener("pagehide", left);
document.addEventListener("visibilitychange", () => (document.visibilityState === "visible" ? arrived() : left()));

// Clicking a run in the Mac window shows it on this page if you can see this page.
// Otherwise it opens a new tab, and an older tab opened that way closes itself.
let seenOpen = null;
let windowWasThere = false;

function followWindow() {
  if (state.window && !windowWasThere) arrived();
  windowWasThere = state.window;
  const wanted = state.wanted || { n: 0 };
  const isNew = wanted.n && seenOpen !== null && wanted.n !== seenOpen;
  seenOpen = wanted.n;
  if (isNew && document.visibilityState === "visible" && !isPhone) {
    tellWindow("opened");
    select(wanted.run);
  }
}

const tabs = "BroadcastChannel" in window ? new BroadcastChannel("claude-dash") : null;
if (tabs && !isWindow) {
  tabs.onmessage = () => {
    if (sessionStorage.getItem("fromWindow") && document.visibilityState === "hidden" && !$("text").value) window.close();
  };
}

// ---- the browser's own pop-out -----------------------------------------------
async function popOut() {
  if (state.window) return tellWindow("show");
  if (floating) return floating.close();
  // Just big enough for what is in it now; you can drag it to any size.
  const ruler = el("div", { className: "ruler" }, miniPage(() => {}));
  ruler.style.width = `${WIDTH[view]}px`;
  document.body.append(ruler);
  const size = { width: WIDTH[view], height: Math.min(Math.max(ruler.offsetHeight, 64), 560) };
  ruler.remove();
  if ("documentPictureInPicture" in window) {
    floating = await documentPictureInPicture.requestWindow({ ...size, disallowReturnToOpener: true });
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
  page.body.className = "popped";
  $("popout").textContent = "Close pop-out";
  floating.addEventListener("pagehide", () => { floating = null; $("popout").textContent = "Open pop-out"; });
  draw();
}

// ---- alerts ----------------------------------------------------------------
async function currentSubscription() {
  const worker = await navigator.serviceWorker.ready;
  return worker.pushManager.getSubscription();
}

async function setUpAlerts() {
  if (!("serviceWorker" in navigator) || !("PushManager" in window)) {
    $("alerts").onclick = () => toast(!window.isSecureContext
      ? "Alerts need an https address, such as the one Tailscale gives"
      : /iPhone|iPad/.test(navigator.userAgent)
      ? "First tap Share, then Add to Home Screen, and open Agent Dash from there"
      : "This browser doesn't support alerts here");
    return;
  }
  try {
    await navigator.serviceWorker.register("/sw.js");
  } catch {
    $("alerts").onclick = () => toast("This browser blocked alerts. Try Chrome, Edge or Safari");
    return;
  }
  navigator.serviceWorker.addEventListener("message", (e) => {
    // An alert about a Kubernetes job opens its run's folder; any other opens the agent's run.
    const pod = e.data.work && (state.pods || []).find((job) => job.id === e.data.work);
    if (pod && pod.folder) openFolder(pod);
    else if (e.data.run) select(e.data.run);
  });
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
      const reply = await api("/api/push", device.toJSON());
      if (!reply) await device.unsubscribe();
      else toast(reply.problem ? `The test alert failed. ${reply.problem}` : "Alerts are on. A test alert is on its way");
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
  if (isWindow) return tellMac({ refused: true });
  $("app").hidden = true;
  $("login").hidden = false;
}

// A page left open would keep running old code after an update. It loads the new version by
// itself, but never while you have something typed.
let build = null;
function renew() {
  build ??= state.build;
  const typing = Object.values(drafts).some(Boolean) || document.querySelector("dialog[open]");
  if (state.build && state.build !== build && !typing) location.reload();
}

function connect() {
  $("login").hidden = true;
  $("app").hidden = false;
  stream = new EventSource("/api/stream");
  stream.onmessage = (event) => {
    $("offline").hidden = true;
    offline = false;
    state = JSON.parse(event.data);
    renew();
    draw();
  };
  stream.onerror = async () => {
    $("offline").hidden = false;
    offline = true;
    if (isWindow) draw();
    if (stream.readyState === EventSource.CLOSED) {   // refused, so check why
      const check = await fetch("/api/push").catch(() => null);
      if (check && check.status === 401) showLogin();
      else setTimeout(connect, 3000);
    }
  };
}

async function signIn(token) {
  if (!await api("/api/login", { token })) return showLogin();
  connect();
  if (!isWindow) setUpAlerts();
}

$("login").addEventListener("submit", (e) => { e.preventDefault(); signIn($("key").value.trim()); });
$("back").onclick = () => select(null);
$("group").value = prefs.get("group", "status");
$("group").onchange = () => { prefs.set("group", $("group").value); draw(); };
$("rename").onchange = () => api("/api/name", { name: $("rename").value });
$("rename").onkeydown = (e) => { if (e.key === "Enter") $("rename").blur(); };
$("auto").checked = prefs.get("autopop", true);
$("auto").onchange = () => prefs.set("autopop", $("auto").checked);
// The menu closes when you click elsewhere or press Escape.
document.addEventListener("click", (e) => { if (!$("options").contains(e.target)) $("options").open = false; });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("options").open = false; });
$("popout").onclick = () => popOut().catch((e) => toast(`Could not pop out: ${e.message}`));
const newAgent = () => document.querySelector("#newagent input:checked").value;
function fillNew() {
  const agent = newAgent();
  fill($("newmodel"), "Model", state.models?.[agent] || [], $("newmodel").value);
  fill($("neweffort"), "Effort", state.models?.efforts || [], $("neweffort").value);
  $("promptlabel").textContent = `What should ${agent === "codex" ? "Codex" : "Claude"} do?`;
  $("newultrarow").hidden = agent !== "claude";
  $("newfastrow").hidden = agent !== "codex";
}
$("newagent").onchange = fillNew;
$("new").onclick = () => {
  $("newagent").hidden = !state.models?.codex?.length;   // Codex is not set up on this machine
  fillNew();
  $("start").showModal();
};
$("cancel").onclick = () => $("start").close();
$("startform").addEventListener("submit", async (event) => {
  event.preventDefault();
  const started = await api("/api/runs", { cwd: $("cwd").value, prompt: $("prompt").value,
    agent: newAgent(), model: $("newmodel").value, effort: $("neweffort").value, ultra: $("newultra").checked,
    ...(newAgent() === "codex" && $("newfast").checked ? { fast: true } : {}) });
  if (started) { $("start").close(); $("prompt").value = ""; select(started.id); }
});
// While a run works and nothing is typed, the send button stops it instead.
function sendOrStop() {
  const run = state.runs.find((r) => r.id === selected);
  const reachable = run && run.host === state.here && (run.managed || (run.open && run.pid && run.tmux));
  const stops = Boolean(reachable && run.status === "running" && !$("text").value.trim());
  $("send").classList.toggle("stops", stops);
  $("send").textContent = stops ? "■" : "↑";
  $("send").ariaLabel = stops ? "Stop" : "Send";
  $("send").title = stops ? "Stop what it is doing. The session stays open." : "";
}

$("reply").addEventListener("submit", async (event) => {
  event.preventDefault();
  const run = selected;
  const prompt = $("text").value;
  if ($("send").classList.contains("stops")) { await api(`/api/runs/${run}/stop`, {}); return; }
  if (!prompt.trim() || $("reply").inert) return;
  $("reply").inert = true;   // no double sends
  const choice = $("reply").classList.contains("fixed") ? {} : { model: $("model").value, effort: $("effort").value,
    ...($("ultrarow").hidden ? {} : { ultra: $("ultra").checked }),
    ...($("fastrow").hidden ? {} : { fast: $("fast").checked }) };
  const sent = await api(`/api/runs/${run}/reply`, { prompt, ...choice });
  $("reply").inert = false;
  if (!sent) return;
  delete drafts[run];
  if (selected === run) { $("text").value = ""; select(sent.id); }
});
$("text").addEventListener("input", () => { drafts[selected] = $("text").value; fitReply(); sendOrStop(); });
$("text").addEventListener("keydown", (e) => {
  // Enter sends and Shift+Enter adds a line. On a phone, Enter adds a line.
  const phone = matchMedia("(pointer: coarse)").matches;
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing && !phone) {
    e.preventDefault();
    if ($("text").value.trim()) $("reply").requestSubmit();   // Enter never stops a run: only the button does
  }
  // Up in an empty box brings back what you last sent in this run, as in a terminal. Up again goes
  // further back and Down comes forward. Once you edit the text, the arrows move the cursor again.
  if ((e.key === "ArrowUp" || e.key === "ArrowDown") && !e.shiftKey && !e.altKey && !e.metaKey && !e.ctrlKey) {
    const box = $("text");
    const sent = [...new Set((state.runs.find((r) => r.id === selected)?.thread || [])
      .filter((m) => m.who === "you").map((m) => m.text).reverse())];   // newest first
    const at = recalled.run === selected && box.value === sent[recalled.at] ? recalled.at : -1;
    if (box.value && at < 0) return;
    const next = at + (e.key === "ArrowUp" ? 1 : -1);
    if (next >= sent.length || (at < 0 && e.key === "ArrowDown")) return;
    e.preventDefault();
    recalled = { run: selected, at: next };
    box.value = next < 0 ? "" : sent[next];
    box.dispatchEvent(new Event("input"));
    box.setSelectionRange(box.value.length, box.value.length);
  }
});
let recalled = { run: null, at: -1 };   // which earlier message the Up key has brought back
window.addEventListener("hashchange", () => {
  const run = new URLSearchParams(location.hash.slice(1)).get("run");
  if (run) select(run);
});
setInterval(() => { if ((isWindow || !$("app").hidden) && !document.activeElement?.closest(".run")) draw(); }, 15000);

(async () => {
  // "./dash link" puts the key after the #, which browsers never send over the network.
  const link = new URLSearchParams(location.hash.slice(1));
  selected = link.get("run");
  if (link.get("from") === "window") {
    sessionStorage.setItem("fromWindow", "1");
    history.replaceState(null, "", `/#run=${selected}`);
    tabs?.postMessage("replaced");
  }
  const secret = link.get("key") || link.get("code");
  if (secret) {
    history.replaceState(null, "", location.pathname + location.search);
    const ready = link.get("code") && await fetch("/api/push").catch(() => null);
    if (!ready?.ok) return signIn(secret);   // a code scanned twice should not sign in twice
  }
  const check = await fetch("/api/push").catch(() => null);
  if (check && check.status === 401) return showLogin();
  connect();
  if (!isWindow) setUpAlerts();
})();
