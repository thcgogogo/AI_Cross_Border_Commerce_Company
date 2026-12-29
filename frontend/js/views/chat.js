// ===========================================================================
// chat.js — 聊天 (/chat, /chat/<id>): the first page after signing in. One box to ask about the
// shop, short reports as answers; beside it the chats from before and every other page of the app.
//
// A ready-made question is answered by the app itself: no model, no key. A typed one is answered
// in the background by a model on the seller's own key, and the page asks for the chat again
// until it is there. The app's own conclusion is always on top; what the model wrote stands
// under it with the label AI. The buttons answer a suggestion like those of 获客 do: they record
// what the seller did, and change nothing at Amazon or TikTok.
//
// Files can be dropped anywhere on the page. The app reads them itself. When a file leaves
// something out, the server stores nothing and asks one question; this page keeps the files and
// sends them again with the answer.
//
// A button under a report opens a piece of work inside the chat: the same card its own page shows
// (CARDS), below the last answer, until it is folded away. Opening it starts nothing.
// ===========================================================================
import * as api from "../api.js";
import { cny, esc, pageHead, skeletonCard } from "../components.js";
import { isAuthError, renderErrorState, requestLogin } from "../errors.js";
import { loadUsage, state } from "../state.js";
import { answers, day, errorHTML } from "./acquisition_ads.js";
import { discoverCard } from "./acquisition_discover.js";
import { ideasCard } from "./acquisition_ideas.js";
import { noticeHTML } from "./model_keys.js";
import { outreachCard } from "./acquisition_outreach.js";
import { listingCard } from "./studio_listing.js";
import { picturesCard } from "./studio_pictures.js";
import { videosCard } from "./studio_videos.js";

const POLL_MS = 1500;
const MAX_MB = 45;                    // of one drop; the server takes 50 MB with everything around
const FEW = 8;                        // more choices than this become a list
const TONES = {
  "pill-error": ["停投", "查退款", "暂停", "访客减少", "转化下降", "丢了购买按钮", "缺货", "亏钱",
    "赚不到", "先别卖", "太挤", "需求在降", "突然爆发", "到货时已过季", "停"],
  "pill-running": ["降价", "降佣金", "利润不够", "缺成本", "建议改", "有新文案", "还没有照片", "素材不够",
    "提醒一次", "问问样品", "要处理", "先办证", "试卖中", "继续"],
  "pill-done": ["加价", "单独投放", "加大合作", "可以投广告", "已上线", "有照片", "有视频", "可以做视频", "没有要处理的",
    "发邀请", "可以继续查", "可以试卖", "补货"],
};
const tone = (verdict) => Object.keys(TONES).find((k) => TONES[k].includes(verdict)) || "pill-idle";
const ARROW = { up: " ↑", down: " ↓" };
const unsent = { who: null, text: "" };      // survives a look at another page, not a reload
const me = () => (state.account ? state.account.email : null);
// Whether this account may open /fusion: where every seller's own key pays, only the owner.
const council = () => !!((state.meta && state.meta.fusion) || (state.usage && state.usage.is_owner));

const link = (l) => `<a class="acq-link" href="${esc(l.href)}" data-nav>${esc(l.label)}</a>`;

// A sentence of the app that names one of its pages in 「」, or one of the provider's of the key,
// gets a link to it.
let names = {}, outside = {};
const linked = (text) => esc(text).replace(/「([^」]+)」/g, (all, name) => (Object.hasOwn(names, name)
  ? `「<a href="${esc(names[name])}" data-nav>${name}</a>」` : Object.hasOwn(outside, name)
    ? `「<a href="${esc(outside[name])}" target="_blank" rel="noopener">${name}</a>」` : all));

// ---------------------------------------------------------------------------
// The work behind a button: kind -> the card, as {el, refresh}. Those with a product of their own
// also have product(), unsaved() and open(id).
// ---------------------------------------------------------------------------
const LOSE = "还有没保存的修改，换商品会丢掉。继续吗？";
const LEAVE = "还有没保存的修改，离开这个聊天会丢掉。继续吗？";

function newProducts() {
  const discover = discoverCard({ onChange: () => ideas.refresh() });
  const ideas = ideasCard({ onAdded: () => discover.refresh() });
  const el = document.createElement("div");
  el.append(discover.el, ideas.el);
  return { el, refresh: () => Promise.all([discover.refresh(), ideas.refresh()]) };
}

function creatorMessages() {
  const card = outreachCard({ onSamples() {} });
  return { el: card.el, refresh: async () => card.refresh((await api.getAcqCreators()).creators) };
}

const CARDS = {
  listing: (w) => listingCard({ product: w.product_id }),
  pictures: async (w) => picturesCard({ product: w.product_id, platforms: (await api.getStudio()).platforms }),
  videos: async (w) => videosCard({ product: w.product_id, platforms: (await api.getStudio()).platforms }),
  outreach: creatorMessages,
  ideas: newProducts,
};
const workHTML = (w) => (w ? `<button type="button" class="ghost-btn" data-work="${esc(JSON.stringify(w))}">${esc(w.label)}</button>` : "");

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
  return `<li class="acq-todo chat-item"><span class="pill ${tone(item.verdict)}">${esc(item.verdict)}</span>
      <div class="chat-item-text"><b>${esc(item.name)}</b>
      ${item.why ? `<p>${esc(item.why)}</p>` : ""}
      ${item.how ? `<p class="how">${esc(item.how)}</p>` : ""}
      ${item.hold ? `<p class="acq-why">${esc(item.hold)}</p>` : ""}
      ${item.where ? `<p class="muted acq-id">${esc(item.where)}</p>` : ""}
      ${said ? `<p class="muted">你的回答：${esc(said)}</p>`
    : item.key ? `<div class="acq-answers">${answers(item)}</div>`
      : item.link ? `<p>${link(item.link)}</p>` : ""}
      ${item.work ? `<div class="chat-work-row">${workHTML(item.work)}</div>` : ""}</div>
      ${figuresHTML(item.figures)}</li>`;
}

function saidHTML(answer) {
  const words = (answer.said || []).map(([kind, text]) =>
    (kind === "name" || kind === "figure" ? `<b>${esc(text)}</b>` : esc(text))).join("");
  return `${words ? `<p class="chat-ai"><span class="td-badge">AI 说明</span> ${words}</p>` : ""}
    ${answer.note ? `<p class="acq-why">${linked(answer.note)}</p>` : ""}`;
}

function topicHTML(topic, answered, under) {
  return `<div class="chat-topic"><p class="chat-head">${esc(topic.headline)}</p>${under}
      ${topic.items.length ? `<ol class="acq-todos">${topic.items.map((i) => itemHTML(i, answered)).join("")}</ol>` : ""}
      ${topic.notes.length ? `<ul class="acq-notes">${topic.notes.map((n) => `<li>${linked(n)}</li>`).join("")}</ul>` : ""}
      <div class="muted acq-id chat-foot">${basisHTML(topic.basis)}${
  topic.more ? `还有 ${esc(topic.more)} 条没有列出。` : ""}<div class="chat-links">${link(topic.link)}</div></div>
      ${topic.work ? `<div class="chat-work-row">${workHTML(topic.work)}</div>` : ""}</div>`;
}

// What was read, what was left for another page, and what that changed.
function filesHTML(a) {
  return `<p class="chat-head">${a.read.length ? "文件读好了。" : "这次没有读入文件。"}</p>
    <ul class="acq-notes">${a.read.map((r) => `<li><b>${esc(r.label)}</b>（${esc(r.names.join("、"))}）：${esc(r.text)}${r.link ? ` ${link(r.link)}` : ""}</li>`).join("")}
      ${a.others.map((o) => `<li>${esc(o.name)}：${linked(o.text)}${o.link ? ` ${link(o.link)}` : ""}</li>`).join("")}</ul>
    ${a.changes.length ? `<p class="chat-change"><b>和上传前比</b></p>
      <ul class="acq-notes">${a.changes.map((c) => `<li>${esc(c)}</li>`).join("")}</ul>` : ""}`;
}

function answerHTML(answer, answered, today) {
  if (answer.kind === "open") {
    return `<p class="chat-head">这件事在「${esc(answer.place.label)}」页面做。</p>
      <p>那个页面可以：${esc(answer.place.what)}。</p><p>${link({ ...answer.place, label: `打开「${answer.place.label}」` })}</p>`;
  }
  if (answer.kind === "cannot") {
    return `<p class="chat-head">这个问题现在还回答不了。</p>
      <p>可以问今天先做什么，或者问广告词、流失的买家、达人、成本、标题、图片、财务和新品，也可以把文件拖进来。${council() ? `店铺以外的问题可以用 <a href="/fusion" data-nav>Fusion</a>。` : ""}</p>`;
  }
  if (answer.kind === "ask") return `${saidHTML(answer)}<p class="muted">请在下面补充。</p>`;
  const old = answer.date !== today
    ? `<p class="muted acq-id">这是 ${esc(day(answer.date))} 的回答，数据可能已经变了。再问一次可以看到最新的。</p>` : "";
  const top = answer.kind === "file" ? `<div class="chat-topic">${filesHTML(answer)}</div>` : "";
  return old + top + answer.topics.map((t, i) => topicHTML(t, answered, i ? "" : saidHTML(answer))).join("");
}

function turnHTML(turn, chat) {
  const body = turn.state === "writing"
    ? `<p class="chat-wait"><span class="spinner" aria-hidden="true"></span>${turn.doing ? `正在看「${esc(turn.doing)}」…` : "正在想…"}</p>`
    : turn.answer ? answerHTML(turn.answer, chat.answered, chat.today)
      : `<p class="form-error">${linked(turn.error || "没有答完，请再问一次。")}</p>`;
  const cost = turn.cost ? `<p class="chat-cost">这次提问约 ${esc(turn.cost < 0.01 ? "不到 ¥0.01" : cny(turn.cost))}，按目录价估算，由你的密钥支付。</p>` : "";
  const pdf = turn.answer && turn.answer.topics.length
    ? `<p class="chat-links"><a class="acq-link" href="/api/chat/${esc(chat.id)}/pdf?turn=${esc(turn.id)}" download>存成 PDF</a></p>` : "";
  return `<article class="chat-turn" data-turn="${esc(turn.id)}"><p class="chat-q">${esc(turn.question)}</p>
    ${body}${cost}${pdf}</article>`;
}

// ---------------------------------------------------------------------------
// The box
// ---------------------------------------------------------------------------
const PLUS = `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" aria-hidden="true"><path d="M10 4v12M4 10h12"/></svg>`;

function boxHTML(home) {
  const { ready, reason, local } = home.key;
  const listed = home.start && home.start.steps.some((s) => s.step === "key");
  const note = !ready && listed ? `打字提问要先<a href="/settings" data-nav>填写密钥</a>。现成的问题和上传文件，现在就能用。`
    : !ready ? `${esc(reason)} <a href="/settings" data-nav>去填写密钥</a>`
    : local ? "由这台电脑上的模型回答，不会发到外面。"
      : "打字提问时，问题和回答它需要的店铺数据会发给阿里云（千问），费用由你的密钥支付。";
  return `<form class="chat-box" novalidate>
      <textarea id="chatText" aria-label="你的问题" rows="1" maxlength="${esc(home.question_chars)}" ${ready ? "" : "disabled"}
        placeholder="${ready ? "例如：哪些广告在浪费钱？" : "填好密钥以后，可以在这里打字提问"}"></textarea>
      <div class="chat-bar"><button type="button" class="chat-plus" data-pick>${PLUS}上传文件</button>
        <button type="submit" class="run-btn" ${ready ? "" : "disabled"}>发送</button></div></form>
    <input class="chat-file" type="file" accept=".xlsx,.csv,.xls,.jpg,.jpeg,.png,.webp" aria-label="上传文件" multiple hidden>
    <p class="chat-note"><span class="chat-hint">平台报告、成本表、对账要用的文件或者商品照片，都可以直接拖进来。由程序读，不用密钥，也不会发给 AI。<br></span>${note}</p>`;
}

// ---------------------------------------------------------------------------
// The first steps of a new seller. The server ticks them off; the next one has the white button.
// ---------------------------------------------------------------------------
const TICK = `<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4.5 10.5l3.6 3.6 7.4-8"/></svg>`;

function stepHTML(s, number, next) {
  const look = s.done ? "link-btn" : next ? "run-btn" : "ghost-btn";
  const act = s.step === "costs" && s.done ? `<button type="button" class="${look}" data-topic="costs">看每单最多花多少</button>`
    : s.done ? ""
      : s.step === "file" ? `<button type="button" class="${look}" data-pick>选择文件</button>`
        : `<a class="${look}" href="${esc(s.open[0])}" data-nav>${esc(s.open[1])}</a>`;
  const files = s.files && !s.done ? `<details class="chat-step-files"><summary>哪些文件能用，各能回答什么</summary><ul class="acq-notes">${s.files.map(([file, answer, page]) =>
    `<li><b>${esc(file)}</b>：${esc(answer)}。<a href="${esc(page)}" data-nav>怎么准备</a></li>`).join("")}</ul></details>` : "";
  return `<li class="chat-step${s.done ? " is-done" : ""}">${s.done ? `<span class="chat-step-mark" role="img" aria-label="已完成">${TICK}</span>` : `<span class="chat-step-mark" aria-hidden="true">${number}</span>`}
      <div class="chat-step-text"><h3>${esc(s.title)}</h3>${s.done ? "" : `<span class="chat-step-tag">${esc(s.tag)}</span>
        <p>${esc(s.half || s.gives)}</p>${files}`}</div>${act}</li>`;
}

function startHTML(start) {
  if (!start) return "";
  const next = start.steps.findIndex((s) => !s.done);
  return `<section class="card chat-start" aria-labelledby="chatStart">
      <div class="chat-start-top"><h2 class="acq-h" id="chatStart">${start.finished ? "开头的几件事都做完了" : "从这几件事开始"}</h2>
        ${start.finished ? "" : `<button type="button" class="link-btn" data-away>不用了，收起</button>`}</div>
      <p class="muted">${start.finished ? "这份清单以后不再出现。平时把新文件拖进来，或者直接问就行。"
    : "先做哪一件都可以，做好会自动打勾。"}</p>
      <ol>${start.steps.map((s, i) => stepHTML(s, i + 1, i === next)).join("")}</ol>
      ${start.also.length ? `<ul class="acq-notes">${start.also.map((n) => `<li>${linked(n)}</li>`).join("")}</ul>` : ""}</section>`;
}

// The one thing a file does not say. The buttons are what the app thinks likely; the seller knows.
function questionHTML(q) {
  const few = q.options.length <= FEW;
  return `<section class="card chat-ask" role="group" aria-label="还差一点信息"><p class="chat-head">${esc(q.text)}</p>
    ${q.lines.length ? `<ul class="acq-notes">${q.lines.map((l) => `<li>${esc(l)}</li>`).join("")}</ul>` : ""}
    <div class="chat-options">${few
    ? q.options.map((o) => `<button type="button" class="ghost-btn" data-option="${esc(o.value)}">${esc(o.label)}</button>`).join("")
    : `<select class="field-input" aria-label="请选择"><option value="">请选择</option>${q.options.map((o) =>
      `<option value="${esc(o.value)}">${esc(o.label)}</option>`).join("")}</select>
       <button type="button" class="ghost-btn" data-chosen>确定</button>`}</div>
    ${q.dates ? `<div class="acq-dates"><label class="acq-inline">或者从 <input type="date" class="field-input" data-from></label>
      <label class="acq-inline">到 <input type="date" class="field-input" data-to></label>
      <button type="button" class="ghost-btn" data-dated>用这段日期</button></div>` : ""}
    <p class="muted acq-id">文件还没有保存。 <button type="button" class="link-btn" data-cancel>不传了</button></p></section>`;
}

const readyHTML = (home) => `<div class="chat-ready"><p>现成的问题，不用密钥，也不会发送任何数据：</p>
    ${[...new Set(home.questions.map((q) => q.group))].map((group) => `<div role="group" aria-label="${esc(group)}"><span>${esc(group)}</span><div>
      ${home.questions.filter((q) => q.group === group).map((q) =>
    `<button type="button" class="ghost-btn" data-topic="${esc(q.topic)}">${esc(q.ask)}</button>`).join("")}</div></div>`).join("")}</div>`;

// Beside the chat, or under it on a phone: the chats from before and the pages behind the reports.
function sideHTML(home, chat) {
  return `${chat ? `<a class="ghost-btn chat-new" href="/chat" data-nav>新的聊天</a>` : ""}${home.chats.length ? `<h2 class="acq-h">以前的聊天</h2>
      <ul class="chat-past">${home.chats.map((c) => `<li><a href="/chat/${esc(c.id)}" data-nav ${chat && c.id === chat.id ? 'aria-current="page"' : ""}>${esc(c.title)}</a>
        <span class="chat-day">${esc(day(c.date))}</span>
        <button type="button" class="link-btn acq-del" data-delete="${esc(c.id)}" aria-label="删除聊天：${esc(c.title)}" title="删除">×</button></li>`).join("")}</ul>` : ""}
      <details class="chat-pages"><summary>全部页面</summary><ul>${home.pages.map(([href, label, what]) =>
    `<li><a href="${esc(href)}" title="${esc(what)}" data-nav>${esc(label)}</a><span>${esc(what)}</span></li>`).join("")}${
    state.usage && state.usage.is_owner ? `<li lang="en"><a href="/owner" data-nav>Owner page</a>
      <span>Who can sign in, and how every account uses the app. Only you can open it.</span></li>` : ""}</ul></details>
      ${council() ? `<p class="muted acq-id">店铺以外的问题，可以用 <a href="/fusion" data-nav>Fusion 多模型对话</a>。</p>` : ""}`;
}

// ---------------------------------------------------------------------------
export async function mount(el, ctx) {
  let home = null;
  let chat = null;
  let timer = null;
  let busy = false;
  let drop = null;                    // files waiting for an answer: {files, answers, ask}
  let opening = false;
  const works = {};                   // the cards opened so far, with what was typed in them
  const first = ctx.params.chatId;

  el.innerHTML = `<div class="page acq chat"><div class="chat-main"><div data-part="head"></div><div data-part="start"></div>
    <div data-part="turns">${skeletonCard()}</div><div class="acq-msg" role="alert"></div>
    <div data-part="file"></div><div data-part="work"></div><div data-part="ask"></div><div data-part="rest"></div></div>
    <aside class="chat-side" data-part="side" aria-label="以前的聊天和全部页面"></aside></div>`;
  const page = el.firstElementChild;
  const part = (name) => page.querySelector(`:scope > .chat-main > [data-part="${name}"]`);   // cards have parts too
  const side = page.querySelector(":scope > .chat-side");
  const text = () => page.querySelector("#chatText");

  function say(message, ok = false) {
    const msg = page.querySelector(".acq-msg");
    msg.innerHTML = message instanceof Error ? errorHTML(message, linked) : linked(message);
    msg.className = `acq-msg ${ok ? "form-ok" : "form-error"}`;
  }

  function lock() {
    const wait = busy || !!(chat && chat.writing);
    page.querySelectorAll("[data-topic], [data-pick], [data-away], .chat-box button, [data-act], .chat-ask button")
      .forEach((b) => { if (!b.closest("[data-card]")) b.disabled = wait; });
    if (!home.key.ready) page.querySelector('.chat-box [type="submit"]').disabled = true;
  }

  function drawBox() {
    const both = [boxHTML(home), readyHTML(home)];     // without a key the box waits
    part("ask").innerHTML = (home.key.ready ? both : both.reverse()).join("");
  }

  // Draws everything but the box, so that typed text is never lost.
  function draw() {
    page.classList.toggle("is-open", !!chat);          // the box then stays at the bottom
    part("head").innerHTML = chat
      ? `<div class="chat-top"><h1 class="page-h">聊天</h1><a class="ghost-btn" href="/chat" data-nav>新的聊天</a></div>`
      : pageHead("问问你的店铺", "用一句话问，或者把文件拖进来。数和判断都由程序算好，不会替你改店铺里的任何东西。");
    part("start").innerHTML = chat ? "" : startHTML(home.start);
    part("turns").innerHTML = chat ? chat.turns.map((t) => turnHTML(t, chat)).join("") : "";
    part("rest").innerHTML = chat ? "" : `${noticeHTML(home.notice)}${home.start && home.start.instead ? "" : `<section class="chat-today">
      ${answerHTML(home.opening, {}, home.opening.date)}</section>`}`;
    lock();
  }

  // 全部页面 stays as the seller left it; it starts open where it stands beside the chat.
  function drawSide() {
    const list = side.querySelector("details");
    const open = list ? list.open : window.matchMedia("(min-width: 1000px)").matches;   // beside the chat there is room
    side.innerHTML = sideHTML(home, chat);
    side.querySelector("details").open = open;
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
      if (page.isConnected) say(e);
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
    home.chats = [{ id: chat.id, title: chat.turns[0].question.slice(0, 60), date: chat.today,
      ...home.chats.find((c) => c.id === chat.id) }, ...home.chats.filter((c) => c.id !== chat.id)];
    draw();
    drawSide();
    watch();
    const last = page.querySelector(".chat-turn:last-child");
    if (last) last.scrollIntoView({ block: "start" });
  }

  // Sends the waiting files. The server either answers with the chat or asks one thing more.
  async function upload() {
    part("file").innerHTML = `<p class="chat-wait"><span class="spinner" aria-hidden="true"></span>正在读文件…</p>`;
    const next = await send(() => api.sendChatFiles(drop.files, drop.answers, chat && chat.id));
    if (!page.isConnected) return;
    // An answer that was refused, such as dates that are not over yet: the question stays.
    const ask = next ? next.ask : drop.ask;
    drop = ask ? { ...drop, ask } : null;
    part("file").innerHTML = drop ? questionHTML(drop.ask) : "";
    if (next && !next.ask) {
      show(next);
      // The work may be about what just came in. Photos only show when their product is read again.
      const { pictures } = works;
      const got = chat.turns[chat.turns.length - 1].answer.topics.some((t) => t.topic === "pictures");
      const open = Object.values(works).find((card) => card.el.isConnected);
      if (got && pictures && !pictures.unsaved()) pictures.open(pictures.product());
      else if (open) open.refresh();
      return;
    }
    if (drop) part("file").scrollIntoView({ block: "nearest" });
    if (!next) page.querySelector(".acq-msg").scrollIntoView({ block: "nearest" });
  }

  function take(files) {
    if (!files.length || !home || busy || (chat && chat.writing)) return;
    if (files.reduce((sum, f) => sum + f.size, 0) > MAX_MB * 1024 * 1024) {
      say(`一次最多传 ${MAX_MB} MB，请分几次上传。`);
      return;
    }
    drop = { files, answers: {}, ask: null };
    upload();
  }

  function answered(value) {
    if (!value) { say("请先选择。"); return; }
    drop = { ...drop, answers: { ...drop.answers, [drop.ask.key]: value } };
    upload();
  }

  // Opens a piece of work under the last answer. Its card stays in memory when it is folded away.
  async function openWork(w) {
    if (opening) return;
    opening = true;
    say("");
    try {
      const first = !works[w.kind];
      if (first) works[w.kind] = await CARDS[w.kind](w);
      if (!page.isConnected) return;
      const card = works[w.kind];
      part("work").innerHTML = `<div class="chat-work-top"><button type="button" class="ghost-btn" data-close>收起，回到聊天</button></div>
        <div data-card></div>`;
      part("work").lastElementChild.append(card.el);
      const other = !first && w.product_id && card.product && card.product() !== w.product_id;
      if (other && (!card.unsaved() || window.confirm(LOSE))) await card.open(w.product_id);
      else await card.refresh();
      if (page.isConnected) part("work").scrollIntoView({ block: "start" });
    } catch (e) {
      if (isAuthError(e)) requestLogin();
      if (page.isConnected) say(e);
    } finally {
      opening = false;
    }
  }

  const load = async () => {
    try {
      [home, chat] = await Promise.all([api.getChatHome(), first ? api.getChat(first) : null, loadUsage()]);
    } catch (e) {
      if (first && e.status === 404) { ctx.navigate("/chat", { replace: true }); return; }
      renderErrorState(part("turns"), e, load);
      return;
    }
    if (!page.isConnected) return;
    ({ names, outside } = home);
    drawBox();
    if (unsent.who === me()) text().value = unsent.text;
    draw();
    drawSide();
    watch();
    if (chat) page.querySelector(".chat-turn:last-child").scrollIntoView({ block: "start" });
  };

  // The cards of a piece of work have forms, buttons and files of their own. The path of the
  // event still knows the card when the card has already redrawn itself.
  const mine = (e) => !e.composedPath().some((n) => n.dataset && "card" in n.dataset);

  page.addEventListener("submit", async (e) => {
    if (!mine(e)) return;
    e.preventDefault();
    const question = text().value.trim();
    if (!question || busy || (chat && chat.writing)) return;
    const next = await send(() => api.askChat(question, chat && chat.id));
    if (next) unsent.text = "";
    if (next && page.isConnected) { text().value = ""; show(next); }
  });

  page.addEventListener("input", (e) => {
    if (e.target.id === "chatText") Object.assign(unsent, { who: me(), text: e.target.value });
  });

  // Enter sends, Shift+Enter starts a line; Enter that only picks a Chinese word does neither.
  page.addEventListener("keydown", (e) => {
    if (e.target.id !== "chatText" || e.key !== "Enter" || e.shiftKey || e.isComposing || e.keyCode === 229) return;
    e.preventDefault();
    e.target.form.requestSubmit();
  });

  // A link away from here, also one in the top bar, and signing out take the open work with them.
  // Heard on the way down, before the router.
  const leaving = (e) => {
    const newTab = e.metaKey || e.ctrlKey || e.shiftKey || e.altKey;
    const away = e.target.closest(newTab ? "[data-logout]" : "a[data-nav], [data-logout]");
    if (away && Object.values(works).some((card) => card.unsaved && card.unsaved())
        && !window.confirm(LEAVE)) { e.preventDefault(); e.stopPropagation(); }
  };

  page.addEventListener("click", async (e) => {
    const button = e.target.closest("button");
    if (!button || button.disabled || !mine(e)) return;
    const asked = button.closest(".chat-ask");
    if ("pick" in button.dataset) {
      page.querySelector(".chat-file").click();
    } else if (button.dataset.work) {
      openWork(JSON.parse(button.dataset.work));
    } else if ("close" in button.dataset) {
      part("work").replaceChildren();
      const last = page.querySelector(".chat-turn:last-child");
      if (last) last.scrollIntoView({ block: "start" });
    } else if ("away" in button.dataset) {
      if (!await send(() => api.putAwayFirstSteps()) || !page.isConnected) return;
      home.start = null;
      draw();
      drawBox();
    } else if ("cancel" in button.dataset) {
      drop = null;
      part("file").innerHTML = "";
      say("");
    } else if ("option" in button.dataset) {
      answered(button.dataset.option);
    } else if ("chosen" in button.dataset) {
      answered(asked.querySelector("select").value);
    } else if ("dated" in button.dataset) {
      const [from, to] = ["from", "to"].map((k) => asked.querySelector(`[data-${k}]`).value);
      answered(from && to ? `${from}/${to}` : "");
    } else if (button.dataset.topic) {
      show(await send(() => api.askReady(button.dataset.topic, chat && chat.id)));
    } else if (button.dataset.act) {
      const done = await send(() => api.decideAcqActions([button.dataset.key], button.dataset.act));
      if (!done || !page.isConnected) return;
      const fresh = await send(() => (chat ? api.getChat(chat.id) : api.getChatHome()));
      if (!fresh || !page.isConnected) return;
      if (chat) chat = fresh; else home = fresh;
      draw();
      say("已记下。想改回来，请到「Amazon 推广」或「TikTok Shop 推广」撤销。", true);
    } else if (button.dataset.delete
        && window.confirm("删除这个聊天？问题和回答会一起删除，不能恢复。你点过的「已做」会保留。")) {
      const id = Number(button.dataset.delete);
      if (!await send(() => api.deleteChat(id)) || !page.isConnected) return;
      if (chat && chat.id === id) { ctx.navigate("/chat", { replace: true }); return; }
      home.chats = home.chats.filter((c) => c.id !== id);
      drawSide();
    }
  });

  page.addEventListener("change", (e) => {
    if (e.target.type !== "file" || !mine(e)) return;
    const files = [...e.target.files];
    e.target.value = "";              // the same file can be chosen again after a fix
    take(files);
  });

  // Anywhere on the page, so that a file dropped beside the box does not replace the page.
  const holds = (e) => !!e.dataTransfer && [...e.dataTransfer.types].includes("Files");
  const over = (on) => page.classList.toggle("chat-over", on);
  const drags = {
    dragover: (e) => { if (holds(e)) { e.preventDefault(); over(true); } },
    dragleave: (e) => { if (!e.relatedTarget) over(false); },
    drop: (e) => {
      if (!holds(e)) return;
      e.preventDefault();
      over(false);
      take([...e.dataTransfer.files]);
    },
  };

  await load();
  if (!page.isConnected) return undefined;      // the seller has left: nobody would remove them
  Object.entries(drags).forEach(([name, act]) => document.addEventListener(name, act));
  document.addEventListener("click", leaving, true);
  return () => {
    clearTimeout(timer);
    document.removeEventListener("click", leaving, true);
    Object.entries(drags).forEach(([name, act]) => document.removeEventListener(name, act));
  };
}
