// ===========================================================================
// support.js — 给站点所有者留言, as it runs beside every page (server: agent_team/support.py):
//
//   the form   one conversation between this account and the owner of the site. It opens from any
//              link to #messages (问题反馈 at the bottom of the page, the help pages, the email about
//              an answer) and from [data-message="<error code>"] on an error card. It says what goes
//              along before anything is sent: the page and the code, never figures or files.
//   the bar    on top of every page while an answer has not been read
//
// The owner answers on /owner and has no form here.
// ===========================================================================
import * as api from "./api.js";
import { esc } from "./components.js";
import { isAuthError, requestLogin } from "./errors.js";
import { bus, loadUsage, state } from "./state.js";

const HASH = "#messages";
let typed = "";                         // what was written and not sent, until the page is reloaded
let writer = null;                      // and the account that wrote it
let dialog = null;
// Open it after the sign-in: the link of an email was followed without one, or the session ran out.
let again = location.hash === HASH;

const time = (iso) => new Date(iso).toLocaleString("zh-CN",
  { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });

// ---- the bar -----------------------------------------------------------------------------------
function drawBar(unread) {
  const old = document.getElementById("answerNotice");
  if (old) old.remove();
  if (!unread) return;
  const bar = Object.assign(document.createElement("section"), { id: "answerNotice", className: "usage-notice" });
  bar.setAttribute("aria-label", "站点所有者的回复");
  bar.innerHTML = `<div class="card"><p><b>站点所有者回复了你的留言。</b></p>
    <div class="usage-acts"><button type="button" class="ghost-btn" data-message>查看回复</button></div></div>`;
  document.getElementById("view").before(bar);
}

// ---- the form ----------------------------------------------------------------------------------
const messageHTML = (m) => `<li class="${m.from_owner ? "from-owner" : ""}">
    <span class="muted">${m.from_owner ? "站点所有者" : "你"} · ${esc(time(m.at))}</span>
    <p>${esc(m.text)}</p>${m.original ? `<p class="muted" lang="en">${esc(m.original)}</p>` : ""}</li>`;

function draw({ messages, chars }, page, code, sent) {
  const mail = state.meta && state.meta.password_by_email ? "，也会发邮件提醒你" : "";
  dialog.querySelector("[data-part]").innerHTML = `
    ${messages.length ? `<ul class="talk" tabindex="0" aria-label="留言和回复">${messages.map(messageHTML).join("")}</ul>` : ""}
    ${sent ? `<p class="form-ok" role="status">已发送。有回复时会显示在这里${mail}。</p>` : ""}
    <form><label class="field-label" for="messageText">${messages.length ? "再写一条" : "想说什么？"}</label>
      <textarea class="field-input" id="messageText" rows="5" maxlength="${chars}" required
        placeholder="例如：你当时在做什么，看到了什么。"></textarea>
      <p class="modal-hint"><b>会一起发送：</b>你所在的页面（${esc(page)}）${code ? `和错误代码（${esc(code)}）` : ""}。你的数据和文件不会发送。</p>
      <p class="modal-hint">站点所有者可能会用 AI 把留言翻译成英文，那时文字会发给本站使用的模型服务商。请不要写密码、密钥和买家的信息。</p>
      <p class="form-error" role="alert" hidden></p>
      <button type="submit" class="run-btn">发送</button></form>`;
  const talk = dialog.querySelector(".talk");
  if (talk) talk.scrollTop = talk.scrollHeight;
  const box = dialog.querySelector("textarea");
  box.value = typed;
  box.addEventListener("input", () => { typed = box.value; writer = state.account.id; });
  if (!sent) box.focus();
}

function close() {
  if (dialog) dialog.remove();
  dialog = null;
}

async function open(code = "") {
  if (dialog) return;
  const page = location.pathname;
  const mine = dialog = Object.assign(document.createElement("dialog"), { className: "modal" });
  mine.setAttribute("aria-labelledby", "messageTitle");
  mine.innerHTML = `<div class="modal-backdrop" data-close></div><div class="modal-card wide">
    <div class="modal-head"><h2 id="messageTitle">给站点所有者留言</h2>
      <button type="button" class="modal-close" data-close aria-label="关闭">×</button></div>
    <p class="modal-sub">只有你和站点所有者看得到。</p><div data-part="talk"></div></div>`;
  document.body.append(mine);
  mine.addEventListener("close", close);                      // Escape
  mine.addEventListener("click", (e) => { if (e.target.closest("[data-close]")) close(); });
  mine.showModal();

  const fail = (e, retry) => {
    if (isAuthError(e)) { again = true; close(); requestLogin(); return; }
    const error = mine.querySelector(".form-error");
    const text = e.status ? e.message : "网络似乎断开了，请再试一次。";
    if (error) { error.hidden = false; error.textContent = text; return; }
    mine.querySelector("[data-part]").innerHTML = `<p class="form-error" role="alert">${esc(text)}</p>
      <button type="button" class="run-btn">重试</button>`;
    mine.querySelector("[data-part] button").addEventListener("click", retry);
  };
  const load = async () => {
    try {
      const talk = await api.getMessages();
      if (dialog !== mine) return;
      draw(talk, page, code);
      drawBar(0);
      if (talk.unread) api.readMessages().catch(() => { /* the bar comes again */ });
    } catch (e) { if (dialog === mine) fail(e, load); }
  };
  mine.addEventListener("submit", async (e) => {
    e.preventDefault();
    const button = e.target.querySelector(".run-btn");
    button.disabled = true;
    try {
      const talk = await api.writeMessage(typed, page, code);
      typed = "";
      if (dialog === mine) draw(talk, page, code, true);
    } catch (err) {
      button.disabled = false;
      if (dialog === mine) fail(err);
    }
  });
  await load();
}

// ---- what opens it -------------------------------------------------------------------------------
// The address keeps no trace of it, so that a reload does not open it again.
async function look() {
  if (!(location.hash === HASH || again) || !state.account) return;
  const usage = await loadUsage();
  if (!(location.hash === HASH || again) || !state.account) return;
  again = false;
  if (location.hash === HASH) history.replaceState(history.state, "", location.pathname + location.search);
  if (!usage || !usage.is_owner) open();
}

document.addEventListener("click", (e) => {
  const link = e.target.closest("[data-message]");
  if (!link) return;
  e.preventDefault();
  open(link.dataset.message);
});
window.addEventListener("hashchange", look);
bus.addEventListener("account", async () => {
  const who = state.account;
  if (who ? who.id !== writer : !again) typed = "";       // nobody else gets to see it
  close();
  drawBar(0);
  const usage = who && await loadUsage();
  if (!usage || state.account !== who) return;
  look();
  if (usage.is_owner) return;
  try {
    const { unread } = await api.getMessages();
    if (state.account === who && !dialog) drawBar(unread);
  } catch (e) { /* the next page load asks again */ }
});
