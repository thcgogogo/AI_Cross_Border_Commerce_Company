// ===========================================================================
// acquisition_outreach.js — 获客: the 邀请与样品跟进 card (TikTok Shop).
//
// Python decides who to write to today, checks every message and counts the quota
// (GET /api/acquisition/outreach). The seller adds creators, asks for a message or writes one,
// copies it into TikTok and marks what happened. The app never sends anything.
//
// The card is one element with its own listeners (data-do). Only its lists are drawn again
// after a change; messages the seller is still editing are put back.
// ===========================================================================
import * as api from "../api.js";
import { copyFrom } from "../clipboard.js";
import { esc, glide } from "../components.js";
import { isAuthError, requestLogin } from "../errors.js";
import { day, money } from "./acquisition_ads.js";

const POLL_MS = 2500;
const STEP_PILL = { checkin: "pill-running", reminder: "pill-running", invite: "pill-done" };
const STAGE_PILL = { replied: "pill-done", selling: "pill-done", posted: "pill-done", lost: "pill-error" };

// ---- one creator ------------------------------------------------------------------
const offerText = (c) => [c.product, c.offer && `佣金 ${c.offer.commission_pct}%`,
  c.offer && (c.offer.sample ? "送样品" : "不送样品")].filter(Boolean).join(" · ");

const head = (c, pill, label, extra = "") => `<div class="acq-todo-head">
    <span class="pill ${pill}">${esc(label)}</span> <b>@${esc(c.creator)}</b>
    ${c.known ? `<span class="td-badge">带过货</span>` : ""}${extra}
    <span class="muted acq-id">${esc(offerText(c))}</span></div>
    ${c.note ? `<p class="muted acq-id">备注：${esc(c.note)}</p>` : ""}`;

const act = (what, label) => `<button type="button" class="link-btn" data-do="${what}">${label}</button>`;
const mark = (to, label) => `<button type="button" class="link-btn" data-do="move" data-to="${to}">${label}</button>`;

// A sample that arrived. One already entered can be corrected in the same form.
const arrivedAct = (c) => act("arrived", c.stage === "sampled" ? "改样品信息" : "样品已送达");
const arrivedHTML = (c, today) => `<form class="acq-arrived acq-dates" novalidate hidden>
    <label class="acq-inline">送达日期 <input class="field-input" type="date" name="delivered_on" max="${esc(today)}"
      value="${esc(c.stage === "sampled" ? c.delivered_on : today)}"></label>
    <label class="acq-inline">一共寄过几个样品 <input class="field-input acq-short" name="samples" inputmode="numeric"
      value="${esc(c.stage === "sampled" ? c.samples : c.samples + 1)}"></label>
    <button type="submit" class="ghost-btn">保存</button>
    <span class="muted acq-hint">最近 90 天的总数，包括最近送达的。成本会从这个达人的利润里扣掉。</span></form>`;

const WHY = {
  reminder: (c) => `${day(c.last_contact_on)} 发过邀请，还没有回复。提醒一次就够了。`,
  checkin: (c) => `样品 ${day(c.delivered_on)} 送达，还没有看到视频。`,
};

function messageHTML(c, rules) {
  const m = c.message;
  if (m.state === "writing") return `<p class="acq-block" role="status">正在写消息，一般不到一分钟。可以先处理别的达人。</p>`;
  const error = m.error ? `<p class="acq-why">${esc(m.error)}</p>` : "";
  const problems = m.problems.length ? `<ul class="acq-problems">${m.problems.map((p) =>
    `<li class="${p.level === "must" ? "acq-why" : "muted"}">${esc(p.text)}</li>`).join("")}</ul>` : "";
  const rows = Math.max(3, Math.min(10, m.text.split("\n").length + Math.ceil(m.text.length / 110)));
  return `${error}<div class="acq-line" ${m.text ? "" : "hidden"}>
      <div class="acq-line-head"><label class="field-label" for="acqM_${esc(c.id)}">消息</label>
        <span class="muted acq-id"><span data-count>${esc([...m.text].length)}</span> / ${esc(rules.message_chars)}</span></div>
      <textarea class="field-input" id="acqM_${esc(c.id)}" rows="${m.text ? rows : 6}">${esc(m.text)}</textarea>
      ${problems}
      ${m.chinese ? `<details class="acq-more"><summary>中文意思</summary><p class="acq-quote">${esc(m.chinese)}</p>
        <p class="muted acq-id">这是模型自己的翻译，只供参考。</p></details>` : ""}</div>
    <div class="acq-tools">
      ${m.text ? "" : `<button type="button" class="ghost-btn" data-do="write">写消息</button>${act("own", "自己写")}`}
      <button type="button" class="ghost-btn" data-do="copy" ${m.text ? "" : "hidden"}>复制</button>
      <button type="button" class="ghost-btn" data-do="sent">已发送</button>
      <button type="button" class="ghost-btn" data-do="save" ${m.text ? "" : "hidden"}>保存修改并检查</button>
      ${m.text ? act("write", "重新写") : ""}
      ${m.cost ? `<span class="muted acq-id">模型费用${m.cost < 0.01 ? "不到 ¥0.01" : `约 ${esc(money(m.cost, "CNY"))}`}</span>` : ""}</div>`;
}

const todayItem = (c, data) => `<li class="acq-todo" data-id="${esc(c.id)}" data-thing="creator:${esc(c.creator)}">
    ${head(c, STEP_PILL[c.step], c.step_label)}
    ${WHY[c.step] ? `<p class="muted">${esc(WHY[c.step](c))}</p>` : ""}
    ${messageHTML(c, data.rules)}
    <div class="acq-answers">${c.step === "invite" ? "" : mark(c.step === "checkin" ? "posted" : "replied", c.step === "checkin" ? "已发视频" : "已回复")}
      ${arrivedAct(c)}${c.step === "invite" ? "" : mark("ended", "结束联系")}${act("delete", "移出名单")}</div>
    ${arrivedHTML(c, data.date)}<div class="acq-msg" role="alert"></div></li>`;

function waitText(c, data) {
  if (c.wait_quota) return `今天的额度用完了，这个达人先排队。每周额度 ${data.quota.resets.slice(5).replace("T", " ")} 重新计算。`;
  if (c.stage === "replied") return "在 TikTok 里继续谈。寄了样品的话，送达后点「样品已送达」。";
  if (c.stage === "sampled") {
    return `样品 ${day(c.delivered_on)} 送达。${day(c.due)} 还没有视频，${c.reminded ? "会记为样品落空" : "会提醒你问一问"}。`;
  }
  return c.reminded ? `${day(c.last_contact_on)} 提醒过。${day(c.due)} 还没有回复就自动结束。`
    : `${day(c.last_contact_on)} 发了邀请。${day(c.due)} 还没有回复，会提醒你再发一次。`;
}

function waitItem(c, data) {
  const acts = {
    to_contact: act("delete", "移出名单"),
    contacted: mark("replied", "已回复") + arrivedAct(c) + mark("ended", "结束联系"),
    replied: arrivedAct(c) + mark("posted", "已发视频") + mark("ended", "结束联系")
      + (c.last_contact_on ? mark("contacted", "还没回复，点错了") : ""),
    sampled: mark("posted", "已发视频") + arrivedAct(c) + mark("ended", "结束联系"),
  }[c.stage];
  return `<li class="acq-todo" data-id="${esc(c.id)}" data-thing="creator:${esc(c.creator)}">${head(c, STAGE_PILL[c.stage] || "pill-idle", c.label)}
      <p class="muted">${esc(waitText(c, data))}</p>
      <div class="acq-answers">${acts}${c.can_unsend ? act("unsend", "撤销「已发送」") : ""}</div>
      ${arrivedHTML(c, data.date)}
      <div class="acq-msg" role="alert"></div></li>`;
}

function overText(c, rules) {
  if (c.stage === "lost") {
    return `样品 ${day(c.delivered_on)} 送达，${rules.lost_days} 天都没有视频。${c.sample_cost
      ? `一个样品的成本 ${c.sample_cost}，已经算进达人利润榜。` : ""}`;
  }
  if (c.stage === "selling") return `${day(c.posted_on)} 起，新的视频或直播带来了订单。`;
  if (c.stage === "no_reply") return `${day(c.last_contact_on)} 最后一次联系，没有回复。`;
  return c.stage === "posted" ? "你标记了已发视频。" : "你结束了联系。";
}

const overItem = (c, rules) => `<li class="acq-todo" data-id="${esc(c.id)}" data-thing="creator:${esc(c.creator)}">
    ${head(c, STAGE_PILL[c.stage] || "pill-idle", c.label)}
    <p class="muted">${esc(overText(c, rules))}</p>
    <div class="acq-answers">${act("again", "再联系")}
      ${c.stage === "no_reply" ? mark("replied", "已回复") : ""}${c.stage === "lost" ? mark("posted", "后来发了视频") : ""}
      ${act("delete", "移出名单")}</div><div class="acq-msg" role="alert"></div></li>`;

// ---- the lists -----------------------------------------------------------------------
function quotaHTML(q) {
  const left = q.limit == null ? "" : `，还能邀请 ${q.left} 位`;
  return `<form class="acq-quota acq-dates" novalidate>
      <span>本周已联系 <b>${esc(q.week)}</b> 位新达人${esc(left)}</span>
      <label class="acq-inline">每周额度 <input class="field-input acq-short" name="quota" inputmode="numeric"
        placeholder="不知道" value="${esc(q.limit == null ? "" : q.limit)}"></label>
      <button type="submit" class="ghost-btn">保存</button></form>
    <p class="muted acq-id">额度每个店铺不同，请在 TikTok Shop 卖家中心查看后填写。回复过你或带过你的货的达人不占额度。
      ${esc(q.resets.slice(5).replace("T", " "))} 重新计算，另外一天最多联系 ${esc(q.daily_max)} 位。</p>`;
}

function listsHTML(data) {
  const { today, waiting, over, rules } = data;
  if (!today.length && !waiting.length && !over.length) {
    return `<p class="acq-block">名单还是空的。先填商品资料，再添加想联系的达人。</p>`;
  }
  const samples = [...today, ...waiting, ...over].some((c) => c.delivered_on && ["sampled", "lost"].includes(c.stage));
  const seen = data.orders_to
    ? `有没有发视频，是从联盟订单看出来的。数据到 ${day(data.orders_to)}，之后的请上传新的联盟订单，或自己点「已发视频」。`
    : "还没有上传联盟订单，达人发了视频的话，请自己点「已发视频」。";
  return `${quotaHTML(data.quota)}${samples ? `<p class="muted acq-id">${esc(seen)}</p>` : ""}
    <h3 class="acq-sub">今天要联系（${esc(data.today_count)}）</h3>
    ${today.length ? `<ul class="acq-todos">${today.map((c) => todayItem(c, data)).join("")}</ul>` : `<p class="muted">今天没有要联系的达人。</p>`}
    ${data.today_count > today.length ? `<p class="muted acq-id">还有 ${esc(data.today_count - today.length)} 位，处理完上面的会接着显示。</p>` : ""}
    ${waiting.length ? `<details class="acq-more" data-keep="waiting"><summary>等待中（${esc(data.waiting_count)}）</summary>
      <ul class="acq-todos">${waiting.map((c) => waitItem(c, data)).join("")}</ul>
      ${data.waiting_count > waiting.length ? `<p class="muted acq-id">还有 ${esc(data.waiting_count - waiting.length)} 位没有列出来。</p>` : ""}</details>` : ""}
    ${over.length ? `<details class="acq-more" data-keep="over"${over.some((c) => c.stage === "lost") ? " open" : ""}><summary>已结束（${esc(data.over_count)}）</summary>
      <ul class="acq-todos">${over.map((c) => overItem(c, rules)).join("")}</ul>
      ${data.over_count > over.length ? `<p class="muted acq-id">只列出最近 ${esc(over.length)} 位。</p>` : ""}</details>` : ""}`;
}

// ---- what the seller types in ----------------------------------------------------------
const productOptions = (products) => products.map((p) => `<option value="${esc(p.product_id)}">${esc(p.name)}</option>`).join("");

const formsHTML = (data) => `<details class="acq-more" data-form="facts"><summary>商品资料</summary>
    <form class="acq-facts" novalidate>
      <div class="field"><label class="field-label" for="acqFactsProduct">商品</label>
        <select class="field-input" id="acqFactsProduct" name="product">${productOptions(data.products)}</select></div>
      <div class="field"><label class="field-label" for="acqFacts">商品事实</label>
        <textarea class="field-input" id="acqFacts" name="facts" rows="5"
          placeholder="尺寸：72 x 24 英寸&#10;厚度：6 mm&#10;材质：TPE，不含乳胶"></textarea>
        <span class="muted acq-hint">每行一条，中文英文都可以。消息里的数字、材质、认证和功能只能来自这里，所以只写真实、能证明的内容。</span></div>
      <div class="acq-tools"><label class="acq-inline">消息用 <select class="field-input" name="language">${data.languages.map((l) =>
    `<option value="${esc(l.key)}">${esc(l.label)}</option>`).join("")}</select> 写</label>
        <button type="submit" class="ghost-btn">保存商品资料</button></div></form>
      <div class="acq-msg" role="status"></div></details>
  <details class="acq-more" data-form="add"><summary>添加达人</summary>
    <form class="acq-add" novalidate>
      <div data-suggest></div>
      <div class="field"><label class="field-label" for="acqNames">达人用户名</label>
        <textarea class="field-input" id="acqNames" name="creators" rows="4" autocapitalize="off" spellcheck="false"
          placeholder="yogajane 做瑜伽教学，粉丝很爱提问&#10;fit.tom"></textarea>
        <span class="muted acq-hint">每行一个，也可以粘贴主页链接。用户名后面空一格写备注，消息会更贴切。</span></div>
      <div class="acq-dates">
        <label class="acq-inline">商品 <select class="field-input" name="product">${productOptions(data.products)}</select></label>
        <label class="acq-inline">佣金 <input class="field-input acq-short" name="commission_pct" inputmode="decimal" autocomplete="off"> %</label>
        <label class="acq-inline"><input type="checkbox" name="sample" checked> 送免费样品</label></div>
      <p class="acq-id" data-limit></p>
      <div class="acq-tools"><button type="submit" class="ghost-btn">加入名单</button></div></form>
      <div class="acq-msg" role="status"></div></details>
  <p class="muted acq-id">「写消息」会把商品资料、佣金、达人用户名和你的备注发给你自己配置的模型，费用由模型服务商直接向你收取。<a href="/model-keys" data-nav>模型密钥</a><br>
    这里不会替你发送，请复制到 TikTok 里发，再回来点「已发送」。</p>`;

function limitHTML(p) {
  if (!p) return "";
  const stale = p.costs_stale ? ` <span class="acq-why">成本 ${esc(p.costs_age_days)} 天没更新，请先核对。</span>` : "";
  return p.limit_pct == null
    ? `<span class="acq-why">${esc(p.reason)}</span> <a href="/acquisition" data-nav>去成本表</a>`
    : `<span class="muted">佣金最高 ${esc(p.limit_pct)}%，再高每单就赚不到你想留的利润。</span>${stale}`;
}

// ---------------------------------------------------------------------------
// `onSamples` runs after a change to the samples, which 达人利润榜 counts too.
export function outreachCard({ onSamples }) {
  const el = Object.assign(document.createElement("section"), { className: "card acq-outreach" });
  el.innerHTML = `<h2>邀请与样品跟进</h2>
    <p class="muted">今天该联系谁、消息怎么写，还有哪些样品一直没有视频。</p>
    <div class="acq-msg" role="alert" data-top></div><div data-lists></div><div data-forms></div>`;
  const lists = el.querySelector("[data-lists]");
  const forms = el.querySelector("[data-forms]");
  let data = null;
  let creators = [];       // 达人利润榜, for who is worth inviting again
  let known = "";          // the products the forms were drawn for
  let timer = null;

  const product = (id) => data.products.find((p) => p.product_id === id);
  const textOf = (item) => item.querySelector(".acq-line textarea");

  function say(near, text, ok = false) {
    const box = near.querySelector(":scope > .acq-msg") || el.querySelector("[data-top]");
    box.textContent = text;
    box.className = `acq-msg ${ok ? "form-ok" : "form-error"}`;
  }

  // Runs one server call with its button disabled; an error shows beside it.
  async function run(button, near, call) {
    button.disabled = true;
    say(near, "");
    try {
      return await call();
    } catch (e) {
      if (isAuthError(e)) requestLogin();
      const all = (e.data && e.data.errors) || [];
      say(near, all.length > 1 ? all.join(" ") : e.message);
      if (e.status === 409) load();             // the page was out of date
      return null;
    } finally {
      button.disabled = false;
    }
  }

  // Draw the lists again, with what is being typed and what is folded open left as it was.
  // `done` is the creator whose sample was just saved: that form closes.
  function show(next, done = null) {
    const typed = new Map();
    const arrived = new Map();
    lists.querySelectorAll("[data-id]").forEach((item) => {
      const box = textOf(item);
      if (box && box.value !== box.defaultValue) typed.set(item.dataset.id, [box.value, box.defaultValue]);
      const form = item.querySelector(".acq-arrived");
      if (form && !form.hidden && item !== done) arrived.set(item.dataset.id, new FormData(form));
    });
    const open = new Map([...lists.querySelectorAll("[data-keep]")].map((d) => [d.dataset.keep, d.open]));
    data = next;
    lists.innerHTML = listsHTML(data);
    typed.forEach(([text, was], id) => {
      const item = lists.querySelector(`[data-id="${id}"]`);
      const box = item && textOf(item);
      if (box && box.defaultValue === was) { editing(item); box.value = text; count(box); }
    });
    arrived.forEach((values, id) => {
      const form = lists.querySelector(`[data-id="${id}"] .acq-arrived`);
      if (!form) return;
      form.hidden = false;
      values.forEach((value, name) => { form.elements[name].value = value; });
    });
    lists.querySelectorAll("[data-keep]").forEach((d) => {
      if (open.has(d.dataset.keep)) d.open = open.get(d.dataset.keep);
    });
    const key = JSON.stringify(data.products.map((p) => [p.product_id, p.name]));
    if (key !== known) {
      known = key;
      forms.innerHTML = data.products.length ? formsHTML(data) : "";
      if (!data.products.length) return;
      fillFacts();
      forms.querySelector('[data-form="facts"]').open = !data.products.some((p) => p.facts.length);
      forms.querySelector('[data-form="add"]').open = !data.today_count && !data.waiting_count;
    }
    suggest();
    showLimit();
    clearTimeout(timer);
    if (data.today.some((c) => c.message.state === "writing")) timer = setTimeout(poll, POLL_MS);
  }

  async function poll() {
    if (!el.isConnected) return;
    const before = data.today.filter((c) => c.message.state === "writing").map((c) => c.id);
    try {
      const { writing } = await api.getAcqOutreachState();
      if (before.some((id) => !writing.includes(id))) { await load(); return; }
    } catch (e) { /* a lost connection: ask again */ }
    timer = setTimeout(poll, POLL_MS);
  }

  async function load() {
    try {
      show(await api.getAcqOutreach());
    } catch (e) {
      if (isAuthError(e)) requestLogin();
      say(el, e.message);
    }
  }

  function fillFacts() {
    const form = forms.querySelector(".acq-facts");
    const p = product(form.elements.product.value);
    form.elements.facts.value = p.facts.join("\n");
    form.elements.facts.defaultValue = form.elements.facts.value;
    form.elements.language.value = p.language;
  }

  function showLimit() {
    const form = forms.querySelector(".acq-add");
    form.querySelector("[data-limit]").innerHTML = limitHTML(product(form.elements.product.value));
  }

  // Creators who earn the seller enough, and are not being talked to.
  function suggest() {
    const good = creators.filter((c) => c.verdict === "creator_more" && !data.active.includes(c.creator)).slice(0, 8);
    forms.querySelector("[data-suggest]").innerHTML = good.length ? `<p class="muted">利润榜上「加大合作」的达人：
      ${good.map((c) => `<button type="button" class="link-btn" data-do="suggest" data-creator="${esc(c.creator)}"
        data-product="${esc(c.product.product_id)}">@${esc(c.creator)}</button>`).join(" ")}</p>` : "";
  }

  function invite(creator, productId) {
    const form = forms.querySelector(".acq-add");
    const names = form.elements.creators;
    names.value = [names.value.trim(), creator].filter(Boolean).join("\n");
    if (product(productId)) { form.elements.product.value = productId; showLimit(); }
    const box = form.closest("details");
    box.open = true;
    box.scrollIntoView({ block: "center", behavior: glide() });
  }

  function editing(item) {
    item.querySelector(".acq-line").hidden = false;
    item.querySelectorAll('[data-do="save"], [data-do="copy"]').forEach((b) => { b.hidden = false; });
  }

  const count = (box) => {
    box.closest(".acq-line").querySelector("[data-count]").textContent = [...box.value.trim()].length;
  };

  el.addEventListener("input", (e) => { if (e.target.closest(".acq-line")) count(e.target); });

  el.addEventListener("change", (e) => {
    const form = e.target.closest("form");
    if (e.target.name !== "product" || !form) return;
    if (form.classList.contains("acq-add")) showLimit();
    else {
      const typed = form.elements.facts;
      if (typed.value !== typed.defaultValue && !window.confirm("商品资料还没保存，换商品会丢掉。继续吗？")) {
        e.target.value = form.dataset.product || data.products[0].product_id;
        return;
      }
      fillFacts();
    }
    form.dataset.product = e.target.value;
  });

  el.addEventListener("submit", async (e) => {
    e.preventDefault();
    e.stopPropagation();
    const form = e.target;
    const button = e.submitter || form.querySelector("[type=submit]");
    const values = Object.fromEntries(new FormData(form));
    if (form.classList.contains("acq-quota")) {
      const next = await run(button, el, () => api.saveAcqQuota(values.quota));
      if (next) show(next);
    } else if (form.classList.contains("acq-facts")) {
      const box = form.closest("details");
      const next = await run(button, box, () => api.saveAcqFacts(values));
      if (next) { show(next); fillFacts(); say(box, "已保存。", true); }
    } else if (form.classList.contains("acq-add")) {
      const box = form.closest("details");
      const next = await run(button, box, () => api.addAcqOutreach({ ...values, sample: form.elements.sample.checked }));
      if (!next) return;
      form.elements.creators.value = "";
      show(next);
      const { added, updated, skipped } = next.done;
      say(box, [added && `加了 ${added} 位。`, updated && `改了 ${updated} 位的条件。`,
        skipped.length && `没有加：${skipped.map((s) => `@${s.creator}（${s.why}）`).join("、")}。`].filter(Boolean).join(""), true);
    } else if (form.classList.contains("acq-arrived")) {
      const item = form.closest("[data-id]");
      const next = await run(button, item, () => api.moveAcqCreator(item.dataset.id, { to: "sampled", ...values }));
      if (next) { show(next, item); onSamples(); }
    }
  });

  el.addEventListener("click", async (e) => {
    const button = e.target.closest("[data-do]");
    if (!button) return;
    const what = button.dataset.do;
    if (what === "suggest") { invite(button.dataset.creator, button.dataset.product); return; }
    const item = button.closest("[data-id]");
    const id = item.dataset.id;
    const box = textOf(item);
    const changed = box && box.value !== box.defaultValue;
    const all = [...data.today, ...data.waiting, ...data.over];
    const c = all.find((x) => String(x.id) === id);
    let next = null;
    if (what === "copy") { await copyFrom(button, box.value); return; }
    if (what === "own") { editing(item); box.focus(); return; }
    if (what === "arrived") {
      const form = item.querySelector(".acq-arrived");
      form.hidden = !form.hidden;
      return;
    }
    if (what === "again") { invite(c.creator, c.product_id); return; }
    if (what === "write") {
      if (box.value.trim() && !window.confirm("重新写会替换现在的消息，包括你改过的地方。继续吗？")) return;
      next = await run(button, item, async () => {
        await api.draftAcqMessage(id);
        box.value = box.defaultValue;              // what was typed is being replaced
        return api.getAcqOutreach();
      });
    } else if (what === "save") {
      next = await run(button, item, () => api.saveAcqMessage(id, box.value));
    } else if (what === "sent") {
      const left = c.message.must && !changed ? `还有 ${c.message.must} 处要改。` : "";
      const none = !box || !box.value.trim();
      if ((left || none) && !window.confirm(none ? "这里没有消息。确认你已经在 TikTok 上自己写好发送了？"
        : `${left}确认已经在 TikTok 上发送了？`)) return;
      next = await run(button, item, async () => {
        if (changed && !none) await api.saveAcqMessage(id, box.value);
        return api.markAcqSent(id);
      });
    } else if (what === "unsend") {
      next = await run(button, item, () => api.unmarkAcqSent(id));
    } else if (what === "move") {
      next = await run(button, item, () => api.moveAcqCreator(id, { to: button.dataset.to }));
    } else if (what === "delete" && window.confirm(`把 @${c.creator} 移出名单？和这个达人有关的消息会一起删除。`)) {
      next = await run(button, item, () => api.deleteAcqCreator(id));
    }
    if (next) show(next);
  });

  return {
    el,
    refresh(list) { creators = list; return load(); },
  };
}
