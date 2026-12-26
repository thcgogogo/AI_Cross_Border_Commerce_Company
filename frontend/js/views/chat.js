// ===========================================================================
// chat.js — 聊天 (/chat, /chat/<id>): one box to ask about the shop, short reports as answers.
//
// A ready-made question is answered by the app itself: no model, no key. A typed one is answered
// in the background by a model on the seller's own key, and the page asks for the chat again
// until it is there. The app's own conclusion is always on top; what the model wrote stands
// under it with the label AI. The buttons answer a suggestion like those of 获客 do: they record
// what the seller did, and change nothing at Amazon or TikTok.
// ===========================================================================
import * as api from "../api.js";
import { cny, esc, pageHead, skeletonCard } from "../components.js";
import { isAuthError, renderErrorState, requestLogin } from "../errors.js";
import { answers, day } from "./acquisition_ads.js";

const POLL_MS = 1500;
const TONES = {
  "pill-error": ["停投", "查退款", "暂停", "访客减少", "转化下降", "丢了购买按钮", "缺货", "亏钱"],
  "pill-running": ["降价", "降佣金", "利润不够", "缺成本"],
  "pill-done": ["加价", "单独投放", "加大合作", "可以投广告"],
};
const tone = (verdict) => Object.keys(TONES).find((k) => TONES[k].includes(verdict)) || "pill-idle";
const ARROW = { up: " ↑", down: " ↓" };

const link = (l) => `<a class="acq-link" href="${esc(l.href)}" data-nav>${esc(l.label)}</a>`;

// ---------------------------------------------------------------------------
// One answer
// ---------------------------------------------------------------------------
// The figures of a thing; "before" stands behind the figure it belongs to.
function figuresHTML(figures) {
  const before = (f) => figures.find((x) => x.label === `之前的${f.label}`);
  const shown = figures.filter((f) => !figures.some((x) => before(x) === f));
  return shown.length ? `<ul class="chat-figures">${shown.map((f) => `<li><span>${esc(f.label)}</span>
      <b>${esc(f.value)}${ARROW[f.trend] || ""}</b>${before(f) ? ` <span>（之前 ${esc(before(f).value)}）</span>` : ""}</li>`).join("")}</ul>` : "";
}

// Which files the answer rests on: one is shown, several are folded away.
const basisHTML = (basis) => (basis.length > 1
  ? `<details class="chat-basis"><summary>依据的数据</summary>${basis.map((b) => `${esc(b)}<br>`).join("")}</details>`
  : basis.map((b) => `${esc(b)}<br>`).join(""));

function itemHTML(item, answered) {
  const said = item.key ? answered[item.key] : item.answered;
  return `<li class="acq-todo">
      <div class="acq-todo-head"><span class="pill ${tone(item.verdict)}">${esc(item.verdict)}</span><b>${esc(item.name)}</b></div>
      ${item.why ? `<p>${esc(item.why)}</p>` : ""}
      ${item.how ? `<p><b>${esc(item.how)}</b></p>` : ""}
      ${item.hold ? `<p class="acq-why">${esc(item.hold)}</p>` : ""}
      ${figuresHTML(item.figures)}
      ${item.where ? `<p class="muted acq-id">${esc(item.where)}</p>` : ""}
      ${said ? `<p class="muted">你的回答：${esc(said)}</p>`
    : item.key ? `<div class="acq-answers">${answers(item)}</div>`
      : item.link ? `<p>${link(item.link)}</p>` : ""}</li>`;
}

function saidHTML(answer) {
  const words = (answer.said || []).map(([kind, text]) =>
    (kind === "text" ? esc(text) : `<b>${esc(text)}</b>`)).join("");
  return `${words ? `<p class="chat-ai"><span class="td-badge">AI 说明</span> ${words}</p>` : ""}
    ${answer.note ? `<p class="acq-why">${esc(answer.note)}</p>` : ""}`;
}

function topicHTML(topic, answered, under) {
  return `<div class="chat-topic"><p class="chat-head">${esc(topic.headline)}</p>${under}
      ${topic.items.length ? `<ol class="acq-todos">${topic.items.map((i) => itemHTML(i, answered)).join("")}</ol>` : ""}
      ${topic.notes.length ? `<ul class="acq-notes">${topic.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul>` : ""}
      <div class="muted acq-id chat-foot">${basisHTML(topic.basis)}${
  topic.more ? `还有 ${esc(topic.more)} 条没有列出。` : ""}${link(topic.link)}</div></div>`;
}

function answerHTML(answer, answered, today) {
  if (answer.kind === "open") {
    return `<p class="chat-head">这件事在「${esc(answer.place.label)}」页面做。</p>
      <p>那个页面可以：${esc(answer.place.what)}。</p><p>${link({ ...answer.place, label: `打开「${answer.place.label}」` })}</p>`;
  }
  if (answer.kind === "cannot") {
    return `<p class="chat-head">这个问题现在还回答不了。</p>
      <p>可以问今天先做什么，或者问 Amazon 的广告词、流失的买家、TikTok Shop 达人、成本和每单上限。店铺以外的问题可以用 <a href="/fusion" data-nav>Fusion</a>。</p>`;
  }
  if (answer.kind === "ask") return `${saidHTML(answer)}<p class="muted">请在下面补充。</p>`;
  const old = answer.date !== today
    ? `<p class="muted acq-id">这是 ${esc(day(answer.date))} 的回答，数据可能已经变了。再问一次可以看到最新的。</p>` : "";
  return old + answer.topics.map((t, i) => topicHTML(t, answered, i ? "" : saidHTML(answer))).join("");
}

function turnHTML(turn, chat) {
  const body = turn.state === "writing"
    ? `<p class="chat-wait"><span class="spinner" aria-hidden="true"></span>${turn.doing ? `正在看「${esc(turn.doing)}」…` : "正在想…"}</p>`
    : turn.answer ? answerHTML(turn.answer, chat.answered, chat.today)
      : `<p class="form-error">${esc(turn.error || "没有答完，请再问一次。")}</p>`;
  const cost = turn.cost ? `<p class="muted acq-id">这次提问约 ${esc(turn.cost < 0.01 ? "不到 ¥0.01" : cny(turn.cost))}，按目录价估算，由你的密钥支付。</p>` : "";
  return `<article class="chat-turn" data-turn="${esc(turn.id)}"><p class="chat-q">${esc(turn.question)}</p>
    <div class="card">${body}${cost}</div></article>`;
}

// ---------------------------------------------------------------------------
// The box
// ---------------------------------------------------------------------------
function boxHTML(home) {
  const { ready, reason, local } = home.key;
  const note = !ready ? `${esc(reason)} <a href="/model-keys" data-nav>去填写密钥</a>`
    : local ? "由这台电脑上的模型回答，不会发到外面。"
      : "打字提问时，问题和回答它需要的店铺数据会发给阿里云（千问），费用由你的密钥支付。";
  return `<form class="chat-box" novalidate>
      <textarea class="field-input" id="chatText" aria-label="你的问题" rows="2" maxlength="${esc(home.question_chars)}" ${ready ? "" : "disabled"}
        placeholder="${ready ? "例如：哪些广告在浪费钱？" : "填好密钥以后，可以在这里打字提问"}"></textarea>
      <button type="submit" class="run-btn" ${ready ? "" : "disabled"}>发送</button>
      <p class="muted acq-id">${note}</p></form>`;
}

const readyHTML = (home) => `<div class="chat-ready"><p class="muted acq-id">现成的问题，不用密钥，也不会发送任何数据：</p>
    ${home.questions.map((q) => `<button type="button" class="ghost-btn" data-topic="${esc(q.topic)}">${esc(q.ask)}</button>`).join("")}</div>`;

function pastHTML(home) {
  return `<section class="chat-past">${home.chats.length ? `<h2 class="acq-h">以前的聊天</h2>
      <ul>${home.chats.map((c) => `<li><a href="/chat/${esc(c.id)}" data-nav>${esc(c.title)}</a>
        <span class="muted acq-id">${esc(day(c.date.slice(0, 10)))}</span>
        <button type="button" class="link-btn acq-del" data-delete="${esc(c.id)}">删除</button></li>`).join("")}</ul>` : ""}
      <p class="muted acq-id">店铺以外的问题，可以用 <a href="/fusion" data-nav>Fusion 多模型对话</a>。</p></section>`;
}

// ---------------------------------------------------------------------------
export async function mount(el, ctx) {
  let home = null;
  let chat = null;
  let timer = null;
  let busy = false;
  const first = ctx.params.chatId;

  el.innerHTML = `<div class="page page-narrow acq chat"><div data-part="head"></div>
    <div data-part="turns">${skeletonCard()}</div><div class="acq-msg" role="alert"></div>
    <div data-part="ask"></div><div data-part="rest"></div></div>`;
  const page = el.firstElementChild;
  const part = (name) => page.querySelector(`[data-part="${name}"]`);
  const text = () => page.querySelector("#chatText");

  function say(message, ok = false) {
    const msg = page.querySelector(".acq-msg");
    msg.textContent = message;
    msg.className = `acq-msg ${ok ? "form-ok" : "form-error"}`;
  }

  function lock() {
    const wait = busy || !!(chat && chat.writing);
    page.querySelectorAll("[data-topic], .chat-box button, [data-act]").forEach((b) => { b.disabled = wait; });
    if (!home.key.ready) page.querySelector(".chat-box button").disabled = true;
  }

  // Draws everything but the box, so that typed text is never lost.
  function draw() {
    part("head").innerHTML = chat
      ? `<div class="chat-top"><h1 class="page-h">聊天</h1><a class="ghost-btn" href="/chat" data-nav>新的聊天</a></div>`
      : pageHead("问问你的店铺", "用一句话问广告、买家、达人或者成本。数和判断都由程序算好，不会替你改任何东西。");
    part("turns").innerHTML = chat ? chat.turns.map((t) => turnHTML(t, chat)).join("") : "";
    part("rest").innerHTML = chat ? "" : `<section class="card chat-today">
      ${answerHTML(home.opening, {}, home.opening.date)}</section>${pastHTML(home)}`;
    lock();
  }

  function watch() {
    clearTimeout(timer);
    if (chat && chat.writing) timer = setTimeout(poll, POLL_MS);
  }

  async function poll() {
    if (!page.isConnected) return;
    const { id } = chat;
    let next;
    try {
      next = await api.getChat(id);
    } catch (e) {
      if (!page.isConnected) return;
      if (isAuthError(e)) { requestLogin(); return; }
      if (e.status === 404) { say(e.message); chat.writing = false; lock(); return; }
      watch();                              // the network blinked: ask again
      return;
    }
    if (!page.isConnected || chat.id !== id) return;
    const was = JSON.stringify(chat);
    chat = next;
    if (JSON.stringify(chat) !== was) draw();
    watch();
  }

  // One request; `busy` keeps a second click out. Returns the answer, or null when it failed.
  async function send(call) {
    if (busy) return null;
    busy = true;
    lock();
    say("");
    try {
      return await call();
    } catch (e) {
      if (isAuthError(e)) requestLogin();
      if (page.isConnected) say(e.message);
      return null;
    } finally {
      busy = false;
      if (page.isConnected) lock();
    }
  }

  function show(next) {
    if (!next || !page.isConnected) return;
    if (!chat) history.pushState({}, "", `/chat/${next.id}`);
    chat = next;
    draw();
    watch();
    const last = page.querySelector(".chat-turn:last-child");
    if (last) last.scrollIntoView({ block: "start" });
  }

  const load = async () => {
    try {
      [home, chat] = await Promise.all([api.getChatHome(), first ? api.getChat(first) : null]);
    } catch (e) {
      if (first && e.status === 404) { ctx.navigate("/chat", { replace: true }); return; }
      renderErrorState(part("turns"), e, load);
      return;
    }
    if (!page.isConnected) return;
    const both = [boxHTML(home), readyHTML(home)];     // without a key the box waits
    part("ask").innerHTML = (home.key.ready ? both : both.reverse()).join("");
    draw();
    watch();
    if (chat) page.querySelector(".chat-turn:last-child").scrollIntoView({ block: "start" });
  };

  page.addEventListener("submit", async (e) => {
    e.preventDefault();
    const question = text().value.trim();
    if (!question || busy || (chat && chat.writing)) return;
    const next = await send(() => api.askChat(question, chat && chat.id));
    if (next && page.isConnected) { text().value = ""; show(next); }
  });

  // Enter sends, Shift+Enter starts a line; Enter that only picks a Chinese word does neither.
  page.addEventListener("keydown", (e) => {
    if (e.target.id !== "chatText" || e.key !== "Enter" || e.shiftKey || e.isComposing || e.keyCode === 229) return;
    e.preventDefault();
    e.target.form.requestSubmit();
  });

  page.addEventListener("click", async (e) => {
    const button = e.target.closest("button");
    if (!button || button.disabled) return;
    if (button.dataset.topic) {
      show(await send(() => api.askReady(button.dataset.topic, chat && chat.id)));
    } else if (button.dataset.act) {
      const done = await send(() => api.decideAcqActions([button.dataset.key], button.dataset.act));
      if (!done || !page.isConnected) return;
      const fresh = await send(() => (chat ? api.getChat(chat.id) : api.getChatHome()));
      if (!fresh || !page.isConnected) return;
      if (chat) chat = fresh; else home = fresh;
      draw();
      say("已记下。想改回来，请到「获客」的对应页面撤销。", true);
    } else if (button.dataset.delete
        && window.confirm("删除这个聊天？问题和回答会一起删除，不能恢复。你点过的「已做」会保留。")) {
      if (!await send(() => api.deleteChat(button.dataset.delete))) return;
      const fresh = await send(api.getChatHome);
      if (fresh && page.isConnected) { home = fresh; draw(); }
    }
  });

  await load();
  return () => clearTimeout(timer);
}
