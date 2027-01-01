// ===========================================================================
// acquisition_discover.js — 获客: 发现新品. 候选清单 with 利润和本金, 能不能卖, 需求走势 and
// Amazon 市场检查, and 试卖 for the ideas that are on sale.
//
// The seller types in a product they might sell, answers a few questions about US rules and
// uploads its Google Trends file and Amazon's files for its niche. Python says whether it can
// make money (`check`), what could stop it (`rules`), whether people will still search for it
// when the stock arrives (`demand`), whether new sellers get anywhere (`market`), what the ads of
// a test sale say (`test`) and the answer of all of them (`verdict`), all in GET
// /api/acquisition/discover; this card lays it out and sends the form, the answers and the files
// back. Nothing here asks a model.
//
// The card is one element with its own listeners (data-do), like acquisition_outreach.js.
// ===========================================================================
import * as api from "../api.js";
import { act, esc, factsHTML, skeletonCard } from "../components.js";
import { isAuthError, renderErrorState, requestLogin } from "../errors.js";
import { costBadge, errorHTML, money } from "./acquisition_ads.js";

const PILL = { restock: "pill-done", testing: "pill-running", try: "pill-done", papers: "pill-running", go: "pill-done", unknown: "pill-idle", no: "pill-error" };
const TREND_LOOK = { rising: "", burst: "bad", falling: "bad", flat: "off", short: "off" };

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

// The trend of a search word, in words and figures; 找点子 has it too.
export const trendAct = (w) => act(w.label_text, TREND_LOOK[w.label]);
export function trendFacts(w) {
  const change = (n) => (n == null ? "—" : `${n > 0 ? "+" : ""}${n}%`);
  return factsHTML([[`${w.grain === "month" ? "近 3 个月" : "近 12 周"}，比去年同期`, esc(change(w.recent_pct))], ["全年，比前一年", esc(change(w.year_pct))],
    ["到货时（现在是 100%）", w.forecast ? `${esc(w.forecast.low_pct)}% – ${esc(w.forecast.high_pct)}%` : "—"]]);
}

// Every search word that has a file, then how the forecast of the first one was made.
function demandHTML(c) {
  const { words, links } = c.demand;
  const table = words.length ? `<div class="rows two">${words.map((w) =>
    `<div><span><b>${esc(w.word)}</b>${trendFacts(w)}</span>${trendAct(w)}</div>`).join("")}</div>` : "";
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

// A button that says `wait` while its request runs.
const waiter = (id, text, wait, attrs) => `<button ${attrs} class="ghost-btn" id="${esc(id)}" data-text="${esc(text)}" data-wait="${esc(wait)}">${esc(text)}</button>`;

// ---- 能不能卖 --------------------------------------------------------------------------
const outside = ([label, url]) => `<a href="${esc(url)}" target="_blank" rel="noopener">${esc(label)}</a>`;
const source = (r) => `<span class="${r.old ? "acq-why" : "muted"}">${r.links.map(outside).join("、")}，${esc(r.checked)} 核对${
  r.old ? "，已经很久没有核对，请以官网为准" : ""}。</span>`;

function questionHTML(c, q) {
  const id = `rule_${c.id}_${q.key}`;
  const looked = q.on && (q.code === "clear" || q.code === "found") ? ` <span class="muted acq-id">${esc(q.on)} 查的</span>` : "";
  return `<li><label for="${esc(id)}">${esc(q.ask)}</label>
      <select class="field-input" id="${esc(id)}" data-rule="${esc(q.key)}"><option value="">请选择</option>${q.options.map(([code, text]) =>
    `<option value="${esc(code)}"${q.code === code ? " selected" : ""}>${esc(text)}</option>`).join("")}</select>${looked}
      ${q.code && q.code !== "no" ? `<div class="acq-id${q.means === "ok" ? " muted" : ""}">${esc(q.needs)} ${source(q)}</div>` : ""}
      <div class="acq-msg" role="alert" data-about="${esc(q.key)}"></div></li>`;
}

function recallsHTML(c) {
  const { recalls: r, word } = c.rules;
  const years = r && Number(r.on.slice(0, 4)) - Number(r.since.slice(0, 4));
  const none = r && !r.total ? `没有查到提到「${esc(r.word)}」的召回。这不等于安全${
    r.word.includes(" ") ? `，可以换个短一点的词再查，例如「${esc(r.word.split(" ").pop())}」` : ""}。` : "";
  const some = r && r.total ? `近 ${esc(years)} 年有 ${esc(r.total)} 次召回提到「${esc(r.word)}」${
    r.reasons.length ? `，原因：${r.reasons.map(([name, n]) => `${esc(name)} ${esc(n)} 次`).join("、")}` : ""}。拿这些原因去问供应商，你的商品是怎么避免的。` : "";
  return `<h3 class="acq-sub">查召回</h3>
      ${r ? `<p>${none}${some}</p>${r.newest.length ? `<ul class="acq-notes">${r.newest.map((x) => `<li>${esc(x.date)}　${
    x.url ? outside([x.title, x.url]) : esc(x.title)}${x.hazard ? `<div class="muted acq-id">${esc(x.hazard)}</div>` : ""}</li>`).join("")}</ul>` : ""}
      ${r.total > r.newest.length ? `<p class="muted acq-id">只列出最近的 ${esc(r.newest.length)} 次。一次召回可能有几个原因。</p>` : ""}
      <p class="muted acq-id">来源：美国消费品安全委员会（CPSC），${esc(r.on)} 查的。</p>` : ""}
      <form class="acq-tools" data-form="recalls"><input class="field-input" id="word_${esc(c.id)}" name="word" aria-label="英文商品词" placeholder="英文商品词，例如 blender" autocomplete="off" value="${esc(word)}">
        ${waiter(`search_${c.id}`, "查同类商品的召回", "正在查…", 'type="submit"')}</form>
      <div class="acq-msg" role="alert" data-about="recalls"></div>
      <p class="muted acq-id">点了才会查，只把这个词发给 CPSC 的网站。</p>`;
}

function rulesHTML(c, open) {
  const r = c.rules;
  const state = r.left && r.answer !== "no" ? `还有 ${r.left} 个问题` : r.title;
  return `<details class="acq-more" data-part="rules"${open ? " open" : ""}><summary>能不能卖（${esc(state)}）</summary>
      <p class="muted">按美国的规定问的。食品、保健品、药和医疗器械的规定不在这里，要另外查。</p>
      <ul class="acq-rules">${r.questions.map((q) => questionHTML(c, q)).join("")}</ul>
      ${r.tips.length ? `<ul class="acq-notes">${r.tips.map((t) => `<li>${esc(t.text)} ${source(t)}</li>`).join("")}</ul>` : ""}
      ${r.questions.some((q) => q.means === "get") ? `<p>先问清楚办证要多少钱，再点「编辑」加到「一次性费用」里。</p>` : ""}
      ${recallsHTML(c)}
      <p class="muted acq-id">这些只是提醒你去查，不是法律意见。</p></details>`;
}

// ---- Amazon 市场检查 ---------------------------------------------------------------------
const pct = (n) => `${Number(n.toFixed(1))}%`;

function marketNotes(c) {
  const { price, crowd, orders, batch, files, lacks, niche } = c.market;
  const lasts = batch && batch.lasts_days;
  return `<ul class="acq-notes">
      ${price ? `<li>市场中间价 <b>${esc(money(price, c.currency))}</b>：点击多的商品算得多一些。算利润时用它代替你抄的同类价格。</li>` : ""}
      ${crowd ? `<li>点击最多的 ${esc(crowd.top)} 个商品拿走了 ${esc(pct(crowd.top_pct))} 的点击。${crowd.new
    ? `近一年上架的有 ${esc(crowd.new)} 个，一共拿到 ${esc(pct(crowd.new_pct))}。` : "没有一个是近一年上架的。"}${
    crowd.undated ? `有 ${esc(crowd.undated)} 个没写上架日期，没有算进新品。` : ""}
        <span class="muted">文件里有 ${esc(crowd.count)} 个商品，一共拿到 ${esc(pct(crowd.listed_pct))} 的点击。</span></li>` : ""}
      ${orders ? `<li>整个细分市场 ${esc(orders.days)} 天大约 <b>${esc(orders.count.toLocaleString("en-US"))}</b> 单：一年 ${esc(orders.searches.toLocaleString("en-US"))} 次搜索，其中 ${esc(orders.conversion_pct)}% 会下单。<span class="muted">只算了文件里的 ${esc(orders.terms)} 个搜索词，是粗略估计。</span></li>` : ""}
      ${batch ? `<li>上榜的新品一般拿到 ${esc(Number(batch.share_pct.toFixed(2)))}% 的点击，${esc(batch.days)} 天大约能卖 ${esc(batch.sells.toLocaleString("en-US"))} 件${
    batch.suggested ? `，所以首批建议 <b>${esc(batch.suggested.toLocaleString("en-US"))} 件</b>左右` : "，太少了，首批要很小"}。${
    lasts > batch.days ? `你填的首批 ${esc(c.first_batch)} 件大约要卖 ${esc(lasts < 60 ? `${lasts} 天` : `${Math.floor(lasts / 30)} 个月`)}。` : ""}<span class="muted">卖得不好的新品不会上榜，所以实际可能更少。</span></li>`
    : crowd && orders ? `<li>上榜的新品太少，估不出首批该进多少。</li>` : ""}
      ${files.length && lacks.length ? `<li>还缺 ${esc(lacks.join("、"))} 文件，有些数还算不出来。</li>` : ""}
      ${files.length ? `<li class="${files.some((f) => f.stale) ? "acq-why" : "muted"}">数据来源：Amazon Product Opportunity Explorer，细分市场「${esc(niche)}」，${
    files.map((f) => `${esc(f.name)} 到 ${esc(f.as_of)}`).join("，")}。${files.some((f) => f.stale) ? "已经有些旧了，请重新下载。" : ""}</li>` : ""}</ul>`;
}

function marketHTML(c, open) {
  const m = c.market;
  const number = (name, label) => `<div class="field"><label class="field-label" for="${name}_${esc(c.id)}">${label}</label>
        <input class="field-input" id="${name}_${esc(c.id)}" name="${name}" inputmode="numeric" autocomplete="off" value="${esc(m[name] == null ? "" : m[name])}"></div>`;
  return `<details class="acq-more" data-part="market"${open ? " open" : ""}><summary>Amazon 市场检查（${esc(m.title)}）</summary>
      <p class="muted">用 Amazon 自己的数字，看新卖家在这类商品里有没有机会。要有 Amazon 专业卖家账号；没有就先跳过，不影响其他检查。</p>
      ${m.started ? `<p>${esc(m.reason)}</p>${marketNotes(c)}` : ""}
      <details class="acq-more"${m.started ? "" : " open"}><summary>怎么拿到这些数字</summary><ol class="acq-notes">
        <li>把 Seller Central 的语言换成 English，打开 ${outside(["Product Opportunity Explorer", m.link])}（中文叫「商机探测器」）。</li>
        <li>搜这个商品的英文词，点开最像它的那个细分市场（niche）。</li>
        <li>在 Products 和 Search Terms 两页各点一次 Download，回到这里把两份文件一起上传。不要改动内容。</li>
        <li>在 Insights 那一页找到上架的新品数和成功的新品数，填在下面。这两个数只在页面上有，文件里没有。</li></ol></details>
      <div class="acq-tools">${waiter(`market_${c.id}`, "上传这两份文件", "正在读取…", 'type="button" data-do="upload"')}
        <input type="file" accept=".csv,.xlsx" multiple hidden data-file="market"></div>
      <div class="acq-msg" role="alert" data-about="market"></div>
      <form data-form="launches"><div class="acq-grid">${number("launched", "上架的新品数（New products launched）")}${number("succeeded", "成功的新品数（Successful launches）")}</div>
        <p class="muted acq-id">两个数要看同一个时间。Amazon 说的「成功」，是一年卖超过 5 万美元。每 ${esc(100 / m.floor_pct)} 个新品至少要有 1 个成功，这个标准是我们定的。${
    m.on ? `现在的数是 ${esc(m.on)} 填的。` : ""}</p>
        <div class="acq-tools">${waiter(`launches_${c.id}`, "保存这两个数", "正在保存…", 'type="submit"')}
          ${m.started ? `<button type="button" class="link-btn acq-del" data-do="clear-market">清除市场数据</button>` : ""}</div></form>
      <div class="acq-msg" role="alert" data-about="launches"></div></details>`;
}

// ---- 试卖和交接 --------------------------------------------------------------------------
function planHTML(c) {
  const { plan } = c.test;
  const cost = (n) => `大约 ${esc(money(n, c.currency))} 广告费`;
  const row = (when, what, then) => `<tr><td>${when}</td><td>${what}</td><td>${then}</td></tr>`;
  return `<div class="acq-scroll acq-sums"><table class="acq-table">
      <thead><tr><th>到这时候</th><th>卖成这样</th><th>怎么办</th></tr></thead><tbody>
        ${row(`${esc(plan.first)} 次点击<br><span class="muted">${cost(plan.first_cost)}</span>`, "一单都没有", "<b>停</b>")}
        ${plan.better == null ? "" : row(`${esc(plan.second)} 次点击<br><span class="muted">${cost(plan.second_cost)}</span>`, `${esc(plan.better)} 单或更多`, "<b>补货</b>")}
        ${plan.worse == null ? "" : row("", plan.worse ? `${esc(plan.worse)} 单或更少` : "一单都没有", "<b>停</b>")}
        ${row("", "在两者中间", "继续小量卖，或者先降成本、改售价")}</tbody></table></div>
      <ul class="acq-notes muted">
        <li>按你的售价和成本，每 100 次点击要有 ${esc(plan.needed_pct)} 单才保本。实际的点击费和你估的不一样时，按实际的判断。</li>
        <li>只在这两个时候判断。天天看，很容易把碰巧当成真的。</li></ul>`;
}

function testHTML(c, open) {
  const t = c.test;
  const figures = t.started && t.clicks ? `<li>到 ${esc(t.to)}：${esc(t.clicks)} 次点击，${esc(t.orders)} 单，广告费 ${esc(money(t.spend, c.currency))}。<span class="muted">数据来源：Amazon 搜索词报告，从 ${esc(t.start)} 算起。</span></li>` : "";
  const shared = t.shared ? `<li class="acq-why">另外有 ${esc(t.shared)} 次点击没有算：那些广告组还卖别的商品，分不清是谁的。</li>` : "";
  const sheet = !t.started ? "" : t.in_sheet
    ? `<p class="muted">这个商品已经在「产品成本表」里，广告词清理和流失诊断都可以用，也可以在 <a href="/studio" data-nav>商品素材</a> 写文案、做图片。</p>`
    : `<p>把商品和成本放进「产品成本表」以后，广告词清理和流失诊断就可以用了，也可以在「商品素材」写文案、做图片。</p>
      <div class="acq-tools">${waiter(`costs_${c.id}`, "放进产品成本表", "正在保存…", 'type="button" data-do="hand-over"')}</div>
      <div class="acq-msg" role="alert" data-about="costs"></div>`;
  return `<details class="acq-more" data-part="test"${open ? " open" : ""}><summary>试卖（${esc(t.started && !t.over ? "进行中" : t.title)}）</summary>
      <p class="muted">先进一小批，投一点广告，看有没有人买。花钱之前先定好什么时候停。</p>
      ${t.started && t.reason ? `<p>${esc(t.reason)}</p>` : ""}
      ${figures || shared ? `<ul class="acq-notes">${figures}${shared}</ul>` : ""}
      ${t.started ? `<div class="acq-tools"><button type="button" class="ghost-btn" data-do="upload">上传广告报告</button>
        <input type="file" accept=".csv,.xlsx" multiple hidden data-file="ads">
        <span class="muted acq-id">和「广告词清理」用的是同一份数据，在哪里上传都可以。</span></div>
      <div class="acq-msg" role="alert" data-about="ads"></div>` : ""}
      ${t.held_back ? (t.started ? "" : `<p>${esc(t.held_back)}</p>`) : planHTML(c)}
      ${t.held_back && !t.started ? "" : `<details class="acq-more"${t.started ? "" : " open"}><summary>怎么试</summary><ol class="acq-notes">
        <li>在 Amazon 上架这个商品，把 ASIN 填在下面。</li>
        <li>给它单独建一个广告组，不要放别的商品。</li>
        <li>每周下载「搜索词报告」（要有每天的数据：新版报告加上「Date」列，旧版把时间单位选成「每天」）和「推广的商品报告」，日期从开始那天选起，回到这里一起上传。</li></ol></details>
      <form data-form="test"><div class="acq-grid">
          <div class="field"><label class="field-label" for="asin_${esc(c.id)}">ASIN</label>
            <input class="field-input" id="asin_${esc(c.id)}" name="product_id" autocomplete="off" value="${esc(t.product_id || "")}"></div>
          <div class="field"><label class="field-label" for="start_${esc(c.id)}">广告从哪天开始</label>
            <input class="field-input" type="date" id="start_${esc(c.id)}" name="start" value="${esc(t.start || t.today)}"></div></div>
        ${t.started ? `<p class="muted acq-id">改 ASIN 或开始日期，会从新的日期重新算。</p>` : ""}
        <div class="acq-tools">${waiter(`test_${c.id}`, t.started ? "重新开始" : "开始试卖", "正在保存…", 'type="submit"')}
          ${t.started ? `<button type="button" class="link-btn acq-del" data-do="clear-test">取消试卖</button>` : ""}</div></form>
      <div class="acq-msg" role="alert" data-about="test"></div>`}
      ${sheet}</details>`;
}

function trackNote(t) {
  if (!t.checked && !t.waiting) return "";
  const waiting = t.waiting ? `${t.checked ? "另有" : "有"} ${t.waiting} 次预测还没到期，以后上传新的走势文件时会核对。` : "";
  return `<li>${t.checked ? `到期的需求预测 ${esc(t.checked)} 次，对了 ${esc(t.right)} 次。` : ""}${esc(waiting)}</li>`;
}

function candidateHTML(c, open) {
  const { check, verdict } = c;
  const about = [c.branded ? "自己的品牌" : "不用品牌", c.words.join("、")].filter(Boolean).join(" · ");
  return `<li class="acq-todo" data-id="${esc(c.id)}" data-thing="idea:${esc(c.id)}">
      <div class="acq-todo-head"><span class="pill ${PILL[verdict.answer]}">${esc(verdict.label)}</span>
        <b>${esc(c.name)}</b> <span class="muted acq-id">${esc(about)}</span>
        ${check.stake.missing.length ? "" : `<span class="acq-stake">最多亏 ${esc(money(check.stake.total, c.currency))}</span>`}</div>
      ${verdict.reasons.map((r, i) => `<p>${esc(r)}${i ? "" : ` ${costBadge(c)}`}</p>`).join("")}
      ${rulesHTML(c, open.has(`${c.id}:rules`))}
      ${marketHTML(c, open.has(`${c.id}:market`))}
      ${testHTML(c, open.has(`${c.id}:test`))}
      <details class="acq-more" data-part="sums"${open.has(`${c.id}:sums`) ? " open" : ""}><summary>看怎么算的</summary>
        <h3 class="acq-sub">利润和本金</h3>${pricesHTML(c)}
        <ul class="acq-notes">${stakeNote(c)}${recoverNote(c)}
          ${check.needed_pct == null ? "" : `<li>每 100 次点击至少要成 ${esc(check.needed_pct)} 单，才留得住你想要的利润。</li>`}
          ${c.lead_weeks ? `<li>大约 ${esc(c.lead_weeks)} 周后能开卖。</li>` : ""}
          <li class="muted">成本填于 ${esc(c.costs_at)}。</li></ul>
        ${demandHTML(c)}</details>
      <div class="acq-msg" role="status"></div>
      <div class="acq-answers">${c.words.length ? `<button type="button" class="link-btn" data-do="upload">上传走势文件</button>
        <input type="file" accept=".csv,.xlsx" multiple hidden data-file="trends">` : ""}
        <button type="button" class="link-btn" data-do="edit">编辑</button>
        <button type="button" class="link-btn acq-del" data-do="delete">删除</button></div>
    </li>`;
}

function listHTML(data, open) {
  const list = data.candidates.filter((c) => !c.test.started);
  const onSale = data.candidates.filter((c) => c.test.started);
  return `<section class="card">
      <h2>候选清单</h2>
      <p class="muted">进货之前，先看这个商品能不能赚钱、最多会亏多少、有没有证书和专利的问题、到货时还有没有人搜。目前按 Amazon 美国站来算，金额都是美元。</p>
      <div class="acq-tools"><button type="button" class="${list.length ? "ghost-btn" : "run-btn"}" data-do="add">添加想卖的商品</button></div>
      <div class="acq-msg" role="status"></div>
      ${list.length ? `<ul class="acq-todos">${list.map((c) => candidateHTML(c, open)).join("")}</ul>
      <ul class="acq-notes muted">
        <li>「可以继续查」说明按这个价格能赚钱，搜索也没有在降。接着回答「能不能卖」里的问题。</li>
        <li>「可以试卖」说明这些检查都通过了，可以先进一小批试试，不是大批进货。进货前先点开「试卖」，看花多少广告费时该停。没有做「Amazon 市场检查」的，还不知道竞争大不大。</li>
        <li>「每单最多花」要够 ${esc(data.min_clicks)} 次广告点击，不够就算赚不到。这个次数是我们定的，不是 Amazon 的规定。</li>
        ${trackNote(data.forecasts)}</ul>` : ""}
    </section>
    ${onSale.length ? `<section class="card">
      <h2>试卖</h2>
      <p class="muted">已经上架、正在投广告的商品。每周上传一次广告报告，看是停、继续，还是补货。</p>
      <ul class="acq-todos">${onSale.map((c) => candidateHTML(c, open)).join("")}</ul></section>` : ""}`;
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
      <h2>${c ? "编辑候选商品" : "添加想卖的商品"}</h2>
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
  const busy = new Set();               // the ids of buttons whose request is running

  function say(html, ok = false, box = el.querySelector(".acq-msg")) {
    if (box) { box.innerHTML = html; box.className = `acq-msg ${ok ? "form-ok" : "form-error"}`; }
  }

  function draw() {
    const open = new Set([...el.querySelectorAll(".acq-todo > details[open]")].map((d) =>
      `${d.closest("[data-id]").dataset.id}:${d.dataset.part}`));
    const typed = [...el.querySelectorAll("[data-form] input")].filter((i) => i.value !== i.defaultValue)
      .map((i) => [i.id, i.value]);     // typed in, not sent yet
    el.innerHTML = listHTML(data, open);
    for (const [id, value] of typed) {
      const input = document.getElementById(id);
      if (input) input.value = value;
    }
    showBusy();
  }

  function showBusy() {
    for (const button of el.querySelectorAll("[data-wait]")) {
      button.disabled = busy.has(button.id);
      button.textContent = button.disabled ? button.dataset.wait : button.dataset.text;
    }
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

  // 能不能卖 and Amazon 市场检查: make one change to an idea and show it where it stands; the list is
  // put in order on the next visit. Answers go out one after another, so that quick ones cannot
  // undo each other, and the page is drawn again after the last one.
  let line = Promise.resolve();
  let waiting = 0;
  let failed = [];
  async function change(id, about, call) {
    try {
      const { candidate } = await call();
      data.candidates = data.candidates.map((c) => (String(c.id) === id ? candidate : c));
    } catch (e) {
      if (isAuthError(e)) requestLogin();
      failed.push([id, about, errorHTML(e)]);
    }
  }

  function show() {
    if (waiting) return;
    const [problems, focus] = [failed, document.activeElement && document.activeElement.id];
    failed = [];
    if (!el.querySelector(".acq-todo")) return;             // the form is open
    draw();
    for (const [id, about, html] of problems) {
      const item = place(id);
      say(html, false, item && item.querySelector(`[data-about="${about}"]`));
    }
    const field = focus && document.getElementById(focus);
    if (field) field.focus({ preventScroll: true });
  }

  function answer(id, key, code) {
    waiting += 1;
    line = line.then(() => change(id, key, () => api.answerRules(id, { [key]: code }))).then(() => {
      waiting -= 1;
      show();
    });
  }

  // The same for a button of its own, which waits until the answer is there.
  async function press(button, id, about, call) {
    if (busy.has(button)) return;
    busy.add(button);
    showBusy();
    await change(id, about, call);
    busy.delete(button);
    show();
  }

  el.addEventListener("submit", async (e) => {
    e.preventDefault();
    e.stopPropagation();
    const form = e.target;
    if (form.dataset.form === "recalls") {
      const { id } = form.closest("[data-id]").dataset;
      press(`search_${id}`, id, "recalls", () => api.searchRecalls(id, form.elements.word.value));
      return;
    }
    if (form.dataset.form === "test") {
      const { id } = form.closest("[data-id]").dataset;
      const test = Object.fromEntries(new FormData(form));
      await press(`test_${id}`, id, "test", () => api.startTest(id, test));
      const item = place(id);           // an idea on test sale has its own list
      if (item) item.scrollIntoView({ block: "nearest" });
      return;
    }
    if (form.dataset.form === "launches") {
      const { id } = form.closest("[data-id]").dataset;
      const numbers = Object.fromEntries(new FormData(form));
      press(`launches_${id}`, id, "launches", () => api.saveLaunches(id, numbers));
      return;
    }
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
    if (e.target.dataset.rule) {
      answer(e.target.closest("[data-id]").dataset.id, e.target.dataset.rule, e.target.value);
      return;
    }
    if (e.target.type !== "file" || !e.target.files.length) return;
    const item = e.target.closest("[data-id]");
    const { id } = item.dataset;
    const [{ file }, picked, files] = [e.target.dataset, [...e.target.files], new FormData()];
    for (const f of picked) files.append("files", f);
    e.target.value = "";
    if (file === "ads") {
      const { currency } = data.candidates.find((c) => String(c.id) === id);
      const box = () => place(id).querySelector("[data-about=ads]");
      say("正在读取…", true, box());
      const read = await send(e.target.previousElementSibling, () => api.importAcqAds(picked, currency), box());
      if (read && await load()) {
        say(esc(`已读入${read.reports.map((r) => `${r.label}（${r.date_from} 到 ${r.date_to}）`).join("、")}。`), true, box());
      }
      return;
    }
    if (file === "market") {
      press(`market_${id}`, id, "market", () => api.importMarket(id, files));
      return;
    }
    const out = await send(item.querySelector(".acq-answers [data-do=upload]"), () => api.importCandidateTrends(id, files),
      item.querySelector(":scope > .acq-msg"));
    if (!out || !await load()) return;
    const now = place(id);              // the answer may have moved it in the list
    say(esc(`已读取「${out.words.join("」「")}」的走势。`), true, now.querySelector(":scope > .acq-msg"));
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
    else if (what === "clear-market") {
      if (window.confirm(`清除「${c.name}」的 Amazon 市场数据？上传的文件和填的两个数都会删除。`)) {
        press(`market_${c.id}`, String(c.id), "market", () => api.clearMarket(c.id));
      }
    }
    else if (what === "hand-over") press(`costs_${c.id}`, String(c.id), "costs", () => api.handOver(c.id));
    else if (what === "clear-test") {
      if (window.confirm(`取消「${c.name}」的试卖？ASIN 和开始日期会清掉，广告报告不会删除。`)) {
        press(`test_${c.id}`, String(c.id), "test", () => api.clearTest(c.id));
      }
    }
    else if (what === "delete" && window.confirm(`从候选清单删除「${c.name}」？填过的成本会一起删除。`)) {
      if (await send(button, () => api.deleteCandidate(c.id)) && await load()) onChange();
    }
  });

  // What the list says in one sentence, for the title of a page.
  function headline() {
    if (!data) return "";
    const list = data.candidates.filter((c) => !c.test.started), sale = data.candidates.length - list.length;
    const ready = list.filter((c) => ["try", "go", "papers"].includes(c.verdict.answer)).length;
    const parts = [list.length && `${list.length} 个候选商品`, ready && `${ready} 个可以往下走`, sale && `${sale} 个正在试卖`].filter(Boolean);
    return parts.length ? `${parts.join("，")}。` : "先找一个想卖的商品。";
  }

  // A form the seller may be typing in stays; saving it loads the list again.
  return { el, headline, refresh: () => (el.querySelector("form:not([data-form])") ? null : load()) };
}
