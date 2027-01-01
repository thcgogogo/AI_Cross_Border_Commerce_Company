// ===========================================================================
// owner.js — the owner page (/owner): what went wrong and what sellers wrote (owner_problems.js), who
// can sign in (owner_accounts.js) and how every account uses this install, in English, because only
// the owner of the site reads it (docs/usage-records.md). It
// is reached from the account sheet; anyone else gets a 403 from the server and a sentence here.
//
// usage_report.py adds everything up; this page only draws it. An account that is not recorded is
// named as such and never shown as zero, and a figure that is not known says "unknown".
// ===========================================================================
import * as api from "../api.js";
import { esc, groupsHTML, showGroup, skeletonCard } from "../components.js";
import { isAuthError, requestLogin } from "../errors.js";
import { headHTML } from "../finance.js";
import { mountAccounts } from "./owner_accounts.js";
import { nowrap, table, time } from "./owner_parts.js";
import { mountMessages, mountProblems } from "./owner_problems.js";
import { mountStorage, mountTerms } from "./owner_rules.js";

const PERIODS = { 7: "7 days", 30: "30 days", 90: "90 days", 364: "1 year" };
const HEIGHT = 170;
const EDGE = { left: 38, right: 6, top: 12, bottom: 24 };

// ---- figures -------------------------------------------------------------------------------------
const count = (n) => Number(n || 0).toLocaleString("en-US");
const plural = (n, one, many = `${one}s`) => `${count(n)} ${n === 1 ? one : many}`;
const spent = (minutes) => (minutes < 120 ? plural(minutes, "minute") : plural(Math.round(minutes / 60), "hour"));
const yuan = (text) => `¥${text}`;
// "2026-06-01" is a day of the app's time zone: no Date in between may move it.
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const day = (iso) => (iso ? `${Number(iso.slice(8, 10))} ${MONTHS[iso.slice(5, 7) - 1]} ${iso.slice(0, 4)}` : "—");
const shortDay = (iso) => day(iso).slice(0, -5);
const amount = (text) => (text == null ? unknown : Number(text).toLocaleString("en-US",
  { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
const unknown = `<span class="muted">unknown</span>`;

function card(title, about, body, csv, d) {
  return `<section class="card"><h2 class="acq-h">${title}</h2>
    ${about ? `<p class="muted">${about}</p>` : ""}${body}${csv
    ? `<div class="usage-acts"><a class="link-btn" href="${api.ownerCsvURL(csv, d.days)}" download>Download CSV${d.account ? " (all accounts)" : ""}</a></div>` : ""}</section>`;
}

const tile = (label, value, more = "") => `<div><dt>${label}</dt><dd>${value}${more ? `<small>${more}</small>` : ""}</dd></div>`;

const unpriced = (n) => (n ? `<br><span class="muted acq-id">+ ${plural(n, "call")} without a known price</span>` : "");

// ---- the parts -------------------------------------------------------------------------------------
function tilesHTML({ totals: t, accounts, account }) {
  const first = account
    ? tile("Active days", count(accounts[0].use ? accounts[0].use.active_days : 0))
    : tile("Active accounts", count(t.active), `of ${plural(t.accounts, "account")}, ${count(t.recorded)} recorded`);
  return `<div class="figs"><dl class="facts">${first}
    ${tile("Time in the app", spent(t.minutes), "an estimate")}
    ${tile("Actions", count(t.actions))}
    ${tile("Files uploaded", count(t.files))}
    ${tile("AI calls", count(t.calls), t.unpriced ? `${count(t.unpriced)} without a known price` : "")}
    ${tile("AI cost, sellers' keys", yuan(t.cost_own), "paid by the sellers")}
    ${tile("AI cost, your keys", yuan(t.cost_site), "paid by you")}
    ${tile("Failures", count(t.failed), `and ${plural(t.refused, "refusal")}`)}</dl></div>`;
}

const STATES = { recorded: ["pill-done", "Recorded"], off: ["pill-idle", "Switched off"],
  "not asked": ["pill-idle", "Not answered yet"] };

function accountsHTML(d) {
  const use = (show) => (a) => (a.use ? show(a.use) : `<span class="muted">—</span>`);
  const seen = (iso) => { const [date, hour] = time(iso).split(", "); return `${nowrap(date)}${hour ? `<div class="muted acq-id">${esc(hour)}</div>` : ""}`; };
  return card("Accounts", "Minutes are an estimate from the time between steps. Someone who switched recording off, or has not answered the notice, shows no figures: that does not mean they use nothing.",
    table([
      ["Account", (a) => `${a.id && !d.account ? `<button type="button" class="link-btn" data-account="${esc(a.id)}">${esc(a.email)}</button>` : `<b>${esc(a.email)}</b>`}
        <div class="muted acq-id">${esc([a.name, a.company].filter(Boolean).join(" · "))}</div>`],
      ["Joined", (a) => nowrap(day(a.joined))],
      ["Recording", (a) => `<span class="pill ${STATES[a.state][0]}">${STATES[a.state][1]}</span>`],
      ["Last seen", use((u) => seen(u.last_seen)), false, true],
      ["Active days", use((u) => count(u.active_days)), true],
      ["Visits", use((u) => `${count(u.visits)}<div class="muted acq-id">${plural(u.minutes, "minute")}</div>`), true],
      ["Actions", use((u) => `${count(u.actions)}<div class="muted acq-id">${plural(u.files, "file")}</div>`), true],
      ["Failures", use((u) => count(u.failed)), true],
      ["AI cost", use((u) => `${yuan(u.cost_own)} <span class="muted acq-id">own key</span><br>${yuan(u.cost_site)} <span class="muted acq-id">your key</span>${u.unpriced ? `<div class="muted acq-id">+ ${count(u.unpriced)} unpriced</div>` : ""}`), true],
    ], d.accounts), "accounts", d);
}

// The days of one bar: "3 Dec 2026", or "3 Dec – 9 Dec 2026" for a week.
const span = (r) => (r.from === r.to ? day(r.to) : `${shortDay(r.from)} – ${day(r.to)}`);

function chartsHTML(d) {
  const per = d.spans[0].from === d.spans[0].to ? "day" : "week";
  const chart = (key, title) => `<div><h3 class="acq-h">${title} per ${per}</h3><div class="owner-plot" data-plot="${key}"></div></div>`;
  return `<section class="card"><div class="owner-charts">
      ${d.account ? "" : chart("active", "Active accounts")}${chart("actions", "Actions")}</div>
    <details class="td-group"><summary>Show these figures as a table</summary>${table([
    [per === "day" ? "Day" : "Week", (r) => nowrap(span(r))],
    ...(d.account ? [] : [["Active accounts", (r) => count(r.active), true]]),
    ["Actions", (r) => count(r.actions), true], ["Failures", (r) => count(r.failed), true],
  ], [...d.spans].reverse())}</details></section>`;
}

const TIMES = [["Times", (r) => count(r.count), true, true], ["Accounts", (r) => count(r.accounts), true]];

function featuresHTML(d) {
  const used = d.features.filter((f) => f.count);
  const rows = [];
  used.forEach((f, i) => {
    if (!i || used[i - 1].area !== f.area) rows.push({ heading: f.area });
    rows.push(f);
  });
  const idle = {};
  d.features.filter((f) => !f.count).forEach((f) => { (idle[f.area] = idle[f.area] || []).push(f.name); });
  return card("Features used", "A refusal is an answer the app meant to give, such as “this file is not complete”. A failure is a fault inside the app.",
    `${table([["Feature", (f) => esc(f.name)], ...TIMES, ["Refused", (f) => count(f.refused), true],
      ["Failed", (f) => count(f.failed), true], ["Last used", (f) => nowrap(day(f.last))]], rows)}
    ${Object.keys(idle).length ? `<details class="td-group"><summary>Not used in this period</summary><ul class="td-pick-list">${
      Object.entries(idle).map(([area, names]) => `<li><b>${esc(area)}</b>: ${names.map(esc).join(", ")}</li>`).join("")}</ul></details>` : ""}`,
    "features", d);
}

function listsHTML(d) {
  const list = (title, rows, columns) => `<div><h2 class="acq-h">${title}</h2>${
    table([["Name", (r) => esc(r.name)], ...columns], rows)}</div>`;
  return `<section class="card"><div class="owner-lists">${list("Pages opened", d.pages, TIMES)}${
    list("Background work", d.runs, [TIMES[0], ["Failed", (r) => count(r.failed), true]])}${
    list("Kinds of files", d.file_kinds, [["Uploads", (r) => count(r.count), true]])}</div></section>`;
}

function modelsHTML(d) {
  return card("AI models", "Costs are worked out from list prices, so a provider's bill can differ.", `${table([
    ["Model", (m) => `${esc(m.model)}<div class="muted acq-id">${esc(m.provider)}</div>`],
    ["Paid by", (m) => (m.own_key ? "the seller's key" : "your key")],
    ["Calls", (m) => count(m.calls), true], ["Accounts", (m) => count(m.accounts), true],
    ["Tokens in", (m) => count(m.input_tokens), true], ["Tokens out", (m) => count(m.output_tokens), true],
    ["Cost", (m) => (m.unpriced === m.calls ? unknown : yuan(m.cost) + unpriced(m.unpriced)), true, true],
  ], d.models, "No AI calls in this period.")}
    ${d.work.length ? `<h3 class="acq-h">What they were used for</h3>${table([
    ["Work", (w) => esc(w.name)], ["Calls", (w) => count(w.calls), true],
    ["Cost", (w) => (w.unpriced === w.calls ? unknown : yuan(w.cost) + unpriced(w.unpriced)), true]], d.work)}` : ""}`,
  "models", d);
}

function errorsHTML(d) {
  return card("Errors", "The kind of error only. Messages are not kept, because they can hold what a seller typed.", `${table([
    ["What", (p) => `${esc(p.name)}<div class="muted acq-id">${esc(p.where)}</div>`],
    ["Kind", (p) => (p.status && p.status < 500 ? "Refused" : `<b>Failed</b>`)],
    ["Reason", (p) => esc([p.reason, p.status].filter(Boolean).join(" · ") || "—")],
    ...TIMES, ["Last day", (p) => nowrap(day(p.last))]], d.problems, "Nothing went wrong in this period.")}
    ${d.newest_errors.length ? `<details class="td-group"><summary>Newest failures, one by one</summary>${table([
    ["When", (e) => nowrap(time(e.at))], ["Account", (e) => esc(e.email)], ["What", (e) => esc(e.name)],
    ["Reason", (e) => esc([e.reason, e.status].filter(Boolean).join(" · ") || "—")]], d.newest_errors)}</details>` : ""}`,
  "errors", d);
}

function salesHTML(d) {
  const abouts = [...new Map(d.sales.map((s) => [s.source, s.about]))];
  const figure = (n) => (n == null ? unknown : count(n));
  return card("Sales", "Monthly totals from the files each seller uploads, for all months that are kept, whatever period is chosen above. The sources overlap, so do not add them up. No total covers everything a seller sells.", `${table([
    ["Account", (s) => esc(s.email)], ["Source", (s) => esc(s.source)], ["Platform", (s) => esc(s.platform)],
    ["Month", (s) => (s.month ? `${MONTHS[s.month.slice(5) - 1]} ${esc(s.month.slice(0, 4))}` : `${esc(day(s.from))} – ${esc(day(s.to))}`)],
    ["Days covered", (s) => (s.month ? nowrap(`${shortDay(s.from)} – ${shortDay(s.to)}`) : "—")],
    ["Sales", (s) => (s.sales == null ? unknown : `${amount(s.sales)} ${esc(s.currency)}`), true, true],
    ["Orders", (s) => figure(s.orders), true], ["Units", (s) => figure(s.units), true],
    ["Refunds", (s) => (s.refunds == null ? unknown : `${amount(s.refunds)} ${esc(s.currency)}`), true],
  ], d.sales, "No sales figures yet. They appear when a recorded seller uploads order, advertising, traffic or settlement files.")}
    ${abouts.length ? `<ul class="td-pick-list">${abouts.map(([source, about]) => `<li><b>${esc(source)}</b>: ${esc(about)}</li>`).join("")}</ul>` : ""}`,
  "sales", d);
}

const KINDS = { page: "Opened", action: "Did", run: "Background work", error: "Error" };

function stepsHTML(d) {
  if (!d.account) return "";
  return card("Newest steps", "", table([
    ["What", (s) => `<b>${esc(s.name)}</b><small>${esc(KINDS[s.kind] || s.kind)}</small>`], ["When", (s) => nowrap(time(s.at)), false, true],
    ["Files", (s) => (s.files ? esc([s.files, s.file_kinds.join(", ")].filter(Boolean).join(" · ")) : "")],
    ["Took", (s) => (s.took_ms == null ? "" : `${(s.took_ms / 1000).toFixed(1)} s`), true],
    ["Result", (s) => (s.ok ? "" : esc(s.reason || "not done"))]], d.steps));
}

function notesHTML(d) {
  const notes = [];
  if (!d.available) notes.push("Recording is switched off for this site (USAGE_RECORDS=0). Below is what was recorded before.");
  if (!d.contact) notes.push("Sellers see no contact yet. Put an address in SITE_CONTACT in the .env file, so that they know whom to ask about their data.");
  return notes.map((n) => `<p class="muted">${n}</p>`).join("");
}

function bodyHTML(d) {
  return `${notesHTML(d)}${tilesHTML(d)}${chartsHTML(d)}${d.account ? stepsHTML(d) : ""}${accountsHTML(d)}${
    featuresHTML(d)}${listsHTML(d)}${modelsHTML(d)}${errorsHTML(d)}${salesHTML(d)}
    <p class="muted">Days follow the time zone of the app; times are those of your browser. Records older than ${
  esc(d.keep_days)} days are deleted every night. Never recorded: what a seller types, file names, keys.</p>`;
}

// ---- the charts -------------------------------------------------------------------------------------
// The top of the axis and its ticks: whole numbers, at most four steps.
function scale(max) {
  let step = 1;
  for (let unit = 1; step * 4 < max; unit *= 10) {
    step = [1, 2, 5, 10].map((n) => n * unit).find((n) => n * 4 >= max) || step;
  }
  const top = step * Math.max(1, Math.ceil(max / step));
  return Array.from({ length: top / step + 1 }, (_, i) => i * step);
}

// One series as columns, one for each day or week.
function plot(box, rows, key, noun) {
  const width = box.clientWidth;
  if (!width) return;
  const inner = width - EDGE.left - EDGE.right;
  const base = HEIGHT - EDGE.bottom;
  const ticks = scale(Math.max(...rows.map((r) => r[key])));
  const slot = inner / rows.length;
  const x = (i) => EDGE.left + slot * (i + 0.5);
  const y = (v) => base - ((base - EDGE.top) * v) / ticks[ticks.length - 1];
  const wide = Math.max(1, Math.min(24, slot - (slot < 6 ? 1 : 2)));
  const column = (r, i) => {
    if (!r[key]) return "";
    const [l, t] = [x(i) - wide / 2, y(r[key])];
    const round = Math.min(4, wide / 2, base - t);
    return `<path class="mark" data-i="${i}" d="M${l},${base}V${t + round}q0,${-round} ${round},${-round}h${wide - 2 * round}q${round},0 ${round},${round}V${base}z"/>`;
  };
  const last = rows.length - 1;
  const labels = [[0, "start"], ...(width > 260 ? [[Math.floor(last / 2), "middle"]] : []), [last, "end"]];
  box.innerHTML = `<svg height="${HEIGHT}" viewBox="0 0 ${width} ${HEIGHT}" tabindex="0" role="img"
      aria-label="Columns of ${esc(noun[1])}, ${esc(day(rows[0].from))} to ${esc(day(rows[last].to))}. The arrow keys read one column at a time.">
    ${ticks.map((t) => `<line class="grid" x1="${EDGE.left}" x2="${width - EDGE.right}" y1="${y(t)}" y2="${y(t)}"/>
      <text x="${EDGE.left - 8}" y="${y(t) + 4}" text-anchor="end">${count(t)}</text>`).join("")}
    ${rows.map(column).join("")}
    ${labels.map(([i, anchor]) => `<text x="${anchor === "start" ? EDGE.left : anchor === "end" ? width - EDGE.right : x(i)}" y="${HEIGHT - 6}" text-anchor="${anchor}">${esc(shortDay(anchor === "end" ? rows[i].to : rows[i].from))}</text>`).join("")}
  </svg><div class="owner-tip" role="status" hidden></div>`;
  const svg = box.firstElementChild;
  const tip = box.querySelector(".owner-tip");
  let at = -1;
  const show = (i) => {
    at = i;
    svg.querySelectorAll(".mark.on").forEach((m) => m.classList.remove("on"));
    tip.hidden = i < 0;
    if (i < 0) return;
    const mark = svg.querySelector(`[data-i="${i}"]`);
    if (mark) mark.classList.add("on");
    const value = rows[i][key];
    tip.innerHTML = `<b>${count(value)}</b> <span>${esc(noun[value === 1 ? 0 : 1])} · ${esc(span(rows[i]))}</span>`;
    tip.style.left = `${Math.max(0, Math.min(x(i) - tip.offsetWidth / 2, width - tip.offsetWidth))}px`;
  };
  svg.addEventListener("pointermove", (e) => {
    const i = Math.floor((e.clientX - svg.getBoundingClientRect().left - EDGE.left) / slot);
    show(i >= 0 && i <= last ? i : -1);
  });
  svg.addEventListener("pointerleave", () => show(-1));
  svg.addEventListener("blur", () => show(-1));
  svg.addEventListener("keydown", (e) => {
    const step = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
    if (!step) return;
    e.preventDefault();
    show(at < 0 ? last : Math.max(0, Math.min(last, at + step)));
  });
}

const ABOUT = "Only you can open this page.";
const PARTS = [["problems", "Problems"], ["messages", "Messages"], ["who", "Who can sign in"], ["room", "Storage"], ["terms", "Terms of use"],
  ["usage", "How it is used"]];
const NOUNS = { active: ["active account", "active accounts"], actions: ["action", "actions"] };

// -----------------------------------------------------------------------------------------------------
export async function mount(el) {
  let days = 30;
  let account = "";
  let data = null;
  let accounts = [];                    // of everybody, for the list to choose from
  let seq = 0;

  el.innerHTML = `<div class="page owner" lang="en" data-camera="soon">
    <header>${headHTML({ title: "Owner page", say: ABOUT })}</header>
    <div class="stage flat" data-stage></div>
    ${groupsHTML(PARTS, "problems", "Parts of the owner page")}
    <div class="cover">
      <div data-in="problems" data-part="problems">${skeletonCard()}</div>
      <div data-in="messages" data-part="messages"></div>
      <div data-in="who" data-part="who">${skeletonCard()}</div>
      <div data-in="room" data-part="room"></div>
      <div data-in="terms" data-part="terms"></div>
      <div data-in="usage"><div class="owner-tools"><div class="choices owner-periods" role="group" aria-label="Period">${
  Object.entries(PERIODS).map(([n, label]) => `<button type="button" data-days="${n}" aria-pressed="${Number(n) === days}">${label}</button>`).join("")}</div>
        <label class="field"><span class="field-label">Account</span><span class="pick"><select class="field-input" id="ownerAccount"><option value="">All accounts</option></select></span></label></div>
        <div class="owner-body" aria-live="off">${skeletonCard()}</div></div>
    </div></div>`;
  const page = el.firstElementChild;
  showGroup(page, "problems");
  // The title says how the site is doing, once that is known.
  const problems = (n) => {
    page.querySelector("header").innerHTML = headHTML({ title: n ? `${plural(n, "thing needs", "things need")} a look.` : "No problems found.", say: ABOUT });
  };
  const messages = (n) => { page.querySelector('[data-group="messages"]').textContent = n ? `Messages (${count(n)} new)` : "Messages"; };
  const body = page.querySelector(".owner-body");
  const choice = page.querySelector("#ownerAccount");

  const plots = () => {
    if (data) body.querySelectorAll("[data-plot]").forEach((box) => plot(box, data.spans, box.dataset.plot, NOUNS[box.dataset.plot]));
  };
  let width = 0;
  const watch = new ResizeObserver(() => {
    if (body.clientWidth !== width) { width = body.clientWidth; plots(); }
  });

  function draw() {
    if (!data.account) {
      accounts = data.accounts.filter((a) => a.id);
      choice.innerHTML = `<option value="">All accounts</option>${accounts.map((a) => `<option value="${esc(a.id)}">${esc(a.email)}</option>`).join("")}`;
    }
    choice.value = account;
    page.querySelectorAll("[data-days]").forEach((b) => b.setAttribute("aria-pressed", String(Number(b.dataset.days) === days)));
    body.innerHTML = bodyHTML(data);
    plots();
  }

  async function load() {
    const mine = ++seq;
    body.setAttribute("aria-busy", "true");
    let next;
    try {
      next = await api.getOwnerUsage(days, account);
    } catch (e) {
      if (!page.isConnected || mine !== seq) return;
      body.removeAttribute("aria-busy");
      if (isAuthError(e)) { requestLogin(); return; }
      data = null;
      if (e.status === 403) {
        page.innerHTML = `${headHTML({ title: "Only the owner of this site can open this page.", say: `<span lang="zh">${esc(e.message)}</span>` })}
          <div class="stage" data-stage></div>`;
        return;
      }
      body.innerHTML = `<section class="card"><p>The figures could not be loaded${e.status ? "" : ": the server cannot be reached"}.</p>
        <button type="button" class="ghost-btn" data-again>Try again</button></section>`;
      return;
    }
    if (!page.isConnected || mine !== seq) return;
    body.removeAttribute("aria-busy");
    data = next;
    draw();
  }

  page.addEventListener("click", (e) => {
    const button = e.target.closest("button");
    if (!button) return;
    if (button.dataset.group) showGroup(page, button.dataset.group);
    else if (button.dataset.days) { days = Number(button.dataset.days); load(); }
    else if (button.dataset.account) { account = button.dataset.account; window.scrollTo(0, 0); load(); }
    else if ("again" in button.dataset) load();
  });
  choice.addEventListener("change", () => { account = choice.value; load(); });

  watch.observe(body);
  const part = (name) => page.querySelector(`[data-part="${name}"]`);
  await Promise.all([mountProblems(part("problems"), problems), mountMessages(part("messages"), messages),
    mountAccounts(part("who")), mountStorage(part("room")), mountTerms(part("terms")), load()]);
  return () => watch.disconnect();
}
