// ===========================================================================
// acquisition_discover.js — 获客: 发现新品. 候选清单 with 利润和本金 and 需求走势.
//
// The seller types in a product they might sell and uploads its Google Trends file. Python
// says whether it can make money (`check`), whether people will still search for it when the
// stock arrives (`demand`) and the answer of both (`verdict`), all in GET
// /api/acquisition/discover; this card lays it out and sends the form and the files back.
// Nothing here asks a model.
//
// The card is one element with its own listeners (data-do), like acquisition_outreach.js.
// ===========================================================================
import * as api from "../api.js";
import { esc, skeletonCard } from "../components.js";
import { isAuthError, renderErrorState, requestLogin } from "../errors.js";
import { costBadge, errorHTML, money } from "./acquisition_ads.js";

const PILL = { go: "pill-done", unknown: "pill-idle", no: "pill-error" };
const TREND_PILL = { rising: "pill-done", burst: "pill-error", falling: "pill-error", flat: "pill-idle", short: "pill-idle" };

// [field, label, hint, optional]. Amounts are in the candidate's currency.
const COSTS = [
  ["product_cost", "商品成本（美元）", "每件的采购价，换算成美元"],
  ["freight_cost", "头程运费和关税（美元）", "每件从工厂到 Amazon 仓库的费用。关税常变，请查最新的"],
  ["delivery_cost", "仓储和配送费（美元）", "卖出一件时 Amazon 收的配送和仓储费"],
  ["fee_pct", "平台费率（%）", "Amazon 按售价收的佣金，不同类目不一样"],
  ["refund_pct", "退款率（%）", "不填按 0 算", true],
  ["keep_profit", "每单想留的利润（美元）", "付完广告费后，你想剩下多少"],
];
const TRIAL = [
  ["first_batch", "首批数量（件）", "第一次准备进多少件"],
  ["one_off_cost", "一次性费用（美元）", "证书、拍照、样品等加起来。没有就填 0"],
  ["click_cost", "每次点击的广告费（美元）", "买家点一次广告你要付多少，可以先估一个"],
  ["lead_weeks", "多少周后能开卖", "从下单到货进 Amazon 仓库。用来预测到货时的需求"],
];

// ---- one candidate ------------------------------------------------------------------
function pricesHTML(c) {
  const { prices, used } = c.check;
  if (!prices.length) return "";
  const line = (label, text, key = "") => `<tr><td>${label}</td>${prices.map((p) =>
    `<td class="num${key}">${esc(text(p))}</td>`).join("")}</tr>`;
  const amount = (field) => (p) => money(p[field], c.currency);
  return `<div class="acq-scroll acq-sums"><table class="acq-table">
      <thead><tr><th>每一单</th>${prices.map((p) =>
        `<th class="num">${esc(p.label)}${prices.length > 1 && p.basis === used ? "<br>按这个算" : ""}</th>`).join("")}</tr></thead>
      <tbody>${line("售价", amount("price"))}${line("成本合计", amount("other_costs"))}
        ${line("付广告费前剩下", amount("kept"))}${line("每单最多花", amount("spend"), " acq-key")}
        ${line("够几次点击", (p) => (p.clicks == null ? "—" : p.clicks))}</tbody></table></div>`;
}

function stakeNote(c) {
  const s = c.check.stake;
  if (s.missing.length) return `<li>还算不出最多亏多少，没填：${esc(s.missing.join("、"))}。</li>`;
  const once = c.one_off_cost ? `，再加一次性费用 ${esc(money(c.one_off_cost, c.currency))}` : "";
  return `<li>一件都卖不出去时，最多亏 <b>${esc(money(s.total, c.currency))}</b>：${esc(c.first_batch)} 件 ×
    ${esc(money(s.unit, c.currency))}（商品、头程和关税）${once}。不含试卖时的广告费和货卖不掉时的仓储费。</li>`;
}

function recoverNote(c) {
  const r = c.check.recover;
  if (!r) return "";
  const text = r.orders == null
    ? "你没有给每单留利润，广告费花满上限时，一次性费用赚不回来"
    : `广告费花满上限时，要卖 ${r.orders} 单才能赚回一次性费用`;
  return `<li${r.beyond_batch ? ` class="acq-why"` : ""}>${esc(text)}${
    r.orders != null && r.beyond_batch ? "，比首批数量还多" : ""}。完全不投广告是 ${esc(r.without_ads)} 单。</li>`;
}

// The trend columns of a table of search words; 找点子 has them too.
export function trendHead(words) {
  const recent = words.some((w) => w.grain === "month") ? "近 3 个月" : "近 12 周";
  return `<th>走势</th><th class="num">${recent}<br>比去年同期</th><th class="num">全年<br>比前一年</th>
        <th class="num">到货时<br>现在是 100%</th>`;
}

export function trendCells(w) {
  const change = (n) => (n == null ? "—" : `${n > 0 ? "+" : ""}${n}%`);
  return `<td><span class="pill ${TREND_PILL[w.label]}">${esc(w.label_text)}</span></td>
      <td class="num">${esc(change(w.recent_pct))}</td><td class="num">${esc(change(w.year_pct))}</td>
      <td class="num">${w.forecast ? `${esc(w.forecast.low_pct)}% – ${esc(w.forecast.high_pct)}%` : "—"}</td>`;
}

// Every search word that has a file, then how the forecast of the first one was made.
function demandHTML(c) {
  const { words, links } = c.demand;
  const rows = words.map((w) => `<tr><td>${esc(w.word)}</td>${trendCells(w)}</tr>`).join("");
  const table = rows ? `<div class="acq-scroll"><table class="acq-table">
      <thead><tr><th>搜索词</th>${trendHead(words)}</tr></thead><tbody>${rows}</tbody></table></div>` : "";
  const open = links.map((l) => `<a href="${esc(l.url)}" target="_blank" rel="noopener">${
    links.length > 1 ? esc(l.words.join("、")) : "打开 Google Trends"}</a>`).join("；");
  return `<h3 class="acq-sub">需求走势</h3>${table}
      ${words.length ? `<ul class="acq-notes">${forecastNotes(c)}</ul>` : ""}
      ${links.length ? `<details class="acq-more"${words.length ? "" : " open"}><summary>怎么下载走势文件</summary><ol class="acq-notes">
        <li>${links.length > 1 ? "分别打开这几页 Google Trends：" : ""}${open}。地区已经选好美国，时间是过去 5 年。</li>
        <li>在「热度随时间变化的趋势」那张图的右上角点下载。</li>
        <li>回到这里点「上传走势文件」。不要改文件名，也不要先用 Excel 打开再保存。</li></ol></details>` : ""}`;
}

function forecastNotes(c) {
  const main = c.demand.words.find((w) => w.word === c.words[0]);
  if (!main) return "";
  const f = main.forecast;
  const how = f && (f.method === "seasonal"
    ? `拿这个词的过去试算了 ${f.tries} 次，按「去年的季节 × 今年的涨幅」有 ${f.wins} 次更接近实际，所以这样预测。`
    : `拿这个词的过去试算了 ${f.tries} 次，按季节算只有 ${f.wins} 次更接近实际，不到 ${f.needed} 次，所以按「和现在一样」预测。`);
  return `${c.words.length > 1 ? `<li>按写在第一行的「${esc(main.word)}」判断，其他词只作参考。</li>` : ""}
    ${f ? `<li>${esc(how)}范围取试算里最大的偏差，大约 ${esc(f.hold_pct)}% 的时候是对的。</li>` : ""}
    ${f && f.method === "seasonal" ? `<li>往年搜索最多的是 ${esc(main.months.map((m) => `${m} 月`).join("、"))}。</li>` : ""}
    <li class="${main.stale ? "acq-why" : "muted"}">数据来源：Google Trends，美国，到 ${esc(main.until)}。${
      main.stale ? "已经有些旧了，请重新下载。" : ""}这是相对热度，不是搜索次数，更不是销量。</li>`;
}

function trackNote(t) {
  if (!t.checked && !t.waiting) return "";
  const waiting = t.waiting ? `${t.checked ? "另有" : "有"} ${t.waiting} 次预测还没到期，以后上传新的走势文件时会核对。` : "";
  return `<li>${t.checked ? `到期的需求预测 ${esc(t.checked)} 次，对了 ${esc(t.right)} 次。` : ""}${esc(waiting)}</li>`;
}

function candidateHTML(c, open) {
  const { check, verdict } = c;
  const about = [c.branded ? "自己的品牌" : "不用品牌", c.words.join("、")].filter(Boolean).join(" · ");
  return `<li class="acq-todo" data-id="${esc(c.id)}">
      <div class="acq-todo-head"><span class="pill ${PILL[verdict.answer]}">${esc(verdict.label)}</span>
        <b>${esc(c.name)}</b> <span class="muted acq-id">${esc(about)}</span>
        ${check.stake.missing.length ? "" : `<span class="acq-stake">最多亏 ${esc(money(check.stake.total, c.currency))}</span>`}</div>
      ${verdict.reasons.map((r, i) => `<p>${esc(r)}${i ? "" : ` ${costBadge(c)}`}</p>`).join("")}
      <details class="acq-more"${open ? " open" : ""}><summary>看怎么算的</summary>
        <h3 class="acq-sub">利润和本金</h3>${pricesHTML(c)}
        <ul class="acq-notes">${stakeNote(c)}${recoverNote(c)}
          ${check.needed_pct == null ? "" : `<li>每 100 次点击至少要成 ${esc(check.needed_pct)} 单，才留得住你想要的利润。</li>`}
          ${c.lead_weeks ? `<li>大约 ${esc(c.lead_weeks)} 周后能开卖。</li>` : ""}
          <li class="muted">成本填于 ${esc(c.costs_at)}。</li></ul>
        ${demandHTML(c)}</details>
      <div class="acq-msg" role="status"></div>
      <div class="acq-answers">${c.words.length ? `<button type="button" class="link-btn" data-do="upload">上传走势文件</button>
        <input type="file" accept=".csv,.xlsx" multiple hidden>` : ""}
        <button type="button" class="link-btn" data-do="edit">编辑</button>
        <button type="button" class="link-btn acq-del" data-do="delete">删除</button></div>
    </li>`;
}

function listHTML(data, open) {
  const list = data.candidates;
  return `<section class="card">
      <h2 class="acq-h">候选清单</h2>
      <p class="muted">进货之前，先看这个商品能不能赚钱、最多会亏多少、到货时还有没有人搜。目前按 Amazon 美国站来算，金额都是美元。</p>
      <div class="acq-tools"><button type="button" class="${list.length ? "ghost-btn" : "run-btn"}" data-do="add">添加想卖的商品</button></div>
      <div class="acq-msg" role="status"></div>
      ${list.length ? `<ul class="acq-todos">${list.map((c) => candidateHTML(c, open.has(String(c.id)))).join("")}</ul>
      <ul class="acq-notes muted">
        <li>「可以继续查」说明按这个价格能赚钱，搜索也没有在降。证书、品牌和竞争还没有查，不等于可以进货。</li>
        <li>「每单最多花」要够 ${esc(data.min_clicks)} 次广告点击，不够就算赚不到。这个次数是我们定的，不是 Amazon 的规定。</li>
        ${trackNote(data.forecasts)}</ul>` : ""}
    </section>`;
}

// ---- the form -------------------------------------------------------------------------
function formHTML(data, c) {
  const v = (f) => esc(c && c[f] != null ? c[f] : "");
  const optional = ' <span class="field-optional">选填</span>';
  const field = (name, label, inner, hint = "", wide = "") => `<div class="field${wide}">
      <label class="field-label" for="disc_${name}">${label}</label>${inner}
      ${hint ? `<span class="muted acq-hint">${hint}</span>` : ""}</div>`;
  const input = (name, attrs = "") => `<input class="field-input" id="disc_${name}" name="${name}"
      value="${v(name)}" autocomplete="off" ${attrs}>`;
  const figures = (list) => list.map(([name, label, hint, skip]) =>
    field(name, label + (skip ? optional : ""), input(name, 'inputmode="decimal"'), esc(hint))).join("");
  const choice = (value, text, on) => `<option value="${value}"${on ? " selected" : ""}>${text}</option>`;
  const similar = Array.from({ length: data.similar_count }, (_, i) =>
    `<input class="field-input" name="similar_prices" inputmode="decimal" autocomplete="off"
      ${i ? "" : 'id="disc_similar"'} aria-label="同类商品的价格 ${i + 1}" value="${esc(c && c.similar_prices[i] != null ? c.similar_prices[i] : "")}">`).join("");
  return `<form class="card acq-form" data-id="${c ? esc(c.id) : ""}" novalidate>
      <h2 class="acq-h">${c ? "编辑候选商品" : "添加想卖的商品"}</h2>
      <p class="muted">不知道的可以先空着，页面会告诉你还差什么，不会替你猜。</p>
      <h3 class="acq-sub">商品</h3>
      <div class="acq-grid">
        ${field("name", "商品名称", input("name"))}
        ${field("branded", "用自己的品牌卖吗", `<select class="field-input" id="disc_branded" name="branded">
          ${choice("", "请选择", !c)}${choice("yes", "用自己的品牌", c && c.branded)}${choice("no", "不用品牌", c && !c.branded)}</select>`)}
        ${field("words", `买家会搜的词${optional}`, `<textarea class="field-input" id="disc_words" name="words" rows="3">${
          esc(c ? c.words.join("\n") : "")}</textarea>`, `英文，每行一个，最多 ${esc(data.max_words)} 个。最主要的写在第一行，需求走势按它判断`)}
      </div>
      <h3 class="acq-sub">价格</h3>
      <div class="acq-grid">
        ${field("price", "你的售价（美元）", input("price", 'inputmode="decimal"'), "买家实际付的价格，扣除折扣后")}
        ${field("similar", `${esc(data.similar_count)} 个同类商品的价格（美元）${optional}`, `<div class="acq-five">${similar}</div>`,
          "在 Amazon 上搜这个商品，抄下来。中间价比你的售价低时，按中间价算", " acq-two")}
      </div>
      <h3 class="acq-sub">每件的成本</h3>
      <p class="muted acq-hint">不知道 Amazon 收多少，可以用它的
        <a href="${esc(data.fees_url)}" target="_blank" rel="noopener">费用计算器</a>。没有卖家账号也能用，选「Continue as guest」。</p>
      <div class="acq-grid">${figures(COSTS)}</div>
      <h3 class="acq-sub">先试一小批</h3>
      <div class="acq-grid">${figures(TRIAL)}</div>
      <div class="acq-msg form-error" role="alert"></div>
      <div class="acq-tools"><button type="submit" class="run-btn">保存</button>
        <button type="button" class="ghost-btn" data-do="cancel">取消</button></div>
    </form>`;
}

// ---------------------------------------------------------------------------
// `onChange` runs after an idea was saved or deleted here.
export function discoverCard({ onChange }) {
  const el = Object.assign(document.createElement("div"), { className: "acq-discover" });
  el.innerHTML = skeletonCard();
  let data = null;

  function say(html, ok = false, box = el.querySelector(".acq-msg")) {
    if (box) { box.innerHTML = html; box.className = `acq-msg ${ok ? "form-ok" : "form-error"}`; }
  }

  function draw() {
    const open = new Set([...el.querySelectorAll(".acq-todo > details[open]")].map((d) => d.closest("[data-id]").dataset.id));
    el.innerHTML = listHTML(data, open);
  }

  async function load() {
    try {
      data = await api.getDiscover();
    } catch (e) {
      renderErrorState(el, e, load);
      return false;
    }
    draw();
    return true;
  }

  function edit(c) {
    el.innerHTML = formHTML(data, c);
    el.querySelector("#disc_name").focus({ preventScroll: true });
    el.scrollIntoView();
  }

  const place = (id) => el.querySelector(`.acq-todo[data-id="${id}"]`);

  async function send(button, call, box) {
    button.disabled = true;
    try {
      return await call();
    } catch (e) {
      if (isAuthError(e)) requestLogin();
      say(errorHTML(e), false, box);
      return null;
    } finally {
      button.disabled = false;
    }
  }

  el.addEventListener("submit", async (e) => {
    e.preventDefault();
    e.stopPropagation();
    const form = e.target;
    const fields = new FormData(form);
    const values = { ...Object.fromEntries(fields), similar_prices: fields.getAll("similar_prices") };
    const out = await send(form.querySelector("[type=submit]"), () => api.saveCandidate(form.dataset.id, values));
    if (out && await load()) {
      say(esc(`已保存「${out.candidate.name}」：${out.candidate.verdict.label}。`), true);
      el.scrollIntoView();
      onChange();
    }
  });

  el.addEventListener("change", async (e) => {
    if (e.target.type !== "file" || !e.target.files.length) return;
    const item = e.target.closest("[data-id]");
    const { id } = item.dataset;
    const files = new FormData();
    for (const f of e.target.files) files.append("files", f);
    e.target.value = "";
    const out = await send(item.querySelector("[data-do=upload]"), () => api.importCandidateTrends(id, files),
      item.querySelector(".acq-msg"));
    if (!out || !await load()) return;
    const now = place(id);              // the answer may have moved it in the list
    say(esc(`已读取「${out.words.join("」「")}」的走势。`), true, now.querySelector(".acq-msg"));
    now.scrollIntoView({ block: "nearest" });
  });

  el.addEventListener("click", async (e) => {
    const button = e.target.closest("[data-do]");
    if (!button) return;
    const what = button.dataset.do;
    if (what === "add") { edit(null); return; }
    if (what === "cancel") { draw(); return; }
    if (what === "upload") { button.nextElementSibling.click(); return; }
    const c = data.candidates.find((x) => String(x.id) === button.closest("[data-id]").dataset.id);
    if (what === "edit") edit(c);
    else if (what === "delete" && window.confirm(`从候选清单删除「${c.name}」？填过的成本会一起删除。`)) {
      if (await send(button, () => api.deleteCandidate(c.id)) && await load()) onChange();
    }
  });

  // A form the seller may be typing in stays; saving it loads the list again.
  return { el, refresh: () => (el.querySelector("form") ? null : load()) };
}
