// ===========================================================================
// acquisition_creators.js — 获客: the HTML of 达人利润榜 (TikTok Shop).
//
// Python works out each creator's profit and words the reason (GET /api/acquisition/creators);
// this only lays it out. acquisition.js owns the listeners.
// ===========================================================================
import { act, esc, factsHTML, rowHTML } from "../components.js";
import { answered, costBadge, CREATOR_LOOK, day, money, said } from "./acquisition_ads.js";

const num = (n) => Number(n).toLocaleString("zh-CN");
const pct = (n) => (n == null ? "—" : `${n}%`);

function uploadHTML(currencies, hasData) {
  return `<div class="acq-tools">
      <button type="button" class="${hasData ? "ghost-btn" : "run-btn"}" data-act="orders-pick">上传联盟订单</button>
      <label class="acq-inline">文件币种
        <select class="field-input" id="acqOrdersCurrency"><option value="">按文件里写的</option>
          ${currencies.map((c) => `<option>${esc(c)}</option>`).join("")}</select></label>
      <input type="file" accept=".xlsx,.csv" class="acq-orders-file" multiple hidden>
      ${hasData ? `<a class="acq-link" href="/api/acquisition/creators/export" download>下载表格</a>` : ""}
    </div>
    <div class="acq-msg" role="status"></div>
    <details class="acq-more"${hasData ? "" : " open"}><summary>怎么下载联盟订单</summary>
      <ol class="acq-notes">
        <li>在 TikTok Shop 卖家中心打开「联盟营销」，进入「联盟订单」。</li>
        <li>日期选最近 90 天，状态选全部，然后导出。</li>
        <li>下载后直接上传，不要先用 Excel 打开保存：Excel 会改掉订单 ID 的最后几位。</li>
      </ol>
      <p class="muted acq-id">以后每周上传一次。重复的订单会自动更新成最新的结算和退款状态，买家信息不会保存。</p>
    </details>`;
}

// The order file does not list free samples, so the seller enters them.
function samplesHTML(data, products) {
  const known = [...new Set([...data.creators, ...data.few].map((c) => c.creator))];
  return `<details class="acq-more"><summary>登记寄出的样品</summary>
      <p class="muted">联盟订单里没有样品。填最近 ${esc(data.judge_days)} 天一共寄了几个，样品成本就会从这个达人的利润里扣掉。填 0 可以清除。</p>
      <form class="acq-samples acq-dates" novalidate>
        <label class="acq-inline">达人 <input class="field-input" name="creator" list="acqCreators"
          placeholder="用户名" autocomplete="off" autocapitalize="off"></label>
        <datalist id="acqCreators">${known.map((c) => `<option value="${esc(c)}"></option>`).join("")}</datalist>
        <label class="acq-inline">商品 <select class="field-input" name="product">${products.map((p) =>
          `<option value="${esc(p.id)}">${esc([p.name || p.product_id, p.sku].filter(Boolean).join(" · "))}</option>`).join("")}</select></label>
        <label class="acq-inline">样品数 <input class="field-input acq-short" name="samples" inputmode="numeric" autocomplete="off"></label>
        <button type="submit" class="ghost-btn">保存</button></form></details>`;
}

// What the profit is made of, so the seller can check it.
function factsOf(c) {
  return [["销售额", esc(money(c.sales, c.currency))], ["已结算", `${esc(num(c.orders))} 单`],
    c.refunded && ["退款", `${esc(num(c.refunded))} 件`],
    c.commission_pct != null && ["佣金", esc(pct(c.commission_pct))],
    c.samples && ["样品", `${esc(num(c.samples))} 个`],
    c.cost != null && ["每件成本", `${esc(money(c.cost, c.currency))}${c.guessed ? "<small>几个规格里按利润最低的算</small>" : ""}`],
    c.pending && ["待结算", `${esc(num(c.pending))} 单`]].filter(Boolean);
}

// Why there is no profit to show, for a product without costs or in another currency.
function lackText(c) {
  const what = c.lacking.slice(0, 3).join("、") + (c.lacking.length > 3 ? ` 等 ${c.lacking.length} 个商品` : "");
  return c.reason === "currency" ? `订单是 ${c.currency}，而成本表里 ${what} 用的是别的币种，算不出利润。`
    : `${what} 还没填好成本，算不出利润。`;
}

function creatorRow(c) {
  const p = c.product;
  const marks = [c.hold && `<span class="td-badge td-badge-stale">${esc(c.hold)}</span>`, costBadge(c),
    c.samples && c.samples_stale && `<span class="td-badge td-badge-stale">样品数是 ${esc(c.samples_age_days)} 天前填的</span>`]
    .filter(Boolean).join(" ");
  return rowHTML({ act: act(c.label, c.answer || !(c.verdict in CREATOR_LOOK) ? "off" : CREATOR_LOOK[c.verdict]),
    name: `@${c.creator}`, mark: marks + answered(c), why: c.reason ? lackText(c) : c.why, value: money(c.profit, c.currency), unit: "利润，未含广告费",
    more: `${c.how ? `<p>${esc(c.how)}</p>` : ""}${c.reason ? `<p><a href="/acquisition" data-nav>去成本表</a></p>` : ""}${factsHTML(factsOf(c))}
      ${p.product_id ? `<p class="muted">${esc(p.name || p.product_id)}${p.count > 1 ? ` 等 ${esc(p.count)} 个商品` : ""}</p>` : ""}${c.fix ? said(c) : ""}` });
}

const tableHTML = (rows) => `<div class="rows">${rows.map(creatorRow).join("")}</div>`;

function handledHTML(handled) {
  if (!handled.length) return "";
  return `<details class="acq-more"><summary>处理记录（${handled.length}）</summary>
      <div class="rows">${handled.map((a) => `<div>${act(a.label, "off")}
        <span><b>@${esc(a.creator)}</b><small>${esc(a.verdict)}${a.rate == null ? "" : ` 到 ${esc(a.rate)}%`}</small>
          <small>${esc(day(a.decided_on))}${a.snooze_until ? `，${esc(day(a.snooze_until))} 再提醒` : ""}</small></span>
        <button type="button" class="link-btn" data-act="undo" data-id="${esc(a.id)}">撤销</button></div>`).join("")}</div>
    </details>`;
}

export function creatorsHTML(data, products, currencies) {
  const some = data.creators.length || data.few_count;
  const head = `<h2>达人利润榜</h2>
    <p class="muted">按你真正赚到的钱给达人排名：卖得最多的达人，不一定让你赚得最多。退款的货和样品按成本全部损失计算。</p>
    ${uploadHTML(currencies, Boolean(data.to))}${products.length ? samplesHTML(data, products) : ""}`;
  if (!some && !data.to) return `<section class="card">${head}</section>`;
  const notes = [
    data.to && `<li>按 ${esc(day(data.from))} 到 ${esc(day(data.to))} 的订单判断，只算已结算的；待结算的订单还可能退款，先不算。${data.stale
      ? `<span class="acq-why">数据已经 ${esc(data.age_days)} 天没更新，请上传新的文件。</span>` : ""}</li>`,
    "<li>TikTok 的文件里没有每个达人的广告费，所以利润都没有扣广告费。</li>",
    data.unknown.length && `<li class="acq-why">这些结算状态还不认识，先按待结算处理：${esc(data.unknown.slice(0, 5).join("、"))}。</li>`,
  ].filter(Boolean).join("");
  return `<section class="card">${head}
      <ul class="acq-notes">${notes}</ul>
      ${data.creators.length ? tableHTML(data.creators) : `<p class="acq-block">还没有达人满 ${esc(data.min_orders)} 个已结算的订单。</p>`}
      ${data.more ? `<p class="muted acq-id">还有 ${esc(data.more)} 个达人，在下载的表格里。</p>` : ""}
      ${data.few_count ? `<details class="acq-more"><summary>数据不足（${esc(data.few_count)}）</summary>
        ${tableHTML(data.few)}
        ${data.few_count > data.few.length ? `<p class="muted acq-id">还有 ${esc(data.few_count - data.few.length)} 个，在下载的表格里。</p>` : ""}</details>` : ""}
      ${handledHTML(data.handled)}
      ${data.to ? `<p class="acq-block"><button type="button" class="link-btn acq-del" data-act="orders-clear">清空达人订单</button>
        <span class="muted acq-id">传错店铺时用。成本表、样品和处理记录会保留。</span></p>` : ""}
    </section>`;
}
