// ===========================================================================
// my_data.js — 我的数据 in 设置 (docs/usage-records.md): what is recorded about the account and the
// switch for it, deleting the records, a copy of all data, and deleting the account, which needs
// the password. The notice itself is in ../usage.js.
// ===========================================================================
import * as api from "../api.js";
import { esc } from "../components.js";
import { isAuthError, renderErrorState, requestLogin } from "../errors.js";
import { loadUsage, setAccount, setUsage, state } from "../state.js";
import { NOTICE, NOTICE_MORE } from "../usage.js";

function recordsHTML(u) {
  if (!u.available) {
    return `<section class="card" data-part="records"><h3 class="acq-h">使用记录</h3>
      <p class="muted">这个站点没有开启使用记录，不会记录你怎样使用它。</p></section>`;
  }
  return `<section class="card" data-part="records"><h3 class="acq-h">使用记录</h3>
      <p class="muted">${NOTICE} 最多保留 ${esc(u.keep_days)} 天。${NOTICE_MORE}</p>
      <div class="td-digest-row">
        <label class="toggle" title="开启或关闭使用记录"><input type="checkbox" id="usageOn" aria-label="记录我的使用情况" ${u.recording ? "checked" : ""}><span class="tknob"></span></label>
        <label for="usageOn">${u.recording ? "正在记录" : "没有记录"}</label>
      </div>
      <p class="muted">关闭后不再记录，已算出的每月销售额马上删除；以前的使用记录会留到过期，也可以现在删除。</p>
      <div class="usage-acts"><button type="button" class="ghost-btn" data-clear>删除以前的记录</button></div>
      ${u.contact ? `<p class="muted">对记录有疑问，请联系站点所有者：${esc(u.contact)}</p>` : ""}
      <p class="form-ok" role="status" hidden></p><p class="form-error" role="alert" hidden></p></section>`;
}

const copyHTML = () => `<section class="card"><h3 class="acq-h">下载我的数据</h3>
      <p class="muted">一个 ZIP 文件，里面是本站保存的关于你的全部内容：账户资料、填写的成本和答案、上传的文件、报告、聊天和使用记录。不含密码和模型密钥。文件里有你的经营数据，请放在安全的地方。</p>
      <div class="usage-acts"><a class="ghost-btn" href="${api.exportURL}" download>下载</a></div></section>`;

function endHTML(u) {
  return `<section class="card"><h3 class="acq-h">删除账户</h3>${u.is_owner
    ? `<p class="muted">你是站点所有者，这个账户不能在这里删除，否则另一个账户会变成所有者。</p>`
    : `<p class="muted">删除你的账户和本站保存的全部内容，包括上传的文件、报告、聊天、成本表、模型密钥和使用记录。<b>不能恢复。</b>想留一份的话，请先下载。自动收取文件的文件夹是你自己的，不会改动。备份里的副本由站点所有者按期清除。</p>
      <details class="td-group"><summary>我要删除账户</summary>
        <form data-end><label class="field-label" for="endPassword">输入登录密码确认</label>
          <input class="field-input" type="password" id="endPassword" autocomplete="current-password" required>
          <div class="usage-acts"><button type="submit" class="ghost-btn usage-danger">永久删除我的账户</button></div>
          <p class="form-error" role="alert" hidden></p></form></details>`}</section>`;
}

function gone(left) {
  return `<div class="page page-narrow"><section class="card" style="margin-top:40px">
      <h1 class="acq-h">账户已经删除</h1>
      <p>你的账户和本站保存的内容都已删除。</p>
      ${left ? `<p class="form-error">有 ${esc(left)} 个文件或文件夹没有删掉。请告诉站点所有者，服务器日志里有它们的位置。</p>` : ""}
      <p><a class="acq-link" href="/" data-nav>回到首页</a></p></section></div>`;
}

export async function mountMyData(el) {
  const say = (box, text, ok = false) => {
    box.querySelectorAll(":scope .form-ok, :scope .form-error").forEach((p) => { p.hidden = true; });
    const msg = box.querySelector(ok ? ".form-ok" : ".form-error");
    msg.hidden = false;
    msg.textContent = text;
  };
  const failed = (box, e) => {
    if (isAuthError(e)) requestLogin();
    else if (el.isConnected) say(box, e.message);
  };

  function draw(message) {
    el.innerHTML = `${recordsHTML(state.usage)}${copyHTML()}${endHTML(state.usage)}`;
    if (message) say(el.querySelector('[data-part="records"]'), message, true);
  }

  // One change of the records; the card is drawn again from the answer.
  async function change(control, call, message) {
    const box = el.querySelector('[data-part="records"]');
    control.disabled = true;
    try {
      setUsage(await call());
      if (el.isConnected) draw(message);
    } catch (e) {
      control.disabled = false;
      if (control.type === "checkbox") control.checked = !control.checked;
      failed(box, e);
    }
  }

  el.addEventListener("change", (e) => {
    if (e.target.id !== "usageOn") return;
    const on = e.target.checked;
    change(e.target, () => api.chooseUsage(on, "settings"), on ? "已开启。" : "已关闭，不再记录。");
  });
  el.addEventListener("click", (e) => {
    const button = e.target.closest("[data-clear]");
    if (!button) return;
    if (!window.confirm("删除到现在为止的全部使用记录？不能恢复。")) return;
    change(button, api.clearUsage, state.usage.recording
      ? "已删除。记录仍然开着：每月销售额会从你的文件重新算出。不想要的话请关闭上面的开关。" : "已删除。");
  });
  el.addEventListener("submit", async (e) => {
    if (!e.target.matches("[data-end]")) return;
    e.preventDefault();
    const form = e.target;
    const button = form.querySelector("button");
    button.disabled = true;
    try {
      const { left } = await api.deleteAccount(form.querySelector("input").value);
      const view = document.getElementById("view");
      setAccount(null);
      const back = document.getElementById("backToChat");
      if (back) back.remove();
      view.innerHTML = gone(left);
      window.scrollTo(0, 0);
    } catch (err) {
      button.disabled = false;
      failed(form, err);
    }
  });

  const load = async () => {
    try {
      if (!state.usage) setUsage(await api.getUsage());
    } catch (e) {
      if (el.isConnected) renderErrorState(el, e, load);
      return;
    }
    if (el.isConnected) draw();
  };
  await loadUsage();
  await load();
}
