// ===========================================================================
// acquisition_traffic.js — 获客: the HTML of 流失诊断 (Amazon).
//
// Python compares each product with its own four weeks before and words the reason
// (GET /api/acquisition/traffic); this only lays it out. acquisition.js owns the listeners.
// ===========================================================================
import { esc } from "../components.js";
import { answers, day, money } from "./acquisition_ads.js";

const range = (p) => `${day(p.from)} 到 ${day(p.to)}`;
const num = (n) => (n == null ? "—" : Number(n).toLocaleString("zh-CN"));
const pct = (n) => (n == null ? "—" : `${n}%`);

// The seller enters the period, because Amazon's file may not carry it. Each button is one
// report still missing: it fills in the dates and opens the file picker.
function uploadHTML(t, products) {
  const first = t.wanted[0] || t.now;
  const buttons = t.wanted.map((p) => `<button type="button" class="${t.now ? "ghost-btn" : "run-btn"}"
      data-act="traffic-pick" data-from="${esc(p.from)}" data-to="${esc(p.to)}">上传 ${esc(range(p))} 的报告</button>`).join("");
  return `<div class="acq-tools">${buttons || `<span class="muted">报告已经是最新的。</span>`}
      <input type="file" accept=".xlsx,.csv" class="acq-traffic-file" multiple hidden></div>
    <div class="acq-msg" role="status"></div>
    <details class="acq-more"${t.now ? "" : " open"}><summary>怎么下载这份报告</summary>
      <ol class="acq-notes">
        <li>在 Amazon 卖家后台打开「业务报告」，选「按子商品」的「详情页面上的销售量与访问量」。</li>
        <li>日期选按钮上写的那一段，然后下载。两段日期要分开下载，各上传一次。</li>
        <li>文件里可能没有日期，所以请核对清楚：日期选错，对比就会出错。</li>
      </ol></details>
    <details class="acq-more"><summary>上传搜索查询报告，或其他日期</summary>
      <p class="muted">有品牌注册的卖家可以再上传「搜索查询绩效」报告（选 ASIN 视图，每个商品一份），就能分清买家是没看到、没点击，还是没购买。</p>
      <div class="acq-dates">
        <label class="acq-inline">从 <input type="date" class="field-input" id="acqFrom" value="${esc(first.from)}"></label>
        <label class="acq-inline">到 <input type="date" class="field-input" id="acqTo" value="${esc(first.to)}"></label>
        <label class="acq-inline">商品 <select class="field-input" id="acqAsin"><option value="">按文件里写的</option>
          ${products.map((p) => `<option value="${esc(p.product_id)}">${esc(p.name || p.product_id)}</option>`).join("")}</select></label>
        <button type="button" class="ghost-btn" data-act="traffic-pick">选择文件</button></div>
      ${t.reports.length ? `<ul class="acq-handled">${t.reports.map((r) => `<li><span>${esc(r.label)}</span>
        <span>${esc(range(r))}<span class="muted"> · ${esc(r.product_id || `${r.rows} 个商品`)}</span></span>
        <button type="button" class="link-btn acq-del" data-act="traffic-delete" data-kind="${esc(r.kind)}"
          data-from="${esc(r.from)}" data-to="${esc(r.to)}" data-product="${esc(r.product_id)}">删除</button></li>`).join("")}</ul>` : ""}
    </details>`;
}

// "4,000 → 3,900", or only the latest figure without an earlier report.
const change = (was, now, show) => (was == null ? show(now) : `${show(was)} → ${show(now)}`);

function searchesHTML(rows) {
  if (!rows.length) return "";
  return `<details class="acq-more acq-id"><summary>看是哪些搜索</summary>
      <ul class="acq-notes">${rows.map((r) => `<li><b>${esc(r.term)}</b> <span class="muted">曝光占比 ${esc(pct(r.impressions))}，点击占比 ${
    esc(pct(r.clicks))}，购买占比 ${esc(pct(r.orders))}</span></li>`).join("")}</ul></details>`;
}

function productRow(p) {
  const was = p.was || {};
  const act = !p.fix ? "" : p.answer
    ? `<span class="muted">${esc(p.answer.label)}</span>
       <button type="button" class="link-btn" data-act="undo" data-id="${esc(p.answer.id)}">撤销</button>` : answers(p);
  const figures = [
    `访客 ${change(was.sessions, p.now.sessions, num)}`,
    `转化率 ${change(was.conversion, p.now.conversion, pct)}`,
    p.now.buy_button == null ? "" : `购买按钮 ${pct(p.now.buy_button)}`,
  ].filter(Boolean).join(" · ");
  return `<tr><td><span class="pill ${p.fix ? "pill-error" : "pill-idle"}">${esc(p.label)}</span> <b>${esc(p.title)}</b>
        ${p.costs_stale ? `<span class="td-badge td-badge-stale">成本 ${esc(p.costs_age_days)} 天没更新</span>` : ""}
        <div class="muted acq-id">ASIN ${esc(p.product_id)} · ${esc(figures)}</div>
        <div class="acq-reason">${esc(p.why)}</div>
        ${p.how ? `<div class="acq-how">${esc(p.how)}${p.rewrite && !p.answer
          ? ` <button type="button" class="link-btn" data-act="rewrite" data-product="${esc(p.product_id)}">写新文案</button>` : ""}</div>` : ""}${searchesHTML(p.searches)}</td>
      <td class="num">${esc(change(was.units, p.now.units, num))}</td>
      <td class="num acq-wide">${p.fix ? esc(money(p.stake, p.currency)) : "—"}</td>
      <td class="acq-row-acts">${act}</td></tr>`;
}

const tableHTML = (rows) => `<div class="acq-scroll"><table class="acq-table">
    <thead><tr><th>商品</th><th class="num">销量</th><th class="num acq-wide">少赚约</th><th></th></tr></thead>
    <tbody>${rows.map(productRow).join("")}</tbody></table></div>`;

const named = (list) => list.map((p) => (p.title && p.title !== p.product_id ? `${p.title}（${p.product_id}）` : p.product_id));

export function trafficHTML(t, products) {
  const head = `<h2 class="acq-h">流失诊断</h2>
    <p class="muted">把每个商品最近四周和再之前四周比，找出卖得少的原因，以及最该先改的一件事。</p>
    ${uploadHTML(t, products)}`;
  if (!t.now) return `<section class="card">${head}</section>`;

  const fixes = t.products.filter((p) => p.fix);
  const rest = t.products.filter((p) => !p.fix);
  const scaled = t.was && t.was.days !== t.now.days ? `，之前的数字已折算成同样的天数` : "";
  const compared = t.was
    ? `对比 ${range(t.now)} 和 ${range(t.was)}${scaled}。`
    : `现在只有 ${range(t.now)} 的报告，还没法和之前比。请再上传上面按钮写的那一段。`;
  const notes = [
    `<li>${esc(compared)}${t.stale ? `<span class="acq-why">数据已经 ${esc(t.age_days)} 天没更新，请上传新的报告。</span>` : ""}</li>`,
    !t.has_searches && fixes.some((p) => p.verdict === "visits")
      && "<li>没有搜索查询报告时，只知道访客少了，分不清买家是没看到还是没点击。</li>",
    t.unlisted.length && `<li>报告里没有这些商品：${esc(named(t.unlisted.slice(0, 5)).join("、"))}${t.unlisted.length > 5
      ? ` 等 ${esc(t.unlisted.length)} 个` : ""}。请确认成本表里填的是子 ASIN。</li>`,
    t.others_count && `<li>报告里还有 ${esc(t.others_count)} 个商品不在成本表里，没有诊断。卖得最多的：${esc(
      t.others.slice(0, 3).map((o) => `${o.product_id}（${num(o.units)} 件）`).join("、"))}。<a href="/acquisition" data-nav>去添加</a></li>`,
  ].filter(Boolean).join("");
  return `<section class="card">${head}
      <ul class="acq-notes">${notes}</ul>
      ${fixes.length ? tableHTML(fixes) : t.was ? `<p class="acq-block">没有发现需要处理的商品。</p>` : ""}
      ${rest.length ? `<details class="acq-more"><summary>其他商品（${esc(rest.length)}）</summary>${tableHTML(rest)}</details>` : ""}
    </section>`;
}
