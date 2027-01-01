// ===========================================================================
// chat.js — 聊天 (/chat, /chat/<id>): the first page after signing in.
//
//   /chat        one line to ask on, the ready-made questions, and today's summary further down
//   /chat/<id>   one answer: the conclusion as the title, the things it is about as rows, and a line to
//                ask on. Earlier questions of the same chat stand under it; a click shows them again.
//
// A ready-made question is answered by the app itself: no model, no key. A typed one is answered
// in the background by a model on the seller's own key, and the page asks for the chat again
// until it is there. The app's own conclusion is always on top; what the model wrote stands
// under it with the label AI. The buttons answer a suggestion like those of 获客 do: they record
// what the seller did, and change nothing at Amazon or TikTok.
//
// Files can be dropped anywhere on the page. The app reads them itself. When a file leaves
// something out, the server stores nothing and asks one question; this page keeps the files and
// sends them again with the answer. 今日 hands its files over here (`handOver`).
//
// The switch under the line says who acts. 代理: what is typed on the front page is a goal, and the agent
// does the steps on a page of its own (views/agent.js). 手动: it is a question, answered as above, and
// nothing is done for the seller. The line under an answer always asks about that answer.
//
// A button under a report opens a piece of work inside the chat: the same card its own page shows
// (CARDS), below the answer, until it is folded away. Opening it starts nothing.
//
// The chats from before are on the account sheet, the other pages in the menu (shell.js).
// ===========================================================================
import * as api from "../api.js";
import { switchHTML } from "../agent.js";
import { act, cny, esc, factsHTML, phrases, rowHTML, skeleton } from "../components.js";
import { isAuthError, renderErrorState, requestLogin } from "../errors.js";
import { cityOfFigure } from "../market.js";
import { flare } from "../planet.js";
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
const ARROW = { up: " ↑", down: " ↓" };
const unsent = { who: null, text: "" };      // survives a look at another page, not a reload
const me = () => (state.account ? state.account.email : null);
// Whether this account may open /fusion: where every seller's own key pays, only the owner.
const council = () => !!((state.meta && state.meta.fusion) || (state.usage && state.usage.is_owner));

const link = (l) => `<a class="acq-link" href="${esc(l.href)}" data-nav>${esc(l.label)}</a>`;

// A sentence of the app that names one of its pages in 「」, or one of the provider's of the key,
// gets a link to it. 「全部页面」 is the menu.
let names = {}, outside = {};
const linked = (text) => esc(text).replace(/「([^」]+)」/g, (all, name) => (Object.hasOwn(names, name)
  ? `「<a href="${esc(names[name])}" data-nav>${name}</a>」` : Object.hasOwn(outside, name)
    ? `「<a href="${esc(outside[name])}" target="_blank" rel="noopener">${name}</a>」`
    : name === "全部页面" ? `「<button type="button" class="link-btn" data-menu>${name}</button>」` : all));

// Files that another page took: opened there, read here.
let handed = null;
export const handOver = (files) => { handed = files; };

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
// The figure that decides: what is earned or lost, else money, else the first one.
const mainOf = (figures) => figures.find((f) => f.earns != null)
  || figures.find((f) => /利润|少赚|差异|总额|金额|每单最多花|可用/.test(f.label)) || figures[0] || null;
const figureHTML = (f, before) => `${esc(f.value)}${ARROW[f.trend] || ""}${before ? ` <small>之前 ${esc(before.value)}</small>` : ""}`;

// All figures of a thing; "before" stands behind the figure it belongs to.
function figuresHTML(figures) {
  const before = (f) => figures.find((x) => x.label === `之前的${f.label}`);
  const shown = figures.filter((f) => !figures.some((x) => before(x) === f));
  return factsHTML(shown.map((f) => [f.label, figureHTML(f, before(f))]));
}

function itemHTML(item, answered, open) {
  const said = item.key ? answered[item.key] : item.answered;
  const main = mainOf(item.figures);
  const more = [
    item.how ? `<p>${esc(item.how)}</p>` : "",
    item.hold && item.why ? `<p class="acq-why">${esc(item.hold)}</p>` : "",
    item.figures.length > 1 ? figuresHTML(item.figures) : "",
    item.where ? `<p class="muted">${esc(item.where)}</p>` : "",
    said ? `<p class="muted">你的回答：${esc(said)}</p>`
      : item.key ? `<div class="acq-answers">${answers(item)}</div>`
        : item.link ? `<p>${link(item.link)}</p>` : "",
    workHTML(item.work)].join("");
  return rowHTML({ act: act(item.verdict), name: item.name, why: item.why || item.hold, open, more,
    value: main ? `${main.value}${ARROW[main.trend] || ""}` : "" });
}

const itemsHTML = (topic, answered, open) => (topic.items.length
  ? `<div class="rows">${topic.items.map((item, i) => itemHTML(item, answered, open && !i)).join("")}</div>` : "");

// Under the rows: what is missing, the files it rests on, the page with all of it.
const underHTML = (topic) => `${topic.notes.length ? `<ul class="acq-notes">${topic.notes.map((n) => `<li>${linked(n)}</li>`).join("")}</ul>` : ""}
  <div class="acts">${workHTML(topic.work)}<a class="quiet s" href="${esc(topic.link.href)}" data-nav>${esc(topic.link.label)}</a></div>
  <p class="sample">${topic.more ? `还有 ${esc(topic.more)} 条没有列出。<br>` : ""}${topic.basis.map(esc).join("<br>")}</p>`;

const topicHTML = (topic, answered) => `<section class="sec"><h2>${phrases(topic.headline)}</h2>
  ${itemsHTML(topic, answered, false)}${underHTML(topic)}</section>`;

function saidHTML(answer) {
  const words = (answer.said || []).map(([kind, text]) =>
    (kind === "name" || kind === "figure" ? `<b>${esc(text)}</b>` : esc(text))).join("");
  return `${words ? `<p class="chat-ai"><span class="sample">AI 说明</span>${words}</p>` : ""}
    ${answer.note ? `<p class="acq-why">${linked(answer.note)}</p>` : ""}`;
}

// What was read, what was left for another page, and what that changed.
const filesHTML = (a) => `<div class="rows">${a.read.map((r) => `<div>${act("读好了")}<span><b>${esc(r.label)}</b>
      <small>${esc(r.names.join("、"))}</small><small>${esc(r.text)}</small></span><span>${r.link ? link(r.link) : ""}</span></div>`).join("")}
    ${a.others.map((o) => `<div>${act("没有读入", "bad")}<span><b>${esc(o.name)}</b><small>${linked(o.text)}</small></span><span>${o.link ? link(o.link) : ""}</span></div>`).join("")}</div>
  ${a.changes.length ? `<h3>和上传前比</h3><ul class="acq-notes">${a.changes.map((c) => `<li>${esc(c)}</li>`).join("")}</ul>` : ""}`;

// One turn as a page: its title, one line under it, what stands below the line of the planet, and the
// city the line touches.
function turnOf(turn, chat) {
  if (turn.state === "writing") {
    return { title: turn.doing ? `正在看「${turn.doing}」…` : "正在想…", body: "", waiting: true };
  }
  const { answer } = turn;
  if (!answer) return { title: "没有答完。", say: linked(turn.error || "没有答完，请再问一次。"), body: "" };
  if (answer.kind === "open") {
    return { title: `这件事在「${answer.place.label}」页面做。`, say: `那个页面可以：${esc(answer.place.what)}。`,
      go: `<a class="go" href="${esc(answer.place.href)}" data-nav>打开「${esc(answer.place.label)}」</a>`, body: "" };
  }
  if (answer.kind === "cannot") {
    return { title: "这个问题现在还回答不了。", body: "",
      say: `可以问今天先做什么，或者问广告词、流失的买家、达人、成本、标题、图片、财务和新品，也可以把文件拖进来。${council() ? `店铺以外的问题可以用 <a href="/fusion" data-nav>Fusion</a>。` : ""}` };
  }
  if (answer.kind === "ask") {
    return { title: (answer.said || []).map(([, text]) => text).join("") || "还差一点信息。", body: "",
      say: `${answer.note ? `${linked(answer.note)} ` : ""}请在下面补充。` };
  }
  const old = answer.date !== chat.today
    ? `<p class="muted">这是 ${esc(day(answer.date))} 的回答，数据可能已经变了。再问一次可以看到最新的。</p>` : "";
  const figure = answer.topics.flatMap((t) => t.items).map((i) => mainOf(i.figures)).find((f) => f && cityOfFigure(f.value));
  const city = figure ? cityOfFigure(figure.value) : "";
  if (answer.kind === "file") {
    return { title: answer.read.length ? "文件读好了。" : "这次没有读入文件。", city,
      body: `${old}${filesHTML(answer)}${saidHTML(answer)}${answer.topics.map((t) => topicHTML(t, chat.answered)).join("")}` };
  }
  const [first, ...rest] = answer.topics;
  return { title: first.headline, city,
    body: `${old}${saidHTML(answer)}${itemsHTML(first, chat.answered, true)}${underHTML(first)}${rest.map((t) => topicHTML(t, chat.answered)).join("")}` };
}

function footHTML(turn, chat) {
  const pdf = turn.answer && turn.answer.topics.length
    ? `<a class="acq-link" href="/api/chat/${esc(chat.id)}/pdf?turn=${esc(turn.id)}" download>存成 PDF</a>` : "";
  const cost = turn.cost ? `这次提问约 ${esc(turn.cost < 0.01 ? "不到 ¥0.01" : cny(turn.cost))}，按目录价估算，由你的密钥支付。` : "";
  return pdf || cost ? `<p class="sample">${cost} ${pdf}</p>` : "";
}

// ---------------------------------------------------------------------------
// The line to ask on
// ---------------------------------------------------------------------------
const ICON = {
  plus: `<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M10 4v12M4 10h12"/></svg>`,
  send: `<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M10 16V4M5 9l5-5 5 5"/></svg>`,
  back: `<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M12 4 6 10l6 6"/></svg>`,
};
const PICK = `<button class="round" type="button" data-pick aria-label="上传文件">${ICON.plus}</button>`;

// What the line says in 代理 and in 手动: [the label, what stands on the empty line, the tip under it].
const LINE = {
  agent: ["说一件事", "说一件事，或把文件拖进来", "代理一步一步做完，再告诉你结果。发送、删除、标记已做之前，都先问你。"],
  manual: ["问一句话", "问一句话，或把文件拖进来", "数由程序算好，不会替你改店铺里的任何东西。"],
};
const askHTML = (home, who) => `<form id="talk" class="chat-box" autocomplete="off" novalidate data-stage>${PICK}
    <input id="chatText" data-touch aria-label="${LINE[who][0]}" maxlength="${esc(home.question_chars)}" placeholder="${LINE[who][1]}" enterkeyhint="send">
    <button class="round lit" type="submit" aria-label="发送">${ICON.send}</button></form>
  <p id="tip">${LINE[who][2]}</p><div data-part="who"></div>`;

const moreHTML = (home) => `<form id="more" class="chat-box" autocomplete="off" novalidate>${PICK}
    <label class="field" for="chatText"><span class="sr">接着问</span>
      <input id="chatText" maxlength="${esc(home.question_chars)}" placeholder="接着问" enterkeyhint="send"></label>
    <button class="round" type="submit" aria-label="发送">${ICON.send}</button></form>
  <details class="ready"><summary>现成的问题</summary><div class="choices">${home.questions.map((q) =>
    `<button type="button" data-topic="${esc(q.topic)}">${esc(q.ask)}</button>`).join("")}</div></details>`;

// Who answers a typed question, and what is sent for it.
function keyHTML({ ready, local }) {
  return !ready ? "现成的问题和上传文件都不用密钥，现在就能用。"
    : local ? "由这台电脑上的模型回答，不会发到外面。"
      : "打字提问时，问题和回答它需要的店铺数据会发给阿里云（千问），费用由你的密钥支付。";
}

// ---------------------------------------------------------------------------
// Under the line: ready-made questions, the first steps of a new seller, today
// ---------------------------------------------------------------------------
// The server ticks the steps off. One that is done stays in the list and is lit.
function stepHTML(s) {
  const words = `<span>${esc(s.title)} <small>${esc(s.done ? "已完成" : s.half || s.tag)}</small></span>`;
  const how = `${s.done ? ' class="is-done"' : ""} title="${esc(s.gives)}"`;
  if (s.done && s.step === "costs") {
    return `<li><button type="button"${how} data-topic="costs">${words}</button></li>`;
  }
  return `<li>${s.step === "file" ? `<button type="button"${how} data-pick>${words}</button>`
    : `<a${how} href="${esc(s.open[0])}" data-nav>${words}</a>`}</li>`;
}

function setsHTML(home) {
  const groups = [...new Set(home.questions.map((q) => q.group))].map((group) => `<div role="group" aria-label="${esc(group)}"><h2>${esc(group)}</h2><ul>
    ${home.questions.filter((q) => q.group === group).map((q) =>
    `<li><button type="button" data-topic="${esc(q.topic)}" data-q>${esc(q.ask)}</button></li>`).join("")}</ul></div>`).join("");
  const start = home.start;
  const steps = start ? `<div id="prep" role="group" aria-label="先准备好"><h2>${start.finished ? "都准备好了" : "先准备好"}${
    start.finished ? "" : `<button type="button" data-away>收起</button>`}</h2>
    <ul>${start.steps.map(stepHTML).join("")}</ul>
    ${start.finished ? `<p class="muted">这份清单以后不再出现。平时把新文件拖进来，或者直接问就行。</p>` : ""}</div>` : "";
  return `<div id="sets" class="cover">${steps ? groups + steps : groups}</div>
    ${start && start.also.length ? `<ul class="acq-notes">${start.also.map((n) => `<li>${linked(n)}</li>`).join("")}</ul>` : ""}
    <details class="which"><summary class="quiet s">哪些文件能用，各能回答什么</summary>
      <div class="rows two">${home.files.map(([file, answer, page]) =>
    `<div><span><b>${esc(file)}</b><small>${esc(answer)}</small></span><a class="acq-link" href="${esc(page)}" data-nav>怎么准备</a></div>`).join("")}</div>
      <p class="muted">对账要用的文件、成本表和商品照片也可以直接拖进来。由程序读，不会发给 AI。</p></details>
    <p class="foot">${keyHTML(home.key)}</p>`;
}

const todayHTML = (home) => (home.start && home.start.instead ? "" : home.opening.topics.map((t) => topicHTML(t, {})).join(""));

// The one thing a file does not say. The buttons are what the app thinks likely; the seller knows.
function questionHTML(q) {
  const few = q.options.length <= FEW;
  return `<section class="sec chat-ask" role="group" aria-label="还差一点信息"><h2>${phrases(q.text)}</h2>
    ${q.lines.length ? `<ul class="acq-notes">${q.lines.map((l) => `<li>${esc(l)}</li>`).join("")}</ul>` : ""}
    <div class="acts">${few
    ? q.options.map((o) => `<button type="button" class="ghost-btn" data-option="${esc(o.value)}">${esc(o.label)}</button>`).join("")
    : `<label class="pick"><select class="field-input" aria-label="请选择"><option value="">请选择</option>${q.options.map((o) =>
      `<option value="${esc(o.value)}">${esc(o.label)}</option>`).join("")}</select></label>
       <button type="button" class="ghost-btn" data-chosen>确定</button>`}</div>
    ${q.dates ? `<div class="acts"><label class="acq-inline">或者从 <input type="date" class="field-input" data-from></label>
      <label class="acq-inline">到 <input type="date" class="field-input" data-to></label>
      <button type="button" class="ghost-btn" data-dated>用这段日期</button></div>` : ""}
    <p class="muted">文件还没有保存。 <button type="button" class="link-btn" data-cancel>不传了</button></p></section>`;
}

// ---------------------------------------------------------------------------
export async function mount(el, ctx) {
  let home = null;
  let agent = null;                   // 代理: its switch, and whether it can work; null when nobody knows
  let chat = null;
  let shown = null;                   // the turn on the page: its id, or null for the newest
  let keyless = "";                   // a question typed without a key: it is not sent anywhere
  let mode = "";                      // "ask" or "answer": which line to type on is drawn
  let timer = null;
  let busy = false;
  let drop = null;                    // files waiting for an answer: {files, answers, ask}
  let opening = false;
  const works = {};                   // the cards opened so far, with what was typed in them
  const first = ctx.params.chatId;

  el.innerHTML = `<div class="page chat" data-camera="${first ? "answer" : "chat"}"><div data-part="head"></div><div data-part="box"></div>
    <div class="acq-msg" role="alert"></div><div data-part="file"></div><div data-part="body">${skeleton()}</div>
    <div data-part="work"></div><div data-part="ask"></div><div data-part="rest"></div>
    <input class="chat-file" type="file" accept=".xlsx,.csv,.xls,.jpg,.jpeg,.png,.webp" aria-label="上传文件" multiple hidden></div>`;
  const page = el.firstElementChild;
  const part = (name) => page.querySelector(`:scope > [data-part="${name}"]`);   // cards have parts too
  const text = () => page.querySelector("#chatText");
  const top = () => window.scrollTo(0, 0);

  function say(message, ok = false) {
    const msg = page.querySelector(":scope > .acq-msg");
    msg.innerHTML = message instanceof Error ? errorHTML(message, linked) : linked(message);
    msg.className = `acq-msg ${ok ? "form-ok" : "form-error"}`;
  }

  function lock() {
    const wait = busy || !!(chat && chat.writing);
    page.querySelectorAll("[data-topic], [data-pick], [data-away], .chat-box button, [data-act], .chat-ask button")
      .forEach((b) => { if (!b.closest("[data-card]")) b.disabled = wait; });
  }

  const who = () => (agent && agent.mode === "agent" ? "agent" : "manual");
  function drawWho() {
    if (mode !== "ask") return;
    const [label, empty, tip] = LINE[who()];
    Object.assign(text(), { placeholder: empty }).setAttribute("aria-label", label);
    page.querySelector("#tip").textContent = tip;
    page.querySelector('[data-part="who"]').innerHTML = agent ? `${switchHTML(agent.mode)}${agent.goals.length
      ? `<p class="sample">${link({ href: "/agent", label: "代理做过的事" })}</p>` : ""}` : "";
  }

  // The line to type on is drawn again only when the page changes its kind, so that typed text is
  // never lost.
  function drawBox(next) {
    if (mode === next) return;
    mode = next;
    part("box").innerHTML = next === "ask" ? askHTML(home, who()) : "";
    drawWho();
    part("ask").innerHTML = next === "answer" ? moreHTML(home) : "";
    if (unsent.who === me()) text().value = unsent.text;
    if (next === "ask" && window.matchMedia("(min-width: 900px)").matches) text().focus({ preventScroll: true });
  }

  function drawAnswer({ question, title, say: words = "", go = "", body, foot = "", rest = "", city = "" }) {
    Object.assign(page.dataset, { camera: "answer", city });
    drawBox("answer");
    part("head").innerHTML = `<a class="back" href="/chat" data-nav aria-label="换个问题"><span class="round">${ICON.back}</span><span>${esc(question)}</span></a>
      <h1>${phrases(title)}</h1>${words ? `<p class="say">${words}</p>` : ""}${go ? `<div class="acts">${go}</div>` : ""}
      <div class="stage" data-stage></div>`;
    part("body").innerHTML = body ? `<div class="sec cover">${body}</div>${foot}` : foot;
    part("rest").innerHTML = rest;
  }

  function draw() {
    if (keyless) {
      drawAnswer({ question: keyless, title: "打字提问要先填密钥。", go: `<a class="go" href="/settings" data-nav>去填密钥</a>`, body: "",
        say: home.start && home.start.steps.some((s) => s.step === "key") ? "现成的问题不用密钥，现在就能问。"
          : esc(home.key.ready ? agent.reason : home.key.reason) });
    } else if (chat) {
      const turn = chat.turns.find((t) => t.id === shown) || chat.turns[chat.turns.length - 1];
      const others = chat.turns.filter((t) => t !== turn).reverse();
      drawAnswer({ question: turn.question, ...turnOf(turn, chat), foot: footHTML(turn, chat),
        rest: others.length ? `<section class="sec"><h2>这个对话里还问过</h2><div class="rows two">${others.map((t) => {
          const { title } = turnOf(t, chat);
          return `<button type="button" data-turn="${esc(t.id)}"><span><b>${esc(t.question)}</b><small>${esc(title)}</small></span><span class="v"></span></button>`;
        }).join("")}</div></section>` : "" });
    } else {
      Object.assign(page.dataset, { camera: "chat", city: "" });
      part("head").innerHTML = `<h1>问问你的店铺</h1>`;
      drawBox("ask");
      part("body").innerHTML = setsHTML(home);
      part("rest").innerHTML = `${noticeHTML(home.notice)}${todayHTML(home)}`;
    }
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
    if (chat.writing && !next.writing) flare(1);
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
    shown = null;
    keyless = "";
    draw();
    watch();
    top();
  }

  // Sends the waiting files. The server either answers with the chat or asks one thing more.
  async function upload() {
    flare(1);
    part("file").innerHTML = `<p class="chat-wait" role="status"><span class="spinner" aria-hidden="true"></span>正在读文件…</p>`;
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
    if (!next) page.querySelector(":scope > .acq-msg").scrollIntoView({ block: "nearest" });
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

  // Opens a piece of work under the answer. Its card stays in memory when it is folded away.
  async function openWork(w) {
    if (opening) return;
    opening = true;
    say("");
    try {
      const fresh = !works[w.kind];
      if (fresh) works[w.kind] = await CARDS[w.kind](w);
      if (!page.isConnected) return;
      const card = works[w.kind];
      part("work").innerHTML = `<div class="chat-work-top"><button type="button" class="ghost-btn" data-close>收起，回到聊天</button></div>
        <div data-card></div>`;
      part("work").lastElementChild.append(card.el);
      const other = !fresh && w.product_id && card.product && card.product() !== w.product_id;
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

  const ready = async (topic) => { flare(1); show(await send(() => api.askReady(topic, chat && chat.id))); };

  // A typed question that is a ready-made one costs nothing, and without a key only those are answered.
  async function ask(question) {
    if (!question) { text().focus(); return; }
    if (busy || (chat && chat.writing)) return;
    const plain = (s) => s.replace(/[？?。\s]+$/, "");
    const known = home.questions.find((q) => plain(q.ask) === plain(question));
    const typed = () => { unsent.text = ""; if (text()) text().value = ""; };
    if (known) { typed(); await ready(known.topic); return; }
    if (mode === "ask" && who() === "agent" && agent.ready) {
      flare(1);
      const goal = await send(() => api.sayToAgent(question));
      if (goal) { typed(); ctx.navigate(`/agent/${goal.id}`); }
      return;
    }
    if (!home.key.ready) { keyless = question; draw(); top(); return; }
    flare(1);
    const next = await send(() => api.askChat(question, chat && chat.id));
    if (!next) return;
    typed();
    show(next);
  }

  const load = async () => {
    try {
      [home, chat, agent] = await Promise.all([api.getChatHome(), first ? api.getChat(first) : null,
        api.getAgent().catch(() => null), loadUsage()]);        // the page does not need the agent
    } catch (e) {
      if (first && e.status === 404) { ctx.navigate("/chat", { replace: true }); return; }
      renderErrorState(part("body"), e, load);
      return;
    }
    if (!page.isConnected) return;
    ({ names, outside } = home);
    draw();
    watch();
    if (handed) { const files = handed; handed = null; take(files); }
  };

  // The cards of a piece of work have forms, buttons and files of their own. The path of the
  // event still knows the card when the card has already redrawn itself.
  const mine = (e) => !e.composedPath().some((n) => n.dataset && "card" in n.dataset);

  page.addEventListener("submit", (e) => {
    if (!mine(e)) return;
    e.preventDefault();
    ask((text().value || text().dataset.ghost || "").trim());
  });

  page.addEventListener("input", (e) => {
    if (e.target.id === "chatText") Object.assign(unsent, { who: me(), text: e.target.value });
  });

  // A question one points at stands on the line, as if it had been typed.
  const peek = (question) => {
    if (mode !== "ask" || !home) return;
    text().dataset.ghost = question;
    text().placeholder = question || LINE[who()][1];
  };
  page.addEventListener("pointerover", (e) => {
    if (e.pointerType !== "mouse") return;
    const at = e.target.closest("[data-q]");
    peek(at ? at.textContent : "");
  });
  page.addEventListener("pointerleave", () => peek(""));

  // A link away from here, also one in the menu, and signing out take the open work with them.
  // Heard on the way down, before the router.
  const leaving = (e) => {
    const newTab = e.metaKey || e.ctrlKey || e.shiftKey || e.altKey;
    const away = e.target.closest(newTab ? "[data-logout]" : "a[data-nav], [data-logout]");
    if (away && Object.values(works).some((card) => card.unsaved && card.unsaved())
        && !window.confirm(LEAVE)) { e.preventDefault(); e.stopPropagation(); }
  };

  page.addEventListener("click", async (e) => {
    // Back from a question without a key: the chat one was in is still here.
    const back = e.target.closest(".back");
    if (back && keyless && mine(e)) {
      e.preventDefault();
      e.stopPropagation();
      keyless = "";
      draw();
      top();
      return;
    }
    const button = e.target.closest("button");
    if (!button || button.disabled || !mine(e)) return;
    const asked = button.closest(".chat-ask");
    if ("pick" in button.dataset) {
      page.querySelector(".chat-file").click();
    } else if (button.dataset.work) {
      openWork(JSON.parse(button.dataset.work));
    } else if (button.dataset.turn) {
      shown = Number(button.dataset.turn);
      draw();
      top();
    } else if ("close" in button.dataset) {
      part("work").replaceChildren();
      top();
    } else if ("away" in button.dataset) {
      if (!await send(() => api.putAwayFirstSteps()) || !page.isConnected) return;
      home.start = null;
      draw();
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
    } else if (button.dataset.agent) {
      const next = button.dataset.agent === agent.mode ? null : await send(() => api.setAgent({ mode: button.dataset.agent }));
      if (next && page.isConnected) { agent = next; drawWho(); }
    } else if (button.dataset.topic) {
      ready(button.dataset.topic);
    } else if (button.dataset.act) {
      const done = await send(() => api.decideAcqActions([button.dataset.key], button.dataset.act));
      if (!done || !page.isConnected) return;
      const fresh = await send(() => (chat ? api.getChat(chat.id) : api.getChatHome()));
      if (!fresh || !page.isConnected) return;
      if (chat) chat = fresh; else home = fresh;
      draw();
      say("已记下。想改回来，请到「Amazon 推广」或「TikTok Shop 推广」撤销。", true);
    }
  });

  page.addEventListener("change", (e) => {
    if (e.target.type !== "file" || !mine(e)) return;
    const files = [...e.target.files];
    e.target.value = "";              // the same file can be chosen again after a fix
    take(files);
  });

  // Anywhere on the page, so that a file dropped beside the line does not replace the page.
  const holds = (e) => !!e.dataTransfer && [...e.dataTransfer.types].includes("Files");
  const drags = {
    dragover: (e) => { if (holds(e)) { e.preventDefault(); flare(0.7); } },
    drop: (e) => {
      if (!holds(e)) return;
      e.preventDefault();
      take([...e.dataTransfer.files]);
    },
  };

  await load();
  if (!page.isConnected) return undefined;      // the seller has left: nobody would remove them
  Object.entries(drags).forEach(([name, on]) => document.addEventListener(name, on));
  document.addEventListener("click", leaving, true);
  return () => {
    clearTimeout(timer);
    document.removeEventListener("click", leaving, true);
    Object.entries(drags).forEach(([name, on]) => document.removeEventListener(name, on));
  };
}
