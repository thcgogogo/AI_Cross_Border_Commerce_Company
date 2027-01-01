// ===========================================================================
// workbench.js — 工作台, the first view of 经营报告 (workflow.js). Above the line: how long until the next
// report is delivered (a live countdown to the earliest active job's next_run_at), or that nothing is
// set up yet. Under it: 立即生成报告, then 最新报告, 数据收件箱 and 企业大脑 (已记住 N 个指标 · 覆盖
// M 个周期) as rows. The countdown timer is returned as the mount cleanup.
// ===========================================================================
import * as api from "../api.js";
import { state } from "../state.js";
import { esc, fmtNum, statusPillHTML } from "../components.js";
import { isAuthError, requestLogin } from "../errors.js";
import { cityOf } from "../market.js";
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

// A row: its name, what there is to say (HTML), and where it leads.
const lineHTML = (name, text, links) => `<span><b>${name}</b><small>${text}</small></span><span class="acts">${links}</span>`;

export function mount(el, ctx) {
  el.innerHTML = `<div class="acts">
      <button type="button" class="go" id="wbNew">立即生成报告</button>
      <a class="quiet" href="/schedule" data-nav id="wbPlan">管理定时与送达</a>
    </div>
    <section class="sec"><div class="rows two">
      <div id="wbLatest">${lineHTML("最新报告", "…", "")}</div>
      <div id="wbInbox">${lineHTML("数据收件箱", "…", "")}</div>
      <div id="wbBrain">${lineHTML("企业大脑", "它记住你的公司：指标、口径、术语、偏好。每份报告都让它更聪明。", `<a class="quiet s" href="/brain" data-nav>打开</a>`)}</div>
    </div></section>`;

  const $ = (id) => el.querySelector("#" + id);
  $("wbNew").addEventListener("click", () => ctx.navigate("/new"));

  let timer = null;

  // A failed fetch says so, with a 重试; it never looks like "nothing here yet".
  const failText = (e) => {
    if (isAuthError(e)) requestLogin();
    return isAuthError(e) ? "登录已过期，请重新登录。" : "暂时加载不出来，可能是网络波动。";
  };
  function rowFail(box, name, e, retry) {
    box.innerHTML = lineHTML(name, failText(e), '<button type="button" class="link-btn wb-retry">重试</button>');
    box.querySelector(".wb-retry").addEventListener("click", retry);
  }

  // ---- above the line: the next delivery — live countdown ---------------------
  async function loadNext() {
    let jobs = [];
    try {
      jobs = (await api.getScheduledJobs()).jobs || [];
    } catch (e) {
      if (!el.isConnected) return;
      ctx.head({ title: "不知道下一份报告什么时候到。", say: `${failText(e)} <button type="button" class="link-btn wb-retry">重试</button>` })
        .querySelector(".wb-retry").addEventListener("click", loadNext);
      return;
    }
    if (!el.isConnected) return;

    // The next REPORT: the daily 今日晨报 is not one, and would always come first.
    const upcoming = jobs
      .filter((j) => !isDigest(j) && !isPickup(j) && j.active && j.next_run_at && !isNaN(new Date(j.next_run_at)))
      .sort((a, b) => new Date(a.next_run_at) - new Date(b.next_run_at))[0];
    if (!upcoming) {
      ctx.head({ title: "还没有定时报告。", say: "两步设置「每周一 08:00」，之后报告自己到。" });
      $("wbPlan").textContent = "去开启每周自动送达";
      return;
    }
    const chans = (upcoming.delivery_channels || []).map(channelLabel).join(" + ");
    const target = new Date(upcoming.next_run_at);
    const left = () => (target - Date.now() <= 0 ? "正在生成…" : fmtCountdown(target - Date.now()));
    // The clock is that of Shanghai (scheduler.py), so the line touches China.
    const figure = ctx.head({ title: "离下一份报告还有", figure: left(), city: cityOf("CN"),
      say: esc([cronLabel(upcoming.cron_expr), chans && `送到${chans}`].filter(Boolean).join("，")) }).querySelector(".big");
    clearInterval(timer);
    timer = setInterval(() => {
      if (!figure.isConnected) { clearInterval(timer); timer = null; return; }
      figure.textContent = left();
    }, 1000);
  }
  loadNext();

  // ---- 最新报告 -------------------------------------------------------------
  async function loadLatest() {
    let reports = [];
    try {
      reports = (await api.getReports()).reports || [];
    } catch (e) {
      if (el.isConnected) rowFail($("wbLatest"), "最新报告", e, loadLatest);
      return;
    }
    if (!el.isConnected) return;
    const box = $("wbLatest"), r = reports[0];
    if (!r) {
      box.innerHTML = lineHTML("最新报告", "还没有报告。跟着新手引导走（可用示例数据），几分钟后第一份就出来了。",
        '<button type="button" class="quiet s" id="wbOnboard">打开新手引导</button>');
      $("wbOnboard").addEventListener("click", () => openOnboarding());
      return;
    }
    box.innerHTML = lineHTML("最新报告", `${esc(reportTitle(r.goal_text))}，${esc(fmtDateCN(r.started_at))} ${statusPillHTML(r.status)}`,
      `${r.has_content ? `<a class="quiet s" href="/reports/${esc(r.id)}" data-nav>查看</a>` : ""}${
        r.download_url ? `<a class="quiet s" href="${esc(r.download_url)}">下载 PDF</a>` : ""}`);
  }
  loadLatest();

  // ---- 企业大脑 — live stats from the summary ----------------------
  (async () => {
    let summary = null;
    try { summary = await api.getBrainSummary(); } catch (e) { /* keep static copy */ }
    if (!el.isConnected || !summary) return;
    const n = summary.kpi_count || 0;
    $("wbBrain").querySelector("small").innerHTML = n
      ? `已记住 ${esc(fmtNum(n))} 个指标，覆盖 ${esc(fmtNum(summary.weeks_covered || 0))} 个周期。每份报告都让它更聪明。`
      : "它记住你的公司：指标、口径、术语、偏好。生成第一份报告，让它开始积累。";
  })();

  // ---- 数据收件箱 ---------------------------------------------------
  async function loadInbox() {
    let inbox = null;
    try {
      inbox = await api.getUploadsLatest();
    } catch (e) {
      if (el.isConnected) rowFail($("wbInbox"), "数据收件箱", e, loadInbox);
      return;
    }
    if (!el.isConnected) return;
    const files = (inbox && inbox.files) || [], shown = files.slice(0, 4);
    $("wbInbox").innerHTML = files.length
      ? lineHTML("数据收件箱", `下次报告将使用 ${files.length} 个文件：${shown.map((f) => esc(f.name)).join("、")}${files.length > shown.length ? "…" : ""}`,
        `<a class="quiet s" href="/schedule" data-nav>管理</a>`)
      : lineHTML("数据收件箱", "收件箱是空的。把最近的经营数据放进来，下次报告（含定时任务）就会用上。",
        `<a class="quiet s" href="/schedule" data-nav>去添加数据</a>`);
  }
  loadInbox();

  return () => { if (timer) clearInterval(timer); };
}
