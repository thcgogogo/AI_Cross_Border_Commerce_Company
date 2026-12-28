// ===========================================================================
// usage.js — 使用记录 (docs/usage-records.md), as it runs beside every page:
//
//   NOTICE      what is recorded and who sees it: also under the sign-up form and in 设置
//   the bar     the same on top of every page, for an account that has not answered it yet.
//               Nothing is recorded before the answer, and both answers are as easy to give.
//   the pages   which page was opened, only for an account that is recorded
//
// main.js gives every page an element of its own inside #view, so a new one there is a new page.
// ===========================================================================
import * as api from "./api.js";
import { isAuthError, requestLogin } from "./errors.js";
import { bus, loadUsage, setUsage, state } from "./state.js";

export const NOTICE = `本站会记录你怎样使用它：登录、打开的页面、用过的功能、上传文件的种类和数量、AI 调用、出错和时间，还有从你上传的文件里算出的每月销售额、订单和退款。<b>站点所有者可以看到这些内容。</b>不记录你输入的文字、文件名和密钥。`;
export const NOTICE_MORE = `<a href="/help/usage-records" target="_blank" rel="noopener">了解详情</a>`;

// ---- the notice --------------------------------------------------------------------------------
function drawNotice() {
  const old = document.getElementById("usageNotice");
  if (old) old.remove();
  const usage = state.usage;
  if (!usage || !usage.available || usage.asked) return;
  const bar = Object.assign(document.createElement("section"), { id: "usageNotice", className: "usage-notice" });
  bar.setAttribute("aria-label", "使用记录的说明");
  bar.innerHTML = `<div class="card"><p><b>可以记录你的使用情况吗？</b>${NOTICE} ${NOTICE_MORE}</p>
    <div class="usage-acts"><button type="button" class="ghost-btn" data-record="1">可以记录</button>
      <button type="button" class="ghost-btn" data-record="">不要记录</button>
      <span class="muted">以后可以在「设置」里改。</span></div>
    <p class="form-error" role="alert" hidden></p></div>`;
  bar.addEventListener("click", async (e) => {
    const button = e.target.closest("[data-record]");
    if (!button) return;
    bar.querySelectorAll("button").forEach((b) => { b.disabled = true; });
    try {
      setUsage(await api.chooseUsage(!!button.dataset.record, "notice"));   // which takes the bar away
    } catch (err) {
      if (isAuthError(err)) { requestLogin(); return; }
      bar.querySelectorAll("button").forEach((b) => { b.disabled = false; });
      const msg = bar.querySelector(".form-error");
      msg.hidden = false;
      msg.textContent = err.message;
    }
  });
  document.getElementById("view").before(bar);
}

// ---- the pages -----------------------------------------------------------------------------------
let noted = "";

async function notePage(path) {
  if (!state.account) return;
  await loadUsage();
  if (path === noted || !state.usage || !state.usage.recording) return;
  noted = path;
  api.recordPage(path).catch(() => { /* nobody waits for it */ });
}

new MutationObserver(() => notePage(location.pathname))
  .observe(document.getElementById("view"), { childList: true });
bus.addEventListener("account", () => { noted = ""; loadUsage(); });
bus.addEventListener("usage", () => { drawNotice(); notePage(location.pathname); });
