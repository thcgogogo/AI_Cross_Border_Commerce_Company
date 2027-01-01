// ===========================================================================
// reports.js — 历史报告. Every run grouped by month: its type (周报/月报/自定义/历史导入), its state,
// the web report (/reports/<id>) and the PDF. Rows without web content (has_content false) are not
// links — PDF-only or plain. The empty state sells the Monday-morning schedule.
// ===========================================================================
import * as api from "../api.js";
import { state } from "../state.js";
import { act, esc, skeleton } from "../components.js";
import { renderErrorState } from "../errors.js";

function typeOf(r) {
  const templates = (state.meta && state.meta.report_goal_templates) || [];
  const t = templates.find((x) => x.goal === r.goal_text);
  if (t) return t.code === "monthly" ? "月报" : "周报";
  return r.has_content ? "自定义" : "历史导入";
}
const STATES = { succeeded: ["已完成", "off"], running: ["生成中", "on"], failed: ["生成失败", "bad"], stopped_budget: ["已中止", "off"] };

function monthKey(iso) {
  const d = new Date(iso);
  if (isNaN(d)) return "更早";
  return `${d.getFullYear()}年${d.getMonth() + 1}月`;
}

function dayLabel(iso) {
  const d = new Date(iso);
  if (isNaN(d)) return "—";
  return `${d.getMonth() + 1}月${d.getDate()}日`;
}

function rowHTML(r) {
  const type = typeOf(r), viewable = !!r.has_content;
  const title = type === "历史导入" ? "历史数据导入" : `经营${type === "自定义" ? "分析报告" : type}`;
  return `<div class="rep-row${viewable ? " viewable" : ""}"${viewable ? ` data-id="${esc(r.id)}" role="link" tabindex="0"` : ""}>
      ${act(...(STATES[r.status] || ["待开始", "off"]))}
      <span><b>${esc(title)}</b><small>${esc(dayLabel(r.started_at))} · ${esc(type)}</small></span>
      <span class="acts">${viewable ? `<a href="/reports/${esc(r.id)}" data-nav class="quiet s">查看</a>` : `<span class="muted">仅 PDF</span>`}${
    r.download_url ? `<a href="${esc(r.download_url)}" class="quiet s">PDF</a>` : ""}</span>
    </div>`;
}

export async function mount(el, ctx) {
  el.innerHTML = `<section class="sec" id="repList">${skeleton({ lines: 4 })}</section>`;
  const list = el.querySelector("#repList");

  let reports = [];
  try {
    reports = (await api.getReports()).reports || [];
  } catch (e) {
    // Error catalogue (B2): 401 → login modal, offline → 重试, else error+重试
    // — a raw "请先登录" paragraph stranded the user here before.
    ctx.head({ title: "历史报告暂时打不开。" });
    renderErrorState(list, e, () => mount(el, ctx));
    return;
  }
  if (!list.isConnected) return;

  if (!reports.length) {
    ctx.head({ title: "还没有报告。" });
    list.innerHTML = `<div class="empty">
        <p class="empty-lead">生成第一份报告，然后开启定时任务。每周一早上 8 点，经营周报会自动送到企业微信和邮箱，你什么都不用做。</p>
        <button type="button" class="go" id="repNew">立即生成第一份报告</button>
      </div>`;
    list.querySelector("#repNew").addEventListener("click", () => ctx.navigate("/new"));
    return;
  }

  ctx.head({ title: `一共 ${reports.length} 份报告，最近一份是 ${dayLabel(reports[0].started_at)}的。` });

  // Group by month, newest first (the API already returns newest-first rows).
  const groups = [];
  const byMonth = {};
  for (const r of reports) {
    const k = monthKey(r.started_at);
    if (!byMonth[k]) { byMonth[k] = []; groups.push(k); }
    byMonth[k].push(r);
  }

  list.innerHTML = groups.map((k) => `<h3>${esc(k)}</h3><div class="rows">${byMonth[k].map(rowHTML).join("")}</div>`).join("");

  // Whole-row click/keyboard → the web report (links inside keep their own behavior).
  list.addEventListener("click", (e) => {
    if (e.target.closest("a")) return;
    const row = e.target.closest(".rep-row.viewable");
    if (row) ctx.navigate(`/reports/${row.dataset.id}`);
  });
  list.addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    const row = e.target.closest(".rep-row.viewable");
    if (row) ctx.navigate(`/reports/${row.dataset.id}`);
  });
}
