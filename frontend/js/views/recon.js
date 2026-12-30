// ===========================================================================
// recon.js — 对账 / 平台结算核对 (settlement reconciliation), a check of 跨境财务 (cross_border.js).
//
//   • base            the run form (pick platform + upload 平台结算单 / 银行流水 / 账本) with a live
//                     progress feed, plus the 对账 history list.
//   • base/<runId>    the result: 未解释差异 very large, the other figures under the line, the
//                     NON-BLOCKING findings with one-tap 这是退款 / 已核对 / 挂账, a PDF + audit-ready
//                     Excel download, and the source-verified 对账报告 with 【N】 anchors.
//
// Every number is the deterministic engine's; this view only displays them. Fed by
// the customer-safe /api/recon/* endpoints (no ¥ COGS, model names, or machinery).
// ===========================================================================
import * as api from "../api.js";
import { cny, esc, factsHTML, renderMarkdown, skeleton } from "../components.js";
import { NOTHING, bannerHTML, fileField, figuresHTML, findingHTML, historyHTML, progressHTML, sourcesHTML, stateHTML, wireAnchors, wireFindings } from "../finance.js";
import { cityOf } from "../market.js";
import { pollJobStatus } from "../poll.js";

const CLASSIFY_OPTS = [
  { label: "refund", text: "这是退款" },
  { label: "checked", text: "已核对" },
  { label: "pending", text: "挂账" },
];

// ---------------------------------------------------------------------------
export async function mount(el, ctx) {
  if (ctx.params && ctx.params.runId) return mountResult(el, ctx, ctx.params.runId);
  return mountForm(el, ctx);
}

// ---- the run form + history -----------------------------------------------
async function mountForm(el, ctx) {
  const base = ctx.base;
  el.innerHTML = skeleton({ title: true, lines: 4 });

  let platforms = [];
  try { platforms = (await api.getReconPlatforms()).platforms || []; } catch (e) { /* leave empty */ }
  let history = [];
  try { history = (await api.getReconHistory()).reports || []; } catch (e) { /* none yet */ }

  const last = history.find((h) => (h.summary || {})["未解释差异"] != null);
  const open = last ? Number(last.summary["未解释差异"]) || 0 : 0;
  if (!last) ctx.head({ title: "钱是否都到账了，差在哪里？", say: "上传平台结算单、银行流水与账本，得到一份每个数字可溯源的对账报告。" });
  else {
    ctx.head(open ? { title: "上次对账，还有一笔差异没有解释。", figure: cny(open), city: cityOf("CNY"), say: esc(last.period_label || "") }
      : { title: "上次对账，没有未解释的差异。", city: cityOf("CNY"), say: esc(last.period_label || "") });
  }

  const opts = platforms.map((p) =>
    `<option value="${esc(p.key)}">${esc(p.display_name_cn || p.key)}</option>`).join("");

  el.innerHTML = `<form id="reconForm" class="sec fin-form" novalidate>
      <h2>${last ? "再对一次账" : "上传三份文件"}</h2>
      <div class="takes">
        ${fileField({ label: "平台结算单", required: true, attrs: 'id="rfPlatformFile"' })}
        ${fileField({ label: "银行流水", required: true, attrs: 'id="rfBankFile"' })}
        ${fileField({ label: "账本 / ERP 导出", attrs: 'id="rfLedgerFile"' })}
      </div>
      <div class="fin-two">
        <label class="field"><span class="field-label">结算平台</span>
          <select id="rfPlatform" class="field-input">${opts || `<option value="">通用 / 其他</option>`}</select></label>
        <label class="field"><span class="field-label">对账期间（可选）</span>
          <input id="rfPeriod" class="field-input" type="text" placeholder="例如 2026-06"></label>
      </div>
      <div class="acts"><button type="submit" id="rfSubmit" class="go">开始对账</button></div>
      <p class="form-error" id="rfErr" role="alert" hidden></p>
    </form>
    ${progressHTML("reconProgress", "reconFeed", "对账进行中…")}
    <section class="sec">
      <h2>对账历史</h2>
      ${historyHTML(history.map((r) => ({ href: `${base}/${r.run_id}`, name: r.period_label || `对账 #${r.run_id}`,
    why: [r.platform, r.bridge_ok ? "" : "桥式未平"].filter(Boolean).join(" · "), value: `${r.unexplained_count} 笔`, unit: "未解释" })),
  "还没有对账记录。上传文件，生成第一份对账报告。")}
    </section>`;

  const $ = (id) => el.querySelector("#" + id);
  let pollTimer = null;

  $("reconForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const err = $("rfErr");
    err.hidden = true;
    const platformFile = $("rfPlatformFile").files[0];
    const bankFile = $("rfBankFile").files[0];
    const ledgerFile = $("rfLedgerFile").files[0];
    if (!platformFile || !bankFile) {
      err.hidden = false; err.textContent = "请至少上传平台结算单与银行流水。";
      return;
    }
    const fd = new FormData();
    fd.append("platform_key", $("rfPlatform").value || "");
    fd.append("period", ($("rfPeriod").value || "").trim());
    fd.append("platform_file", platformFile);
    fd.append("bank_file", bankFile);
    if (ledgerFile) fd.append("ledger_file", ledgerFile);

    const btn = $("rfSubmit");
    btn.disabled = true; btn.textContent = "上传中…";
    let res;
    try {
      res = await api.startRecon(fd);
    } catch (ex) {
      btn.disabled = false; btn.textContent = "开始对账";
      err.hidden = false; err.textContent = ex.message;
      return;
    }
    $("reconProgress").hidden = false;
    pollTimer = pollJobStatus(res.job_id, $("reconFeed"), (ok) => {
      if (ok && res.run_id) ctx.navigate(`${base}/${res.run_id}`);
      else { btn.disabled = false; btn.textContent = "重新对账"; }
    }, { errorText: "对账失败。" });
  });

  return () => { if (pollTimer) clearInterval(pollTimer); };
}

// ---- the result view ------------------------------------------------------
async function mountResult(el, ctx, runId) {
  const back = [ctx.base, "对账"];
  el.innerHTML = skeleton({ title: true, lines: 6 });

  let r;
  try { r = await api.getReconResult(runId); } catch (e) {
    ctx.head({ back, title: `对账 #${runId} 打不开。`, say: esc((e.data && e.data.error) || e.message) });
    el.innerHTML = "";
    return;
  }

  const s = r.summary || {};
  const gap = Number(s["未解释差异"]) || 0;
  if (s["未解释差异"] == null) ctx.head({ back, title: NOTHING, say: stateHTML([r.platform, r.period_label], r.status) });
  else if (!gap && !Number(s["应收"]) && !Number(s["到账"])) {     // files that hold no amounts at all
    ctx.head({ back, title: "这些文件里没有读到金额。", say: stateHTML([r.platform, r.period_label], r.status) });
  } else ctx.head({ back, title: gap ? "还有一笔差异没有解释。" : "没有未解释的差异。", figure: cny(gap ? gap : s["到账"]), city: cityOf("CNY"),
    say: stateHTML([gap ? "未解释差异" : "到账", r.platform, r.period_label], r.status) });

  const reasons = (r.attributions || []).filter((a) => Number(a.amount));
  el.innerHTML = `${s["未解释差异"] == null ? "" : figuresHTML([
    ["应收", cny(s["应收"])], ["实收", cny(s["实收"])], ["到账", cny(s["到账"])],
    ...(Number(s["更早订单到账"]) ? [["其中更早订单", cny(s["更早订单到账"])]] : []),
    ["在途", cny(s["在途金额"])], ["总手续费", cny(s["总手续费"])], ["未解释差异", cny(s["未解释差异"]), gap],
  ])}
    ${r.bridge_ok === false ? bannerHTML("桥式核对未平", "平台结算单内部金额不一致（应收 − 优惠 ≠ 平台应结），请人工复核。") : ""}
    <div class="acts">
      ${r.download_url ? `<a class="go" href="${esc(r.download_url)}">下载 PDF</a>` : ""}
      ${r.ledger_url ? `<a class="quiet" href="${esc(r.ledger_url)}">导出对账明细 (Excel)</a>` : ""}
    </div>

    <section class="sec" id="reconWorklist">
      <h2>需要你核查的条目</h2>
      <p>一键分类后，下次对账会自动识别同类情况。</p>
      <div id="reconExcList">${skeleton({ lines: 3 })}</div>
    </section>
    ${reasons.length ? `<section class="sec"><h2>差异归因</h2>${factsHTML(reasons.map((a) =>
    [a.cause, `${esc(cny(a.amount))}<small>${esc(a.count)} 笔</small>`]))}</section>` : ""}
    <section class="sec"><h2>对账报告</h2>
      <div class="prose">${r.final_report ? renderMarkdown(r.final_report, { anchors: true })
    : `<p class="muted">报告正文尚未生成。</p>`}</div>
      ${sourcesHTML(r.sources, (by) => (by === "recon_engine" ? "对账引擎" : by))}
    </section>`;

  wireAnchors(el);
  await renderWorklist(el, runId);
}

async function renderWorklist(el, runId) {
  const host = el.querySelector("#reconExcList");
  let items = [];
  try { items = (await api.getReconExceptions({ run_id: runId })).exceptions || []; }
  catch (e) { host.innerHTML = `<p class="form-error">${esc(e.message)}</p>`; return; }

  if (!items.length) {
    host.innerHTML = `<p class="muted">没有需要处理的异常。</p>`;
    return;
  }
  host.innerHTML = `<div class="rows">${items.map((it) => excRowHTML(it)).join("")}</div>`;
  wireFindings(host, CLASSIFY_OPTS, async (id, label) => (await api.classifyReconException(id, label)).exception,
    (it) => excRowHTML(it, true));
}

const excRowHTML = (it, justDone) => findingHTML({
  id: it.id, word: ["待核对", "bad"], name: it.cause || "", amount: it.amount,
  detail: it.detail || it.platform_ref || it.ledger_ref || it.bank_ref || "",
  facts: [["层级", esc(it.layer || "—")], ["类型", esc(it.bucket || "—")]],
  done: justDone || (it.status && it.status !== "open") ? it.user_label || it.cause || "—" : "", options: CLASSIFY_OPTS,
});
