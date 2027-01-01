// ===========================================================================
// today.js — 今日, the morning page (daily operator step 3).
//
// Everything on this page comes from GET /api/today, which Python assembles from the
// lasting items and the latest 现金位置 run: which items appear, in what order, and every
// number. This view only lays it out and sends the seller's clicks back:
//   - one item at a time with its amount very large, and up to five ranked ones to choose from; the
//     line touches the country whose currency it is in;
//   - 自上次查看以来: new / worse / reopened / resolved since this browser's last visit;
//   - 需要你看一眼: closures held for the seller (confirm / reject) and items older
//     than the latest files reach;
//   - 其他事项: the rest, folded, grouped by source.
// An action calls the same classify the old worklist pages use, so the two views stay in
// step. Nothing here sends a reminder or moves money: 催收 is only a link to its page.
// No amount is ever added across sources. Files chosen or dropped here are read by the chat,
// which knows every kind of them.
// ===========================================================================
import * as api from "../api.js";
import { state } from "../state.js";
import { act, cny, esc, factsHTML, phrases, rowHTML, skeleton } from "../components.js";
import { renderErrorState } from "../errors.js";
import { cityOf } from "../market.js";
import { flare } from "../planet.js";
import { handOver } from "./chat.js";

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

export function when(iso) {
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

// ---- one item ------------------------------------------------------------------
// Why it stands here, in a word: [word, look of its dot].
function urgency(it) {
  if (it.state && it.state !== "open") return [STATE_LABELS[it.state] || it.state, "off"];
  if (it.tier === 1) return [it.past_deadline ? (it.source_kind === "ar" ? "已逾期" : "已过截止日") : "即将到期", "bad"];
  if (it.tier === 2) return ["金额较大", ""];
  return [it.source_label, "off"];
}

const nameOf = (it) => [it.cause || it.source_label, it.ref].filter(Boolean).join(" · ");

function factsOf(it) {
  const facts = [["来源", esc(it.source_label)]];
  if (it.key_strength === "weak") facts.push(["参考号", "没有，是同类汇总"]);
  else if (it.ref) facts.push(["参考号", esc(it.ref)]);
  if (it.deadline) facts.push([it.deadline_label, esc(day(it.deadline))]);
  if (it.event_date && it.event_date !== it.deadline) facts.push(["日期", esc(day(it.event_date))]);
  if (it.first_seen_at) facts.push(["首次发现", esc(localDay(it.first_seen_at))]);
  if (it.amount_first != null && it.amount_now != null && it.amount_first !== it.amount_now) {
    facts.push(["金额变化", `${esc(money(it.amount_first, it.currency))} → ${esc(money(it.amount_now, it.currency))}`]);
  }
  if (it.decision) facts.push(["你的处理", esc(it.decision)]);
  if (it.state === "snoozed" && it.snooze_until) facts.push(["暂缓至", esc(day(it.snooze_until))]);
  if (it.stale) facts.push(["数据", "较旧，请上传最新文件"]);
  return facts;
}

// What the seller can say about it, and what happened to it so far. `main` gives its page the main button.
function actionsHTML(it, snoozeDays, main) {
  const canDecide = ["open", "snoozed", "out_of_window"].includes(it.state);
  const canSnooze = ["open", "out_of_window"].includes(it.state);
  const link = it.link ? `<a class="${main ? "go" : "quiet s"}" href="${esc(it.link.href)}" data-nav>${esc(it.link.label)}</a>` : "";
  const decide = canDecide ? (it.actions || []).map((a) =>
    `<button type="button" class="quiet s td-decide" data-action="${esc(a.key)}">${esc(a.label)}</button>`).join("") : "";
  const snooze = canSnooze ? (snoozeDays || []).map((d) =>
    `<button type="button" class="link-btn td-snooze" data-days="${esc(d)}">暂缓 ${esc(d)} 天</button>`).join("") : "";
  return `${main && link ? `<div class="acts">${link}</div>` : ""}
    <div class="acts td-say">${main ? "" : link}${decide}${snooze}<button type="button" class="link-btn td-hist" aria-expanded="false">历史</button></div>
    <div class="td-history" hidden></div>
    <p class="td-msg form-error" role="alert" hidden></p>`;
}

const itemRow = (it, snoozeDays) => rowHTML({ act: act(...urgency(it)), name: nameOf(it), why: it.source_label,
  value: money(it.amount_now, it.currency), attrs: ` data-id="${esc(it.id)}"`, more: `${factsHTML(factsOf(it))}${actionsHTML(it, snoozeDays, false)}` });

// What a 退税 deadline means, once per section however many items share it.
function dueNotesHTML(items) {
  return [...new Set(items.map((it) => it.deadline_note).filter(Boolean))].map((note) =>
    `<p class="sample">退税收汇：${esc(note)}</p>`).join("");
}

// ---- the page: one item large ----------------------------------------------------
const PICK = (words) => `<button type="button" class="${words === "上传文件" ? "go" : "quiet s"}" data-pick>${words}</button>`;

function headHTML(data, at) {
  const items = data.act_on || [];
  // One that is put off is not for today.
  const all = items.length + (data.everything_else || []).reduce((n, g) => n + g.items.filter((x) => x.state !== "snoozed").length, 0);
  const it = items[at];
  if (!it) {
    const waits = (data.needs_look.held || []).length || (data.needs_look.out_of_window || []).length;
    return `<h1>${phrases(waits ? "没有紧急的事，下面有几项等你确认。" : "今天没有要处理的事。")}</h1>
      <p class="say">金额都来自你的文件，由程序计算，不经过模型。</p><div class="stage" data-stage></div>
      <div class="acts">${PICK("上传新的文件")}</div>`;
  }
  const [word, look] = urgency(it);
  const facts = factsOf(it).filter(([label]) => label !== "首次发现");
  return `<h1>${phrases(all === 1 ? "今天有 1 件事。" : `今天有 ${all} 件事，${at ? "这是其中一件" : "先看这一笔"}。`)}</h1>
    <p class="big" id="tdSum">${esc(money(it.amount_now, it.currency))}</p>
    <div class="stage" data-stage></div>
    <div class="cover td-one" data-id="${esc(it.id)}"><p class="lead">${esc(nameOf(it))}</p>
      <div class="td-why">${act(word, look)}<span>${facts.map(([label, value]) => (label === "来源" ? value : `${esc(label)} ${value}`)).join(" · ")}</span></div>
      ${it.deadline_note ? `<p class="sample">退税收汇：${esc(it.deadline_note)}</p>` : ""}
      ${actionsHTML(it, data.snooze_days, true)}</div>
    ${items.length > 1 ? `<div class="choices" id="tdTodo" role="group" aria-label="先处理这几件">${items.map((x, i) =>
    `<button type="button" data-at="${i}" aria-pressed="${i === at}"><b>${esc(money(x.amount_now, x.currency))}</b><span>${esc(x.cause || x.source_label)}</span></button>`).join("")}</div>
      <p class="sample">按紧急程度、涉及金额、发生时间排序。</p>` : ""}`;
}

// ---- below: cash, what changed, what waits for a word, the rest ----------------------
function cashHTML(cash) {
  if (!cash) {
    return `<section class="sec"><h2>还没有现金计划。</h2>
      <div class="acts"><a class="quiet s" href="/cross-border/cash" data-nav>去生成现金计划</a></div></section>`;
  }
  return `<section class="sec"><h2>${phrases(cash.crunch_date ? `现金最早在 ${day(cash.crunch_date)} 紧张，缺口 ${cny(cash.shortfall)}。`
    : "按目前的计划，未来几周不会跌破现金缓冲。")}</h2>
    <p class="big m">${esc(cny(cash.available_now))}</p>
    <p class="sample">可动用现金 · 数据截至 ${esc(day(cash.as_of) || localDay(cash.created_at))}${cash.stale ? "，较旧" : ""}</p>
    <div class="acts"><a class="quiet s" href="${esc(cash.link)}" data-nav>打开现金计划</a></div></section>`;
}

function sinceHTML(changes, since) {
  const rows = changes.map((c) => {
    const it = c.item;
    const detail = c.change === "worse" && c.amount_before != null
      ? `${money(c.amount_before, it.currency)} → ${money(it.amount_now, it.currency)}`
      : money(it.amount_now, it.currency);
    const undo = c.change === "resolved" && it.state === "closed_by_data"
      ? `<button type="button" class="link-btn td-undo">撤销</button>` : "";
    return `<div data-id="${esc(it.id)}">${act(CHANGE_LABELS[c.change] || c.change, c.change === "resolved" ? "" : c.change === "worse" ? "bad" : "off")}
        <span><b>${esc(nameOf(it))}</b><small>${esc(it.source_label)}${c.change === "resolved" && c.note ? ` · ${esc(noteText(c.note))}` : ""}</small>
          ${undo}<span class="td-msg form-error" role="alert" hidden></span></span>
        <span class="v">${esc(detail)}</span></div>`;
  }).join("");
  return `<section class="sec"><h2>自上次查看以来</h2>
    <p>${changes.length ? `从 ${esc(when(since))} 起，数据带来的变化。` : `从 ${esc(when(since))} 起，没有新的变化。`}</p>
    ${rows ? `<div class="rows">${rows}</div>` : ""}</section>`;
}

function needsLookHTML(needs, snoozeDays) {
  const held = needs.held || [];
  const oow = needs.out_of_window || [];
  const batches = held.map((b) => `<section class="sec td-held" data-run="${esc(b.run_id)}">
      <h2>${phrases(`${b.source_label}：第 ${b.run_id} 次上传想关闭 ${b.items.length} 项，等你确认。`)}</h2>
      <p>${b.reason ? `${esc(b.reason)}。` : ""}确认前这些事项保持原状。</p>
      <div class="rows two">${b.items.map((it) =>
    `<div><span><b>${esc(nameOf(it))}</b></span><span class="v">${esc(money(it.amount_now, it.currency))}</span></div>`).join("")}</div>
      <div class="acts td-say"><button type="button" class="quiet s td-held-confirm">确认关闭</button>
        <button type="button" class="quiet s td-held-reject">不采纳，继续跟踪</button></div>
      <p class="td-msg form-error" role="alert" hidden></p></section>`).join("");
  const old = oow.length ? `<section class="sec"><h2>早于最近文件覆盖范围的事项</h2>
      <p>最新文件已不再覆盖这些日期，无法由数据确认是否已解决，请自行判断。</p>
      <div class="rows">${oow.map((it) => itemRow(it, snoozeDays)).join("")}</div></section>` : "";
  return batches + old;
}

function restHTML(groups, snoozeDays) {
  if (!groups.length) return "";
  return `<section class="sec"><h2>其他事项</h2>
      ${groups.map((g) => `<details class="td-group"><summary>${esc(g.source_label)} · ${esc(g.items.length)} 项</summary>
          ${dueNotesHTML(g.items)}<div class="rows">${g.items.map((it) => itemRow(it, snoozeDays)).join("")}</div></details>`).join("")}
    </section>`;
}

const sourcesHTML = (sources) => (sources.length ? `<section class="sec"><h2>最近上传的文件</h2>
    <div class="rows two">${sources.map((s) => `<div><span><b>${esc(s.source_label)}</b><small>${esc(s.open_count)} 项未关闭${s.stale ? "。数据较旧，请上传最新文件" : ""}</small></span>
      <span class="v">${s.latest_upload ? esc(s.latest_upload) : "暂无上传"}</span></div>`).join("")}</div></section>` : "");

const emptyHTML = () => `<h1>今天还没有事项。</h1>
  <p class="say"><span>放一份对账、应收或三流合一的文件进来，</span><span>这里会按轻重排好今天该处理的事。</span></p>
  <div class="acts">${PICK("上传文件")}</div>
  <p class="foot">金额都来自你的文件，由程序计算，不经过模型。</p><div class="stage" data-stage></div>`;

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
export async function mount(el, ctx) {
  const since = takeVisitSince();
  el.innerHTML = `<div class="page today" data-camera="today"><div data-part="head"><h1>今日</h1>${skeleton()}</div>
      <div class="cover" data-part="body"></div>
      <p class="foot sample cover">让文件自动进来，或者每天早上收到这一页的要点：<a href="/settings" data-nav>到「设置」里开启</a>。</p>
      <input class="td-file" type="file" accept=".xlsx,.csv,.xls" aria-label="上传文件" multiple hidden></div>`;
  const page = el.firstElementChild;
  const part = (name) => page.querySelector(`:scope > [data-part="${name}"]`);
  let alive = true;
  let data = null;
  let shown = null;                   // the item on top, by its ID: it stays there when the list is read again

  function draw() {
    if (!data.has_data) {
      page.dataset.city = "";
      part("head").innerHTML = emptyHTML();
      part("body").innerHTML = "";
      return;
    }
    const items = data.act_on || [];
    const at = Math.max(0, items.findIndex((it) => it.id === shown));
    page.dataset.city = items[at] ? cityOf(items[at].currency || "CNY") : "";
    part("head").innerHTML = headHTML(data, at);
  }

  async function load() {
    try {
      data = await api.getToday(since);
    } catch (e) {
      if (!alive) return;
      part("head").innerHTML = "<h1>今日</h1>";
      renderErrorState(part("body"), e, load);
      return;
    }
    if (!alive) return;
    draw();
    if (!data.has_data) return;
    const sd = data.snooze_days || [];
    part("body").innerHTML = needsLookHTML(data.needs_look || {}, sd)
      + restHTML(data.everything_else || [], sd)
      + sinceHTML(data.since_last || [], data.since)
      + cashHTML(data.cash)
      + sourcesHTML(data.sources || [])
      + ((data.act_on || []).length ? `<div class="acts td-more">${PICK("上传新的文件")}</div>` : "");
  }

  async function run(row, fn) {
    const buttons = row.querySelectorAll("button");
    buttons.forEach((b) => { b.disabled = true; });
    try {
      await fn();
      await load();
    } catch (err) {
      buttons.forEach((b) => { b.disabled = false; });
      const msg = row.querySelector(".td-msg");
      if (msg) { msg.hidden = false; msg.textContent = err.message; }
    }
  }

  // The chat reads every kind of file and asks when one leaves something out.
  function take(files) {
    if (!files.length) return;
    flare(1);
    handOver(files);
    ctx.navigate("/chat");
  }

  async function history(button, row) {
    const box = row.querySelector(".td-history");
    box.hidden = !box.hidden;
    button.setAttribute("aria-expanded", String(!box.hidden));
    if (box.hidden) return;
    box.innerHTML = skeleton({ lines: 2 });
    try {
      const h = await api.todayHistory(row.dataset.id);
      box.innerHTML = historyHTML(h.events || [], (h.item || {}).currency);
    } catch (err) {
      box.innerHTML = `<p class="form-error">${esc(err.message)}</p>`;
    }
  }

  page.addEventListener("click", async (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    const row = btn.closest("[data-id]");
    const held = btn.closest(".td-held");
    const is = (name) => btn.classList.contains(name);
    if ("pick" in btn.dataset) page.querySelector(".td-file").click();
    else if (btn.dataset.at) {
      shown = data.act_on[Number(btn.dataset.at)].id;
      draw();
      page.querySelector(`[data-at="${btn.dataset.at}"]`).focus({ preventScroll: true });
    } else if (held && is("td-held-confirm")) await run(held, () => api.todayConfirmHeld(held.dataset.run));
    else if (held && is("td-held-reject")) await run(held, () => api.todayRejectHeld(held.dataset.run));
    else if (!row) return;
    else if (is("td-decide")) await run(row, () => api.todayDecide(row.dataset.id, btn.dataset.action));
    else if (is("td-snooze")) await run(row, () => api.todaySnooze(row.dataset.id, Number(btn.dataset.days)));
    else if (is("td-undo")) await run(row, () => api.todayUndo(row.dataset.id));
    else if (is("td-hist")) await history(btn, row);
  });
  page.addEventListener("change", (e) => { if (e.target.type === "file") take([...e.target.files]); });

  const holds = (e) => !!e.dataTransfer && [...e.dataTransfer.types].includes("Files");
  const over = (e) => { if (holds(e)) { e.preventDefault(); flare(0.7); } };
  const drop = (e) => { if (holds(e)) { e.preventDefault(); take([...e.dataTransfer.files]); } };
  document.addEventListener("dragover", over);
  document.addEventListener("drop", drop);

  load();
  return () => {
    alive = false;
    document.removeEventListener("dragover", over);
    document.removeEventListener("drop", drop);
  };
}
