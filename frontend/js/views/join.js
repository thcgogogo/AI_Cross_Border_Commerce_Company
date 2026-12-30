// ===========================================================================
// join.js — where a one-time link leads (access.py), copied by the site owner or sent by email:
//
//   /login#invite=<secret>   create the account the invitation is for, and be signed in
//   /login#reset=<secret>    set a new password, and sign in with it
//
// main.js reads the secret and takes it out of the address. It lives in this page only and goes to
// the server in the body of a request, never in an address. The server says whose link it is; one
// that does not work gets the same answer whatever the reason.
// ===========================================================================
import * as api from "../api.js";
import { esc, skeleton } from "../components.js";
import { needsHttps, NEEDS_HTTPS, renderErrorState } from "../errors.js";
import { loadChangelogState, loadMeta, setAccount, state } from "../state.js";
import { NOT_TICKED, termsBox, ticked } from "../terms.js";
import { NOTICE, NOTICE_MORE } from "../usage.js";
import { closeLoginModal, openLoginModal, openResetModal, passwordByEmail } from "./auth.js";

const TEXT = {
  invite: { title: "创建你的账户", send: "创建账户", sending: "创建中…",
    lead: "站点所有者邀请你使用这个站点。填好下面几项就能开始。" },
  reset: { title: "设置新密码", send: "保存新密码", sending: "保存中…",
    lead: "保存后，这个账户会在所有设备上退出登录，请用新密码重新登录。" },
};
const field = (id, label, input) => `<label class="field-label" for="${id}">${label}</label>
        <input class="field-input" id="${id}" ${input}>`;

// 使用记录: the version of the notice this install shows, or null when it records nothing.
const usageNotice = () => (state.meta && state.meta.usage && state.meta.usage.notice) || null;

function formHTML(kind, email, notice) {
  const other = state.account && state.account.email !== email
    ? `<p class="muted">这个浏览器现在登录的是 ${esc(state.account.email)}。继续的话，会退出那个账户。</p>` : "";
  return `<form class="join-form" data-join>
      ${other}
      ${field("joinEmail", "邮箱", `type="email" value="${esc(email)}" autocomplete="username" readonly`)}
      ${kind === "invite" ? field("joinName", "姓名", `type="text" autocomplete="name" placeholder="王老板" required`)
    + field("joinCompany", `公司 <span class="field-optional">（选填）</span>`, `type="text" autocomplete="organization" placeholder="星河跨境贸易"`) : ""}
      ${field("joinPassword", `${kind === "invite" ? "密码" : "新密码"} <span class="field-optional">（至少 8 位）</span>`, `type="password" autocomplete="new-password" required`)}
      ${field("joinAgain", "再输入一次密码", `type="password" autocomplete="new-password" required`)}
      ${notice ? `<p class="modal-hint">${NOTICE} 注册后可以随时在「设置」里关闭、下载或删除。${NOTICE_MORE}</p>` : ""}
      ${kind === "invite" ? termsBox("joinTerms") : ""}
      <p class="form-error" role="alert" hidden></p>
      <button type="submit" class="run-btn">${TEXT[kind].send}</button></form>`;
}

export async function mount(el, { params: { kind, token }, navigate }) {
  closeLoginModal();                    // it may be open when the link was pasted into this window
  el.innerHTML = `<div class="page join" data-camera="soon"><h1 data-part="title">${TEXT[kind].title}</h1>
    <p class="say" data-part="lead">${TEXT[kind].lead}</p><div class="stage flat" data-stage></div>
    <div class="cover" data-part="link">${skeleton()}</div></div>`;
  const box = el.querySelector('[data-part="link"]');
  // How it ended: the title of the page says it.
  const tell = (title, text, button = "") => {
    el.querySelector('[data-part="title"]').textContent = title;
    el.querySelector('[data-part="lead"]').textContent = text;
    box.innerHTML = button ? `<div class="acts">${button}</div>` : "";
  };

  const gone = (e) => {
    const again = kind === "reset" && passwordByEmail();     // the seller can get another one alone
    tell("链接不能用了", again
      ? "这个链接可能已经用过，或者过期了。可以马上再要一封邮件。" : e.message,
    `${again ? `<button type="button" class="run-btn" data-again>再发一封邮件</button> ` : ""
    }<a class="ghost-btn" href="/" data-nav>回到首页</a>`);
    if (again) box.querySelector("[data-again]").addEventListener("click", () => openResetModal());
  };

  async function send(form, notice) {
    const value = (id) => { const input = form.querySelector(`#${id}`); return input ? input.value : ""; };
    const error = form.querySelector(".form-error");
    const say = (text) => { error.hidden = !text; error.textContent = text; };
    const button = form.querySelector("button");
    const password = value("joinPassword");
    say("");
    if (kind === "invite" && !value("joinName").trim()) { say("请填写姓名。"); return; }
    if (password.length < 8) { say("密码至少 8 位。"); return; }
    if (password !== value("joinAgain")) { say("两次输入的密码不一样。"); return; }
    const terms = ticked("joinTerms");
    if (terms === "") { say(NOT_TICKED); return; }
    button.disabled = true;
    button.textContent = TEXT[kind].sending;
    try {
      if (kind === "invite") {
        // `notice`: the version of the notice that was on the screen. Without it nothing is recorded.
        const { customer } = await api.acceptInvite({
          token, name: value("joinName").trim(), company: value("joinCompany").trim(), password, notice, terms });
        await loadMeta();
        setAccount(customer);
        loadChangelogState();
        navigate("/chat", { replace: true });
        return;
      }
      await api.resetByLink(token, password);
      if (state.account) {
        try { await api.logout(); } catch (e) { /* the server ended it already */ }
        setAccount(null);
      }
      tell("新密码已保存", "请用新密码登录。",
        `<button type="button" class="run-btn" data-sign-in>登录</button>`);
      box.querySelector("[data-sign-in]").addEventListener("click", openLoginModal);
    } catch (e) {
      if (!form.isConnected) return;
      if (e.data && e.data.code === "link_gone") { gone(e); return; }
      button.disabled = false;
      button.textContent = TEXT[kind].send;
      say(e.status ? e.message : "网络似乎断开了，请再试一次。");
    }
  }

  async function load() {
    if (needsHttps()) {             // the account would be made, and nobody signed in to it
      tell("请换一个网址打开", `${NEEDS_HTTPS}这个链接还没有用掉。`);
      return;
    }
    let email;
    try {
      ({ email } = await api.checkLink(kind, token));
    } catch (e) {
      if (!box.isConnected) return;
      if (e.data && e.data.code === "link_gone") gone(e);
      else renderErrorState(box, e, load);
      return;
    }
    if (!box.isConnected) return;
    const notice = kind === "invite" ? usageNotice() : null;
    box.innerHTML = formHTML(kind, email, notice);
    const form = box.firstElementChild;
    form.addEventListener("submit", (e) => { e.preventDefault(); send(form, notice); });
    form.querySelector(kind === "invite" ? "#joinName" : "#joinPassword").focus();
  }
  await load();
}
