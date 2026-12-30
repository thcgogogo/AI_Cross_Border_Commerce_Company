// ===========================================================================
// market_intel.js — 跨境市场情报日报 (daily cross-border market-intelligence report), 市场情报 in the menu.
//
//   • /markets            what the latest report found; 立即生成今日日报; the earlier reports; the
//                         关注列表 with its inline editor. Every morning at 08:00 the report
//                         auto-delivers (pause it in 送达设置); «立即生成» renders it on demand.
//   • /markets/settings   where it is delivered to.
//   • /markets/<runId>    the report: the 8-section structure (抬头 / 今日要点 / 截止日期 /
//                         政策合规 / 成本利润 / 需求机会 / 竞争态势 / 数据来源) with a section
//                         jump-nav, 【N】 anchors, the two tables, and a branded-PDF download.
//
// Every item is the deterministic engine's, already recency-gated server-side. Customer-safe
// /api/market-intel/* endpoints only (no ¥/model/token).
// ===========================================================================
import * as api from "../api.js";
import { tellOwnerHTML } from "../errors.js";
import { figuresHTML, headHTML, historyHTML, stateHTML, wireAnchors } from "../finance.js";
import { cityOf } from "../market.js";
import { loadUsage } from "../state.js";
import { esc, glide, renderMarkdown, skeleton } from "../components.js";
import { pollJobStatus } from "../poll.js";

const BASE = "/markets";
const LIST_FIELDS = [
  ["platforms", "销售平台", "例如 amazon, temu, tiktok"],
  ["markets", "目标市场 / 国家", "例如 US, DE, UK"],
  ["competitors", "竞品 / 品牌（可选）", "例如 Anker, 某品牌"],
  ["keywords", "关键词（可选）", "例如 air fryer, 智能家居"],
];
// The 8 report sections (picture-1 structure) — shown in 情报范围 + the result jump-nav.
const SECTIONS = ["抬头", "今日要点", "截止日期 / 时间敏感", "政策与合规",
  "成本与利润", "需求与机会", "竞争态势", "数据来源与核验"];

// ---------------------------------------------------------------------------
export async function mount(el, ctx) {
  if (ctx.params && ctx.params.settings) return mountSettings(el, ctx);
  if (ctx.params && ctx.params.runId) return mountResult(el, ctx, ctx.params.runId);
  return mountDashboard(el, ctx);
}

// ---- the page ----------------------------------------------------------------
const quietDay = (r) => (r.highlight_count || 0) === 0 && (r.kept_count || 0) === 0;
function titleOf(r) {
  if (quietDay(r)) return "今日无重大情报。";
  return `${r.highlight_count || 0} 条要点${r.deadline_count ? `，${r.deadline_count} 个截止事项` : ""}。`;
}

async function mountDashboard(el, ctx) {
  el.innerHTML = `<div class="page" data-camera="answer">${skeleton({ title: true, lines: 4 })}</div>`;
  const $ = (id) => el.querySelector("#" + id);
  let pollTimer = null;
  let watchlist = null;

  const [wlRes, histRes] = await Promise.allSettled([
    api.getMarketIntelWatchlist(), api.getMarketIntelHistory(),
  ]);
  watchlist = (wlRes.value && wlRes.value.watchlist) || {};
  const miOff = !!(wlRes.value && wlRes.value.enabled === false);
  if (miOff && wlRes.value.seller) await loadUsage();      // for the way to tell the owner
  const history = (histRes.value && histRes.value.reports) || [];
  const hasWatch = () => (watchlist.platforms || []).length > 0;      // asked again after a save
  const latest = history[0];

  el.innerHTML = `<div class="page fin" data-camera="answer" data-city="${latest ? cityOf((watchlist.markets || [])[0]) : ""}">
    <header>${latest ? headHTML({ title: titleOf(latest), say: esc(latest.period_label || "") })
    : `<h1>每天早上，知道市场上变了什么。</h1>`}</header>
    <div class="stage" data-stage></div>
    <div class="cover">
      <div class="acts">
        <button type="button" class="go" id="miGen">立即生成今日日报</button>
        ${latest ? `<a class="quiet" href="${BASE}/${esc(latest.run_id)}" data-nav>查看日报</a>` : ""}
      </div>
      <p class="form-error" id="miGenErr" role="alert" hidden></p>
      <div id="miNext" class="mi-next"></div>
      <div id="miProgress" class="sec fin-progress" hidden>
        <h2><span class="spinner" aria-hidden="true"></span>跨境市场情报日报生成中…</h2>
        <div id="miFeed" class="recon-feed" aria-live="polite"></div>
      </div>
      <section class="sec"><h2>关注列表</h2><div id="miWatch"></div>
        <div id="miEditor" class="fin-form" hidden></div></section>
      <section class="sec"><h2>日报</h2><div id="miLatest"></div>
        <p class="sample">每份日报覆盖 8 个板块，每条情报都可溯源：${SECTIONS.map(esc).join("、")}。</p></section>
    </div>
  </div>`;

  // ---- 下次送达 ----------------------------------------------------------
  $("miNext").innerHTML = miOff
    ? `<p class="muted">市场情报未开启，不会自动采集或送达。</p>
       <p class="muted">${wlRes.value.seller ? `市场情报要由站点所有者来开启。${tellOwnerHTML("mi_disabled")}`
    : `在服务器的 .env 中设置 <code>MI_ENABLED=1</code> 和
         <code>MI_SEARCH_API_KEY</code>（博查搜索），重启后每天早上 08:00 自动生成。`}</p>`
    : `<p class="muted">每天早上 08:00 自动送到企业微信 / 邮箱。<a href="/markets/settings" data-nav>管理送达渠道</a></p>`;

  // ---- 日报 ----------------------------------------------------------
  function noReportYet() {
    if (latest) return;
    $("miLatest").innerHTML = `<p class="muted">${hasWatch() ? "今天还没有日报。点「立即生成今日日报」马上看一份。" : "先设置关注列表，之后每天自动生成。"}</p>`;
  }
  noReportYet();
  if (latest) {
    $("miLatest").innerHTML = historyHTML(history.map((r) => ({ href: `${BASE}/${r.run_id}`, name: r.period_label || `日报 #${r.run_id}`,
      why: quietDay(r) ? "无重大情报" : "", value: String(r.highlight_count || 0), unit: "要点" })));
  }

  // ---- 关注列表 ----------------------------------------------------------
  function watchSummary() {
    const facts = [["平台", watchlist.platforms], ["市场", watchlist.markets], ["类目", watchlist.category && [watchlist.category]],
      ["竞品", watchlist.competitors], ["关键词", watchlist.keywords]].filter(([, vals]) => vals && vals.length);
    $("miWatch").innerHTML = `${hasWatch() ? `<dl class="facts">${facts.map(([label, vals]) =>
      `<div><dt>${label}</dt><dd>${esc(vals.join("、"))}</dd></div>`).join("")}</dl>` : `<p class="muted">还没有设置关注的平台、市场与类目。</p>`}
      <div class="acts"><button type="button" class="quiet" id="miEditBtn">${hasWatch() ? "编辑关注列表" : "设置关注列表"}</button></div>`;
    const b = $("miEditBtn");
    if (b) b.addEventListener("click", () => toggleEditor(true));
  }
  watchSummary();

  // ---- inline 关注列表 editor ----------------------------------------------
  function renderEditor() {
    const val = (k) => esc((Array.isArray(watchlist[k]) ? watchlist[k].join(", ") : (watchlist[k] || "")));
    const fields = LIST_FIELDS.map(([k, label, ph]) => `
      <label class="field">
        <span class="field-label">${esc(label)}</span>
        <input id="mi_${k}" class="field-input" type="text" value="${val(k)}" placeholder="${esc(ph)}">
      </label>`).join("");
    $("miEditor").innerHTML = `<p class="sample">日报的每个板块都会按这里的设置过滤。</p>
      ${fields}
      <label class="field">
        <span class="field-label">主营类目</span>
        <input id="mi_category" class="field-input" type="text" value="${esc(watchlist.category || "")}" placeholder="例如 家居、3C、服饰">
      </label>
      <div class="acts">
        <button type="button" id="miSave" class="quiet">保存</button>
        <button type="button" id="miCancel" class="link-btn">收起</button>
      </div>
      <p class="form-error" id="miErr" role="alert" hidden></p>
      <p class="muted" id="miMsg" role="status" hidden></p>`;
    $("miSave").addEventListener("click", saveWatchlist);
    $("miCancel").addEventListener("click", () => toggleEditor(false));
  }
  let seen = false;                      // the first look at the page starts at its top
  function toggleEditor(open) {
    $("miEditor").hidden = !open;
    if (open) { renderEditor(); if (seen) $("miEditor").scrollIntoView({ behavior: glide(), block: "center" }); }
  }
  const collect = () => {
    const body = { category: ($("mi_category").value || "").trim() };
    for (const [k] of LIST_FIELDS) {
      body[k] = ($("mi_" + k).value || "").split(",").map((s) => s.trim()).filter(Boolean);
    }
    return body;
  };
  async function saveWatchlist() {
    $("miErr").hidden = true; $("miMsg").hidden = true;
    const btn = $("miSave"); btn.disabled = true; btn.textContent = "保存中…";
    try {
      const res = await api.saveMarketIntelWatchlist(collect());
      watchlist = res.watchlist || collect();
      $("miMsg").hidden = false; $("miMsg").textContent = "关注列表已保存。";
      watchSummary();
      noReportYet();
    } catch (ex) { $("miErr").hidden = false; $("miErr").textContent = ex.message; }
    btn.disabled = false; btn.textContent = "保存";
  }
  if (!hasWatch()) toggleEditor(true);   // first-time setup: open the editor right away
  seen = true;

  // ---- 立即生成 -------------------------------------------------------------
  $("miGen").addEventListener("click", async () => {
    if (!hasWatch()) { toggleEditor(true); return; }
    $("miGenErr").hidden = true;
    const btn = $("miGen"); btn.disabled = true; btn.textContent = "生成中…";
    try {
      const res = await api.startMarketIntel();
      $("miProgress").hidden = false;
      pollTimer = pollJobStatus(res.job_id, $("miFeed"), async (ok) => {
        if (!ok) { btn.disabled = false; btn.textContent = "重新生成"; return; }
        let runId = res.run_id;
        if (!runId) {
          // Run succeeded but the run-row id wasn't returned (e.g. a transient
          // company-brain hiccup). The report still exists — recover its id from history.
          try {
            const h = await api.getMarketIntelHistory();
            runId = ((h.reports || [])[0] || {}).run_id || null;
          } catch (_) { /* handled just below */ }
        }
        if (runId) { ctx.navigate(`${BASE}/${runId}`); return; }
        // Couldn't recover an id, but the run DID succeed — surface that instead of a
        // misleading "重新生成" retry button on a report that actually exists.
        $("miProgress").insertAdjacentHTML("beforeend",
          `<p class="muted">今日日报已生成，刷新这一页就能看到。</p>`);
        btn.disabled = false; btn.textContent = "立即生成今日日报";
      }, { errorText: "生成失败。" });
    } catch (ex) {
      btn.disabled = false; btn.textContent = "立即生成今日日报";
      const code = ex.status;
      const msg = (ex.data && ex.data.error) || ex.message;
      if (code === 400) { toggleEditor(true); }      // no watchlist
      else { $("miGenErr").hidden = false; $("miGenErr").textContent = msg; }
    }
  });

  return () => { if (pollTimer) clearInterval(pollTimer); };
}

// ---- 送达设置 (market-intel's OWN delivery subpage; cadence is fixed daily 08:00) --------
async function mountSettings(el, ctx) {
  el.innerHTML = `<div class="page" data-camera="soon">${skeleton({ title: true, lines: 5 })}</div>`;

  let d = {};
  try { d = (await api.getMarketIntelDelivery()).delivery || {}; } catch (e) { /* defaults */ }

  const channels = d.channels || ["email"];

  el.innerHTML = `<div class="page fin" data-camera="soon">
    <header>${headHTML({ back: [BASE, "市场情报"], title: "日报每天早上 08:00 送到哪里？" })}</header>
    <div class="stage flat" data-stage></div>
    <form class="sec fin-form cover" id="dForm">
      <label class="mi-check-row"><input type="checkbox" id="dEmail" ${channels.includes("email") ? "checked" : ""}>邮箱 <span class="muted">${esc(d.email || "")}</span></label>
      <label class="mi-check-row"><input type="checkbox" id="dWechat" ${channels.includes("wechat") ? "checked" : ""}>企业微信群机器人</label>
      <label class="field fin-one">
        <span class="field-label">企业微信 Webhook（群机器人地址）</span>
        <input id="dHook" class="field-input" type="text" value="${esc(d.wechat_webhook || "")}"
               placeholder="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=…">
      </label>
      <div class="acts">
        <button type="button" id="dTestEmail" class="quiet s">测试邮箱</button>
        <button type="button" id="dTestWechat" class="quiet s">测试企业微信</button>
      </div>
      <label class="mi-check-row"><input type="checkbox" id="dPaused" ${d.paused ? "checked" : ""}>暂停每日推送</label>
      <p class="sample">勾选后不再自动生成与送达，随时可恢复。</p>
      <div class="acts"><button type="submit" id="dSave" class="go">保存</button></div>
      <p class="form-error" id="dErr" role="alert" hidden></p>
      <p class="muted" id="dMsg" role="status" hidden></p>
    </form>
  </div>`;

  const $ = (id) => el.querySelector("#" + id);
  const collect = () => {
    const chans = [];
    if ($("dEmail").checked) chans.push("email");
    if ($("dWechat").checked) chans.push("wechat");
    return { channels: chans, wechat_webhook: ($("dHook").value || "").trim(), paused: $("dPaused").checked };
  };
  $("dForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("dErr").hidden = true; $("dMsg").hidden = true;
    const btn = $("dSave"); btn.disabled = true; btn.textContent = "保存中…";
    try {
      await api.saveMarketIntelDelivery(collect());
      $("dMsg").hidden = false; $("dMsg").textContent = "送达设置已保存。";
    } catch (ex) {
      $("dErr").hidden = false; $("dErr").textContent = (ex.data && ex.data.error) || ex.message;
    }
    btn.disabled = false; btn.textContent = "保存";
  });
  const test = async (channel, btnId) => {
    const b = $(btnId); const label = b.textContent; b.disabled = true; b.textContent = "发送中…";
    try { const r = await api.deliveryTest(channel); b.textContent = r.ok ? "已发送" : "失败，请先保存"; }
    catch (ex) { b.textContent = "失败"; }
    setTimeout(() => { b.disabled = false; b.textContent = label; }, 2500);
  };
  $("dTestEmail").addEventListener("click", () => test("email", "dTestEmail"));
  $("dTestWechat").addEventListener("click", () => test("wechat", "dTestWechat"));
}

// ---- result view (the 8-section report) -----------------------------------
async function mountResult(el, ctx, runId) {
  el.innerHTML = `<div class="page" data-camera="answer">${skeleton({ title: true, lines: 6 })}</div>`;
  const back = [BASE, "市场情报"];

  let r;
  try { r = await api.getMarketIntelResult(runId); } catch (e) {
    el.innerHTML = `<div class="page" data-camera="soon">
        ${headHTML({ back, title: `日报 #${runId} 打不开。`, say: esc((e.data && e.data.error) || e.message) })}
        <div class="stage" data-stage></div></div>`;
    return;
  }
  let markets = [];
  try { markets = ((await api.getMarketIntelWatchlist()).watchlist || {}).markets || []; } catch (e) { /* the line floats */ }

  const text = r.final_report || "";
  const nav = SECTIONS.filter((s) => text.split("\n").some((line) => /^#{1,2}\s/.test(line) && line.replace(/^#+\s*/, "").trim() === s));
  el.innerHTML = `<div class="page fin" data-camera="answer" data-city="${cityOf(markets[0])}">
    <header>${headHTML({ back, title: titleOf(r), say: stateHTML([r.period_label], r.status) })}</header>
    <div class="stage" data-stage></div>
    <div class="cover">
      ${figuresHTML([["今日要点", String(r.highlight_count ?? "—")], ["截止事项", String(r.deadline_count ?? "—")]])}
      ${quietDay(r) ? `<p class="why mi-quiet">系统已按发布日期核验，今日你的关注范围内没有新的市场情报。明早 8 点会继续为你盯。</p>` : ""}
      ${r.download_url ? `<div class="acts"><a class="go" href="${esc(r.download_url)}">下载 PDF</a></div>` : ""}
      ${nav.length > 1 ? `<nav class="choices" id="miNav" aria-label="日报目录">${nav.map((s) => `<button type="button" data-sec="${esc(s)}">${esc(s)}</button>`).join("")}</nav>` : ""}
      <div class="prose" id="miBody">${text ? renderMarkdown(text, { anchors: true })
    : `<p class="muted">报告正文尚未生成。</p>`}</div>
    </div>
  </div>`;
  wireAnchors(el);

  // Jump-nav: scroll to the section whose <h1/h2> text matches.
  const jump = el.querySelector("#miNav");
  if (jump) jump.addEventListener("click", (e) => {
    const chip = e.target.closest("[data-sec]");
    if (!chip) return;
    const head = [...el.querySelectorAll("#miBody h1, #miBody h2")]
      .find((h) => h.textContent.trim() === chip.dataset.sec);
    if (head) head.scrollIntoView({ behavior: glide(), block: "start" });
  });
}
