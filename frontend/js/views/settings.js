// ===========================================================================
// settings.js — 设置 (/settings, and /model-keys from before): what the app needs to know once, in four
// parts with one shown at a time (/settings?part=data opens the last one):
//
//   模型密钥       the seller's own API keys (model_keys.js)
//   产品成本表     where it is, and what is still missing in it
//   自动收取文件   the folder the app watches, what it is waiting for and what it ran
//   今日晨报       the facts of 今日 by email or 企业微信 each morning
//   修改密码       which signs out every other device (password.js)
//   存储空间       how much room its files take, and clearing old uploads (../storage.js)
//   我的数据       what is recorded about the account, its copy and its end (my_data.js)
//   使用条款       which version was accepted, on a site that asks for it (../terms.js)
//
// The folder and the email come from /api/today/*: Python decides everything, this page shows it and sends
// the seller's choice back. Neither calls a model.
// ===========================================================================
import * as api from "../api.js";
import { esc, groupsHTML, showGroup, skeletonCard } from "../components.js";
import { isAuthError, ownerOr, renderErrorState, requestLogin } from "../errors.js";
import { headHTML } from "../finance.js";
import { loadUsage } from "../state.js";
import { mountStorage } from "../storage.js";
import { mountTerms } from "../terms.js";
import { mountKeys } from "./model_keys.js";
import { mountMyData } from "./my_data.js";
import { mountPassword } from "./password.js";
import { fmtNextRun } from "./schedule.js";
import { when } from "./today.js";

function costsHTML({ products }) {
  const missing = products.filter((p) => p.limit.state === "missing").length;
  const have = !products.length ? "还没有填写任何商品。"
    : `已有 ${products.length} 个商品${missing ? `，其中 ${missing} 个还缺成本` : ""}。`;
  return `<section class="card"><h2 class="acq-h">产品成本表</h2>
      <p class="muted">每个商品的售价和各项成本。每单最多能花多少广告费、哪些广告在亏钱，都从这里算出来。</p>
      <p>${esc(have)}</p>
      <div class="usage-acts"><a class="ghost-btn" href="/acquisition" data-nav>打开「产品成本表」</a></div></section>`;
}

// ---- 自动收取文件 ------------------------------------------------------------------
const PICKUP_POLL_MS = 2000;

function pickupStatusHTML(d) {
  const out = [];
  const list = (title, rows) => {
    if (rows.length) out.push(`<h3>${title}</h3><ul class="td-pick-list">${rows.map((r) => `<li>${r}</li>`).join("")}</ul>`);
  };
  if (d.folder_error) out.push(`<p class="form-error">${esc(d.folder_error)}</p>`);
  if (d.settling.length) list("刚放入，稍后读取", d.settling.map(esc));
  list("还在等", d.waiting.map((w) => `<b>${esc(w.label)}</b>：${esc(w.text)}`));
  list("没有使用的文件", d.problems.map((p) => `${esc(p.name)}：${esc(p.reason)}${
    p.by_hand ? `，可以到<a href="/cross-border" data-nav>跨境财务</a>手动上传` : ""}`));
  list("最近自动处理", d.recent.map((r) => `${esc(when(r.at))} <b>${esc(r.label)}</b>：${r.files.map(esc).join("、")} · ${
    r.status === "succeeded" ? `已完成 <a href="${esc(r.link)}" data-nav>查看</a>` : `未完成：${esc(r.error)}`}`));
  return out.join("");
}

function pickupHTML(d) {
  const needs = d.workflows.map((w) => `<li><b>${esc(w.label)}</b>：${w.needs.map(esc).join(" + ")}${
    w.extra.length ? `（可加 ${w.extra.map(esc).join("、")}）` : ""}</li>`).join("");
  return `<section class="card td-digest">
      <h2 class="acq-h">自动收取文件</h2>
      <p class="muted">把平台、银行、报关等导出文件放进一个文件夹，系统每 ${esc(d.every_minutes)} 分钟看一次，认出后自动核算，结果会出现在聊天和「今日」里。只读取这一个文件夹，不会改动、移动或删除你的文件；不调用模型，没有模型费用。</p>
      <div class="td-digest-row">
        <label class="toggle" title="开启或关闭自动收取"><input type="checkbox" id="tdPickupOn" aria-label="开启自动收取文件" ${d.enabled ? "checked" : ""}><span class="tknob"></span></label>
        <label for="tdPickupOn">${d.enabled ? "已开启" : "未开启"}</label>
        ${d.enabled ? `<button type="button" class="ghost-btn td-pickup-check" ${d.checking ? "disabled" : ""}>${d.checking ? "正在检查…" : "立即检查"}</button>` : ""}
        ${d.enabled && d.checked_at && !d.checking ? `<span class="muted">上次检查 ${esc(when(d.checked_at))}</span>` : ""}
      </div>
      ${d.enabled ? `<div class="td-pick-folder"><span class="muted">文件夹</span> <code title="点一下即可全选，再复制">${esc(d.folder)}</code></div>` : ""}
      <details class="td-group"><summary>哪些文件会自动处理</summary>
        <p class="muted">同一项工作的文件日期要对得上，缺一份就先等着。催收草稿和文字报告仍由你手动生成。</p>
        <ul class="td-pick-list">${needs}</ul></details>
      ${d.enabled ? pickupStatusHTML(d) : ""}
      <p class="td-msg form-error" hidden></p>
    </section>`;
}

// ---- 今日晨报 ----------------------------------------------------------------------
const CHANNEL_LABELS = { email: "邮箱", wechat: "企业微信群" };

function digestStatusHTML(d) {
  const out = [];
  if (d.enabled && d.next_run_at) out.push(`下次发送：${esc(fmtNextRun(d.next_run_at))}（北京时间）`);
  if (d.nothing_last_run && d.last_run_at) {
    out.push(`${esc(when(d.last_run_at))} 没有需要处理的事项或变化，未发送`);
  } else {
    for (const s of d.last_deliveries || []) {
      const result = s.status === "sent" ? "已发送"
        : s.status === "unknown" ? esc(s.error) : `发送失败：${esc(s.error)}`;
      out.push(`上次（${esc(CHANNEL_LABELS[s.channel] || s.channel)}，${esc(when(s.created_at))}）：${result}`);
    }
  }
  return out.map((t) => `<div>${t}</div>`).join("");
}

function digestHTML(d) {
  const on = (c) => ((d.channels || []).includes(c) ? "checked" : "");
  return `<section class="card td-digest">
      <h2 class="acq-h">今日晨报</h2>
      <p class="muted">每天早上把「今日」的要点发给你：现金、最该处理的几件事、数据带来的变化。没有需要处理的事项或变化时不发送。</p>
      <div class="td-digest-row">
        <label class="toggle" title="开启或关闭晨报"><input type="checkbox" id="tdDigestOn" aria-label="开启今日晨报" ${d.enabled ? "checked" : ""}><span class="tknob"></span></label>
        <label for="tdDigestTime">每天</label>
        <input id="tdDigestTime" class="field-input" type="time" value="${esc(d.time || "08:30")}">
        <span class="muted">北京时间</span>
      </div>
      <div class="td-digest-row">
        <label><input type="checkbox" id="tdDigestEmail" ${on("email")}>邮箱 ${esc(d.email)}</label>
        <label><input type="checkbox" id="tdDigestWechat" ${on("wechat")} ${d.wechat_ready || on("wechat") ? "" : "disabled"}>企业微信群机器人</label>
      </div>
      ${d.email_ready ? "" : `<p class="muted">${ownerOr("这个站点还没有配置发信服务（.env 里的 SMTP_*），邮件暂时发不出去。",
    "这个站点还没有设置发邮件，邮件暂时发不出去。", "no_mail")}</p>`}
      ${d.wechat_ready ? "" : `<p class="muted">要发到企业微信，请先在<a href="/schedule" data-nav>定时与送达</a>保存群机器人地址。</p>`}
      <div class="usage-acts"><button type="button" class="ghost-btn td-digest-save">保存</button></div>
      <p class="td-msg form-error" hidden></p>
      <p class="sch-ok" hidden></p>
      <div class="muted td-digest-status">${digestStatusHTML(d)}</div>
    </section>`;
}

// ---------------------------------------------------------------------------
const PARTS = [["keys", "模型密钥"], ["shop", "店铺和文件"], ["account", "账户"], ["data", "我的数据"]];

export async function mount(el) {
  const asked = new URLSearchParams(location.search).get("part");
  const first = PARTS.some(([key]) => key === asked) ? asked : "keys";
  el.innerHTML = `<div class="page settings" data-camera="soon">
    <header>${headHTML({ title: "填好一次，就不用再管。", say: "密钥的费用由服务商直接向你收取，这里不收钱，也不加价。" })}</header>
    <div class="stage flat" data-stage></div>
    ${groupsHTML(PARTS, first, "设置")}
    <div class="cover">
      <div data-in="keys" data-part="keys">${skeletonCard()}</div>
      <div data-in="shop"><div data-part="costs"></div><div data-part="pickup"></div><div data-part="digest"></div></div>
      <div data-in="account" data-part="password"></div>
      <div data-in="data"><div data-part="storage"></div><div data-part="mine">${skeletonCard()}</div><div data-part="terms"></div></div>
    </div></div>`;
  const page = el.firstElementChild;
  showGroup(page, first);
  const part = (name) => page.querySelector(`[data-part="${name}"]`);
  let timer = 0;

  function showError(name, e) {
    if (isAuthError(e)) { requestLogin(); return; }
    const msg = part(name).querySelector(".td-msg");
    if (msg) { msg.hidden = false; msg.textContent = e.message; }
  }

  // Draws the folder; while a check runs, asks again until it ends.
  function showPickup(d) {
    if (!page.isConnected) return;
    const open = part("pickup").querySelector("details[open]");
    part("pickup").innerHTML = d.offered ? pickupHTML(d) : "";      // on a server the folder is the owner's alone
    if (open) part("pickup").querySelector("details").open = true;
    clearTimeout(timer);
    if (!d.checking) return;
    timer = setTimeout(async () => {
      let next = d;
      try { next = await api.getTodayPickup(); } catch (e) { /* ask again */ }
      showPickup(next);
    }, PICKUP_POLL_MS);
  }

  async function changePickup(control, call) {
    control.disabled = true;
    try {
      showPickup(await call());
    } catch (e) {
      if (!page.isConnected) return;
      if (control.type === "checkbox") control.checked = !control.checked;
      control.disabled = false;
      showError("pickup", e);
    }
  }

  async function saveDigest(button) {
    const at = part("digest");
    const channels = [["#tdDigestEmail", "email"], ["#tdDigestWechat", "wechat"]]
      .filter(([sel]) => at.querySelector(sel).checked).map(([, c]) => c);
    button.disabled = true;
    try {
      const d = await api.saveTodayDigest({
        enabled: at.querySelector("#tdDigestOn").checked,
        time: at.querySelector("#tdDigestTime").value, channels });
      if (!page.isConnected) return;
      at.innerHTML = digestHTML(d);
      const ok = at.querySelector(".sch-ok");
      ok.hidden = false;
      ok.textContent = d.enabled ? "已保存，晨报已开启。" : "已保存，晨报已关闭。";
    } catch (e) {
      if (!page.isConnected) return;
      button.disabled = false;
      showError("digest", e);
    }
  }

  page.addEventListener("change", (e) => {
    if (e.target.id === "tdPickupOn") changePickup(e.target, () => api.saveTodayPickup(e.target.checked));
  });
  page.addEventListener("click", (e) => {
    const button = e.target.closest("button");
    if (!button) return;
    if (button.dataset.group) showGroup(page, button.dataset.group);
    else if (button.classList.contains("td-digest-save")) saveDigest(button);
    else if (button.classList.contains("td-pickup-check")) changePickup(button, api.checkTodayPickup);
  });

  mountPassword(part("password"));
  // Each part loads alone: one that fails says so and leaves the others usable.
  const load = async (name, call, show) => {
    try {
      const d = await call();
      if (page.isConnected) show(d);
    } catch (e) {
      if (page.isConnected) renderErrorState(part(name), e, () => load(name, call, show));
    }
  };
  const [stopKeys, stopTerms] = await Promise.all([mountKeys(part("keys")), mountTerms(part("terms")), mountMyData(part("mine")), mountStorage(part("storage")),
    load("costs", api.getAcquisition, (d) => { part("costs").innerHTML = costsHTML(d); }),
    load("pickup", api.getTodayPickup, showPickup),
    load("digest", async () => (await Promise.all([api.getTodayDigest(), loadUsage()]))[0], (d) => { part("digest").innerHTML = digestHTML(d); })]);
  return () => { clearTimeout(timer); stopKeys(); stopTerms(); };
}
