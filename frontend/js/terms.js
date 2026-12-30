// ===========================================================================
// terms.js — 使用条款 (server: agent_team/terms.py), as it runs beside every page:
//
//   the box     under both sign-up forms: never ticked beforehand
//   the panel   on top of every page for an account that has not accepted the version in force: an
//               older account, or everybody after a new version. Until then the server lets it read,
//               download, delete, write to the owner and leave (app._terms_first).
//   the card    in 设置: what was accepted, and when
//
// Where nobody is asked (one's own computer, or a text with gaps) there is none of it.
// ===========================================================================
import * as api from "./api.js";
import { esc } from "./components.js";
import { isAuthError, requestLogin } from "./errors.js";
import { bus, state } from "./state.js";

// The version a form has to show, or null.
export const termsVersion = () => (state.meta && state.meta.terms) || null;

const LINK = `<a href="/help/terms" target="_blank" rel="noopener">使用条款</a>`;
const boxHTML = (id, version) => `<label class="ob-check terms-box"><input type="checkbox" id="${id}">
    <span>我看过并同意${LINK}（${esc(version)} 版）</span></label>`;
export const NOT_TICKED = "请先看过使用条款，再勾选同意。";

// The box under a sign-up form, or nothing. `ticked(form)`: the version to send, or "" when the box is
// there and not ticked, or null when nobody asks.
export const termsBox = (id) => (termsVersion() ? boxHTML(id, termsVersion()) : "");
export function ticked(id) {
  const box = document.getElementById(id);
  return box ? (box.checked ? termsVersion() : "") : null;
}

const day = (iso) => new Date(iso).toLocaleDateString("zh-CN", { year: "numeric", month: "long", day: "numeric" });

// ---- the panel ------------------------------------------------------------------------------------
function draw(terms) {
  const old = document.getElementById("termsNotice");
  if (old) old.remove();
  if (!state.account || !terms || !terms.needed) return;
  const bar = Object.assign(document.createElement("section"), { id: "termsNotice", className: "usage-notice" });
  bar.setAttribute("aria-label", "使用条款");
  bar.innerHTML = `<div class="card"><p><b>${terms.accepted ? "使用条款有了新版本" : "请先看过使用条款"}</b>${terms.accepted
    ? `你同意过 ${esc(terms.accepted)} 版。请看过新的版本，再决定要不要继续使用。` : "条款写明了谁在运行这个站点、数据怎样处理、各自负责什么。"}同意之前，不能上传文件或开始新的工作；查看内容、下载数据和删除账户不受影响，已开启的定时报告照常发送。</p>
    <form>${boxHTML("termsTick", terms.version)}
      <div class="usage-acts"><button type="submit" class="run-btn">同意并继续</button>
        <span class="muted">不同意的话，可以在<a href="/settings?part=data" data-nav>设置</a>里下载数据或删除账户，也可以<a href="#messages">给站点所有者留言</a>。</span></div>
      <p class="form-error" role="alert" hidden></p></form></div>`;
  bar.querySelector("form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const say = (text) => { const msg = bar.querySelector(".form-error"); msg.hidden = false; msg.textContent = text; };
    const button = bar.querySelector("button");
    if (!bar.querySelector("#termsTick").checked) { say(NOT_TICKED); return; }
    button.disabled = true;
    try {
      const now = await api.acceptTerms(terms.version);
      draw(now);
      bus.dispatchEvent(new CustomEvent("terms", { detail: now }));
    } catch (err) {
      if (isAuthError(err)) { requestLogin(); return; }
      button.disabled = false;
      say(err.message);
    }
  });
  // Above the other notices, because nothing goes on without an answer to this one.
  (document.querySelector(".usage-notice") || document.getElementById("view")).before(bar);
}

async function look() {
  const who = state.account;
  if (!who) { draw(null); return; }
  try {
    const terms = await api.getTerms();
    if (state.account === who) draw(terms);
  } catch (e) { /* the server still asks: the next refusal comes back here */ }
}

bus.addEventListener("account", look);
window.addEventListener("refused", (e) => {
  if (e.detail !== "terms_needed") return;
  look().then(() => { const bar = document.getElementById("termsNotice"); if (bar) bar.scrollIntoView({ block: "nearest" }); });
});

// ---- the card in 设置 --------------------------------------------------------------------------------
export async function mountTerms(el) {
  const show = (terms) => {
    if (!el.isConnected) return;
    el.innerHTML = terms && terms.version ? `<section class="card"><h2 class="acq-h">使用条款</h2>
      <p class="muted">${terms.accepted ? `你在 ${esc(day(terms.at))} 同意了 ${esc(terms.accepted)} 版。` : "你还没有同意使用条款。"}${
  terms.needed && terms.accepted ? "现在有了新版本，请在页面上方看过再决定。" : ""}</p>
      <div class="usage-acts"><a class="ghost-btn" href="/help/terms" target="_blank" rel="noopener">查看使用条款</a></div></section>` : "";
  };
  const changed = (e) => show(e.detail);
  bus.addEventListener("terms", changed);
  try { show(await api.getTerms()); } catch (e) { /* the page above it says what is wrong */ }
  return () => bus.removeEventListener("terms", changed);
}
