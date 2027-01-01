// ===========================================================================
// ar.js — 应收账款管理 + 催收 (AR aging + dunning), a check of 跨境财务 (cross_border.js).
//
//   • base          the run form (pick format + upload 发票台账 / 回款记录 / 客户主数据)
//                   with a live progress feed, plus the 应收账款 history list.
//   • base/<runId>  the result: 逾期总额 very large, the other figures and the aging buckets under
//                   the line, the 逾期/异常 findings (确定/疑似) with one-tap classify, the 催收
//                   draft worklist (edit / approve / SEND=blocking / dismiss), a PDF + audit-ready
//                   Excel download, and the source-verified 账龄报告 with 【N】 anchors. On a server
//                   a seller has no send button: they copy the text or open it in their own mail
//                   program, send it themselves and mark it (`own_mailbox` in the answer of
//                   /api/ar/dunning). Every number is the engine's; this view only displays them.
//                   Fed by the customer-safe /api/ar/* endpoints.
// ===========================================================================
import * as api from "../api.js";
import { copyFrom } from "../clipboard.js";
import { cny, esc, factsHTML, renderMarkdown, skeleton } from "../components.js";
import { NOTHING, bannerHTML, fileField, figuresHTML, findingHTML, historyHTML, progressHTML, sourcesHTML, stateHTML, wireAnchors, wireFindings } from "../finance.js";
import { mailLink } from "../mail_link.js";
import { cityOf } from "../market.js";
import { pollJobStatus } from "../poll.js";

const CLASSIFY_OPTS = [
  { label: "confirmed", text: "已确认" },
  { label: "paid", text: "已收款" },
  { label: "dispute", text: "争议" },
  { label: "pending", text: "挂账" },
];
const AGING_BUCKETS = ["current", "0-30", "31-60", "61-90", "90+"];
const BUCKET_CN = { current: "未到期", "0-30": "0-30 天", "31-60": "31-60 天",
  "61-90": "61-90 天", "90+": "90 天以上" };
const TIER_CN = { reminder: "提醒", urge: "催促", final_notice: "最终通知",
  handoff: "转人工/法务" };

// ---------------------------------------------------------------------------
export async function mount(el, ctx) {
  if (ctx.params && ctx.params.runId) return mountResult(el, ctx, ctx.params.runId);
  return mountForm(el, ctx);
}

// ---- the run form + history -----------------------------------------------
async function mountForm(el, ctx) {
  const base = ctx.base;
  el.innerHTML = skeleton({ title: true, lines: 4 });

  let formats = [];
  try { formats = (await api.getArPacks()).formats || []; } catch (e) { /* leave empty */ }
  let history = [];
  try { history = (await api.getArHistory()).reports || []; } catch (e) { /* none yet */ }

  const last = history.find((h) => h.overdue_total != null);
  if (!last) ctx.head({ title: "谁欠多少，哪些逾期？", say: "上传发票台账、回款记录与客户主数据，得到一份可溯源的账龄报告和催收草稿。" });
  else {
    ctx.head(Number(last.overdue_total) ? { title: "上次核算，客户欠的钱里有这些已经逾期。", figure: cny(last.overdue_total), city: cityOf("CNY"), say: esc(last.period_label || "") }
      : { title: "上次核算，没有逾期的应收款。", city: cityOf("CNY"), say: esc(last.period_label || "") });
  }

  const opts = formats.map((p) =>
    `<option value="${esc(p.key)}">${esc(p.display_name_cn || p.key)}</option>`).join("");

  el.innerHTML = `<form id="arForm" class="sec fin-form" novalidate>
      <h2>${last ? "再核算一次" : "上传应收文件"}</h2>
      <div class="takes">
        ${fileField({ label: "应收发票台账", required: true, attrs: 'id="afInvFile"' })}
        ${fileField({ label: "回款记录", required: true, attrs: 'id="afPayFile"' })}
        ${fileField({ label: "客户主数据", note: "账期 / 信用额度 / 联系方式，可选", attrs: 'id="afCusFile"' })}
      </div>
      <div class="fin-two">
        <label class="field"><span class="field-label">应收格式</span>
          <select id="afFormat" class="field-input">${opts || `<option value="">通用应收台账</option>`}</select></label>
        <label class="field"><span class="field-label">核算期间（可选）</span>
          <input id="afPeriod" class="field-input" type="text" placeholder="例如 2026-06"></label>
      </div>
      <div class="acts"><button type="submit" id="afSubmit" class="go">开始核算应收</button></div>
      <p class="form-error" id="afErr" role="alert" hidden></p>
      <p class="sample">催收消息由你审核后发出，系统绝不自动发送。</p>
    </form>
    ${progressHTML("arProgress", "arFeed", "应收核算进行中…")}
    <section class="sec">
      <h2>应收核算历史</h2>
      ${historyHTML(history.map((r) => ({ href: `${base}/${r.run_id}`, name: r.period_label || `应收 #${r.run_id}`,
    why: `待核查 ${r.suspect_count} 项`, value: cny(r.overdue_total), unit: "逾期" })),
  "还没有应收核算记录。上传发票与回款，生成第一份账龄报告。")}
    </section>`;

  const $ = (id) => el.querySelector("#" + id);
  let pollTimer = null;

  $("arForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const err = $("afErr");
    err.hidden = true;
    const invFile = $("afInvFile").files[0];
    const payFile = $("afPayFile").files[0];
    const cusFile = $("afCusFile").files[0];
    if (!invFile || !payFile) {
      err.hidden = false; err.textContent = "请至少上传发票台账与回款记录。";
      return;
    }
    const fd = new FormData();
    fd.append("format_key", $("afFormat").value || "");
    fd.append("period", ($("afPeriod").value || "").trim());
    fd.append("invoices_file", invFile);
    // The list says what was unpaid the day it was saved; the file's own dates may be older.
    const saved = new Date(invFile.lastModified);
    fd.append("invoices_saved_on", [saved.getFullYear(), saved.getMonth() + 1, saved.getDate()]
      .map((n) => String(n).padStart(2, "0")).join("-"));
    fd.append("payments_file", payFile);
    if (cusFile) fd.append("customers_file", cusFile);

    const btn = $("afSubmit");
    btn.disabled = true; btn.textContent = "上传中…";
    let res;
    try {
      res = await api.startAr(fd);
    } catch (ex) {
      btn.disabled = false; btn.textContent = "开始核算应收";
      err.hidden = false; err.textContent = ex.message;
      return;
    }
    $("arProgress").hidden = false;
    pollTimer = pollJobStatus(res.job_id, $("arFeed"), (ok) => {
      if (ok && res.run_id) ctx.navigate(`${base}/${res.run_id}`);
      else { btn.disabled = false; btn.textContent = "重新核算"; }
    }, { errorText: "应收核算失败。" });
  });

  return () => { if (pollTimer) clearInterval(pollTimer); };
}

// ---- the result view ------------------------------------------------------
async function mountResult(el, ctx, runId) {
  const back = [ctx.base, "应收账款"];
  el.innerHTML = skeleton({ title: true, lines: 6 });

  let r;
  try { r = await api.getArResult(runId); } catch (e) {
    ctx.head({ back, title: `应收 #${runId} 打不开。`, say: esc((e.data && e.data.error) || e.message) });
    el.innerHTML = "";
    return;
  }

  const s = r.summary || {};
  const late = Number(s["逾期总额"]) || 0;
  if (s["逾期总额"] == null) ctx.head({ back, title: NOTHING, say: stateHTML([r.period_label], r.status) });
  else ctx.head({ back, title: late ? "客户欠的钱里，有这些已经逾期。" : "没有逾期的应收款。", figure: cny(late ? late : s["应收账款总额"]), city: cityOf("CNY"),
    say: stateHTML([late ? "逾期总额" : "应收账款总额", r.period_label], r.status) });

  el.innerHTML = `${s["逾期总额"] == null ? "" : figuresHTML([
    ["应收账款总额", cny(s["应收账款总额"])], ["逾期总额", cny(s["逾期总额"]), late],
    ["DSO", s["DSO"] == null ? "数据不足" : `${s["DSO"]} 天`],
    ["待人工核查", `${s["疑似条目数"] || 0} 项`, Number(s["疑似条目数"]) > 0],
  ])}
    ${r.bridge_ok === false ? bannerHTML("应收核算未平", "应收账款总额与「已核销 + 未结」不一致，请人工复核数据源。") : ""}
    <div class="acts">
      ${r.download_url ? `<a class="go" href="${esc(r.download_url)}">下载 PDF</a>` : ""}
      ${r.ledger_url ? `<a class="quiet" href="${esc(r.ledger_url)}">导出应收明细 (Excel)</a>` : ""}
    </div>

    <section class="sec">
      <h2>逾期 / 异常工作清单</h2>
      <p>确定 = 可直接催收；疑似 = 数据存疑，请先核实。一键分类后，下次核算会自动识别同类情况。</p>
      <div id="arFlagList">${skeleton({ lines: 3 })}</div>
    </section>
    <section class="sec">
      <h2>催收草稿</h2>
      <p>系统已按账龄与金额自动判定催收级别，并注入真实金额/到期日。
        <span id="arDunHow"></span>系统绝不自动发送。</p>
      <div id="arDunList">${skeleton({ lines: 3 })}</div>
    </section>
    <section class="sec"><h2>按账龄看</h2>${factsHTML(AGING_BUCKETS.map((b) => [BUCKET_CN[b], esc(cny(s[b]))]))}</section>
    <section class="sec"><h2>账龄报告</h2>
      <div class="prose">${r.final_report ? renderMarkdown(r.final_report, { anchors: true })
    : `<p class="muted">报告正文尚未生成。</p>`}</div>
      ${sourcesHTML(r.sources, (by) => (by === "ar_aging_engine" ? "应收引擎" : by))}
    </section>`;

  wireAnchors(el);
  await renderFlags(el, runId);
  await renderDunning(el, runId);
}

// ---- 逾期 / 异常 worklist --------------------------------------------------
async function renderFlags(el, runId) {
  const host = el.querySelector("#arFlagList");
  let items = [];
  try { items = (await api.getArFlags({ run_id: runId })).flags || []; }
  catch (e) { host.innerHTML = `<p class="form-error">${esc(e.message)}</p>`; return; }

  if (!items.length) {
    host.innerHTML = `<p class="muted">没有逾期或需要处理的条目。</p>`;
    return;
  }
  const suspect = items.filter((it) => it.grade === "疑似");
  const confirmed = items.filter((it) => it.grade !== "疑似");
  const group = (title, list) => (list.length ? `<h3>${title}</h3><div class="rows">${list.map((it) => flagRowHTML(it)).join("")}</div>` : "");
  host.innerHTML = group("疑似（请先核实）", suspect) + group("确定逾期", confirmed);
  wireFindings(host, CLASSIFY_OPTS, async (id, label) => (await api.classifyArFlag(id, label)).flag, (it) => flagRowHTML(it, true));
}

const flagRowHTML = (it, justDone) => findingHTML({
  id: it.id, word: it.grade === "疑似" ? ["疑似", ""] : ["逾期", "bad"], name: it.cause || "", amount: it.amount,
  detail: it.detail || it.invoice_ref || it.customer_ref || "",
  facts: [["账龄", esc(it.bucket || "—")], ...((it.suspect_reasons || []).length ? [["存疑", esc(it.suspect_reasons.join("、"))]] : [])],
  done: justDone || (it.status && it.status !== "open") ? it.user_label || it.cause || "—" : "", options: CLASSIFY_OPTS,
});

// ---- 催收 draft worklist ---------------------------------------------------
const SUBJECT = "应收账款付款提醒";
const OPEN_MAIL = "用我的邮箱打开";
const AFTER = "发出以后，请回到这里点「标记为已发送」，以免很快又提醒同一位客户。";

async function renderDunning(el, runId) {
  const host = el.querySelector("#arDunList"), how = el.querySelector("#arDunHow");
  let found;
  try { found = await api.getArDunning({ run_id: runId }); }
  catch (e) { host.innerHTML = `<p class="form-error">${esc(e.message)}</p>`; return; }
  const own = Boolean(found.own_mailbox);          // the seller sends it, not this site
  const msgs = new Map((found.messages || []).map((m) => [String(m.id), m]));
  how.textContent = own
    ? "请你审核后，用自己的邮箱发给客户，再标记为已发送。" : "每封都需你审核、确认后才会发送。";

  if (!msgs.size) {
    host.innerHTML = `<p class="muted">本期暂无需催收的客户。</p>`;
    return;
  }
  host.innerHTML = [...msgs.values()].map((m) => dunCardHTML(m, own)).join("");

  const cardOf = (id) => host.querySelector(`.dun-card[data-id="${CSS.escape(id)}"]`);
  const buttons = (card) => [...card.querySelectorAll("button[data-act]")];
  // Only the card that changed is drawn again: another one may hold an edit that is not saved yet.
  const show = (m) => {
    msgs.set(String(m.id), m);
    cardOf(String(m.id)).outerHTML = dunCardHTML(m, own);
  };

  host.addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-act]");
    if (!btn) return;
    const card = btn.closest(".dun-card");
    const id = card.dataset.id;
    const act = btn.dataset.act;
    const text = msgs.get(id).body;                // what is saved, and what the card shows
    const note = card.querySelector(".dun-note");
    card.querySelector(".dun-err").hidden = true;

    if (act === "edit") {
      const ta = card.querySelector(".dun-body");
      ta.removeAttribute("readonly");
      ta.focus();
      btn.dataset.act = "save"; btn.textContent = "保存";
      // Nothing may leave with the older wording while a newer one is being typed.
      buttons(card).forEach((b) => { b.disabled = b !== btn; });
      if (note) note.textContent = "先保存改动，再复制或打开邮件。";
      return;
    }
    if (act === "copy") {
      const done = await copyFrom(btn, text);
      note.textContent = (done ? "文字已复制，请粘贴到你的邮箱里发给客户。"
        : "没能自动复制，请选中上面的文字，手动复制。") + AFTER;
      return;
    }
    if (act === "mail") {
      const link = mailLink(SUBJECT, text);
      // Copy before the mail program comes to the front: a page behind it may not copy.
      const done = link.whole || await copyFrom(btn, text, [OPEN_MAIL, "文字已复制", OPEN_MAIL]);
      Object.assign(document.createElement("a"), { href: link.href }).click();
      note.textContent = (link.whole ? "邮件没有打开？点「复制」，再粘贴到你的邮箱里。"
        : done ? "文字较长，已经替你复制：请粘贴到打开的邮件里。邮件没有打开的话，粘贴到你的邮箱里也一样。"
          : "文字较长，没能自动复制：请手动复制上面的文字，粘贴到打开的邮件里。") + AFTER;
      return;
    }

    const were = buttons(card).filter((b) => !b.disabled);
    were.forEach((b) => { b.disabled = true; });   // a double click is one click
    try {
      let res;
      if (act === "save") res = await api.editArDunning(id, card.querySelector(".dun-body").value);
      else if (act === "approve") res = await api.approveArDunning(id);
      else if (act === "dismiss") res = await api.dismissArDunning(id);
      else if (act === "mark") res = await api.markArDunningSent(id, text);
      else if (act === "undo") res = await api.undoArDunningSent(id);
      else if (act === "received" || act === "not-received") {
        res = await api.reconcileArDunning(id, act === "received");
      } else if (act === "group") res = await api.sendArDunning(id, { channel: "wechat" });
      else if (act === "send") {
        const channel = card.querySelector(".dun-channel").value;
        const to = (card.querySelector(".dun-to").value || "").trim();
        if (channel === "email" && !to) { throw new Error("请填写收件人邮箱。"); }
        res = await api.sendArDunning(id, { channel, to });
      } else return;
      show(res.message);
    } catch (ex) {
      were.forEach((b) => { b.disabled = false; });
      if (ex.status === 409) {                     // it changed meanwhile: show how it stands now
        try {
          const now = (await api.getArDunning({ run_id: runId })).messages.find((m) => String(m.id) === id);
          if (now) show(now);
        } catch (e2) { /* the error below still says what happened */ }
      }
      const errEl = cardOf(id).querySelector(".dun-err");
      errEl.hidden = false; errEl.textContent = ex.message;
    }
  });
}

// The day a UTC time of the server fell on, where the seller is.
const day = (utc) => new Date(`${String(utc).replace(" ", "T")}Z`).toLocaleDateString("zh-CN");

function dunCardHTML(m, own) {
  const tier = TIER_CN[m.tier] || m.tier;
  if (m.tier === "handoff") {
    return `<div class="dun-card handoff" data-id="${esc(m.id)}" data-thing="reminder:${esc(m.customer_key)}">
        <div class="dun-head"><span class="dun-tier legal">转人工 / 法务</span>
          <span class="dun-cust">${esc(m.customer_key)}</span>
          <span class="dun-amt">${esc(cny(m.amount))} · 逾期 ${esc(m.days_overdue)} 天</span></div>
        <p class="muted">该客户逾期严重或数据存疑，已转人工/法务处理，不自动起草催收消息。</p>
      </div>`;
  }
  const sent = m.state === "sent";
  const dismissed = m.state === "dismissed";
  const body = esc(m.body || "");
  const warn = m.audit_warning
    ? `<details class="dun-check" open><summary>自动核验提示（仅审核可见）</summary><pre class="dun-audit">${esc(m.audit_warning)}</pre></details>` : "";
  const byHand = sent && m.channel === "by_hand";
  const stateBadge = byHand ? `<span class="dun-state sent">已发送（${esc(day(m.sent_at))} 由你标记）</span>`
    : sent ? `<span class="dun-state sent">已发送</span>`
    : dismissed ? `<span class="dun-state">已忽略</span>`
    : m.state === "approved" ? `<span class="dun-state ok">已批准</span>`
    : m.state === "edited" ? `<span class="dun-state">已编辑</span>` : "";
  const actions = m.state === "unknown" ? `
      <p>送达结果待确认。请核对邮件或群消息记录，再选择实际结果。</p>
      <button class="ghost-btn" data-act="received">已核实送达</button>
      <button class="ghost-btn" data-act="not-received">已核实未送达</button>`
    : m.state === "sending" ? "<p>发送处理中，请稍后刷新。</p>"
    : byHand ? `
      <div class="dun-actions">
        <button type="button" class="ghost-btn" data-act="undo">其实没有发出，撤回标记</button>
      </div>`
    : (sent || dismissed) ? "" : own ? `
      <div class="dun-actions">
        <button type="button" class="ghost-btn" data-act="edit">编辑</button>
        <button type="button" class="ghost-btn" data-act="dismiss">忽略</button>
        <button type="button" class="ghost-btn" data-act="group">发到企业微信（内部群）</button>
      </div>
      <div class="dun-actions">
        <button type="button" class="ghost-btn" data-act="copy">复制</button>
        <button type="button" class="ghost-btn" data-act="mail">${OPEN_MAIL}</button>
        <button type="button" class="ghost-btn" data-act="mark">标记为已发送</button>
      </div>
      <p class="dun-note muted" role="status">本站不会替你发给客户。复制或打开邮件，用你的邮箱发出，再标记为已发送。</p>`
    : `
      <div class="dun-actions">
        <button type="button" class="ghost-btn" data-act="edit">编辑</button>
        <button type="button" class="ghost-btn" data-act="approve">批准</button>
        <button type="button" class="ghost-btn" data-act="dismiss">忽略</button>
      </div>
      <div class="dun-send">
        <span class="pick"><select class="dun-channel field-input" aria-label="怎么发送">
          <option value="email">邮件发送给客户</option>
          <option value="wechat">企业微信（转内部群）</option>
        </select></span>
        <input class="dun-to field-input" type="email" aria-label="收件人邮箱" placeholder="收件人邮箱">
        <button type="button" class="ghost-btn" data-act="send">确认发送</button>
      </div>`;
  return `<div class="dun-card ${m.grade === "疑似" ? "suspect" : ""}" data-id="${esc(m.id)}" data-thing="reminder:${esc(m.customer_key)}">
      <div class="dun-head">
        <span class="dun-tier ${esc(m.tier)}">${esc(tier)}</span>
        <span class="dun-cust">${esc(m.customer_key)}</span>
        <span class="dun-amt">${esc(cny(m.amount))} · 逾期 ${esc(m.days_overdue)} 天</span>
        ${m.grade === "疑似" ? '<span class="dun-state warn">疑似</span>' : ""}
        ${stateBadge}
      </div>
      ${warn}
      <textarea class="dun-body field-input" rows="5" readonly>${body}</textarea>
      ${actions}
      <p class="dun-err form-error" hidden></p>
    </div>`;
}
