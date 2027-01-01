// ===========================================================================
// agent.js — 代理, as it runs beside every page (server: agent_team/agent.py).
//
//   the bar       at the bottom of every page while the agent works, waits for an answer or stands
//                 still, and until its result has been looked at. 停下 is always one click away. On the
//                 page of that goal (views/agent.js) the bar is not needed.
//   taking over   what the agent works on carries data-thing on its page ("listing:B0…"). A click or a
//                 key of the seller in there pauses the agent at once, and the bar asks whether it
//                 should go on.
//
// It is the one place that asks the server how a goal is doing. Every answer with a goal in it is told
// to the window as "agent" (api.js), and the page of the goal draws itself from that.
// ===========================================================================
import * as api from "./api.js";
import { esc } from "./components.js";
import { isAuthError, requestLogin } from "./errors.js";
import { bus, state } from "./state.js";

const WORKING_MS = 1500, WAITING_MS = 15000;
let active = [];                // goals that are not over, as the server gave them
let over = null;                // one that ended while the seller was on another page
let problem = "";
let timer = 0;

export const switchHTML = (mode) => `<div class="choices agent-switch" role="group" aria-label="谁来做">${
  [["agent", "代理"], ["manual", "手动"]].map(([key, name]) =>
    `<button type="button" data-agent="${key}" aria-pressed="${key === mode}">${name}</button>`).join("")}</div>`;

const first = () => ["working", "waiting", "paused"].map((s) => active.find((g) => g.state === s)).find(Boolean) || null;
const onItsPage = (g) => location.pathname === `/agent/${g.id}`;

// ---- the bar ---------------------------------------------------------------------------------------
const button = (what, name, look = "quiet s") => `<button type="button" class="${look}" data-bar="${what}">${name}</button>`;
const goTo = (g, name) => `<a class="quiet s" href="/agent/${g.id}" data-nav>${name}</a>`;

function barHTML(g) {
  const goal = `<small>${esc(g.goal)}</small>`;
  const say = (word, text, acts) => `<p><b>${word}</b>${text ? ` ${esc(text)}` : ""}${goal}</p><div class="acts">${acts}</div>`;
  if (g === over) return say({ done: "代理做完了。", failed: "代理没有做完。" }[g.state] || "代理停下了。", "", goTo(g, "看结果") + button("seen", "知道了"));
  if (g.state === "working") return say("代理正在做", g.doing || "", goTo(g, "去看") + button("stop", "停下"));
  if (g.state === "waiting") return say("代理在等你回答。", "", goTo(g, "去看") + button("stop", "停下"));
  return say(g.why === "taken" ? "你动了代理正在处理的东西，它先停下了。要它接着做吗？" : "代理停在一半。", g.why === "taken" ? "" : g.why_text,
    button("go", "接着做") + button("stop", "到此为止") + (g.why === "taken" ? "" : goTo(g, "去看")));
}

function draw() {
  let bar = document.getElementById("agentBar");
  const now = first(), g = now && !onItsPage(now) ? now : over;
  document.body.classList.toggle("has-agent", !!g);
  if (!g) { if (bar) bar.remove(); return; }
  if (!bar) {
    bar = Object.assign(document.createElement("section"), { id: "agentBar" });
    bar.setAttribute("aria-label", "代理");
    bar.setAttribute("aria-live", "polite");
    bar.addEventListener("click", act);
    document.body.append(bar);
  }
  const html = barHTML(g) + (problem ? `<p class="form-error" role="alert">${esc(problem)}</p>` : "");
  if (bar.dataset.html !== html) { bar.innerHTML = html; bar.dataset.html = html; }
  bar.dataset.id = g.id;
}

async function act(e) {
  const at = e.target.closest("[data-bar]");
  if (!at) return;
  const id = Number(at.closest("#agentBar").dataset.id);
  if (at.dataset.bar === "seen") { over = null; draw(); return; }
  at.disabled = true;
  await ask(() => (at.dataset.bar === "go" ? api.goOnGoal(id) : api.stopGoal(id)));
  if (at.dataset.bar === "stop" && over && over.id === id) over = null;       // the seller knows
  at.disabled = false;
  draw();
}

// ---- asking the server --------------------------------------------------------------------------------
async function ask(call) {
  try {
    await call();
    problem = "";
  } catch (e) {
    if (isAuthError(e)) { requestLogin(); return; }
    problem = e.status ? e.message : "网络似乎断开了，请再试一次。";
    look();
  }
}

// One goal as it is now, whoever asked for it.
function heard(g) {
  const was = active.some((x) => x.id === g.id);
  active = active.filter((x) => x.id !== g.id);
  if (["working", "waiting", "paused"].includes(g.state)) active.unshift(g);
  else if (was && !onItsPage(g)) over = g;
  if (over && (onItsPage(over) || g.state === "working")) over = null;
  draw();
  next();
}

function next() {
  clearTimeout(timer);
  const g = first();
  if (g) timer = setTimeout(g.state === "working" ? () => see(g.id) : look, g.state === "working" ? WORKING_MS : WAITING_MS);
}

async function see(id) {
  try { await api.getGoal(id); } catch (e) {
    if (e.status) look(); else next();            // the network blinked: ask again
  }
}

async function look() {
  clearTimeout(timer);
  const who = state.account;
  if (!who) { active = []; over = null; problem = ""; draw(); return; }
  let home;
  try { home = await api.getAgent(); } catch (e) { if (!e.status) next(); return; }     // the next page asks again
  if (state.account !== who) return;
  const gone = active.filter((g) => !home.active.some((x) => x.id === g.id));
  active = home.active;
  if (over && onItsPage(over)) over = null;
  draw();
  next();
  gone.forEach((g) => see(g.id));                 // it ended, here or on another device
}

// ---- taking over ---------------------------------------------------------------------------------------
function things(e) {
  return e.composedPath().flatMap(({ dataset: d }) => (!d ? [] : d.thing ? [d.thing] : d.act && d.key ? [`mark:${d.key}`] : []));
}

let pausing = false;
async function mine(e) {
  const g = first();
  if (!e.isTrusted || pausing || !g || g.state !== "working") return;
  const both = things(e).filter((t) => g.things.includes(t));
  if (!both.length) return;
  pausing = true;
  await ask(() => api.pauseGoal(g.id, both));
  pausing = false;
}
["pointerdown", "click", "input"].forEach((name) => document.addEventListener(name, mine, true));

window.addEventListener("agent", (e) => heard(e.detail));
new MutationObserver(look).observe(document.getElementById("view"), { childList: true });
bus.addEventListener("account", look);
