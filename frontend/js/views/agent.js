// ===========================================================================
// agent.js — 代理 (/agent, /agent/<id>; server: agent_team/agent.py).
//
//   /agent        the switch 代理 / 手动, what it cost today and the most it may cost, the goals so far
//   /agent/<id>   one goal: what the agent is doing, its question with 同意 / 不同意, its report, and
//                 every step with its reason, its cost, what the seller decided and 撤回
//
// A question shows the whole of what will happen, above its buttons, and the answer carries the sign of
// exactly that text: a yes to an older question is refused by the server. js/agent.js asks how a goal is
// doing and tells the window; this page only draws it. What was typed is never lost by that.
// ===========================================================================
import * as api from "../api.js";
import { act, esc, phrases, rowHTML, skeleton } from "../components.js";
import { switchHTML } from "../agent.js";
import { isAuthError, renderErrorState, requestLogin } from "../errors.js";
import { flare } from "../planet.js";

const usd = (n) => (n > 0 && n < 0.01 ? "不到 US$0.01" : `US$${n.toFixed(2)}`);
const ARROW = `<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M10 16V4M5 9l5-5 5 5"/></svg>`;
const BACK = `<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M12 4 6 10l6 6"/></svg>`;
const ERROR = (e) => (e.status ? e.message : "网络似乎断开了，请再试一次。");

const WORDS = { working: ["正在做", "on"], waiting: ["等你回答", ""], paused: ["停在一半", "off"], done: ["做完了", ""],
  stopped: ["停下了", "off"], failed: ["没有做完", "bad"] };
const over = (g) => ["done", "stopped", "failed"].includes(g.state);

const lineHTML = (label, chars) => `<form class="agent-line" autocomplete="off" novalidate>
    <label class="field" for="agentText"><span class="sr">${esc(label)}</span>
      <input id="agentText" maxlength="${esc(chars)}" placeholder="${esc(label)}" enterkeyhint="send"></label>
    <button class="round" type="submit" aria-label="发送">${ARROW}</button></form>`;
const textHTML = (text, look = "") => (text ? `<p class="agent-text${look}">${esc(text)}</p>` : "");

// ---------------------------------------------------------------------------
// One goal
// ---------------------------------------------------------------------------
// A short first sentence is the title, the rest stands under the line.
function cut(text, most) {
  const found = text.match(/^([^\n]*?[。？！?!])\s*([\s\S]*)$/) || text.match(/^([^\n]+)\n*([\s\S]*)$/);
  return found && found[1].length <= most ? [found[1], found[2]] : ["", text];
}

function titleOf(g) {
  if (!g.readable) return ["这件事的记录现在读不出来。", ""];
  if (g.state === "working") return [`${g.doing || "在想怎么做"}…`, ""];
  if (g.ask) return cut(g.ask.question, 60)[0] ? cut(g.ask.question, 60) : ["有一件事要你决定。", g.ask.question];
  if (g.state === "paused") return [g.why === "taken" ? "你动了它正在处理的东西，它先停下了。" : g.why_text || "停在一半。", ""];
  const text = (g.report && g.report.text) || "";
  const [first, rest] = cut(text, 60);
  return first ? [first, rest] : [WORDS[g.state][0] + "。", text];
}

const ANSWERS = { yes: "你同意了", no: "你说不" };
function stepHTML(s, g) {
  const cost = s.cost ? usd(s.cost) : "";
  if (s.kind === "note") return `<div>${act("记录", "off")}<span><b>${esc(s.text)}</b></span><span class="v"></span></div>`;
  if (s.kind === "words") {
    return rowHTML({ act: act("退回重写", "off"), name: "AI 写的报告和程序的结果对不上", why: "这一份没有给你看。", value: cost,
      more: `<ul class="acq-notes">${(s.problems || []).map((p) => `<li>${esc(p)}</li>`).join("")}</ul>` });
  }
  if (s.kind === "ask") {
    const waits = !s.answer && g.state === "waiting";
    const said = !s.answer ? (waits ? "" : "你没有回答。") : ANSWERS[s.answer] || `你回答：${s.answer}`;
    return rowHTML({ act: act(waits ? "等你回答" : s.answer === "no" ? "没有做" : "问了你", waits ? "" : "off"), name: s.label, why: said, more: textHTML(s.text) });
  }
  const word = s.undone ? ["撤回了", "off"] : s.ok === true ? ["做了", ""] : s.ok === false ? ["没有做", "off"]
    : g.state === "working" ? ["正在做", "on"] : ["不清楚", "bad"];
  const acts = [s.link ? `<a class="acq-link" href="${esc(s.link)}" data-nav>打开这一页</a>` : "",
    s.undo && !s.undone && g.state !== "working" ? `<button type="button" class="link-btn" data-undo="${s.n}">撤回这一步</button>` : ""].join("");
  return rowHTML({ act: act(...word), name: s.label, why: s.why, value: cost,
    more: textHTML(s.text) + (acts ? `<p class="agent-acts">${acts}</p>` : "") });
}

function bodyHTML(g, rest, chars) {
  const { ask } = g, stop = `<button type="button" class="quiet s" data-do="stop">${g.state === "paused" ? "到此为止" : "停下"}</button>`;
  const parts = [];
  if (ask) {
    if (ask.changed) parts.push(`<p class="acq-why">内容刚刚变了，所以再问你一次。</p>`);
    parts.push(textHTML(rest, " quote"));
    if (ask.kind === "text") parts.push(lineHTML("写下你的回答", chars), `<div class="acts">${stop}</div>`);
    else {
      parts.push(`<div class="acts"><button type="button" class="go" data-do="yes">同意</button>
          <button type="button" class="quiet" data-do="no">不同意</button>${stop}</div>
        <p class="sample">${ask.kind === "limit" ? "只对这件事有效，每天的上限不变。" : "同意只算这一次，只算上面写的这些。"}</p>`);
    }
  } else if (g.state === "working") parts.push(`<div class="acts">${stop}</div>`);
  else if (g.state === "paused") {
    parts.push(`<div class="acts"><button type="button" class="go" data-do="go">接着做</button>${stop}</div>`);
  } else {
    const back = g.steps.filter((s) => s.undone).map((s) => s.label);
    if (back.length) parts.push(`<p class="acq-why">你后来撤回了：${esc(back.join("、"))}。</p>`);
    parts.push(textHTML(rest));
    const notes = (g.report && g.report.notes) || [];
    if (notes.length) parts.push(`<ul class="acq-notes">${notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul>`);
    parts.push(lineHTML("接着说，或者交给它另一件事", chars));
  }
  return parts.join("");
}

async function one(el, ctx, id) {
  let goal = null, home = null, busy = false, typed = "", drawn = "";
  const open = new Set();                         // steps that are unfolded
  el.innerHTML = `<div class="page agent" data-camera="answer"><div data-part="head">${skeleton()}</div>
    <div class="acq-msg" role="alert"></div><div data-part="now"></div><div data-part="steps"></div></div>`;
  const page = el.firstElementChild, part = (name) => page.querySelector(`[data-part="${name}"]`);
  const say = (text, ok) => {
    const msg = page.querySelector(".acq-msg");
    msg.textContent = text;
    msg.className = `acq-msg ${ok ? "form-ok" : "form-error"}`;
  };

  function put(name, html) {                      // only what changed is drawn again
    if (part(name).dataset.html === html) return;
    part(name).dataset.html = html;
    part(name).innerHTML = html;
  }

  function draw() {
    const [title, rest] = titleOf(goal);
    const plan = ["working", "waiting"].includes(goal.state) ? goal.plan : "";
    put("head", `<a class="back" href="/chat" data-nav aria-label="回到聊天"><span class="round">${BACK}</span><span>${esc(goal.goal)}</span></a>
      <h1 aria-live="polite">${phrases(title)}</h1>${plan ? `<p class="say">${esc(plan)}</p>` : ""}<div class="stage" data-stage></div>`);
    put("now", `<div class="sec cover">${bodyHTML(goal, rest, home.goal_chars)}</div>`);
    const input = page.querySelector("#agentText");
    if (input && drawn !== goal.state) input.value = typed;
    drawn = goal.state;
    const steps = goal.steps.map((s) => stepHTML(s, goal)).join("");
    put("steps", `${steps ? `<section class="sec cover"><h2>${over(goal) ? "它做过的每一步" : "到现在做的每一步"}</h2><div class="rows">${steps}</div></section>` : ""}
      <p class="sample agent-foot">${goal.cost ? `<span>这件事用了 ${usd(goal.cost)}，由你的密钥支付。</span>` : ""}
        <a class="acq-link" href="/agent" data-nav>代理做过的事</a>${over(goal) ? `<button type="button" class="link-btn" data-do="delete">删除这条记录</button>` : ""}</p>`);
    part("steps").querySelectorAll("details").forEach((d, i) => { d.open = open.has(i); });
    page.querySelectorAll("button").forEach((b) => { b.disabled = busy; });
  }

  async function send(call) {
    if (busy) return null;
    busy = true;
    say("");
    draw();
    try { return await call(); } catch (e) {
      if (isAuthError(e)) requestLogin();
      else if (page.isConnected) {
        say(ERROR(e));
        if (e.status === 409) api.getGoal(id).catch(() => {});      // it has moved on: show where it is
      }
      return null;
    } finally {
      busy = false;
      if (page.isConnected) draw();
    }
  }

  page.addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = typed.trim();
    if (!text) { page.querySelector("#agentText").focus(); return; }
    flare(1);
    const { ask } = goal;
    const next = await send(() => (ask ? api.answerGoal(id, { ask: ask.id, mark: ask.mark, text }) : api.sayToAgent(text)));
    if (!next) return;
    typed = "";
    if (next.id !== id) ctx.navigate(`/agent/${next.id}`);
  });
  page.addEventListener("input", (e) => { if (e.target.id === "agentText") typed = e.target.value; });
  page.addEventListener("toggle", (e) => {
    const at = [...part("steps").querySelectorAll("details")].indexOf(e.target);
    if (at >= 0) open[e.target.open ? "add" : "delete"](at);
  }, true);
  page.addEventListener("click", async (e) => {
    const b = e.target.closest("button");
    if (!b || b.disabled) return;
    const { ask } = goal, what = b.dataset.do;
    if (what === "yes" || what === "no") {
      await send(() => api.answerGoal(id, { ask: ask.id, mark: ask.mark, yes: what === "yes" }));
    } else if (what === "stop") await send(() => api.stopGoal(id));
    else if (what === "go") await send(() => api.goOnGoal(id));
    else if (what === "delete") {
      if (!window.confirm("删除这条记录？它做过的事不会撤回。")) return;
      if (await send(() => api.deleteGoal(id))) ctx.navigate("/agent", { replace: true });
    } else if (b.dataset.undo) {
      if (await send(() => api.undoGoalStep(id, b.dataset.undo))) say("已撤回。", true);
    }
  });

  const heard = (e) => {
    if (e.detail.id !== id || !page.isConnected) return;
    const was = goal;
    goal = e.detail;
    if (was && was.state === "working" && goal.state !== "working") flare(1);
    if (home) draw();
  };
  window.addEventListener("agent", heard);
  const load = async () => {
    try { [home] = await Promise.all([api.getAgent(), api.getGoal(id)]); } catch (e) {
      if (e.status === 404) ctx.navigate("/agent", { replace: true });
      else renderErrorState(part("head"), e, load);
      return;
    }
    if (page.isConnected) draw();
  };
  await load();
  return () => window.removeEventListener("agent", heard);
}

// ---------------------------------------------------------------------------
// All goals, the switch and the limit
// ---------------------------------------------------------------------------
const TABLE = [
  ["自己做", "", "看数据、比较、计算、打开页面、核对文件夹里的文件、整理要去 Amazon 改的清单。写文案、达人邀请和催款消息，在每天的上限以内也自己做，写好的都是草稿。"],
  ["先问你", "", "发送、删除、标记成已做、替换你写的内容、超过每天的上限。它会把要做的事完整写出来，你点「同意」才做。"],
  ["不会做", "off", "不碰密码和密钥，不删除账号，不登录你的 Amazon 或 TikTok 店铺。"]];

function homeTitle(home) {
  const waiting = home.active.filter((g) => g.state === "waiting").length;
  const today = home.goals.filter((g) => g.date === home.today).length;
  if (waiting) return `有 ${waiting} 件事等你回答。`;
  if (home.active.some((g) => g.state === "working")) return "代理正在做事。";
  return today ? `代理今天做了 ${today} 件事。` : home.goals.length ? "代理今天还没有做事。" : "交给代理一件事。";
}

const goalRow = (g) => `<a href="/agent/${g.id}" data-nav>${act(...WORDS[g.state])}<span><b>${esc(g.goal)}</b><small>${esc(g.date)}</small></span>
    <span class="v">${g.cost ? usd(g.cost) : ""}</span></a>`;

async function all(el, ctx) {
  let home = null, busy = false;
  el.innerHTML = `<div class="page agent" data-camera="soon"><div data-part="head">${skeleton()}</div>
    <div class="acq-msg" role="alert"></div><div class="cover" data-part="body"></div></div>`;
  const page = el.firstElementChild, part = (name) => page.querySelector(`[data-part="${name}"]`);
  const say = (text, ok) => {
    const msg = page.querySelector(".acq-msg");
    msg.textContent = text;
    msg.className = `acq-msg ${ok ? "form-ok" : "form-error"}`;
  };

  function draw() {
    const manual = home.mode === "manual";
    const typed = page.querySelector("#agentText") ? page.querySelector("#agentText").value : "";
    part("head").innerHTML = `<h1>${phrases(homeTitle(home))}</h1>
      <p class="say">${manual ? "现在是「手动」：代理什么都不会自己做，每个页面都由你自己用。" : "说一件要办的事，它一步一步做完，再告诉你结果。"}</p>
      <div class="stage flat" data-stage></div>${switchHTML(home.mode)}`;
    const line = manual ? "" : home.ready ? lineHTML("说一件要办的事", home.goal_chars)
      : `<p class="acq-why">${esc(home.reason)}</p><div class="acts"><a class="go" href="/settings" data-nav>去设置</a></div>`;
    part("body").innerHTML = `${line}
      ${home.goals.length ? `<section class="sec"><h2>代理做过的事</h2><div class="rows">${home.goals.map(goalRow).join("")}</div></section>` : ""}
      <section class="sec"><h2>${phrases(`今天用了 ${usd(home.spent)}，最多用 ${usd(home.limit)}。`)}</h2>
        <form class="agent-limit" novalidate><label class="acq-inline">每天最多花 <input class="field-input" name="limit" type="number" inputmode="decimal"
          min="0" max="${esc(home.day_most)}" step="0.5" value="${esc(home.limit)}"> 美元</label>
          <button type="submit" class="ghost-btn">保存</button></form>
        <p class="sample">代理想事情、写文字用的 AI 都算在里面，由你自己的密钥付给阿里云。按目录价估算。快到上限时，它会先问你。</p></section>
      <section class="sec"><h2>它可以做什么</h2><div class="rows two agent-may">${TABLE.map(([who, look, what]) =>
    `<div>${act(who, look)}<span>${esc(what)}</span></div>`).join("")}</div></section>`;
    if (page.querySelector("#agentText")) page.querySelector("#agentText").value = typed;
  }

  async function send(call) {
    if (busy) return null;
    busy = true;
    say("");
    page.querySelectorAll("button").forEach((b) => { b.disabled = true; });
    try { return await call(); } catch (e) {
      if (isAuthError(e)) requestLogin(); else if (page.isConnected) say(ERROR(e));
      return null;
    } finally {
      busy = false;
      page.querySelectorAll("button").forEach((b) => { b.disabled = false; });
    }
  }

  page.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (e.target.matches(".agent-limit")) {
      const next = await send(() => api.setAgent({ limit: Number(e.target.elements.limit.value) }));
      if (next) { home = next; draw(); say("已保存。", true); }
      return;
    }
    const text = page.querySelector("#agentText").value.trim();
    if (!text) { page.querySelector("#agentText").focus(); return; }
    flare(1);
    const goal = await send(() => api.sayToAgent(text));
    if (goal) ctx.navigate(`/agent/${goal.id}`);
  });
  page.addEventListener("click", async (e) => {
    const b = e.target.closest("[data-agent]");
    if (!b || b.disabled || b.dataset.agent === home.mode) return;
    const next = await send(() => api.setAgent({ mode: b.dataset.agent }));
    if (next && page.isConnected) { home = next; draw(); }
  });

  // A goal that moved on while this page is open.
  const heard = async (e) => {
    if (!home || busy) return;
    const known = home.goals.find((g) => g.id === e.detail.id);
    if (known && known.state === e.detail.state) return;
    try { home = await api.getAgent(); } catch (err) { return; }
    if (page.isConnected) draw();
  };
  window.addEventListener("agent", heard);
  const load = async () => {
    try { home = await api.getAgent(); } catch (e) { renderErrorState(part("head"), e, load); return; }
    if (page.isConnected) draw();
  };
  await load();
  return () => window.removeEventListener("agent", heard);
}

export const mount = (el, ctx) => (ctx.params.goalId ? one(el, ctx, Number(ctx.params.goalId)) : all(el, ctx));
