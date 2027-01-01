// ===========================================================================
// components.js — shared HTML builders + formatters (ported from app.js).
// Pure functions returning HTML strings; views wire their own listeners.
// ===========================================================================
import { state } from "./state.js";

// "smooth" unless the seller asked their computer for less motion
export const glide = () => (window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth");

// ---- escapes / formatters ---------------------------------------------------
export function esc(s) {
  return String(s == null ? "" : s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function fmtBytes(n) {
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return (n / 1024).toFixed(0) + " KB";
  return (n / 1024 / 1024).toFixed(1) + " MB";
}

export function fmtNum(n) {
  n = Number(n || 0);
  if (n >= 1_000_000) return (n / 1_000_000).toFixed(n % 1_000_000 === 0 ? 0 : 1) + "M";
  if (n >= 1_000) return (n / 1_000).toFixed(n % 1_000 === 0 ? 0 : 1) + "K";
  return String(n);
}

export function fmtTime(iso) {
  try {
    return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  } catch (e) {
    return "";
  }
}

// ¥ formatter — the symbol comes from /api/meta (falls back to "¥").
export function cny(n, dp = 2) {
  if (n == null || isNaN(n)) return "—";
  const sym = (state.meta && state.meta.currency_symbol) || "¥";
  return `${sym}${Number(n).toLocaleString(undefined, { minimumFractionDigits: dp, maximumFractionDigits: dp })}`;
}

// ---- tiny, SAFE markdown renderer (escape first, then format) ----------------
// Phase 4 additions, still escape-first: GFM tables (reports carry them — the
// wrap div lets them scroll horizontally on a phone), safe [text](url) links,
// and — opt-in via `opts.anchors` — the report's 【N】 source anchors rendered
// as tappable chips wired by the report view.
export function renderMarkdown(md, opts = {}) {
  const lines = esc(md).split("\n");
  let html = "";
  let listType = null;
  let tableRows = null;
  const closeList = () => {
    if (listType) { html += `</${listType}>`; listType = null; }
  };
  const flushTable = () => {
    if (tableRows) { html += tableHTML(tableRows, opts); tableRows = null; }
  };
  for (const raw of lines) {
    const line = raw.trimEnd();
    if (/^\s*\|.*\|\s*$/.test(line)) {
      closeList();
      (tableRows = tableRows || []).push(line.trim());
      continue;
    }
    flushTable();
    if (/^\s*&gt;\s?/.test(line)) {                     // "> …" (escaped above)
      closeList();
      html += `<blockquote>${inline(line.replace(/^\s*&gt;\s?/, ""), opts)}</blockquote>`;
    } else if (/^\s*#{1,6}\s+/.test(line)) {
      closeList();
      const level = line.match(/^\s*(#{1,6})/)[1].length;
      html += `<h${level}>${inline(line.replace(/^\s*#{1,6}\s+/, ""), opts)}</h${level}>`;
    } else if (/^\s*[-*]\s+/.test(line)) {
      if (listType !== "ul") { closeList(); html += "<ul>"; listType = "ul"; }
      html += `<li>${inline(line.replace(/^\s*[-*]\s+/, ""), opts)}</li>`;
    } else if (/^\s*\d+\.\s+/.test(line)) {
      if (listType !== "ol") { closeList(); html += "<ol>"; listType = "ol"; }
      html += `<li>${inline(line.replace(/^\s*\d+\.\s+/, ""), opts)}</li>`;
    } else if (line.trim() === "") {
      closeList();
    } else {
      closeList();
      html += `<p>${inline(line, opts)}</p>`;
    }
  }
  closeList();
  flushTable();
  return html;
}

// "| a | b |" → ["a", "b"] (cells keep their inline markdown for inline()).
function splitTableRow(row) {
  return row.replace(/^\|/, "").replace(/\|\s*$/, "").split("|").map((c) => c.trim());
}

const isSeparatorRow = (cells) =>
  cells.length > 0 && cells.every((c) => /^:?-{2,}:?$/.test(c));

function tableHTML(rows, opts) {
  const parsed = rows.map(splitTableRow);
  let header = null;
  let body = parsed;
  if (parsed.length >= 2 && isSeparatorRow(parsed[1])) {
    header = parsed[0];
    body = parsed.slice(2).filter((r) => !isSeparatorRow(r));
  }
  const cells = (tag, r) => r.map((c) => `<${tag}>${inline(c, opts)}</${tag}>`).join("");
  let html = '<div class="md-table-wrap"><table class="md-table">';
  if (header) html += `<thead><tr>${cells("th", header)}</tr></thead>`;
  html += `<tbody>${body.map((r) => `<tr>${cells("td", r)}</tr>`).join("")}</tbody>`;
  return html + "</table></div>";
}

function inline(s, opts = {}) {
  s = s
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/`([^`]+?)`/g, "<code>$1</code>")
    .replace(/(^|[^*])\*([^*]+?)\*(?!\*)/g, "$1<em>$2</em>")
    // Links: the text/href are already HTML-escaped (escape-first); only
    // http(s)/mailto/relative/in-page destinations become real links.
    .replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (m, text, href) => {
      if (!/^(https?:\/\/|mailto:|\/|#)/i.test(href)) return m;
      return `<a href="${href}" target="_blank" rel="noopener noreferrer">${text}</a>`;
    });
  if (opts.anchors) {
    s = s.replace(/【\s*(\d+)\s*】/g,
      '<button type="button" class="anchor-chip" data-anchor="$1">【$1】</button>');
  }
  return s;
}

// ---- status pill (Chinese-first) ---------------------------------------------
// Covers both live job snapshots (starting/waiting/running/done/error) and the DB run
// statuses the 历史报告 rows carry (running/succeeded/failed; stopped_budget only
// on runs from older versions, which had a spend budget).
export function statusPillHTML(status) {
  const map = {
    starting: ["启动中…", "pill-running"],
    waiting: ["排队中…", "pill-running"],
    running: ["生成中…", "pill-running"],
    done: ["已完成", "pill-done"],
    error: ["出错", "pill-error"],
    succeeded: ["已完成", "pill-done"],
    failed: ["生成失败", "pill-error"],
    stopped_budget: ["已中止", "pill-idle"],
  };
  const [label, cls] = map[status] || ["待开始", "pill-idle"];
  return `<span class="pill ${cls}">${label}</span>`;
}

// ---- live feed row -------------------------------------------------------------
// Customer-facing display name for a feed event's author: the Chinese role name
// (name_cn from config) when the org chart is loaded, else the raw name.
export function whoName(id) {
  if (id === "system") return "系统";
  const a = state.agents.find((x) => x.id === id);
  if (!a) return id;
  return a.name_cn || `${a.name} · ${a.title}`;
}

export function feedRowHTML(a) {
  return `<li class="feed-item ${esc(a.type || "info")}">
      <span class="feed-badge"></span>
      <div>
        <span class="feed-who">${esc(whoName(a.agent))}</span>
        <div class="feed-msg">${esc(a.message)}</div>
      </div>
      <span class="feed-time">${fmtTime(a.ts)}</span>
    </li>`;
}

// ---- the pieces of the design --------------------------------------------------
// A title that breaks after its commas, so that no line is left with one word.
export const phrases = (text) => (String(text == null ? "" : text).match(/[^，]+，?/g) || [])
  .map((part) => `<span>${esc(part)}</span>`).join("");

// A verdict in one word with its dot. Gold: something to do, or earning. A coral ring: losing money. A dim
// ring: nothing to do, or not known yet. The word is always there, so nobody needs the colour.
const LOSING = new Set(["停投", "降价", "查退款", "暂停", "降佣金", "访客减少", "转化下降", "没曝光", "没点击", "没购买", "丢了购买按钮", "缺货", "亏钱",
  "利润不够", "赚不到", "先别卖", "太挤", "需求在降", "突然爆发", "到货时已过季", "停", "有问题", "未到账", "逾期"]);
const RESTING = new Set(["观察", "数据不足", "没有下降", "没有明显变化", "还不知道", "看不出来", "没有要处理的", "没有记录", "已上线", "已做", "不做", "稍后",
  "等待中", "先不看", "没有数据"]);
export function act(word, look) {
  const how = look || (LOSING.has(word) ? "bad" : RESTING.has(word) ? "off" : "");
  return `<span class="act${how ? ` ${how}` : ""}${String(word).length > 4 ? " long" : ""}">${esc(word)}</span>`;
}

// One row: what to do | what and why | the figure. With `more` (HTML) it opens; `open` shows it opened.
// `name` and `why` are text, `act` is HTML (act(…)) and may be left out in a list of `.rows.two`. `unit` is
// a word under the figure that says what it is; `mark` is HTML behind the name.
export function rowHTML({ act: verdict = "", name, mark = "", why = "", value = "", unit = "", more = "", open = false, attrs = "" }) {
  const head = `${verdict}<span><b>${esc(name)}</b>${mark ? ` ${mark}` : ""}${why ? `<small>${esc(why)}</small>` : ""}</span><span class="v">${
    esc(value)}${unit ? `<small>${esc(unit)}</small>` : ""}</span>`;
  return more ? `<details${open ? " open" : ""}${attrs}><summary>${head}</summary><div class="more">${more}</div></details>` : `<div${attrs}>${head}</div>`;
}

// Figures side by side, each under its name. `pairs`: [[label, text or HTML of the figure], …]
export const factsHTML = (pairs) => (pairs.length
  ? `<dl class="facts">${pairs.map(([label, value]) => `<div><dt>${esc(label)}</dt><dd>${value}</dd></div>`).join("")}</dl>` : "");

// ---- a long page in parts, one shown at a time ------------------------------------
// The choice stands under the line; what belongs to a part carries its key in data-in.
export const groupsHTML = (groups, at, label) => `<div class="choices" role="group" aria-label="${esc(label)}">${groups.map(([key, name]) =>
  `<button type="button" data-group="${key}" aria-pressed="${key === at}">${esc(name)}</button>`).join("")}</div>`;
export function showGroup(page, key) {
  page.querySelectorAll("[data-group]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.group === key)));
  page.querySelectorAll("[data-in]").forEach((el) => { el.hidden = el.dataset.in !== key; });
}

// ---- page scaffolding ------------------------------------------------------------
export function pageHead(title, lead, badge) {
  return `<h1 class="page-h">${esc(title)}${badge ? `<span class="soon-badge">${esc(badge)}</span>` : ""}</h1>
    ${lead ? `<p class="page-lead">${esc(lead)}</p>` : ""}`;
}

// A friendly “即将上线” block for pages whose full experience lands in a later
// phase. `points` previews what the page will do; `cta` is {label, id} for an
// optional action button the view wires itself.
export function comingSoon({ title, lead, points = [], cta = null }) {
  return `<div class="empty">
      <div class="empty-title">${esc(title)}</div>
      <p class="empty-lead">${esc(lead)}</p>
      ${points.length ? `<ul class="empty-points">${points.map((p) => `<li>${esc(p)}</li>`).join("")}</ul>` : ""}
      ${cta ? `<button type="button" id="${esc(cta.id)}" class="run-btn">${esc(cta.label)}</button>` : ""}
    </div>`;
}

// ---- loading skeleton (Phase 10 B3) ------------------------------------------------
// Shimmering placeholder lines, so content settles into the page instead of
// popping in after a "正在载入…" string. Width pattern repeats but staggers,
// so a stack of lines reads as text. `title` adds a wider, taller first bar.
export function skeleton({ lines = 3, title = false } = {}) {
  const widths = [92, 64, 78, 55, 84];
  return `<div class="skeleton" aria-hidden="true">
      ${title ? '<div class="skel skel-title"></div>' : ""}
      ${Array.from({ length: lines }, (_, i) =>
        `<div class="skel skel-line" style="width:${widths[i % widths.length]}%"></div>`).join("")}
    </div>`;
}

// A whole placeholder card (the common case for page-level loads).
export function skeletonCard(opts = {}) {
  return `<div class="card">${skeleton(opts)}</div>`;
}

// ---- stat tile (design-system atom, used from Phase 5 on) ------------------------
export function statTile({ value, delta = null, label }) {
  let deltaHTML = "";
  if (delta != null && !isNaN(delta)) {
    const up = Number(delta) >= 0;
    deltaHTML = `<span class="stat-delta ${up ? "up" : "down"}">${up ? "↑" : "↓"} ${esc(Math.abs(Number(delta)))}%</span>`;
  }
  return `<div class="stat">
      <span class="stat-val">${esc(value)}</span>
      ${deltaHTML}
      <span class="stat-label">${esc(label)}</span>
    </div>`;
}

// Inline SVG sparkline from a numeric series (企业大脑 KPI tiles, B6). Flat
// single-color polyline, no axes/labels — the tile text carries the numbers.
export function sparklineSVG(values, { width = 120, height = 34, stroke = "var(--accent)" } = {}) {
  // Number.isFinite, not !isNaN: an Infinity that slipped through would make
  // every other point's y-coordinate NaN (span = Infinity) and kill the SVG.
  const nums = (values || []).map(Number).filter((v) => Number.isFinite(v));
  if (nums.length < 2) return "";
  const min = Math.min(...nums);
  const span = (Math.max(...nums) - min) || 1;
  const pad = 2;
  const step = (width - pad * 2) / (nums.length - 1);
  const pts = nums.map((v, i) =>
    `${(pad + i * step).toFixed(1)},${(height - pad - ((v - min) / span) * (height - pad * 2)).toFixed(1)}`).join(" ");
  return `<svg class="sparkline" viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" aria-hidden="true">
      <polyline points="${pts}" fill="none" stroke="${stroke}" stroke-width="2"
        stroke-linecap="round" stroke-linejoin="round" vector-effect="non-scaling-stroke"/>
    </svg>`;
}

// Pill tab strip (the .freq-tab pattern generalized into a reusable atom —
// 企业大脑 editors are its first user). Views wire the click handler and call
// it again (or toggle .on) when the active tab changes.
export function tabsHTML(tabs, activeKey) {
  return `<div class="tabs" role="tablist">
      ${tabs.map((t) => `<button type="button" role="tab" class="tab${t.key === activeKey ? " on" : ""}"
        data-tab="${esc(t.key)}" aria-selected="${t.key === activeKey ? "true" : "false"}">${esc(t.label)}</button>`).join("")}
    </div>`;
}
