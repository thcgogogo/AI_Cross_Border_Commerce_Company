// ===========================================================================
// storage.js — 存储空间 (server: agent_team/storage.py), as it runs beside every page:
//
//   the bar    on top of every page once the files of the account take most of its room, and when
//              there is none left. An upload, taken or refused, draws it at once.
//   the card   in 设置: what is used, of how much, and the button that clears old uploads
//
// Nothing is deleted without a click on that button. Where there is no limit, there is no bar.
// ===========================================================================
import * as api from "./api.js";
import { esc, skeletonCard } from "./components.js";
import { isAuthError, renderErrorState, requestLogin, tellOwnerHTML } from "./errors.js";
import { bus, loadUsage, state } from "./state.js";

// 1.7 GB. The server says it the same way (storage.say).
export function size(bytes) {
  for (const [unit, one] of [["GB", 1024 ** 3], ["MB", 1024 ** 2]]) {
    if (bytes >= one) return `${(bytes / one).toFixed(1).replace(/\.0$/, "")} ${unit}`;
  }
  return `${Math.max(0, Math.round(bytes / 1024))} KB`;
}

// ---- the bar -----------------------------------------------------------------------------------
let seen = false;                       // 知道了 holds until the page is loaded again

function drawBar(room) {
  const old = document.getElementById("storageNotice");
  if (old) old.remove();
  if (!state.account || !room || !room.limit || room.state === "ok" || (seen && room.state !== "full")) return;
  const full = room.state === "full";
  const bar = Object.assign(document.createElement("section"), { id: "storageNotice", className: "usage-notice" });
  bar.setAttribute("aria-label", "存储空间");
  bar.innerHTML = `<div class="card"><p><b>${full ? "存储空间满了" : "存储空间快满了"}</b>已用 ${size(room.used)}，上限 ${size(room.limit)}。${full
    ? "现在不能上传文件，也不能做新的商品视频。看报告、下载数据和提问不受影响，已有的内容不会被删除。"
    : "满了以后就不能再上传文件。先清理旧文件，就不会在要用的时候停下。"}</p>
    <div class="usage-acts"><a class="ghost-btn" href="/settings?part=data" data-nav>去「设置」清理</a>
      ${full ? "" : `<button type="button" class="link-btn" data-seen>知道了</button>`}</div></div>`;
  bar.addEventListener("click", (e) => {
    if (!e.target.closest("[data-seen]")) return;
    seen = true;
    bar.remove();
  });
  document.getElementById("view").before(bar);
}

async function look() {
  const who = state.account;
  if (!who) { drawBar(null); return; }
  try {
    const room = await api.getStorage();
    if (state.account === who) drawBar(room);
  } catch (e) { /* the next page asks again */ }
}

bus.addEventListener("account", () => { seen = false; look(); });
window.addEventListener("refused", (e) => { if (e.detail === "storage_full") look(); });
window.addEventListener("uploaded", look);

// ---- the card in 设置 -----------------------------------------------------------------------------
const PARTS = { uploads: "上传的文件", pictures: "商品照片和视频", reports: "报告和工作记录", other: "其他" };

function cardHTML(room, done) {
  const { used, limit, parts, old } = room;
  const share = limit ? Math.min(100, Math.round((used / limit) * 100)) : 0;
  const level = room.state === "full" ? "exceeded" : room.state === "near" ? "warning" : "ok";
  const list = Object.entries(PARTS).filter(([key]) => parts[key])
    .map(([key, label]) => `<li>${label}：${size(parts[key])}</li>`).join("");
  return `<section class="card"><h2 class="acq-h">存储空间</h2>
    ${limit ? `<div class="quota"><div class="quota-caption"><span>已用 ${size(used)}，上限 ${size(limit)}</span><strong>${share}%</strong></div>
      <div class="meter"><div class="meter-fill ${level}" style="width:${share}%"></div></div></div>
      <p class="muted">满了以后不能再上传文件，也不能做新的商品视频。看报告、下载数据和提问不受影响，定时报告照常生成。程序不会自己删除任何东西。</p>`
    : `<p>已用 ${size(used)}，没有上限。</p>`}
    ${list ? `<ul class="td-pick-list">${list}</ul>` : ""}
    ${old ? `<p><b>可以腾出 ${size(old)}：</b>以前做报告和核对时上传的文件。用它们做好的报告和数字都会留下，你电脑里的原文件不会改动。清理以后，「下载我的数据」里也不再有这些旧文件。最近一次上传的、定时任务要用的、还在处理的，都不会删。</p>
      <div class="usage-acts"><button type="button" class="ghost-btn" data-tidy>清理旧的上传文件</button></div>`
    : `<p class="muted">没有可以清理的旧上传文件。</p>`}
    ${limit && parts.uploads - old > limit / 10 ? `<p class="muted">还在用的上传文件占 ${size(parts.uploads - old)}。不要的，可以先在<a href="/schedule" data-nav>数据收件箱</a>里移除，再回来清理。</p>` : ""}
    ${parts.pictures ? `<p class="muted">不用的商品照片和视频，可以在<a href="/studio" data-nav>商品素材</a>里删除。</p>` : ""}
    ${limit && room.state !== "ok" ? `<p class="muted">清理后还是不够用，可以请站点所有者给你多一些空间。${tellOwnerHTML("storage_full")}</p>` : ""}
    ${done ? `<p class="form-ok" role="status">${esc(done)}</p>` : ""}<p class="form-error" role="alert" hidden></p></section>`;
}

export async function mountStorage(el) {
  el.innerHTML = skeletonCard();
  let room = null;
  el.addEventListener("click", async (e) => {
    const button = e.target.closest("[data-tidy]");
    if (!button || !window.confirm(`永久删除 ${size(room.old)} 旧的上传文件？报告和数字会留下。删除后不能恢复。`)) return;
    button.disabled = true;
    const before = room.used;
    try {
      room = await api.tidyStorage();
      if (!el.isConnected) return;
      el.innerHTML = cardHTML(room, `已清理，腾出了 ${size(before - room.used)}。`);
      drawBar(room);
    } catch (err) {
      if (isAuthError(err)) { requestLogin(); return; }
      button.disabled = false;
      const msg = el.querySelector(".form-error");
      if (msg) { msg.hidden = false; msg.textContent = err.message; }
    }
  });
  const load = async () => {
    try {
      [room] = await Promise.all([api.getStorage(true), loadUsage()]);
      if (el.isConnected) el.innerHTML = cardHTML(room);
    } catch (e) {
      if (el.isConnected) renderErrorState(el, e, load);
    }
  };
  await load();
}
