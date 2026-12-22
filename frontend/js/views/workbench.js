// ===========================================================================
// workbench.js — 工作台 (logged-in home, plan §3.2). Cards: ① 下次送达 (live
// countdown to the earliest active job's next_run_at — or the setup CTA),
// ② 最新报告, ③ 数据收件箱 mini card, ④ 企业大脑 teaser (已记住 N 个指标 ·
// 覆盖 M 个周期, live from the B6 summary), plus the primary action 立即生成报告.
// The countdown timer is returned as the mount cleanup.
// ===========================================================================
import * as api from "../api.js";
import { state } from "../state.js";
import { esc, fmtNum, pageHead, skeleton, statusPillHTML } from "../components.js";
import { isAuthError, requestLogin } from "../errors.js";
import { openOnboarding } from "./onboarding.js";
import { cronLabel, isDigest, isPickup } from "./schedule.js";

function reportTitle(goalText) {
  const templates = (state.meta && state.meta.report_goal_templates) || [];
  const t = templates.find((x) => x.goal === goalText);
  return t ? t.label : "经营分析报告";
}

function fmtDateCN(iso) {
  const d = new Date(iso);
  if (!iso || isNaN(d)) return "";
  return `${d.getMonth() + 1}月${d.getDate()}日`;
}

function fmtCountdown(ms) {
  const s = Math.max(0, Math.floor(ms / 1000));
  const pad = (n) => String(n).padStart(2, "0");
  const d = Math.floor(s / 86400);
  const rest = `${pad(Math.floor((s % 86400) / 3600))}:${pad(Math.floor((s % 3600) / 60))}:${pad(s % 60)}`;
  return d > 0 ? `${d} 天 ${rest}` : rest;
}

const channelLabel = (c) => ({ email: "邮箱", wechat: "企业微信", service_account: "服务号" }[c] || c);

// Card titles render a tinted line-icon chip (Claude Design). The map keys are the
// emoji the call sites already pass, so the (icon,label) signature is unchanged.
const CARD_ICONS = {
  "⏰": `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"><circle cx="12" cy="13" r="8"/><path d="M12 9v4l2.5 2"/><path d="M5 3 2 6M19 3l3 3"/></svg>`,
  "📄": `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8z"/><path d="M14 3v5h5"/><path d="M9 13h6M9 17h4"/></svg>`,
  "📊": `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/></svg>`,
  "📂": `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M3 13h5l1.5 3h5L21 13"/><path d="M5 6h14l2 7v5a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-5z"/></svg>`,
  "🧠": `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><circle cx="6" cy="8" r="2.2"/><circle cx="18" cy="6" r="2.2"/><circle cx="16" cy="17" r="2.2"/><circle cx="8" cy="16" r="2.2"/><path d="M7.6 9.6l5.6 5.6M8 8.3 16 6.4M9.7 14.8 14.6 7"/></svg>`,
};
const cardTitle = (icon, label) =>
  `<h3 class="card-title"><span class="ct-ico" aria-hidden="true">${CARD_ICONS[icon] || icon}</span> ${label}</h3>`;

export function mount(el, ctx) {
  const name = (state.account && state.account.name) || "";
  el.innerHTML = `<div class="page">
    <div class="wb-hero">
      ${pageHead(`你好，${name}`, "你的 AI 经营分析团队，随时待命。")}
      <button type="button" class="run-btn" id="wbNew">立即生成报告</button>
    </div>
    <div class="card-grid">
      <div class="card" id="wbNext">${cardTitle("⏰", "下次送达")}${skeleton({ lines: 2 })}</div>
      <div class="card" id="wbLatest">${cardTitle("📄", "最新报告")}${skeleton({ lines: 2 })}</div>
      <div class="card" id="wbInbox">${cardTitle("📂", "数据收件箱")}${skeleton({ lines: 2 })}</div>
      <div class="card wb-brain-dark" id="wbBrain">
        ${cardTitle("🧠", "企业大脑")}
        <p class="muted">它记住你的公司：指标、口径、术语、偏好。每份报告都让它更聪明。</p>
        <div class="wb-card-cta"><button type="button" class="ghost-btn" id="wbBrainGo">打开企业大脑</button></div>
      </div>
    </div>
  </div>`;

  const $ = (id) => el.querySelector("#" + id);
  $("wbNew").addEventListener("click", () => ctx.navigate("/new"));
  $("wbBrainGo").addEventListener("click", () => ctx.navigate("/brain"));
  el.addEventListener("click", (e) => {
    const go = e.target.closest("[data-go]");
    if (go) ctx.navigate(go.dataset.go);
  });

  let timer = null;

  // Card-level failure (Phase 10 B1/B2): a failed fetch renders a compact
  // 重试 line INSIDE the card, never a misleading empty state.
  function cardFail(box, title, e, retry) {
    if (isAuthError(e)) requestLogin();
    box.innerHTML = `${title}
      <p class="muted">${isAuthError(e) ? "登录已过期，请重新登录。" : "暂时加载不出来，可能是网络波动。"}
        ${retry ? '<button type="button" class="link-btn wb-retry">重试</button>' : ""}</p>`;
    const btn = box.querySelector(".wb-retry");
    if (btn && retry) btn.addEventListener("click", retry);
  }

  // ---- ① 下次送达 — live countdown ------------------------------------------
  async function loadNextCard() {
    let jobs = [];
    try {
      jobs = (await api.getScheduledJobs()).jobs || [];
    } catch (e) {
      // B1 — a fetch failure is NOT "no schedule yet": show retry.
      const box = $("wbNext");
      if (box && box.isConnected) cardFail(box, cardTitle("⏰", "下次送达"), e, loadNextCard);
      return;
    }
    const box = $("wbNext");
    if (!box || !box.isConnected) return;

    // The next REPORT: the daily 今日晨报 is not one, and would always come first.
    const upcoming = jobs
      .filter((j) => !isDigest(j) && !isPickup(j) && j.active && j.next_run_at && !isNaN(new Date(j.next_run_at)))
      .sort((a, b) => new Date(a.next_run_at) - new Date(b.next_run_at))[0];

    if (upcoming) {
      const chans = (upcoming.delivery_channels || []).map(channelLabel).join(" + ") || "—";
      box.innerHTML = `${cardTitle("⏰", "下次送达")}
        <div class="wb-count-val" id="wbCount">--:--:--</div>
        <div class="wb-count-sub">${esc(cronLabel(upcoming.cron_expr))} → ${esc(chans)}</div>
        <div class="wb-links"><a href="/schedule" data-nav>管理定时与送达 →</a></div>`;
      const target = new Date(upcoming.next_run_at);
      const tick = () => {
        const n = el.querySelector("#wbCount");
        if (!n) { clearInterval(timer); timer = null; return; }
        const left = target - Date.now();
        n.textContent = left <= 0 ? "正在生成…" : fmtCountdown(left);
      };
      tick();
      timer = setInterval(tick, 1000);
    } else {
      box.innerHTML = `${cardTitle("⏰", "下次送达")}
        <p class="muted">还没有定时报告。两步设置「每周一 08:00」，之后报告自己到。</p>
        <div class="wb-card-cta"><button type="button" class="ghost-btn" data-go="/schedule">去开启每周自动送达</button></div>`;
    }
  }
  loadNextCard();

  // ---- ② 最新报告 -------------------------------------------------------------
  async function loadLatestCard() {
    let reports = [];
    try {
      reports = (await api.getReports()).reports || [];
    } catch (e) {
      const box = $("wbLatest");
      if (box && box.isConnected) cardFail(box, cardTitle("📄", "最新报告"), e, loadLatestCard);
      return;
    }
    const box = $("wbLatest");
    if (!box || !box.isConnected) return;
    const r = reports[0];
    if (!r) {
      box.innerHTML = `${cardTitle("📄", "最新报告")}
        <p class="muted">还没有报告。跟着新手引导走（可用示例数据），几分钟后第一份就出来了。</p>
        <div class="wb-card-cta"><button type="button" class="ghost-btn" id="wbOnboard">打开新手引导</button></div>`;
      const btn = box.querySelector("#wbOnboard");
      if (btn) btn.addEventListener("click", () => openOnboarding());
      return;
    }
    const links = [];
    if (r.has_content) links.push(`<a href="/reports/${esc(r.id)}" data-nav>查看 →</a>`);
    if (r.download_url) links.push(`<a href="${esc(r.download_url)}">下载 PDF</a>`);
    links.push(`<a href="/reports" data-nav>全部历史 →</a>`);
    box.innerHTML = `${cardTitle("📄", "最新报告")}
      <div class="wb-report-title">${esc(reportTitle(r.goal_text))}</div>
      <div class="wb-report-meta"><span>${esc(fmtDateCN(r.started_at))}</span>${statusPillHTML(r.status)}</div>
      <div class="wb-links">${links.join("")}</div>`;
  }
  loadLatestCard();

  // ---- ④ 企业大脑 teaser — live stats from the B6 summary ----------------------
  (async () => {
    let summary = null;
    try { summary = await api.getBrainSummary(); } catch (e) { /* keep static copy */ }
    const box = $("wbBrain");
    if (!box || !box.isConnected || !summary) return;
    const n = summary.kpi_count || 0;
    const m = summary.weeks_covered || 0;
    const line = n
      ? `已记住 <strong>${esc(fmtNum(n))}</strong> 个指标 · 覆盖 <strong>${esc(fmtNum(m))}</strong> 个周期 — 每份报告都让它更聪明。`
      : "它记住你的公司：指标、口径、术语、偏好。生成第一份报告，让它开始积累。";
    box.innerHTML = `${cardTitle("🧠", "企业大脑")}
      <p class="muted">${line}</p>
      <div class="wb-card-cta"><button type="button" class="ghost-btn" data-go="/brain">打开企业大脑</button></div>`;
  })();

  // ---- ③ 数据收件箱 mini card ---------------------------------------------------
  async function loadInboxCard() {
    let inbox = null;
    try {
      inbox = await api.getUploadsLatest();
    } catch (e) {
      const box = $("wbInbox");
      if (box && box.isConnected) cardFail(box, cardTitle("📂", "数据收件箱"), e, loadInboxCard);
      return;
    }
    const box = $("wbInbox");
    if (!box || !box.isConnected) return;
    const files = (inbox && inbox.files) || [];
    if (!files.length) {
      box.innerHTML = `${cardTitle("📂", "数据收件箱")}
        <p class="muted">收件箱是空的。把最近的经营数据放进来，下次报告（含定时任务）就会用上。</p>
        <div class="wb-card-cta"><button type="button" class="ghost-btn" data-go="/schedule">去添加数据</button></div>`;
      return;
    }
    const shown = files.slice(0, 4);
    box.innerHTML = `${cardTitle("📂", "数据收件箱")}
      <p class="muted" style="margin:4px 0 0;">下次报告将使用 ${files.length} 个文件：</p>
      <ul class="wb-files">${shown.map((f) => `<li>· ${esc(f.name)}</li>`).join("")}${files.length > shown.length ? `<li>…等 ${files.length} 个</li>` : ""}</ul>
      <div class="wb-links"><a href="/schedule" data-nav>管理数据收件箱 →</a></div>`;
  }
  loadInboxCard();

  return () => { if (timer) clearInterval(timer); };
}
