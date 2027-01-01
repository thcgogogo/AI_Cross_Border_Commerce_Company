// ===========================================================================
// acquisition.js — 获客: winning more customers for products the seller already sells.
//
// /acquisition (获客) holds the 产品成本表 and each product's 获客上限, the most it can spend to win one
// order and still keep the profit the seller chose: a name typed on the line starts a product, each
// product is a row with that one figure. Every platform has a page of its own whose title says what
// waits there: Amazon finds out why a product sells less (acquisition_traffic.js),
// judges search terms by the limit (acquisition_ads.js) and turns it into ACOS targets;
// TikTok Shop ranks creators by profit (acquisition_creators.js), says who to write to today
// (acquisition_outreach.js, a card with its own listeners) and splits the limit between creator
// commission and ads. 发现新品 (acquisition_ideas.js and acquisition_discover.js, cards of
// their own) is about products the seller does not sell yet. Python computes every number
// (GET /api/acquisition, …/ads, …/traffic, …/creators, …/discover); this view lays them out
// and sends the seller's inputs back.
// ===========================================================================
import * as api from "../api.js";
import { act, esc, factsHTML, phrases, rowHTML, skeleton } from "../components.js";
import { renderErrorState, isAuthError, requestLogin } from "../errors.js";
import { cityOf } from "../market.js";
import { adsHTML, costBadge, day, errorHTML, money, resultsHTML, weeklyHTML } from "./acquisition_ads.js";
import { creatorsHTML } from "./acquisition_creators.js";
import { discoverCard } from "./acquisition_discover.js";
import { ideasCard } from "./acquisition_ideas.js";
import { outreachCard } from "./acquisition_outreach.js";
import { trafficHTML } from "./acquisition_traffic.js";

const NUMBER_FIELDS = [
  // [field, label, unit ("" = the currency), hint, optional]
  ["price", "售价", "", "买家实际付的价格，扣除折扣后"],
  ["product_cost", "商品成本", "", "每件的采购价"],
  ["shipping_cost", "运费和履约", "", "每单的头程、仓储、配送合计"],
  ["fee_pct", "平台费率", "%", "平台按售价收的佣金，请看你的结算单"],
  ["keep_profit", "每单想留的利润", "", "付完广告和佣金后，你想剩下多少"],
  ["refund_pct", "退款率", "%", "不填按 0 算", true],
  ["stock", "库存", "件", "", true],
];

// ---- formatting -------------------------------------------------------------
const pct = (n) => (n == null ? "—" : `${n}%`);
const times = (n) => Number(n).toFixed(2);

const productTitle = (p) => p.name || p.product_id;

const metaText = (p, idLabel, platform = "") => [platform, `${idLabel} ${p.product_id}`, p.sku && `SKU ${p.sku}`].filter(Boolean).join(" · ");

// Why a product has no limit, in words. Empty when it has one.
function problem(p) {
  const l = p.limit;
  if (l.state === "missing") return `还没填：${l.missing.join("、")}`;
  if (l.state === "loss") {
    return l.kept < 0 ? `不花广告费，每单也亏 ${money(-l.kept, p.currency)}` : "不花广告费，每单也不赚钱";
  }
  if (l.state === "no_room") return `每单只赚 ${money(l.kept, p.currency)}，不够你想留的利润`;
  return "";
}

// ---- 获客: the cost sheet ------------------------------------------------------
const FEW = 8;                        // more products than this fold away

function productRow(p, platform) {
  const why = problem(p);
  return rowHTML({ act: act(why ? (p.limit.state === "missing" ? "没填完" : p.limit.state === "loss" ? "亏钱" : "利润不够") : "算好了", why ? (p.limit.state === "missing" ? "off" : "bad") : ""),
    name: productTitle(p), mark: costBadge(p), why: why || metaText(p, platform.id_label, platform.label), value: money(p.limit.spend, p.currency), unit: "每单最多花",
    attrs: ` data-row="${esc(p.id)}" data-thing="product:${esc(p.id)}"`, more: `${factsHTML([["售价", esc(money(p.price, p.currency))], ["成本合计", esc(money(p.limit.other_costs, p.currency))],
      ["想留利润", esc(money(p.keep_profit, p.currency))], ["占售价", esc(pct(p.limit.limit_pct))]])}
      ${why ? `<p class="muted">${esc(metaText(p, platform.id_label, platform.label))}</p>` : ""}
      <div class="acq-answers"><button type="button" class="link-btn" data-act="edit">编辑</button>
        <button type="button" class="link-btn" data-act="delete">删除</button></div>` });
}

function sheetHTML(data) {
  const platform = Object.fromEntries(data.platforms.map((p) => [p.key, p]));
  const rows = data.products.map((p) => productRow(p, platform[p.platform]));
  const rest = rows.slice(FEW);
  return `<section class="card">
      <h2 class="sr">产品成本表</h2>
      <div class="rows">${rows.slice(0, FEW).join("")}</div>
      ${rest.length ? `<details class="acq-more" data-keep="products"><summary>还有 ${rest.length} 个商品</summary><div class="rows">${rest.join("")}</div></details>` : ""}
      <p class="sample">「每单最多花」= 售价 − 所有成本 − 你想留的利润，广告费和达人佣金都从这里出。有退款时，退掉的订单按成本全部损失计算。</p>
    </section>`;
}

// The title and the line a new product is typed on. The rest of its costs is asked for in the form.
function sheetHeadHTML(data) {
  const bad = data.products.filter(problem).length, n = data.products.length;
  const title = !n ? "先填商品成本。" : bad ? `${n} 个商品里，${bad} 个还不能花钱拿单。` : `${n} 个商品，每单最多花多少都算好了。`;
  return `<h1>${phrases(title)}</h1>
    <p class="say">${n ? "想推广新的商品，先在这里写名称。" : "填好售价、成本和你想留的利润，就能看到每个商品最多能花多少钱拿一单。"}</p>
    <form id="make" autocomplete="off" novalidate><div class="stage" data-stage></div>
      <label class="sr" for="acqNew">商品名称</label>
      <input id="acqNew" name="name" data-touch maxlength="255" placeholder="500 毫升不锈钢保温杯" enterkeyhint="next">
      <div class="acts"><button type="submit" class="go">填成本</button>
        <button type="button" class="quiet" data-act="import">从文件导入</button></div></form>
    <p class="sample"><a href="/api/acquisition/template" download>下载 Excel 模板</a></p>
    <input type="file" accept=".xlsx,.csv" class="acq-file" hidden>`;
}

function formHTML(data, p, name) {
  const v = (f) => esc(p && p[f] != null ? p[f] : f === "name" && name ? name : "");
  const platform = p ? p.platform : data.platforms[0].key;
  const currency = p ? p.currency : (data.products[0] || {}).currency || data.currencies[0];
  const option = (value, text, on) => `<option value="${esc(value)}"${on ? " selected" : ""}>${esc(text)}</option>`;
  const field = (name, label, inner, hint) => `<div class="field">
      <label class="field-label" for="acq_${name}">${label}</label>${inner}
      ${hint ? `<span class="muted acq-hint">${esc(hint)}</span>` : ""}</div>`;
  const input = (name, attrs = "") =>
    `<input class="field-input" id="acq_${name}" name="${name}" value="${v(name)}" autocomplete="off" ${attrs}>`;
  return `<form class="card acq-form" novalidate>
      <div class="acq-grid">
        ${field("name", `商品名称 <span class="field-optional">选填</span>`, input("name"))}
        ${field("platform", "平台", `<select class="field-input" id="acq_platform" name="platform">
          ${data.platforms.map((x) => option(x.key, x.label, x.key === platform)).join("")}</select>`)}
        ${field("product_id", `<span data-id-label></span>`, input("product_id"), " ")}
        ${field("sku", `SKU <span class="field-optional">选填</span>`, input("sku"), "同一商品有多个规格、成本不同时填")}
        ${field("currency", "币种", `<select class="field-input" id="acq_currency" name="currency">
          ${data.currencies.map((c) => option(c, c, c === currency)).join("")}</select>`, "下面的金额都用这个币种")}
        ${NUMBER_FIELDS.map(([f, label, unit, hint, optional]) => field(f,
          `${label}${unit ? `（${unit}）` : ""}${optional ? ' <span class="field-optional">选填</span>' : ""}`,
          input(f, 'inputmode="decimal"'), hint)).join("")}
      </div>
      <div class="acq-msg form-error" role="alert"></div>
      <div class="acts">
        <button type="submit" class="run-btn">保存</button>
        <button type="button" class="ghost-btn" data-act="cancel">取消</button>
      </div>
    </form>`;
}

// ---- Amazon: ACOS targets --------------------------------------------------------
function amazonHTML(products, idLabel) {
  const rows = products.map((p) => {
    const l = p.limit, why = problem(p);
    return rowHTML({ act: act(why ? "先别投" : "可以投", why ? "bad" : ""), name: productTitle(p), mark: costBadge(p), why: why || metaText(p, idLabel),
      value: pct(l.limit_pct), unit: "目标 ACOS", more: `${factsHTML([["保本 ACOS", esc(pct(l.break_even_pct))], ["每单最多花", esc(money(l.spend, p.currency))]])}
        ${why ? `<p class="muted">${esc(metaText(p, idLabel))}</p>` : ""}` });
  }).join("");
  return `<section class="card">
      <h2>广告 ACOS 上限</h2>
      <p class="muted">ACOS 是广告花费占广告销售额的比例。在广告后台按下面的数字设目标：不超过「目标 ACOS」，每单能留下你想要的利润；超过「保本 ACOS」，广告带来的订单就在亏钱。</p>
      <div class="rows">${rows}</div>
    </section>`;
}

// ---- TikTok Shop: 佣金 + 广告上限 ----------------------------------------------------
// `fact` is what the affiliate orders say about this product's last 30 days, if anything.
function tiktokHTML(products, idLabel, p, fact) {
  const why = problem(p);
  const v = (f) => esc(p[f] != null ? p[f] : fact && fact[f] != null ? fact[f] : "");
  const period = fact && `${day(fact.from)} 到 ${day(fact.to)}`;
  return `<section class="card">
      <h2>佣金 + 广告上限</h2>
      <p class="muted">GMV Max 会把达人带来的订单和自然订单也算进广告回报（ROI），但不会扣掉你付给达人的佣金。填好佣金，就能算出 ROI 目标该设多少才不会花掉利润。</p>
      <div class="field"><label class="field-label" for="acqPick">商品</label>
        <select class="field-input" id="acqPick">${products.map((x) =>
          `<option value="${esc(x.id)}"${x.id === p.id ? " selected" : ""}>${esc(productTitle(x))}（${esc(
            [x.product_id, x.sku].filter(Boolean).join(" · "))}）</option>`).join("")}</select></div>
      ${why ? `<p class="acq-why acq-block">${esc(why)}。<a href="/acquisition" data-nav>去成本表修改</a></p>` : `
      <p class="acq-block">这个商品每单最多花 <b>${esc(money(p.limit.spend, p.currency))}</b>，占售价 ${esc(pct(p.limit.limit_pct))}。
        ${p.costs_stale ? `<span class="td-badge td-badge-stale">成本 ${esc(p.costs_age_days)} 天没更新</span>` : ""}</p>
      <form class="acq-calc" novalidate>
        <div class="acq-grid">
          <div class="field"><label class="field-label" for="acqCommission">达人佣金（%）</label>
            <input class="field-input" id="acqCommission" name="commission_pct" value="${v("commission_pct")}"
              inputmode="decimal" autocomplete="off">
            <span class="muted acq-hint">${fact && fact.commission_pct != null
              ? `你付给达人的佣金比例。${esc(period)} 的联盟订单里，平均是 ${esc(pct(fact.commission_pct))}` : "你付给达人的佣金比例"}</span></div>
          <div class="field"><label class="field-label" for="acqShare">达人订单占比（%）</label>
            <input class="field-input" id="acqShare" name="creator_share_pct" value="${v("creator_share_pct")}"
              inputmode="decimal" autocomplete="off">
            <span class="muted acq-hint">最近 30 天，达人带来的销售额占这个商品总销售额的比例</span></div>
          ${fact ? `<div class="field"><label class="field-label" for="acqTotal">或者填总销售额，自动算占比 <span class="field-optional">选填</span></label>
            <input class="field-input" id="acqTotal" name="total_sales" inputmode="decimal" autocomplete="off">
            <span class="muted acq-hint">${esc(period)}，达人带来了 ${esc(money(fact.sales, p.currency))}。请在卖家中心查这个商品同一段时间的总销售额</span></div>` : ""}
        </div>
        <div class="acq-msg form-error" role="alert"></div>
        <div class="acts"><button type="submit" class="ghost-btn">计算</button></div>
      </form>
      ${resultHTML(p)}`}
    </section>
    ${products.length > 1 ? tiktokListHTML(products, idLabel) : ""}`;
}

function resultHTML(p) {
  const t = p.tiktok;
  if (p.commission_pct == null || p.creator_share_pct == null) return "";
  const lead = t.state === "no_ads"
    ? `<div class="acq-result"><p class="sample">GMV Max 目标 ROI</p><p class="big m">先别投广告</p>
        <p>达人佣金已经用完了获客预算。先降低佣金，或提高售价、降低成本。</p></div>`
    : `<div class="acq-result"><p class="sample">GMV Max 目标 ROI，不低于</p><p class="big m">${esc(times(t.target))}</p>
        <p>付完佣金后，广告费最多占这个商品全部销售额的 ${esc(pct(t.ad_pct))}。</p></div>`;
  const notes = [
    t.commission_over && `<li class="acq-why">佣金 ${esc(pct(p.commission_pct))} 超过了上限 ${esc(pct(t.max_commission_pct))}，达人带来的每一单都留不下你想要的利润。</li>`,
    p.commission_pct > 0 && p.creator_share_pct > 0 && `<li>如果设目标时没算佣金，只设 ${esc(times(t.combined_target))}，平均每单${t.kept_if_ignored < 0 ? `会亏 ${esc(money(-t.kept_if_ignored, p.currency))}`
        : `只剩 ${esc(money(t.kept_if_ignored, p.currency))}`}，而不是 ${esc(money(p.keep_profit, p.currency))}。</li>`,
    `<li>如果广告后台能选「广告 + 达人」的综合 ROI 目标，佣金已经算在里面，设 ${esc(times(t.combined_target))} 就行。</li>`,
    `<li>完全不投广告时，佣金最高可以给到 ${esc(pct(t.max_commission_pct))}。</li>`,
  ].filter(Boolean).join("");
  return `${lead}<ul class="acq-notes">${notes}</ul>`;
}

function tiktokListHTML(products, idLabel) {
  const rows = products.map((p) => {
    const t = p.tiktok;
    const why = problem(p) || (t.state === "no_ads" ? "先别投广告" : t.target == null ? "还没填佣金" : "");
    return rowHTML({ act: act(why ? "还不能设" : "可以设", why ? "off" : ""), name: productTitle(p), mark: costBadge(p), why: why || metaText(p, idLabel),
      value: t.target == null ? "—" : times(t.target), unit: "目标 ROI", more: factsHTML([["每单最多花", esc(money(p.limit.spend, p.currency))],
        ["达人佣金", esc(pct(p.commission_pct))], ["达人订单占比", esc(pct(p.creator_share_pct))]]) });
  }).join("");
  return `<section class="card"><h2>全部 TikTok Shop 商品</h2><div class="rows">${rows}</div></section>`;
}

const dueHTML = (n) => (n ? `<section class="card"><h2>${phrases(`今天有 ${n} 位 TikTok 达人要联系。`)}</h2>
    <div class="acts"><a class="quiet s" href="/acquisition/tiktok" data-nav>去看名单</a></div></section>` : "");

// ---- the title of a platform's page: what waits there ----------------------------------
function amazonTitle(ads, traffic) {
  const terms = ads.terms.filter((t) => t.verdict !== "watch" && !t.answer).length;
  const losing = traffic.products.filter((p) => p.fix && !p.answer).length;
  if (!ads.markets.length && !traffic.now) return ["上传报告，看清楚广告费花在哪。", false];
  const say = [terms && `${terms} 个搜索词要处理`, losing && `${losing} 个商品在流失买家`].filter(Boolean);
  return say.length ? [`${say.join("，")}。`, true] : ["按现有的报告，没有要处理的事。", false];
}

function tiktokTitle(creators, due) {
  if (!creators.creators.length && !creators.few_count && !creators.to && !due) return ["上传联盟订单，看清楚谁在帮你赚钱。", false];
  const n = creators.creators.filter((c) => c.fix && !c.answer).length;
  const say = [n && `${n} 个达人要处理`, due && `今天要联系 ${due} 位`].filter(Boolean);
  return say.length ? [`${say.join("，")}。`, true] : ["今天没有要处理的达人。", false];
}

// ---------------------------------------------------------------------------
export async function mount(el, ctx) {
  const tab = ctx.params.tab;
  let data = null;
  let ads = null;         // 广告词清理, on the Amazon tab only
  let traffic = null;     // 流失诊断, on the Amazon tab only
  let creators = null;    // 达人利润榜, on the TikTok Shop tab only
  let shown = null;       // the verdict its filter shows
  let picked = null;      // the TikTok product in the calculator
  // These keep their own element, so redrawing the tab never loses typed text.
  const outreach = tab === "tiktok" ? outreachCard({ onSamples: () => load() }) : null;
  const discover = tab === "discover" ? discoverCard({ onChange: () => { ideas.refresh(); headDiscover(); } }) : null;
  const ideas = discover && ideasCard({ onAdded: async () => { await discover.refresh(); headDiscover(); } });

  el.innerHTML = `<div class="page acq" data-camera="${tab ? "answer" : "assets"}"><div id="acqHead">${skeleton()}</div>
    <div id="acqBody" class="cover"></div></div>`;
  const page = el.firstElementChild;
  const head = el.querySelector("#acqHead");
  const body = el.querySelector("#acqBody");

  // A title that says what waits here, and the city whose money it is about.
  function drawHead(title, sentence, city = "") {
    page.dataset.city = city;
    head.innerHTML = `<h1>${phrases(title)}</h1><p class="say">${esc(sentence)}</p><div class="stage" data-stage></div>`;
  }
  const headDiscover = () => {
    drawHead(discover.headline() || "发现新品", "先花时间查清楚，再决定要不要花钱进货。", /可以|试卖/.test(discover.headline()) ? cityOf("US") : "");
  };

  const load = async () => {
    try {
      [data, ads, traffic, creators] = await Promise.all([api.getAcquisition(),
        tab === "amazon" ? api.getAcqAds() : null, tab === "amazon" ? api.getAcqTraffic() : null,
        tab === "tiktok" ? api.getAcqCreators() : null]);
    } catch (e) {
      head.innerHTML = "<h1>获客</h1>";
      renderErrorState(body, e, load);
      return false;
    }
    if (!el.isConnected || !body.isConnected) return false;
    draw();
    if (outreach && outreach.el.isConnected) outreach.refresh(creators.creators);
    if (discover) {
      ideas.refresh();
      Promise.resolve(discover.refresh()).then(headDiscover);
    }
    return true;
  };

  function draw() {
    const mine = data.platforms.filter((p) => data.products.some((x) => x.platform === p.key));
    const platform = data.platforms.find((p) => p.key === tab);
    if (discover) {
      if (!discover.el.isConnected) { headDiscover(); body.replaceChildren(discover.el, ideas.el); }
      return;
    }
    if (!platform) {
      const typed = head.querySelector("#acqNew");
      if (!typed) head.innerHTML = sheetHeadHTML(data);
      else {                                                // what is being typed stays
        const { value } = typed;
        head.innerHTML = sheetHeadHTML(data);
        head.querySelector("#acqNew").value = value;
      }
      page.dataset.camera = "assets";
      body.innerHTML = `<div class="acq-msg" role="status"></div>${data.products.length
        ? sheetHTML(data) + weeklyHTML(data.actions, mine) + dueHTML(data.creators_due) : ""}${resultsHTML(data.results)}`;
      return;
    }
    const products = data.products.filter((p) => p.platform === tab);
    if (!products.length) {
      drawHead(`还没有 ${platform.label} 的商品。`, "先填商品成本，才知道每单最多能花多少。");
      body.innerHTML = `<div class="acts"><a class="go" href="/acquisition" data-nav>去填商品成本</a></div>`;
      return;
    }
    const [title, found] = tab === "tiktok" ? tiktokTitle(creators, data.creators_due) : amazonTitle(ads, traffic);
    drawHead(title, tab === "tiktok" ? "按你真正赚到的钱看达人，再决定佣金和广告给多少。" : "先处理亏得多的，改好后回来点「已做」。",
      found ? cityOf(products[0].currency) : "");
    if (tab === "tiktok") {
      if (!products.some((p) => p.id === picked)) {
        picked = (products.find((p) => p.limit.state === "ok") || products[0]).id;
      }
      body.innerHTML = creatorsHTML(creators, products, data.currencies)
        + tiktokHTML(products, platform.id_label, products.find((p) => p.id === picked), creators.shares[picked]);
      body.firstElementChild.after(outreach.el);
    } else {
      const first = ads.verdicts.find((v) => ads.counts[v.key]) || ads.verdicts[0];
      body.innerHTML = adsHTML(ads, data.currencies, shown || first.key) + trafficHTML(traffic, products)
        + amazonHTML(products, platform.id_label);
    }
  }

  function say(html, ok = false, near = body) {
    const box = near.querySelector(".acq-msg") || body.querySelector(".acq-msg");
    if (box) { box.innerHTML = html; box.className = `acq-msg ${ok ? "form-ok" : "form-error"}`; }
  }

  function openForm(p, name = "") {
    page.dataset.camera = "soon";
    page.dataset.city = "";
    head.innerHTML = `<h1>${esc(p ? productTitle(p) : name || "添加商品")}</h1>
      <p class="say">不知道的可以先空着，页面会告诉你还差什么。</p><div class="stage flat" data-stage></div>`;
    body.innerHTML = formHTML(data, p, name);
    window.scrollTo(0, 0);
    const form = body.querySelector("form");
    form.dataset.id = p ? p.id : "";
    const describeId = () => {
      const platform = data.platforms.find((x) => x.key === form.elements.platform.value);
      form.querySelector("[data-id-label]").textContent = platform.id_label;
      form.elements.product_id.closest(".field").querySelector(".acq-hint").textContent = platform.id_hint;
    };
    describeId();
    form.elements.platform.addEventListener("change", describeId);
    form.elements[p ? "price" : "product_id"].focus({ preventScroll: true });
  }

  // Runs one server call with its button disabled; shows the error where the seller is looking.
  async function send(button, call) {
    if (button) button.disabled = true;
    try {
      return await call();
    } catch (e) {
      if (isAuthError(e)) requestLogin();
      say(errorHTML(e), false, (button && button.closest(".card")) || body);
      return null;
    } finally {
      if (button) button.disabled = false;
    }
  }

  page.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-act]");
    if (!btn || !data) return;
    const row = btn.closest("[data-row]");
    const p = row && data.products.find((x) => x.id === Number(row.dataset.row));
    const act = btn.dataset.act;
    if (act === "edit") openForm(p);
    else if (act === "cancel") { head.replaceChildren(); draw(); window.scrollTo(0, 0); }
    else if (act === "import") head.querySelector(".acq-file").click();
    else if (act === "delete" && window.confirm(`从成本表删除「${productTitle(p)}」？`)) {
      if (await send(btn, () => api.deleteAcqProduct(p.id))) await load();
    } else if (act === "ads-pick") body.querySelector(".acq-ads-file").click();
    else if (act === "traffic-pick") {
      if (btn.dataset.from) {
        body.querySelector("#acqFrom").value = btn.dataset.from;
        body.querySelector("#acqTo").value = btn.dataset.to;
        body.querySelector("#acqAsin").value = "";
      }
      body.querySelector(".acq-traffic-file").click();
    } else if (act === "traffic-delete") {
      const { kind, from, to, product } = btn.dataset;
      if (window.confirm(`删除 ${day(from)} 到 ${day(to)} 的这份报告？`)
        && await send(btn, () => api.deleteAcqTraffic({ kind, from, to, product_id: product }))) await load();
    }
    else if (act === "filter") { shown = btn.dataset.verdict; draw(); }
    else if (["done", "declined", "later"].includes(act)) {
      if (await send(btn, () => api.decideAcqActions([btn.dataset.key], act))) await load();
    } else if (act === "undo") {
      if (await send(btn, () => api.undoAcqAction(btn.dataset.id))) await load();
    } else if (act === "all-done") {
      const verdict = body.querySelector(".acq-filter .on").dataset.verdict;
      const keys = ads.terms.filter((t) => t.verdict === verdict && !t.answer).map((t) => t.key);
      if (window.confirm(`确认这 ${keys.length} 个词都已经在 Amazon 改好了？`)
        && await send(btn, () => api.decideAcqActions(keys, "done"))) await load();
    } else if (act === "orders-pick") body.querySelector(".acq-orders-file").click();
    else if (act === "orders-clear" && window.confirm("清空已上传的达人订单？之后需要重新上传。")) {
      if (await send(btn, () => api.clearAcqCreators())) await load();
    } else if (act === "ads-clear" && window.confirm("清空已上传的广告数据？之后需要重新上传报告。")) {
      if (await send(btn, () => api.clearAcqAds())) await load();
    }
  });

  page.addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.target;
    if (form.id === "make") { openForm(null, form.elements.name.value.trim()); return; }
    const values = Object.fromEntries(new FormData(form));
    const button = form.querySelector("[type=submit]");
    if (form.classList.contains("acq-brand")) {
      if (await send(button, () => api.saveAcqBrand(values.words)) && await load()) {
        say("品牌词已保存。", true, body.querySelector(".acq-brand").closest(".card"));
      }
      return;
    }
    if (form.classList.contains("acq-samples")) {
      if (await send(button, () => api.saveAcqSamples(values)) && await load()) {
        say(esc(`已保存 @${values.creator.trim().replace(/^@/, "")} 的样品数。`), true,
          body.querySelector(".acq-orders-file").closest(".card"));
      }
      return;
    }
    const out = await send(button, () => (form.classList.contains("acq-calc")
      ? api.saveAcqTiktok(picked, values) : api.saveAcqProduct(form.dataset.id, values)));
    if (!out) return;
    if (!form.classList.contains("acq-calc")) { head.replaceChildren(); window.scrollTo(0, 0); }
    await load();
  });

  page.addEventListener("change", async (e) => {
    if (e.target.id === "acqPick") {
      picked = Number(e.target.value);
      draw();
    } else if (e.target.classList.contains("acq-file") && e.target.files[0]) {
      const form = new FormData();
      form.append("file", e.target.files[0]);
      e.target.value = "";          // the same file can be chosen again after a fix
      const out = await send(head.querySelector('[data-act="import"]'), () => api.importAcqProducts(form));
      if (out && await load()) {
        const ignored = out.ignored_columns.length ? `没有用到的列：${out.ignored_columns.join("、")}。` : "";
        say(esc(`已导入：新增 ${out.added} 个，更新 ${out.updated} 个。${ignored}`), true);
      }
    } else if (e.target.classList.contains("acq-traffic-file") && e.target.files.length) {
      const form = new FormData();
      for (const file of e.target.files) form.append("files", file);
      form.append("date_from", body.querySelector("#acqFrom").value);
      form.append("date_to", body.querySelector("#acqTo").value);
      form.append("product_id", body.querySelector("#acqAsin").value);
      e.target.value = "";
      say("正在读取…", true);
      const out = await send(body.querySelector('[data-act="traffic-pick"]'), () => api.importAcqTraffic(form));
      if (out && await load()) {
        say(esc(`已读入${out.reports.map((r) => `${r.label}（${r.date_from} 到 ${r.date_to}）`).join("、")}。`), true);
      }
    } else if (e.target.classList.contains("acq-orders-file") && e.target.files.length) {
      const form = new FormData();
      for (const file of e.target.files) form.append("files", file);
      form.append("currency", body.querySelector("#acqOrdersCurrency").value);
      const card = () => body.querySelector(".acq-orders-file").closest(".card");
      e.target.value = "";
      say("正在读取…", true, card());
      const out = await send(body.querySelector('[data-act="orders-pick"]'), () => api.importAcqCreators(form));
      if (out && await load()) {
        const unpaid = out.unpaid ? `没有付款的 ${out.unpaid} 个订单没有算。` : "";
        say(esc(`已读入 ${out.creators} 个达人的 ${out.orders} 个订单（${out.date_from} 到 ${out.date_to}）。${unpaid}`), true, card());
      }
    } else if (e.target.classList.contains("acq-ads-file") && e.target.files.length) {
      const [files, currency] = [[...e.target.files], body.querySelector("#acqAdsCurrency").value];
      const card = () => body.querySelector(".acq-ads-file").closest(".card");
      e.target.value = "";
      say("正在读取…", true, card());
      const out = await send(body.querySelector('[data-act="ads-pick"]'), () => api.importAcqAds(files, currency));
      if (out && await load()) {
        say(esc(`已读入${out.reports.map((r) => `${r.label}（${r.date_from} 到 ${r.date_to}）`).join("、")}。`), true, card());
      }
    }
  });

  await load();
}
