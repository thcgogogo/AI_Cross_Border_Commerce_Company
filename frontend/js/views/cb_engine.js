// ===========================================================================
// cb_engine.js — the four evidence engines of 跨境财务 (cross_border.js).
//
// ONE config-driven view behind 三流合一 / 退税核算 / 发票审核 / 无票免税. It fetches the kind's
// form/render config from /api/crossborder/<kind>/config, renders an upload form (one line per
// document role) + history, runs the engine, polls the live feed, and shows the result: the one
// figure it is about very large, the others under the line, the 待人工核查 findings and the
// deterministic report (with 【N】 anchors + 数据来源与核验). Every number is the engine's; the
// customer-safe /api/crossborder/* endpoints expose no models/tokens/¥.
// ===========================================================================
import * as api from "../api.js";
import { cny, esc, renderMarkdown, skeleton } from "../components.js";
import { NOTHING, bannerHTML, fileField, figuresHTML, findingHTML, historyHTML, progressHTML, sourcesHTML, stateHTML, wireAnchors, wireFindings } from "../finance.js";
import { cityOf } from "../market.js";
import { pollJobStatus } from "../poll.js";
import { cronLabel } from "./schedule.js";

const CLASSIFY_OPTS = [
  { label: "已核实", text: "已核实" },
  { label: "无需处理", text: "无需处理" },
  { label: "待处理", text: "待处理" },
  { label: "转人工", text: "转人工核查" },
];

// money-ish summary keys render as ¥; everything else (counts) as a plain number.
const isMoneyKey = (k) => /额|税|所得/.test(k) && !/笔数|数$/.test(k);

// The amount each check is about (三流合一 is about a number of deals: its figure is the count).
const MAIN = { rebate: "可退税额", invoice: "有效进项税额", vatexempt: "符合无票免税出口额" };

// The figure on top: [as text, its name], or nothing when the run did not work it out.
function mainFigure(kind, s) {
  if (!MAIN[kind]) return s["不一致"] == null ? null : [`${s["不一致"]} 笔`, "不一致"];
  return s[MAIN[kind]] == null ? null : [cny(s[MAIN[kind]]), MAIN[kind]];
}

// ---------------------------------------------------------------------------
export async function mount(el, ctx, kind) {
  if (ctx.params && ctx.params.runId) return mountResult(el, ctx, kind, ctx.params.runId);
  return mountForm(el, ctx, kind);
}

// ---- run form + history ----------------------------------------------------
async function mountForm(el, ctx, kind) {
  const base = ctx.base;
  el.innerHTML = skeleton({ title: true, lines: 4 });

  let cfg = null;
  try { cfg = await api.getCbConfig(kind); }
  catch (e) {
    ctx.head({ title: "这一项现在打不开。", say: esc(e.message) });
    el.innerHTML = "";
    return;
  }
  let history = [];
  try { history = (await api.getCbHistory(kind)).reports || []; } catch (e) { /* none */ }

  const last = history.find((h) => Object.keys(h.summary || {}).length), figure = last && mainFigure(kind, last.summary || {});
  if (!last) ctx.head({ title: "上传单证，逐笔核对。", say: "系统按确定性规则交叉核验，并生成可溯源报告。" });
  else {
    ctx.head({ title: last.exception_count ? `上次核验有 ${last.exception_count} 项待核查。` : "上次核验一致。",
      figure: figure ? figure[0] : "", city: cityOf("CNY"), say: esc([figure && figure[1], last.period_label].filter(Boolean).join(" · ")) });
  }

  el.innerHTML = `<form id="cbForm" class="sec fin-form" novalidate>
      <h2>${esc(cfg.label)}</h2>
      <div class="takes">${cfg.roles.map((r) => fileField({ label: r.label.replace(/（可由(.+)带入）$/, ""), required: r.required,
    note: (r.label.match(/（(可由.+带入)）$/) || [])[1] ? `${r.label.match(/（(可由.+带入)）$/)[1]}，可选` : "可选", attrs: `data-field="${esc(r.field)}"` })).join("")}</div>
      <label class="field fin-one"><span class="field-label">核验期间（可选）</span>
        <input id="cbPeriod" class="field-input" type="text" placeholder="例如 2026-06"></label>
      <div class="acts"><button type="submit" id="cbSubmit" class="go">开始核验</button></div>
      <p class="form-error" id="cbErr" role="alert" hidden></p>
      <p class="sample">本工具仅整理与提示合规证据，<b>不替代申报/报税</b>，税务口径以主管税务机关为准。</p>
    </form>
    ${progressHTML("cbProgress", "cbFeed", "核验进行中…")}
    <section class="sec">
      <h2>核验历史</h2>
      ${historyHTML(history.map((r) => ({ href: `${base}/${r.run_id}`, name: r.period_label || `${cfg.label} #${r.run_id}`,
    why: r.bridge_ok ? "" : "自检未平", value: `${r.exception_count} 项`, unit: "待核查" })), "还没有核验记录。上传单证，生成第一份报告。")}
    </section>

    <section class="sec">
      <h2>定时自动核验并发送</h2>
      <p>用上面选好的文件，按周期自动核验并把报告送达邮箱 / 企业微信。催收类不在此列（绝不自动发送给客户）。</p>
      <div id="cbSchList">${skeleton({ lines: 1 })}</div>
      <details class="fin-more"><summary>新建定时任务</summary>
        <div class="fin-form">
          <div class="fin-two">
            <label class="field"><span class="field-label">任务名称</span>
              <input id="cbSchName" class="field-input" type="text" value="${esc(cfg.label)}"></label>
            <label class="field"><span class="field-label">频率</span>
              <select id="cbSchFreq" class="field-input">
                <option value="weekly">每周一 08:00</option>
                <option value="monthly">每月 1 日 09:00</option>
                <option value="cron">自定义 (cron)</option>
              </select></label>
            <label class="field" id="cbSchCronWrap" hidden><span class="field-label">cron 表达式</span>
              <input id="cbSchCron" class="field-input" type="text" placeholder="0 8 * * mon"></label>
          </div>
          <div class="acts fin-chans">
            <label><input type="checkbox" class="cbSchChan" value="email" checked>邮件</label>
            <label><input type="checkbox" class="cbSchChan" value="wechat">企业微信</label>
            <button type="button" id="cbSchCreate" class="quiet">创建定时任务</button>
          </div>
        </div>
      </details>
      <p class="form-msg" id="cbSchMsg" role="status" hidden></p>
    </section>`;

  const $ = (id) => el.querySelector("#" + id);
  let pollTimer = null;

  $("cbForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const err = $("cbErr");
    err.hidden = true;
    const fd = new FormData();
    fd.append("period", ($("cbPeriod").value || "").trim());
    let missing = null;
    for (const inp of el.querySelectorAll(".takes input[type=file]")) {
      const f = inp.files[0];
      if (f) fd.append(inp.dataset.field, f);
      else if (inp.required) {
        const role = cfg.roles.find((r) => r.field === inp.dataset.field);
        missing = role ? role.label : "必填文件";
      }
    }
    if (missing) { err.hidden = false; err.textContent = `请上传${missing}文件。`; return; }

    const btn = $("cbSubmit");
    btn.disabled = true; btn.textContent = "上传中…";
    let res;
    try { res = await api.startCb(kind, fd); }
    catch (ex) {
      btn.disabled = false; btn.textContent = "开始核验";
      err.hidden = false; err.textContent = ex.message;
      return;
    }
    $("cbProgress").hidden = false;
    pollTimer = pollJobStatus(res.job_id, $("cbFeed"), (ok) => {
      if (ok && res.run_id) ctx.navigate(`${base}/${res.run_id}`);
      else { btn.disabled = false; btn.textContent = "重新核验"; }
    }, { errorText: "核验失败。" });
  });

  // ---- 定时任务 (auto-deliver this engine on cadence) ----
  $("cbSchFreq").addEventListener("change", () => {
    $("cbSchCronWrap").hidden = $("cbSchFreq").value !== "cron";
  });
  const composeCron = () => {
    const f = $("cbSchFreq").value;
    if (f === "weekly") return "0 8 * * mon";
    if (f === "monthly") return "0 9 1 * *";
    return ($("cbSchCron").value || "").trim();
  };
  const schedRowHTML = (j) => {
    const chans = (j.delivery_channels || []).join(" + ") || "未设置渠道";
    return `<div class="cbf-sched-job" data-id="${esc(j.id)}" data-active="${j.active}">
        <span><b>${esc(j.name_cn)}</b>
          <small>${esc(cronLabel(j.cron_expr))} · ${esc(chans)}${j.active ? "" : " · 已暂停"}</small></span>
        <span class="acts">
          <button type="button" class="quiet s" data-act="toggle">${j.active ? "暂停" : "启用"}</button>
          <button type="button" class="link-btn" data-act="del">删除</button>
        </span>
      </div>`;
  };
  async function loadSchedules() {
    const host = $("cbSchList");
    let jobs = [];
    try { jobs = (await api.getScheduledJobs()).jobs || []; } catch (e) { host.innerHTML = ""; return; }
    const mine = jobs.filter((j) => j.engine_kind === kind);
    host.innerHTML = mine.length ? `<div class="rows two">${mine.map(schedRowHTML).join("")}</div>`
      : `<p class="muted">还没有该核验的定时任务。</p>`;
  }
  $("cbSchList").addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-act]");
    if (!btn) return;
    const row = btn.closest(".cbf-sched-job");
    const id = row.dataset.id;
    try {
      if (btn.dataset.act === "del") await api.deleteScheduledJob(id);
      else await api.updateScheduledJob({ id, active: row.dataset.active !== "true" });
    } catch (ex) { /* best-effort; reload reflects truth */ }
    loadSchedules();
  });
  $("cbSchCreate").addEventListener("click", async () => {
    const msg = $("cbSchMsg");
    msg.hidden = true; msg.classList.remove("ok");
    const cron = composeCron();
    if (!cron) { msg.hidden = false; msg.textContent = "请填写频率（cron）。"; return; }
    const chans = [...el.querySelectorAll(".cbSchChan:checked")].map((c) => c.value);
    if (!chans.length) { msg.hidden = false; msg.textContent = "请至少选择一个送达渠道。"; return; }
    const fd = new FormData();
    fd.append("name", ($("cbSchName").value || cfg.label).trim());
    fd.append("cron", cron);
    fd.append("channels", chans.join(","));
    let missing = null;
    for (const inp of el.querySelectorAll(".takes input[type=file]")) {
      const f = inp.files[0];
      if (f) fd.append(inp.dataset.field, f);
      else if (inp.required) {
        const role = cfg.roles.find((r) => r.field === inp.dataset.field);
        missing = role ? role.label : "必填文件";
      }
    }
    if (missing) { msg.hidden = false; msg.textContent = `请先在上方选择${missing}文件。`; return; }
    const btn = $("cbSchCreate");
    btn.disabled = true; btn.textContent = "创建中…";
    try {
      await api.scheduleCb(kind, fd);
      await loadSchedules();
      msg.hidden = false; msg.classList.add("ok"); msg.textContent = "定时任务已创建。";
    } catch (ex) {
      msg.hidden = false; msg.textContent = ex.message;
    }
    btn.disabled = false; btn.textContent = "创建定时任务";
  });
  loadSchedules();

  return () => { if (pollTimer) clearInterval(pollTimer); };
}

// ---- result view -----------------------------------------------------------
async function mountResult(el, ctx, kind, runId) {
  el.innerHTML = skeleton({ title: true, lines: 6 });

  let r;
  try { r = await api.getCbResult(kind, runId); }
  catch (e) {
    ctx.head({ back: [ctx.base, "返回"], title: `核验 #${runId} 打不开。`, say: esc((e.data && e.data.error) || e.message) });
    el.innerHTML = "";
    return;
  }

  const s = r.summary || {}, figure = mainFigure(kind, s);
  let items = [], failed = "";
  try { items = (await api.getCbFlags(kind, { run_id: runId })).flags || []; } catch (e) { failed = e.message; }
  const open = items.filter((it) => !it.status || it.status === "open").length;
  if (!Object.keys(s).length) ctx.head({ back: [ctx.base, r.label || "核验"], title: NOTHING, say: stateHTML([r.period_label], r.status) });
  else ctx.head({ back: [ctx.base, r.label || "核验"], figure: figure ? figure[0] : "", city: cityOf("CNY"),
    title: failed ? "核验已完成。" : open ? `${open} 项要人工核查。` : items.length ? "要核查的都处理好了。" : "本期核验一致。",
    say: stateHTML([figure && figure[1], r.period_label], r.status) });

  const upstream = (s["上游带入"] || "").trim();
  el.innerHTML = `${!Object.keys(s).length ? "" : figuresHTML((r.summary_cards || []).map((c) => {
    const v = s[c.key];
    return [c.label, v == null ? "—" : isMoneyKey(c.key) ? cny(v) : String(v), c.warn && Number(v) > 0];
  }))}
    ${upstream ? `<p class="muted">已自动带入上游数据：${esc(upstream)}（无需重复上传）</p>` : ""}
    ${r.bridge_ok === false ? bannerHTML("自检未平", "系统自检发现汇总金额不一致，请人工复核数据源。") : ""}
    ${r.download_url ? `<div class="acts"><a class="go" href="${esc(r.download_url)}">下载 PDF</a></div>` : ""}

    <section class="sec">
      <h2>待人工核查</h2>
      <p>系统标记的不一致/异常条目。请逐条核实后分类。</p>
      <div id="cbFlagList">${failed ? `<p class="form-error">${esc(failed)}</p>` : items.length
    ? `<div class="rows">${items.map((it) => flagRowHTML(it)).join("")}</div>` : `<p class="muted">本期核验一致，无需人工处理。</p>`}</div>
    </section>
    <section class="sec"><h2>${esc(r.label || "核验")}报告</h2>
      <div class="prose">${r.final_report ? renderMarkdown(r.final_report, { anchors: true })
    : `<p class="muted">报告正文尚未生成。</p>`}</div>
      ${sourcesHTML(r.sources, (by) => (/_engine$/.test(by) ? "系统引擎" : by))}
    </section>`;

  wireAnchors(el);
  wireFindings(el.querySelector("#cbFlagList"), CLASSIFY_OPTS, async (id, label) => (await api.classifyCbFlag(id, label)).flag,
    (it) => flagRowHTML(it, true));
}

const flagRowHTML = (it, justDone) => findingHTML({
  id: it.id, word: ["待核查", it.severity === "高" ? "bad" : ""], name: it.cause || "", amount: it.amount || null, detail: it.detail || "",
  facts: [...(it.severity ? [["严重程度", esc(it.severity)]] : []), ...(it.ref ? [["单据", esc(it.ref)]] : [])],
  done: justDone || (it.status && it.status !== "open") ? it.user_label || it.cause || "—" : "", options: CLASSIFY_OPTS,
});
