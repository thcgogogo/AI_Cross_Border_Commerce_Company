// ===========================================================================
// today.js — 今日, the morning page (daily operator step 3).
//
// Everything on this page comes from GET /api/today, which Python assembles from the
// lasting items and the latest 现金位置 run: which items appear, in what order, and every
// number. This view only lays it out and sends the seller's clicks back:
//   - 先处理这几件: up to five ranked items, each with its source's actions;
//   - 自上次查看以来: new / worse / reopened / resolved since this browser's last visit;
//   - 需要你看一眼: closures held for the seller (confirm / reject) and items older
//     than the latest files reach;
//   - 其他事项: the rest, collapsed, grouped by source;
//   - 自动收取文件: the folder the app watches, what it is waiting for and what it ran;
//   - 今日晨报: the seller's setting for the same facts by email or 企业微信 each morning.
// An action calls the same classify the old worklist pages use, so the two views stay in
// step. Nothing here sends a reminder or moves money: 催收 is only a link to its page.
// No amount is ever added across sources.
// ===========================================================================
import * as api from "../api.js";
import { state } from "../state.js";
import { esc, cny, skeleton } from "../components.js";
import { fmtNextRun } from "./schedule.js";

// "自上次查看以来" starts at this browser's previous visit. Opens within VISIT_GAP_MS of
// each other count as one visit, so a refresh keeps the same list.
const VISIT_GAP_MS = 2 * 60 * 60 * 1000;

const CHANGE_LABELS = {
  new: "新出现", worse: "金额增加", reopened: "重新出现", resolved: "已由数据确认解决",
};
const EVENT_LABELS = {
  new: "首次出现", seen: "再次出现", amount_changed: "金额变化", cause_changed: "原因变化",
  reopened: "重新打开", closed_by_data: "数据确认已解决", out_of_window: "超出文件覆盖范围",
  held: "暂缓关闭，等你确认", released: "恢复跟踪", snoozed: "暂缓", woke: "提前唤醒",
  decided: "已处理",
};
const STATE_LABELS = {
  open: "待处理", snoozed: "暂缓中", decided: "已处理", held: "等你确认",
  out_of_window: "超出覆盖范围", closed_by_data: "已解决",
};

function visitKey() {
  const a = state.account || {};
  return `tangent.today.visit.${a.id || "me"}`;
}

// The previous visit's start (ISO) or null on the first visit; records this visit.
function takeVisitSince() {
  let v = {};
  try { v = JSON.parse(localStorage.getItem(visitKey()) || "{}") || {}; } catch (e) { v = {}; }
  const now = Date.now();
  let since = v.since || null;
  const seen = Date.parse(v.seen || "");
  if (!isNaN(seen) && now - seen > VISIT_GAP_MS) since = v.seen;
  try {
    localStorage.setItem(visitKey(), JSON.stringify({ seen: new Date(now).toISOString(), since }));
  } catch (e) { /* private mode: the server's default window applies */ }
  return since;
}

// ---- formatting -------------------------------------------------------------
function money(amount, currency) {
  if (amount == null || isNaN(amount)) return "—";
  const cur = String(currency || "CNY").toUpperCase();
  if (cur === "CNY" || cur === "RMB") return cny(amount);
  return `${cur} ${Number(amount).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

// A date field (YYYY-MM-DD) as is.
const day = (iso) => (iso ? String(iso).slice(0, 10) : "");

// Server times are naive UTC; show them in the seller's local time.
function utc(iso) {
  const t = String(iso).replace(" ", "T");
  return new Date(/[zZ]|[+-]\d\d:\d\d$/.test(t) ? t : t + "Z");
}

function when(iso) {
  if (!iso) return "";
  const d = utc(iso);
  if (isNaN(d)) return day(iso);
  return d.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
}

// A stored time's local date, YYYY-MM-DD.
function localDay(iso) {
  if (!iso) return "";
  const d = utc(iso);
  if (isNaN(d)) return day(iso);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function noteText(note) {
  if (!note) return "";
  if (note.startsWith("{")) {
    try { return JSON.parse(note).reason || ""; } catch (e) { return ""; }
  }
  return note;
}

// ---- item rows ----------------------------------------------------------------
function badgesHTML(it) {
  const out = [];
  if (it.tier === 1) {
    const due = it.past_deadline ? (it.source_kind === "ar" ? "已逾期" : "已过截止日") : "即将到期";
    out.push(`<span class="td-badge td-badge-due">${due}</span>`);
  }
  else if (it.tier === 2) out.push(`<span class="td-badge td-badge-big">金额较大</span>`);
  if (it.state && it.state !== "open") {
    out.push(`<span class="td-badge">${esc(STATE_LABELS[it.state] || it.state)}</span>`);
  }
  if (it.stale) out.push(`<span class="td-badge td-badge-stale">数据较旧</span>`);
  return out.join("");
}

function factsHTML(it) {
  const facts = [];
  if (it.key_strength === "weak") facts.push("无参考号的同类汇总");
  else if (it.ref) facts.push(`参考号 ${esc(it.ref)}`);
  if (it.deadline) facts.push(`${esc(it.deadline_label)} ${esc(day(it.deadline))}`);
  if (it.event_date && it.event_date !== it.deadline) facts.push(`日期 ${esc(day(it.event_date))}`);
  if (it.first_seen_at) facts.push(`首次发现 ${esc(localDay(it.first_seen_at))}`);
  if (it.amount_first != null && it.amount_now != null && it.amount_first !== it.amount_now) {
    facts.push(`金额 ${esc(money(it.amount_first, it.currency))} → ${esc(money(it.amount_now, it.currency))}`);
  }
  if (it.decision) facts.push(`你的处理：${esc(it.decision)}`);
  if (it.state === "snoozed" && it.snooze_until) facts.push(`暂缓至 ${esc(day(it.snooze_until))}`);
  return facts.join(" · ");
}

function itemHTML(it, snoozeDays) {
  const canDecide = ["open", "snoozed", "out_of_window"].includes(it.state);
  const canSnooze = ["open", "out_of_window"].includes(it.state);
  const actions = canDecide ? (it.actions || []).map((a) =>
    `<button type="button" class="ghost-btn td-decide" data-action="${esc(a.key)}">${esc(a.label)}</button>`).join("") : "";
  const snooze = canSnooze ? (snoozeDays || []).map((d) =>
    `<button type="button" class="ghost-btn td-snooze" data-days="${esc(d)}">暂缓 ${esc(d)} 天</button>`).join("") : "";
  const link = it.link ? `<a class="td-link" href="${esc(it.link.href)}" data-nav>${esc(it.link.label)}</a>` : "";
  return `<div class="td-item" data-id="${esc(it.id)}">
      <div class="td-item-main">
        <span class="td-src">${esc(it.source_label)}</span>
        <span class="td-amt">${esc(money(it.amount_now, it.currency))}</span>
        <span class="td-cause">${esc(it.cause || "")}</span>
        <span class="td-badges">${badgesHTML(it)}</span>
      </div>
      <div class="td-facts muted">${factsHTML(it)}</div>
      <div class="td-actions">
        ${actions}${snooze}${link}
        <button type="button" class="link-btn td-hist">历史</button>
      </div>
      <div class="td-history" hidden></div>
      <p class="td-msg form-error" hidden></p>
    </div>`;
}

// ---- sections -------------------------------------------------------------------
function cashHTML(cash) {
  if (!cash) {
    return `<section class="card td-cash">
        <div class="td-sec-title">现金</div>
        <p class="muted">还没有现金位置数据。<a href="/cross-border/cash" data-nav>去生成现金计划</a></p>
      </section>`;
  }
  const crunch = cash.crunch_date
    ? `<span class="td-crunch">最早现金紧张：${esc(day(cash.crunch_date))}，缺口 ${esc(cny(cash.shortfall))}</span>`
    : `<span class="td-ok">按目前的计划，未来几周不会跌破现金缓冲</span>`;
  return `<section class="card td-cash">
      <div class="td-sec-title">现金 ${cash.stale ? '<span class="td-badge td-badge-stale">数据较旧</span>' : ""}</div>
      <div class="td-cash-main"><span class="muted">可动用现金</span><b>${esc(cny(cash.available_now))}</b></div>
      <div class="td-cash-crunch">${crunch}</div>
      <div class="muted">数据截至 ${esc(day(cash.as_of) || localDay(cash.created_at))} ·
        <a href="${esc(cash.link)}" data-nav>打开现金计划</a></div>
    </section>`;
}

// What a 退税 deadline means, once per section however many items share it.
function dueNotesHTML(items) {
  return [...new Set(items.map((it) => it.deadline_note).filter(Boolean))].map((note) =>
    `<p class="td-due-note">退税收汇：${esc(note)}</p>`).join("");
}

function actOnHTML(items, snoozeDays) {
  const body = items.length ? items.map((it) => itemHTML(it, snoozeDays)).join("")
    : `<p class="muted">目前没有待处理的事项 ✓</p>`;
  return `<section class="card td-act">
      <div class="td-sec-title">先处理这几件</div>
      <p class="muted">按紧急程度、涉及金额、发生时间排序。</p>
      ${dueNotesHTML(items)}
      ${body}
    </section>`;
}

function sinceHTML(changes, since) {
  const body = changes.length ? changes.map((c) => {
    const it = c.item;
    const detail = c.change === "worse" && c.amount_before != null
      ? `${money(c.amount_before, it.currency)} → ${money(it.amount_now, it.currency)}`
      : money(it.amount_now, it.currency);
    const undo = c.change === "resolved" && it.state === "closed_by_data"
      ? `<button type="button" class="link-btn td-undo">撤销</button>` : "";
    return `<div class="td-change td-change-${esc(c.change)}" data-id="${esc(it.id)}">
        <span class="td-change-kind">${esc(CHANGE_LABELS[c.change] || c.change)}</span>
        <span class="td-src">${esc(it.source_label)}</span>
        <span class="td-change-text">${esc(it.cause || "")}${it.ref ? " · " + esc(it.ref) : ""} · ${esc(detail)}</span>
        ${c.change === "resolved" && c.note ? `<span class="muted td-change-note">${esc(noteText(c.note))}</span>` : ""}
        ${undo}
        <p class="td-msg form-error" hidden></p>
      </div>`;
  }).join("") : `<p class="muted">没有新的变化。</p>`;
  return `<section class="card td-since">
      <div class="td-sec-title">自上次查看以来</div>
      <p class="muted">从 ${esc(when(since))} 起，数据带来的变化。</p>
      ${body}
    </section>`;
}

function needsLookHTML(needs, snoozeDays) {
  const held = needs.held || [];
  const oow = needs.out_of_window || [];
  if (!held.length && !oow.length) return "";
  const batches = held.map((b) => `<div class="td-held" data-run="${esc(b.run_id)}">
      <div class="td-held-head">
        <b>${esc(b.source_label)}</b>：第 ${esc(b.run_id)} 次上传想关闭 ${esc(b.items.length)} 项，已暂缓
      </div>
      <p class="muted">${esc(b.reason || "")}。确认前这些事项保持原状。</p>
      <ul class="td-held-list">${b.items.map((it) =>
        `<li>${esc(it.cause || "")}${it.ref ? " · " + esc(it.ref) : ""} · ${esc(money(it.amount_now, it.currency))}</li>`).join("")}</ul>
      <div class="td-actions">
        <button type="button" class="ghost-btn td-held-confirm">确认关闭</button>
        <button type="button" class="ghost-btn td-held-reject">不采纳，继续跟踪</button>
      </div>
      <p class="td-msg form-error" hidden></p>
    </div>`).join("");
  const old = oow.length ? `<div class="td-sub-title">早于最近文件覆盖范围的事项</div>
      <p class="muted">最新文件已不再覆盖这些日期，无法由数据确认是否已解决，请自行判断。</p>
      ${oow.map((it) => itemHTML(it, snoozeDays)).join("")}` : "";
  return `<section class="card td-needs">
      <div class="td-sec-title">需要你看一眼</div>
      ${batches}${old}
    </section>`;
}

function restHTML(groups, snoozeDays) {
  if (!groups.length) return "";
  return `<section class="card td-rest">
      <div class="td-sec-title">其他事项</div>
      ${groups.map((g) => `<details class="td-group">
          <summary>${esc(g.source_label)} · ${esc(g.items.length)} 项</summary>
          ${dueNotesHTML(g.items)}
          ${g.items.map((it) => itemHTML(it, snoozeDays)).join("")}
        </details>`).join("")}
    </section>`;
}

function sourcesHTML(sources) {
  if (!sources.length) return "";
  return `<section class="td-sources muted">
      ${sources.map((s) => `<span class="td-source ${s.stale ? "stale" : ""}">
          ${esc(s.source_label)}：${s.latest_upload ? "最近上传 " + esc(s.latest_upload) : "暂无上传"} ·
          ${esc(s.open_count)} 项未关闭${s.stale ? " · 数据较旧，请上传最新文件" : ""}
        </span>`).join("")}
    </section>`;
}

function emptyHTML() {
  return `<div class="empty">
      <div class="empty-icon">🗓️</div>
      <div class="empty-title">还没有可跟踪的事项</div>
      <p class="empty-lead">在跨境财务上传对账、应收、三流合一等文件后，这里会列出今天最该处理的事项，并在之后每次上传时自动更新。</p>
      <a class="run-btn" href="/cross-border" data-nav>去跨境财务上传文件</a>
    </div>`;
}

// ---- 自动收取文件 ------------------------------------------------------------------
const PICKUP_POLL_MS = 2000;

function pickupStatusHTML(d) {
  const out = [];
  const list = (title, rows) => {
    if (rows.length) out.push(`<div class="td-sub-title">${title}</div><ul class="td-pick-list">${rows.map((r) => `<li>${r}</li>`).join("")}</ul>`);
  };
  if (d.folder_error) out.push(`<p class="form-error">${esc(d.folder_error)}</p>`);
  if (d.settling.length) list("刚放入，稍后读取", d.settling.map(esc));
  list("还在等", d.waiting.map((w) => `<b>${esc(w.label)}</b>：${esc(w.text)}`));
  list("没有使用的文件", d.problems.map((p) => `${esc(p.name)}：${esc(p.reason)}${
    p.by_hand ? `，可以到<a href="/cross-border" data-nav>跨境财务</a>手动上传` : ""}`));
  list("最近自动处理", d.recent.map((r) => `${esc(when(r.at))} <b>${esc(r.label)}</b>：${r.files.map(esc).join("、")} · ${
    r.status === "succeeded" ? `已完成 <a href="${esc(r.link)}" data-nav>查看</a>` : `未完成：${esc(r.error)}`}`));
  return out.join("");
}

function pickupHTML(d) {
  const needs = d.workflows.map((w) => `<li><b>${esc(w.label)}</b>：${w.needs.map(esc).join(" + ")}${
    w.extra.length ? `（可加 ${w.extra.map(esc).join("、")}）` : ""}</li>`).join("");
  return `<section class="card td-digest td-pickup">
      <div class="td-sec-title">自动收取文件</div>
      <p class="muted">把平台、银行、报关等导出文件放进一个文件夹，系统每 ${esc(d.every_minutes)} 分钟看一次，认出后自动核算并更新这一页。只读取这一个文件夹，不会改动、移动或删除你的文件；不调用模型，没有模型费用。</p>
      <div class="td-digest-row">
        <label class="toggle" title="开启或关闭自动收取"><input type="checkbox" id="tdPickupOn" aria-label="开启自动收取文件" ${d.enabled ? "checked" : ""}><span class="tknob"></span></label>
        <label for="tdPickupOn">${d.enabled ? "已开启" : "未开启"}</label>
        ${d.enabled ? `<button type="button" class="ghost-btn td-pickup-check" ${d.checking ? "disabled" : ""}>${d.checking ? "正在检查…" : "立即检查"}</button>` : ""}
        ${d.enabled && d.checked_at && !d.checking ? `<span class="muted">上次检查 ${esc(when(d.checked_at))}</span>` : ""}
      </div>
      ${d.enabled ? `<div class="td-pick-folder"><span class="muted">文件夹</span> <code title="点一下即可全选，再复制">${esc(d.folder)}</code></div>` : ""}
      <details class="td-group"><summary>哪些文件会自动处理</summary>
        <p class="muted">同一项工作的文件日期要对得上，缺一份就先等着。催收草稿和文字报告仍由你手动生成。</p>
        <ul class="td-pick-list">${needs}</ul></details>
      ${d.enabled ? pickupStatusHTML(d) : ""}
      <p class="td-msg form-error" hidden></p>
    </section>`;
}

// ---- 今日晨报 ----------------------------------------------------------------------
const CHANNEL_LABELS = { email: "邮箱", wechat: "企业微信群" };

function digestStatusHTML(d) {
  const out = [];
  if (d.enabled && d.next_run_at) out.push(`下次发送：${esc(fmtNextRun(d.next_run_at))}（北京时间）`);
  if (d.nothing_last_run && d.last_run_at) {
    out.push(`${esc(when(d.last_run_at))} 没有需要处理的事项或变化，未发送`);
  } else {
    for (const s of d.last_deliveries || []) {
      const result = s.status === "sent" ? "已发送"
        : s.status === "unknown" ? esc(s.error) : `发送失败：${esc(s.error)}`;
      out.push(`上次（${esc(CHANNEL_LABELS[s.channel] || s.channel)}，${esc(when(s.created_at))}）：${result}`);
    }
  }
  return out.map((t) => `<div>${t}</div>`).join("");
}

function digestHTML(d) {
  const on = (c) => ((d.channels || []).includes(c) ? "checked" : "");
  return `<section class="card td-digest">
      <div class="td-sec-title">今日晨报</div>
      <p class="muted">每天早上把这一页的要点发给你：现金、最该处理的几件事、数据带来的变化。没有需要处理的事项或变化时不发送。</p>
      <div class="td-digest-row">
        <label class="toggle" title="开启或关闭晨报"><input type="checkbox" id="tdDigestOn" aria-label="开启今日晨报" ${d.enabled ? "checked" : ""}><span class="tknob"></span></label>
        <label for="tdDigestTime">每天</label>
        <input id="tdDigestTime" class="field-input" type="time" value="${esc(d.time || "08:30")}">
        <span class="muted">北京时间</span>
      </div>
      <div class="td-digest-row">
        <label class="ob-check"><input type="checkbox" id="tdDigestEmail" ${on("email")}> 邮箱 ${esc(d.email)}</label>
        <label class="ob-check"><input type="checkbox" id="tdDigestWechat" ${on("wechat")} ${d.wechat_ready || on("wechat") ? "" : "disabled"}> 企业微信群机器人</label>
      </div>
      ${d.email_ready ? "" : `<p class="muted">这个站点还没有配置发信服务（.env 里的 SMTP_*），邮件暂时发不出去。</p>`}
      ${d.wechat_ready ? "" : `<p class="muted">要发到企业微信，请先在<a href="/schedule" data-nav>定时与送达</a>保存群机器人地址。</p>`}
      <div class="td-actions"><button type="button" class="ghost-btn td-digest-save">保存</button></div>
      <p class="td-msg form-error" hidden></p>
      <p class="sch-ok" hidden></p>
      <div class="muted td-digest-status">${digestStatusHTML(d)}</div>
    </section>`;
}

// ---- history ----------------------------------------------------------------------
function historyHTML(events, currency) {
  if (!events.length) return `<p class="muted">暂无记录。</p>`;
  // Collapse runs of "再次出现" into one line: a daily upload sees an item every day.
  const rows = [];
  for (const e of events) {
    const last = rows[rows.length - 1];
    if (e.kind === "seen" && last && last.kind === "seen") { last.count += 1; last.to = e.at; continue; }
    rows.push({ ...e, count: 1, to: e.at });
  }
  return `<ul class="td-hist-list">${rows.map((e) => `<li>
      <span class="td-hist-at">${esc(when(e.at))}${e.count > 1 ? " – " + esc(when(e.to)) : ""}</span>
      <span>${esc(EVENT_LABELS[e.kind] || e.kind)}${e.count > 1 ? ` ×${esc(e.count)}` : ""}</span>
      ${e.amount != null ? `<span class="td-hist-amt">${esc(money(e.amount, currency))}</span>` : ""}
      <span class="muted">${e.actor === "user" ? "你" : "系统"}${e.run_id ? ` · 第 ${esc(e.run_id)} 次上传` : ""}</span>
      ${noteText(e.note) ? `<span class="muted">${esc(noteText(e.note))}</span>` : ""}
    </li>`).join("")}</ul>`;
}

// ---------------------------------------------------------------------------
export async function mount(el) {
  const since = takeVisitSince();
  el.innerHTML = `<div class="page page-narrow today">
      <header class="page-head">
        <h1>今日</h1>
        <p class="muted">今天最该处理的几件事。所有事项和金额都来自你上传的文件，排序由程序计算，不经过模型。</p>
      </header>
      <div id="tdBody"><div class="card">${skeleton({ title: true, lines: 5 })}</div></div>
      <div id="tdPickup"></div>
      <div id="tdDigest"></div>
    </div>`;
  const body = el.querySelector("#tdBody");
  const digest = el.querySelector("#tdDigest");
  const pickup = el.querySelector("#tdPickup");
  let pickupTimer = 0;
  let alive = true;
  let data = null;

  async function load() {
    try {
      data = await api.getToday(since);
    } catch (e) {
      if (alive) body.innerHTML = `<div class="card"><p class="form-error">${esc(e.message)}</p></div>`;
      return;
    }
    if (!alive) return;
    if (!data.has_data) { body.innerHTML = emptyHTML(); return; }
    const sd = data.snooze_days || [];
    body.innerHTML = cashHTML(data.cash)
      + actOnHTML(data.act_on || [], sd)
      + sinceHTML(data.since_last || [], data.since)
      + needsLookHTML(data.needs_look || {}, sd)
      + restHTML(data.everything_else || [], sd)
      + sourcesHTML(data.sources || []);
  }

  // Kept outside #tdBody: an action reloads the items without losing an unsaved setting.
  async function loadDigest() {
    try {
      const d = await api.getTodayDigest();
      if (alive) digest.innerHTML = digestHTML(d);
    } catch (e) { /* the page works without the setting; the next visit retries */ }
  }

  // Draws the card; while a check runs, asks again until it ends, then reloads the items.
  function showPickup(d) {
    if (!alive) return;
    const open = pickup.querySelector("details[open]");
    pickup.innerHTML = pickupHTML(d);
    if (open) pickup.querySelector("details").open = true;
    clearTimeout(pickupTimer);
    if (!d.checking) return;
    pickupTimer = setTimeout(async () => {
      let next = d;
      try { next = await api.getTodayPickup(); } catch (e) { /* ask again */ }
      showPickup(next);
      if (alive && !next.checking) {
        await load();
        if (alive && data && data.has_data && !digest.innerHTML) await loadDigest();
      }
    }, PICKUP_POLL_MS);
  }

  async function loadPickup() {
    try { showPickup(await api.getTodayPickup()); } catch (e) { /* like the digest */ }
  }

  async function changePickup(control, call) {
    control.disabled = true;
    try {
      showPickup(await call());
    } catch (err) {
      await loadPickup();
      showError(pickup.querySelector(".td-pickup"), err);
    }
  }

  async function saveDigest(btn) {
    const card = btn.closest(".td-digest");
    const channels = [["#tdDigestEmail", "email"], ["#tdDigestWechat", "wechat"]]
      .filter(([sel]) => card.querySelector(sel).checked).map(([, c]) => c);
    btn.disabled = true;
    try {
      const d = await api.saveTodayDigest({
        enabled: card.querySelector("#tdDigestOn").checked,
        time: card.querySelector("#tdDigestTime").value, channels });
      if (!alive) return;
      digest.innerHTML = digestHTML(d);
      const ok = digest.querySelector(".sch-ok");
      ok.hidden = false;
      ok.textContent = d.enabled ? "已保存，晨报已开启。" : "已保存，晨报已关闭。";
    } catch (err) {
      btn.disabled = false;
      showError(card, err);
    }
  }

  function showError(row, err) {
    const msg = row && row.querySelector(".td-msg");
    if (msg) { msg.hidden = false; msg.textContent = err.message; }
  }

  async function run(btn, row, fn) {
    const buttons = row.querySelectorAll("button");
    buttons.forEach((b) => { b.disabled = true; });
    try {
      await fn();
      await load();
    } catch (err) {
      buttons.forEach((b) => { b.disabled = false; });
      showError(row, err);
    }
  }

  el.addEventListener("change", (e) => {
    if (e.target.id === "tdPickupOn") changePickup(e.target, () => api.saveTodayPickup(e.target.checked));
  });

  el.addEventListener("click", async (e) => {
    const btn = e.target.closest("button");
    if (!btn || !el.contains(btn)) return;
    const item = btn.closest("[data-id]");
    const held = btn.closest(".td-held");
    const id = item && item.dataset.id;
    if (btn.classList.contains("td-digest-save")) {
      await saveDigest(btn);
    } else if (btn.classList.contains("td-pickup-check")) {
      await changePickup(btn, api.checkTodayPickup);
    } else if (btn.classList.contains("td-decide") && id) {
      await run(btn, item, () => api.todayDecide(id, btn.dataset.action));
    } else if (btn.classList.contains("td-snooze") && id) {
      await run(btn, item, () => api.todaySnooze(id, Number(btn.dataset.days)));
    } else if (btn.classList.contains("td-undo") && id) {
      await run(btn, item, () => api.todayUndo(id));
    } else if (btn.classList.contains("td-held-confirm") && held) {
      await run(btn, held, () => api.todayConfirmHeld(held.dataset.run));
    } else if (btn.classList.contains("td-held-reject") && held) {
      await run(btn, held, () => api.todayRejectHeld(held.dataset.run));
    } else if (btn.classList.contains("td-hist") && id) {
      const box = item.querySelector(".td-history");
      if (!box.hidden) { box.hidden = true; return; }
      box.hidden = false;
      box.innerHTML = skeleton({ lines: 2 });
      try {
        const h = await api.todayHistory(id);
        box.innerHTML = historyHTML(h.events || [], (h.item || {}).currency);
      } catch (err) {
        box.innerHTML = `<p class="form-error">${esc(err.message)}</p>`;
      }
    }
  });

  await load();
  if (alive) await loadPickup();
  // Nothing to put in a digest yet: the empty page only points at the first upload.
  if (alive && data && data.has_data) await loadDigest();
  return () => { alive = false; clearTimeout(pickupTimer); };
}
