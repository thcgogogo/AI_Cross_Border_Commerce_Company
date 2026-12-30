// ===========================================================================
// acquisition_ads.js — 获客: the HTML of 本周行动 and 效果追踪 (总览) and 广告词清理 (Amazon).
//
// Python judges everything and words the reason (GET /api/acquisition/ads, and `actions` and
// `results` of GET /api/acquisition, for every platform); these builders only lay it out.
// acquisition.js owns the listeners: buttons carry data-act, and data-key names the
// suggestion they answer.
// ===========================================================================
import { act, esc, factsHTML, phrases, rowHTML } from "../components.js";

export function money(n, currency) {
  if (n == null) return "—";
  return Number(n).toLocaleString("zh-CN", { style: "currency", currency });
}

export const day = (iso) => (iso ? iso.slice(5) : "");

// What the server refused: one line, or a list when there are several.
// `text` turns a line into HTML.
export function errorHTML(e, text = esc) {
  const list = (e.data && e.data.errors) || [];
  return list.length > 1
    ? `<ul class="acq-errors">${list.map((m) => `<li>${text(m)}</li>`).join("")}</ul>` : text(e.message);
}
// The dot before a verdict: "" earns, "bad" loses, "off" rests.
const LOOK = { stop: "bad", lower: "bad", watch: "off" };
export const CREATOR_LOOK = { creator_more: "", creator_cut: "bad", creator_refunds: "bad", creator_pause: "bad" };
export const costBadge = (c) => (c.costs_stale
  ? `<span class="td-badge td-badge-stale">成本 ${esc(c.costs_age_days)} 天没更新</span>` : "");

const howText = (t) => `${t.how}${t.bid == null ? "" : ` ${money(t.bid, t.currency)}`}`;

function placeText(t) {
  return [t.country, `${t.campaign} › ${t.ad_group}`, t.match].filter(Boolean).join(" · ");
}

function productText(t) {
  const p = t.product;
  const strict = t.products > 1 ? `（这个广告组有 ${t.products} 个商品，按最严的它算）` : "";
  return `${p.name}${strict}：每单最多花 ${money(p.limit, t.currency)}`;
}

const badges = (t) => [
  t.brand && `<span class="td-badge">品牌词</span>`,
  t.hold && `<span class="td-badge td-badge-stale">${esc(t.hold)}</span>`,
  costBadge(t.product),
].filter(Boolean).join(" ");

export const answers = (t) => `<button type="button" class="link-btn" data-act="done" data-key="${esc(t.key)}">已做</button>
  <button type="button" class="link-btn" data-act="declined" data-key="${esc(t.key)}">不做</button>
  <button type="button" class="link-btn" data-act="later" data-key="${esc(t.key)}">稍后</button>`;

// ---- 总览: 本周行动 --------------------------------------------------------------
// A creator's money: what is missing to the profit to keep, or what came on top of it.
function creatorTodo(t) {
  const product = `${t.product.name || t.product.product_id}${t.cost == null ? "" : `：每件成本 ${money(t.cost, t.currency)}`}`;
  return rowHTML({ act: act(t.label, CREATOR_LOOK[t.verdict]), name: `@${t.creator}`, why: t.why,
    value: money(t.stake, t.currency), unit: t.verdict === "creator_more" ? "比目标多赚" : "少赚约", more: `<p>${esc(t.how)}</p>
      <p class="muted">TikTok Shop 达人 · ${esc(product)} · 利润未含广告费 ${costBadge(t)}${t.to
        ? `<br>${esc(day(t.from))} 到 ${esc(day(t.to))} 的已结算订单` : ""}</p>
      <div class="acq-answers">${answers(t)}</div>` });
}

const STAKE = { stop: "亏了", lower: "多花了" };

function todoHTML(t) {
  if (t.type === "creator") return creatorTodo(t);
  const product = t.type === "product";
  const place = product
    ? `ASIN ${esc(t.product_id)}：每单扣掉成本赚 ${esc(money(t.kept, t.currency))} ${costBadge(t)}`
    : `${esc(placeText(t))}<br>${esc(productText(t))} ${badges(t)}`;
  return rowHTML({ act: act(t.label, product ? "bad" : LOOK[t.verdict]), name: product ? t.title : t.term, why: t.why,
    value: money(t.stake, t.currency), unit: product ? "少赚约" : STAKE[t.verdict] || "获客预算还剩", more: `<p>${esc(product ? t.how : howText(t))}${product && t.rewrite
      ? ` <a href="/studio?product=${esc(encodeURIComponent(t.product_id))}" data-nav>写新文案</a>` : ""}</p>
      <p class="muted">${place}<br>${esc(day(t.from))} 到 ${esc(day(t.to))} 的数据</p>
      <div class="acq-answers">${answers(t)}</div>` });
}

const FILES = { amazon: "Amazon 的流量报告或广告报告", tiktok: "TikTok Shop 的联盟订单" };

// `platforms` are the ones the seller has a product on: [{key, label}].
export function weeklyHTML(actions, platforms) {
  const links = platforms.map((p) => `<a href="/acquisition/${esc(p.key)}" data-nav>${esc(p.label)}</a>`).join("、");
  if (!actions.has_data) {
    return `<section class="card"><h2>本周行动</h2>
      <p class="muted">上传${platforms.map((p) => FILES[p.key]).join("，或者")}后，这里会列出最值得先处理的几件事。去上传：${links}</p></section>`;
  }
  const none = actions.stale ? `数据太久没更新了，请上传新的文件：${links}` : "现在没有要处理的事。";
  const n = actions.items.length;
  return `<section class="card"><h2>${n ? phrases(`本周先做这 ${n} 件事。`) : "本周行动"}</h2>
      ${n ? `<p class="muted">按涉及的金额排序。请到平台后台修改，改好后回来点「已做」，之后会用新的数据重新判断。</p>
        <div class="acq-msg" role="status"></div><div class="rows">${actions.items.map(todoHTML).join("")}</div>
        ${actions.more ? `<p class="sample">还有 ${esc(actions.more)} 条，在这里查看：${links}</p>` : ""}`
        : `<div class="acq-msg" role="status"></div><p class="muted">${none}</p>`}
    </section>`;
}

// ---- 总览: 效果追踪 --------------------------------------------------------------
const RESULT_LOOK = { better: "", worse: "bad", unclear: "off", waiting: "off" };

function resultText(r) {
  if (r.note) return r.note;
  if (r.before == null && r.state !== "waiting") return "上线之前没有流量报告，没法对比。补传那段时间的报告后，这里会自动对比。";
  if (r.state === "waiting") {
    return r.aim === "profit" ? `改动之后满 ${r.follow_days} 天的数据还没到齐，请继续每周上传广告报告。`
      : `要等一份从 ${day(r.decided_on)} 之后开始的流量报告。`;
  }
  const say = {
    profit: (n) => `每周${n < 0 ? "亏" : "赚"} ${money(Math.abs(n), r.currency)}`,
    units: (n) => `每天卖 ${n} 件`,
    visits: (n) => `每天 ${n} 个访客`,
    conversion: (n) => `转化率 ${n}%`,
    orders: (n) => `每周 ${n} 单`,
    commission: (n) => `佣金 ${n}%`,
    refunds: (n) => `退款率 ${n}%`,
  }[r.aim];
  const same = r.state === "unclear" ? "差别不大，可能只是正常波动。" : "";
  const still = r.still_clicks ? `改动后还有 ${r.still_clicks} 次点击，请检查是不是真的停掉了。` : "";
  return `之前${say(r.before)}，之后${say(r.after)}。${same}${still}`;
}

export function resultsHTML(results) {
  if (!results.length) return "";
  return `<section class="card"><h2>效果追踪</h2>
      <p class="muted">你标记「已做」之后发生了什么。季节和竞争对手也会影响销量，所以变化不一定是改动带来的。</p>
      <div class="rows acq-results">${results.map((r) => `<div>${act(r.state_label, RESULT_LOOK[r.state])}
        <span><b>${esc(r.title)}</b><small>${esc(resultText(r))}</small><small>${esc(day(r.decided_on))} ${esc(r.label)} · ${esc(r.where)}</small></span>
        <button type="button" class="link-btn" data-act="undo" data-id="${esc(r.id)}">撤销</button></div>`).join("")}</div>
    </section>`;
}

// ---- Amazon: 广告词清理 ------------------------------------------------------------
function uploadHTML(currencies, hasData) {
  return `<div class="acq-tools">
      <button type="button" class="${hasData ? "ghost-btn" : "run-btn"}" data-act="ads-pick">上传广告报告</button>
      <label class="acq-inline">报告币种
        <select class="field-input" id="acqAdsCurrency"><option value="">按文件里写的</option>
          ${currencies.map((c) => `<option>${esc(c)}</option>`).join("")}</select></label>
      <input type="file" accept=".xlsx,.csv" class="acq-ads-file" multiple hidden>
      ${hasData ? `<a class="acq-link" href="/api/acquisition/ads/export" download>下载表格</a>` : ""}
    </div>
    <div class="acq-msg" role="status"></div>
    <details class="acq-more"${hasData ? "" : " open"}><summary>要上传哪些报告</summary>
      <ol class="acq-notes">
        <li><b>搜索词报告</b>：商品推广，日期选最近 60 天，要有每天的数据。</li>
        <li><b>推广的商品报告</b>：选一样的日期。它说明每个广告组在卖哪个商品。</li>
      </ol>
      <p class="muted acq-id"><b>怎样才有每天的数据</b>：新版报告（Measurement &amp; Reporting → Reporting）请加上「Date」这一列，去掉「Date range」。旧版报告请把时间单位选成「每天」；Amazon 正在停用旧版页面。</p>
      <p class="muted acq-id">在 Amazon 广告后台的报告页面下载，两份可以一起上传。以后每周上传一次，重复的日期会自动替换。</p>
    </details>`;
}

const names = (b) => {
  const all = b.products.map((id, i) => (b.names[i] ? `${b.names[i]}（${id}）` : id));
  return all.length > 5 ? `${all.slice(0, 5).join("、")} 等 ${all.length} 个商品` : all.join("、");
};

// Terms that got no verdict, and what would give them one.
function blockedHTML(b) {
  const what = `${b.terms} 个搜索词（花了 ${money(b.spend, b.currency)}）`;
  const toSheet = `<a href="/acquisition" data-nav>去成本表</a>`;
  const text = {
    no_product: `${esc(what)}没有判断：不知道它们的广告组在卖哪个商品。请上传「推广的商品报告」。`,
    no_costs: `${esc(what)}没有判断：${esc(names(b))} 还没填好成本。${toSheet}`,
    currency: `${esc(what)}没有判断：报告是 ${esc(b.currency)}，而成本表里 ${esc(names(b))} 用的是别的币种。${toSheet}`,
    loss: `<b>先停掉这些广告：</b>${esc(names(b))} 不花广告费也亏，这段时间又花了 ${esc(money(b.spend, b.currency))}。先提高售价或降低成本。`,
    no_room: `<b>先停掉这些广告：</b>${esc(names(b))} 的利润还不够你想留的，付不起广告费，这段时间花了 ${esc(money(b.spend, b.currency))}。${toSheet}`,
  };
  return `<li>${text[b.reason]}</li>`;
}

function marketHTML(m, several, creditDays) {
  const where = several ? `${[m.country, m.currency].filter(Boolean).join(" ")}：` : "";
  if (!m.to) return `<li>${esc(where)}数据还不满 ${esc(creditDays)} 天，Amazon 会继续补记订单，暂时不能判断。</li>`;
  return `<li>${esc(where)}按 ${esc(day(m.from))} 到 ${esc(day(m.to))} 的点击判断。最后 ${esc(creditDays)} 天 Amazon 还会补记订单，先不算。${m.stale
    ? `<span class="acq-why">数据已经 ${esc(m.age_days)} 天没更新，请上传新的报告。</span>` : ""}</li>`;
}

// What the seller said about it: a word behind the name, and the way to take it back.
export const answered = (t) => (t.answer ? ` <span class="td-badge">${esc(t.answer.label)}</span>` : "");

// The same inside the row, or the buttons to say it.
export const said = (t) => (t.answer ? `<p class="muted">你的回答：${esc(t.answer.label)}
    <button type="button" class="link-btn" data-act="undo" data-id="${esc(t.answer.id)}">撤销</button></p>` : `<div class="acq-answers">${answers(t)}</div>`);

function termRow(t) {
  return rowHTML({ act: act(t.label, t.answer ? "off" : LOOK[t.verdict]), name: t.term, mark: badges(t) + answered(t), why: t.why, value: money(t.profit, t.currency),
    unit: "广告后利润", more: `${t.how ? `<p>${esc(howText(t))}</p>` : ""}
      ${factsHTML([["花费", esc(money(t.spend, t.currency))], ["点击", `${esc(t.clicks)} 次`], ["订单", `${esc(t.orders)} 单`]])}
      <p class="muted">${esc(placeText(t))}<br>${esc(productText(t))}</p>${t.verdict === "watch" ? "" : said(t)}` });
}

const tableHTML = (terms) => `<div class="rows">${terms.map(termRow).join("")}</div>`;

const ABOUT = {
  stop: "这些词带来的订单太少，每点一次都在亏钱。",
  lower: "这些词能出单，但按现在的点击价格，留不下你想要的利润。",
  raise: "这些词赚得比需要的多，可以多花一点拿更多订单。",
  isolate: "这些词表现好，但只是自动、广泛或词组投放碰到的，值得单独投放。",
  watch: "数据还不够，或者结果已经接近目标，先不用动。",
};

// `shown` is the verdict picked in the filter.
export function adsHTML(ads, currencies, shown) {
  const hasData = ads.markets.length > 0;
  const label = (ads.verdicts.find((v) => v.key === shown) || {}).label;
  const head = `<h2>广告词清理</h2>
    <p class="muted">逐个检查买家搜过的词：扣掉广告费后，它带来的订单是赚还是亏。出价建议从平均点击价格算起，每次最多调 25%。</p>
    ${uploadHTML(currencies, hasData)}`;
  if (!hasData) return `<section class="card">${head}</section>`;

  const terms = ads.terms.filter((t) => t.verdict === shown).map((t) => ({ label, ...t }));
  const codes = terms.filter((t) => t.code);
  const words = terms.filter((t) => !t.code);
  const open = terms.filter((t) => !t.answer);
  const any = ads.terms.length > 0;
  const filters = ads.verdicts.map((v) => `<button type="button" class="tab${v.key === shown ? " on" : ""}"
      data-act="filter" data-verdict="${esc(v.key)}" aria-pressed="${v.key === shown}">${esc(v.label)} ${esc(ads.counts[v.key] || 0)}</button>`).join("");
  const hidden = shown === "watch" ? (ads.counts.watch || 0) - terms.length : 0;
  return `<section class="card">${head}
      <ul class="acq-notes">
        ${ads.markets.map((m) => marketHTML(m, ads.markets.length > 1, ads.credit_days)).join("")}
        ${ads.blocked.map(blockedHTML).join("")}
        ${ads.quiet ? `<li>${esc(ads.quiet)} 个词最近 ${esc(ads.quiet_days)} 天没有点击，没有列出。</li>` : ""}
      </ul>
      ${any ? `<div class="tabs acq-filter">${filters}</div><p class="muted">${esc(ABOUT[shown])}</p>` : ""}
      ${words.length ? tableHTML(words) : ""}
      ${codes.length ? `<h3 class="acq-sub">搜索词是商品编号</h3>
        <p class="muted acq-id">这些不是文字，要在 Amazon 的商品投放里处理，不能加成否定关键词。</p>${tableHTML(codes)}` : ""}
      ${terms.length || !any ? "" : `<p class="acq-block">没有${esc(label)}的词。</p>`}
      ${hidden > 0 ? `<p class="muted acq-id">还有 ${esc(hidden)} 个花费更少的词，在下载的表格里。</p>` : ""}
      ${shown !== "watch" && open.length > 1 ? `<div class="acq-tools">
        <button type="button" class="ghost-btn" data-act="all-done">这 ${open.length} 个都做了</button></div>` : ""}
      ${handledHTML(ads.handled)}
      <details class="acq-more"><summary>品牌词和数据</summary>
        <form class="acq-brand" novalidate><div class="field">
          <label class="field-label" for="acqBrand">你的品牌词</label>
          <input class="field-input" id="acqBrand" name="words" value="${esc(ads.brand_words.join("，"))}" autocomplete="off">
          <span class="muted acq-hint">多个词用逗号分开。含有品牌词的搜索不会被建议停投。</span></div>
          <button type="submit" class="ghost-btn">保存品牌词</button></form>
        <p class="acq-block"><button type="button" class="link-btn acq-del" data-act="ads-clear">清空广告数据</button>
          <span class="muted acq-id">传错店铺时用。成本表和处理记录会保留。</span></p>
      </details>
    </section>`;
}

function handledHTML(handled) {
  if (!handled.length) return "";
  return `<details class="acq-more"><summary>处理记录（${handled.length}）</summary>
      <div class="rows">${handled.map((a) => `<div>${act(a.label, "off")}
        <span><b>${esc(a.term)}</b><small>${esc(a.verdict)}${a.bid == null ? "" : ` ${esc(money(a.bid, a.currency))}`} · ${esc(a.campaign)} › ${esc(a.ad_group)}</small>
          <small>${esc(day(a.decided_on))}${a.snooze_until ? `，${esc(day(a.snooze_until))} 再提醒` : ""}</small></span>
        <button type="button" class="link-btn" data-act="undo" data-id="${esc(a.id)}">撤销</button></div>`).join("")}</div>
    </details>`;
}
