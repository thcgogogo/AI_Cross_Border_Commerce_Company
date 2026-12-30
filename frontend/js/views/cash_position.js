// ===========================================================================
// cash_position.js — 现金位置 / 资金跑道 (the 跨境财务 capstone), the first check of cross_border.js.
//
// Its value IS being downstream of the reconciled hub data. The hub passes
// ctx = { params:{runId}, navigate, head, base:"/cross-border/cash" }. Two surfaces:
//   • base               what can be spent now very large, what is locked / on its way and the next cash
//                        crunch under the line, «立即计算», the two what-ifs (能否备货, 压力测试) and the
//                        设置假设 editor (assumptions + manual inputs the hub can't know).
//   • base/<runId>       the report: the same figures, the runway week by week, 【N】 prose + PDF.
//
// EVERY number is the deterministic engine's (server-side). Decision-support only — never
// advice, never an action. Customer-safe /api/cash/* endpoints (no ¥/model/token).
// ===========================================================================
import * as api from "../api.js";
import { act, esc, factsHTML, glide, renderMarkdown, rowHTML, skeleton } from "../components.js";
import { NOTHING, figuresHTML, progressHTML, sourcesHTML, stateHTML, wireAnchors } from "../finance.js";
import { cityOf } from "../market.js";
import { pollJobStatus } from "../poll.js";

const fmtY = (n) => "¥" + Number(n || 0).toLocaleString("zh-CN",
  { minimumFractionDigits: 2, maximumFractionDigits: 2 });

// 备货 / replenishment-plan row columns (Phase 3). label/amount/currency/date are the core;
// 定金%(deposit_pct) + 头程(freight_days) are optional → 定金 now, 尾款 on arrival.
const RESTOCK_COLS = [
  { k: "label", ph: "说明，如 夏季补货" }, { k: "amount", ph: "金额", type: "number" },
  { k: "currency", ph: "币种 CNY/USD" }, { k: "due_date", ph: "下单/付款日 2026-07-15" },
  { k: "deposit_pct", ph: "定金%(可选)", type: "number" },
  { k: "freight_days", ph: "头程天(可选)", type: "number" },
];

// ---------------------------------------------------------------------------
export async function mount(el, ctx) {
  if (ctx.params && ctx.params.runId) return mountResult(el, ctx, ctx.params.runId);
  return mountDashboard(el, ctx);
}

const theDay = (iso) => { const m = /^\d{4}-(\d\d)-(\d\d)/.exec(iso || ""); return m ? `${Number(m[1])} 月 ${Number(m[2])} 日` : String(iso || ""); };

// What a run found, for the head of both surfaces.
function headOf(position, summary, crunch, weeks) {
  const now = position.available_now ?? summary["可动用现金"];
  if (now == null) return { title: NOTHING };
  return { title: crunch ? `${theDay(crunch.date)}起，现金会低于你留的缓冲。` : `未来 ${weeks} 周，现金都够用。`,
    figure: fmtY(now), city: cityOf("CNY") };
}

function positionFigures(position, summary, crunch) {
  const locked = position.locked_now || {};
  return [["锁定 / 在途", fmtY(locked.total ?? summary["锁定在途合计"])], ["平台准备金", fmtY(locked.reserve)], ["在途回款", fmtY(locked.in_transit)],
    ["预计退税", fmtY((position.expected || {}).rebate ?? summary["预计退税"])], ["现金缓冲", fmtY(summary["现金缓冲"])],
    ...(crunch ? [["缺口", fmtY(crunch.shortfall), true]] : [])];
}

// What the figures leave out.
function gapsHTML(dc) {
  const gaps = [...(dc.stale ? [`对账数据可能已过期（数据截至 ${dc.settlements_through || "未知"}）`] : []), ...(dc.missing || [])];
  return gaps.length ? `<ul class="acq-notes fin-gaps">${gaps.map((g) => `<li>${esc(g)}</li>`).join("")}</ul>` : "";
}

// ---- dashboard ------------------------------------------------------------
async function mountDashboard(el, ctx) {
  const base = ctx.base;
  el.innerHTML = skeleton({ title: true, lines: 4 });
  const $ = (id) => el.querySelector("#" + id);
  let pollTimer = null;

  const [setRes, histRes] = await Promise.allSettled([
    api.getCashSettings(), api.getCashHistory(),
  ]);
  const settings = (setRes.status === "fulfilled" && setRes.value) || {};
  const history = (histRes.value && histRes.value.reports) || [];

  const assume = settings.assumptions || {};
  const manual = settings.manual_inputs || {};
  const prefs = settings.prefs || {};
  const lags = assume.lags || {};
  const latest = history[0];
  const pos = (latest && latest.position) || {};
  const sum = (latest && latest.summary) || {};
  const crunch = latest && latest.crunch;

  ctx.head(latest ? { ...headOf(pos, sum, crunch, assume.horizon_weeks || 13), say: "现在能动用的钱。锁定和在途的钱暂时动不了，不算在内。" }
    : { title: "你真正能动用的钱有多少，还能撑多久？", say: "填好假设，再点「立即计算」。" });

  el.innerHTML = `${latest ? figuresHTML(positionFigures(pos, sum, crunch)) : ""}
    ${latest ? gapsHTML(latest.data_completeness || {}) : ""}
    <div class="acts">
      <button type="button" class="go" id="cpRun">立即计算</button>
      ${latest ? `<a class="quiet" href="${esc(base)}/${esc(latest.run_id)}" data-nav>查看完整报告</a>`
    : `<a class="quiet" href="/cross-border/recon" data-nav>还没对账？先去回款核对</a>`}
    </div>
    <p class="form-error" id="cpRunErr" role="alert" hidden></p>
    ${progressHTML("cpProgress", "cpFeed", "现金位置推演中…")}
    <section class="sec" id="cpSolve"></section>
    <section class="sec" id="cpScenario"></section>
    <section class="sec"><h2>关键假设</h2>
      ${factsHTML([["现金缓冲", fmtY(assume.buffer_cny)], ["汇率 USD→CNY", esc(assume.fx_rate || "7.20")], ["跑道", `${esc(assume.horizon_weeks || 13)} 周`],
    ["到账", `T+${esc(lags.settlement_lag_days ?? 7)}`], ["准备金释放", `${esc(lags.reserve_release_days ?? 14)} 天`], ["退税", `${esc(lags.rebate_lag_days ?? 60)} 天`]])}
      ${assume.provisional ? `<p class="sample">这些是默认值，建议核对。</p>` : ""}
      <div class="acts"><button type="button" class="quiet" id="cpEditBtn" aria-expanded="false">设置假设与计划</button></div>
      <div id="cpEditor" hidden></div>
    </section>`;

  // ---- inline 设置 editor -------------------------------------------------
  const work = {
    restock: Array.isArray(manual.restock) ? manual.restock.slice() : [],
    fixed_costs: Array.isArray(manual.fixed_costs) ? manual.fixed_costs.slice() : [],
  };
  const FIXED_COLS = [{ k: "label", ph: "说明，如 工资/房租" }, { k: "amount", ph: "月额", type: "number" },
    { k: "day_of_month", ph: "每月几号 5", type: "number" }];
  function rowsHTML(items, cols) {
    return items.map((it, i) => `<div class="cp-row" data-i="${i}">${cols.map((c) =>
      `<input class="field-input cp-cell" data-k="${c.k}" type="${c.type || "text"}" aria-label="${esc(c.ph)}"
        value="${esc(it[c.k] ?? "")}" placeholder="${esc(c.ph)}">`).join("")}
      <button type="button" class="link-btn cp-del" data-i="${i}">删除</button></div>`).join("");
  }
  function renderEditor() {
    const num = (k, label, val, ph) => `<label class="field"><span class="field-label">${esc(label)}</span>
      <input id="cp_${k}" class="field-input" type="number" step="any" value="${esc(val ?? "")}" placeholder="${esc(ph || "")}"></label>`;
    $("cpEditor").innerHTML = `<p class="sample">下面的数字都是「假设」，可随时改。系统会基于你已对账的真实回款来推演。</p>
      <div class="fin-two">
        ${num("open_cny", "期初可动用·银行(¥)", (manual.opening_balances || {}).CNY, "如 80000")}
        ${num("open_usd", "期初可动用·收款服务商(US$)", (manual.opening_balances || {}).USD, "如 5000")}
        ${num("buffer", "现金缓冲(¥)", assume.buffer_cny, "低于此值即预警")}
        ${num("fx", "汇率 USD→CNY", assume.fx_rate, "如 7.20")}
        ${num("horizon", "跑道周数", assume.horizon_weeks, "如 13")}
        ${num("lag_settle", "到账时滞(天, T+)", lags.settlement_lag_days, "如 7")}
        ${num("lag_reserve", "准备金释放(天)", lags.reserve_release_days, "如 14")}
        ${num("lag_rebate", "退税到账(天)", lags.rebate_lag_days, "如 60")}
      </div>
      <h3>计划备货 / 大额支出</h3>
      <p class="muted">可选「定金%」+「头程(天)」：按定金当天付、尾款到货付拆分现金流出。</p>
      <div id="cpRestock">${rowsHTML(work.restock, RESTOCK_COLS)}</div>
      <button type="button" class="link-btn" id="cpAddRestock">添加备货/支出</button>
      <h3>固定成本（按月）</h3>
      <div id="cpFixed">${rowsHTML(work.fixed_costs, FIXED_COLS)}</div>
      <button type="button" class="link-btn" id="cpAddFixed">添加固定成本</button>
      <h3>自动送达</h3>
      <label class="mi-check-row"><input type="checkbox" id="cp_active" ${prefs && settings.active ? "checked" : ""}>开启自动送达（基于下方节奏与渠道）</label>
      <div class="fin-two">
        <label class="field"><span class="field-label">节奏</span>
          <select id="cp_cadence" class="field-input">
            <option value="weekly" ${(prefs.cadence || "weekly") === "weekly" ? "selected" : ""}>每周一</option>
            <option value="daily" ${prefs.cadence === "daily" ? "selected" : ""}>每天早 8 点</option>
          </select></label>
        <div class="fin-chans">
          <label><input type="checkbox" id="cp_ch_email" ${(prefs.delivery_channels || ["email"]).includes("email") ? "checked" : ""}>邮箱</label>
          <label><input type="checkbox" id="cp_ch_wechat" ${(prefs.delivery_channels || []).includes("wechat") ? "checked" : ""}>企业微信群机器人</label>
        </div>
      </div>
      <div class="acts">
        <button type="button" id="cpSave" class="quiet">保存</button>
        <button type="button" id="cpCancel" class="link-btn">收起</button>
      </div>
      <p class="form-error" id="cpErr" role="alert" hidden></p>
      <p class="muted" id="cpMsg" role="status" hidden></p>
      <p class="sample">即将推出：接入「库存补货」后，备货计划将自动生成、并提供现金循环周期(CCC)与库存周转分析（需库存数据）。</p>`;

    const bindRows = (hostId, arr, cols, addId) => {
      const host = $(hostId);
      host.addEventListener("input", (e) => {
        const cell = e.target.closest(".cp-cell"); if (!cell) return;
        const row = cell.closest(".cp-row"); const i = +row.dataset.i;
        arr[i] = arr[i] || {}; arr[i][cell.dataset.k] = cell.value;
      });
      host.addEventListener("click", (e) => {
        const del = e.target.closest(".cp-del"); if (!del) return;
        arr.splice(+del.dataset.i, 1); host.innerHTML = rowsHTML(arr, cols);
      });
      $(addId).addEventListener("click", () => { arr.push({}); host.innerHTML = rowsHTML(arr, cols); });
    };
    bindRows("cpRestock", work.restock, RESTOCK_COLS, "cpAddRestock");
    bindRows("cpFixed", work.fixed_costs, FIXED_COLS, "cpAddFixed");
    $("cpSave").addEventListener("click", saveSettings);
    $("cpCancel").addEventListener("click", () => toggleEditor(false));
  }
  function toggleEditor(open) {
    $("cpEditor").hidden = !open;
    $("cpEditBtn").setAttribute("aria-expanded", String(open));
    if (open) renderEditor();
  }
  const numv = (id) => { const v = ($(id).value || "").trim(); return v === "" ? null : Number(v); };
  function collect() {
    const channels = [];
    if ($("cp_ch_email").checked) channels.push("email");
    if ($("cp_ch_wechat").checked) channels.push("wechat");
    const clean = (arr) => arr.filter((it) => it && (it.amount || it.label));
    return {
      assumptions: {
        buffer_cny: numv("cp_buffer"), fx_rate: numv("cp_fx"),
        horizon_weeks: numv("cp_horizon"),
        lags: {
          settlement_lag_days: numv("cp_lag_settle"),
          reserve_release_days: numv("cp_lag_reserve"),
          rebate_lag_days: numv("cp_lag_rebate"),
        },
      },
      manual_inputs: {
        opening_balances: { CNY: numv("cp_open_cny") || 0, USD: numv("cp_open_usd") || 0 },
        restock: clean(work.restock), fixed_costs: clean(work.fixed_costs),
      },
      prefs: { cadence: $("cp_cadence").value, delivery_channels: channels },
      active: $("cp_active").checked,
    };
  }
  async function saveSettings() {
    $("cpErr").hidden = true; $("cpMsg").hidden = true;
    const btn = $("cpSave"); btn.disabled = true; btn.textContent = "保存中…";
    try {
      await api.saveCashSettings(collect());
      $("cpMsg").hidden = false; $("cpMsg").textContent = "已保存。点「立即计算」查看更新后的现金位置。";
    } catch (ex) { $("cpErr").hidden = false; $("cpErr").textContent = (ex.data && ex.data.error) || ex.message; }
    btn.disabled = false; btn.textContent = "保存";
  }
  $("cpEditBtn").addEventListener("click", () => {
    toggleEditor($("cpEditor").hidden);
    if (!$("cpEditor").hidden) $("cpEditBtn").scrollIntoView({ behavior: glide(), block: "start" });
  });
  if (!latest) toggleEditor(true);   // first-time: open the editor

  // ---- 立即计算 -----------------------------------------------------------
  $("cpRun").addEventListener("click", async () => {
    const btn = $("cpRun"); btn.disabled = true; btn.textContent = "计算中…";
    $("cpRunErr").hidden = true;
    try {
      const res = await api.startCash();
      $("cpProgress").hidden = false;
      pollTimer = pollJobStatus(res.job_id, $("cpFeed"), async (ok) => {
        if (!ok) { btn.disabled = false; btn.textContent = "重新计算"; return; }
        let runId = res.run_id;
        if (!runId) {
          try { const h = await api.getCashHistory(); runId = ((h.reports || [])[0] || {}).run_id || null; }
          catch (_) { /* handled below */ }
        }
        if (runId) { ctx.navigate(`${base}/${runId}`); return; }
        $("cpProgress").insertAdjacentHTML("beforeend",
          `<p class="muted">已生成，请刷新查看。</p>`);
        btn.disabled = false; btn.textContent = "立即计算";
      }, { errorText: "计算失败。" });
    } catch (ex) {
      btn.disabled = false; btn.textContent = "立即计算";
      $("cpRunErr").hidden = false; $("cpRunErr").textContent = (ex.data && ex.data.error) || ex.message;
    }
  });

  // ---- Phase 2: interactive affordability solver + scenarios (synchronous, no run) -------
  renderInteractive();

  function renderInteractive() {
    const solve = $("cpSolve"); const scen = $("cpScenario");
    solve.innerHTML = `<h2>能否备货？</h2>
      <p>基于已承诺的资金跑道，算出最多可一次性投入的备货金额，并校验某笔备货是否安全。</p>
      <p class="big m" id="cpMaxSafe">…</p>
      <p class="muted">本周起最多可安全备货。<span id="cpMaxNote"></span></p>
      <form class="fin-form" id="cpPo" novalidate><div class="fin-two">
        <label class="field"><span class="field-label">这笔备货金额(¥)</span>
          <input id="cpPoAmt" class="field-input" type="number" step="any" placeholder="如 120000"></label>
        <label class="field"><span class="field-label">付款日期</span>
          <input id="cpPoDate" class="field-input" type="date"></label></div>
        <div class="acts"><button type="submit" id="cpAfford" class="quiet">能否承受？</button></div>
        <div id="cpAffordOut" class="fin-out" role="status"></div></form>`;
    scen.innerHTML = `<h2>压力测试 / 情景</h2>
      <p>测试不利情况对资金跑道的影响（已承诺部分确定，销售为低置信度预测）。</p>
      <form class="fin-form" id="cpStress" novalidate><div class="fin-three">
        <label class="field"><span class="field-label">销售变化(%)</span>
          <input id="cpLvSales" class="field-input" type="number" step="any" value="-20"></label>
        <label class="field"><span class="field-label">退税延迟(天)</span>
          <input id="cpLvRebate" class="field-input" type="number" step="1" value="30"></label>
        <label class="field"><span class="field-label">备货推迟(周)</span>
          <input id="cpLvPo" class="field-input" type="number" step="1" value="0"></label></div>
        <div class="acts"><button type="submit" id="cpScenBtn" class="quiet">运行压力测试</button></div>
        <div id="cpScenOut" class="fin-out" role="status"></div></form>`;

    // auto-load the max-safe figure
    api.cashSolve({}).then((r) => {
      const ms = r.max_safe || {};
      $("cpMaxSafe").textContent = fmtY(ms.max_amount);
      $("cpMaxNote").textContent = ms.binding_date
        ? `受限于 ${ms.binding_date}（届时余额最接近缓冲 ${fmtY(ms.buffer)}）。`
        : "";
    }).catch((e) => { $("cpMaxSafe").textContent = "—"; });

    $("cpPo").addEventListener("submit", async (e) => {
      e.preventDefault();
      const amount = Number(($("cpPoAmt").value || "").trim());
      const date = ($("cpPoDate").value || "").trim();
      const out = $("cpAffordOut");
      if (!amount || !date) { out.textContent = "请填写金额与付款日期。"; return; }
      out.textContent = "测算中…";
      try {
        const r = await api.cashSolve({ po: { amount, currency: "CNY", date } });
        const a = r.affordability || {};
        out.innerHTML = a.affordable
          ? `<p>${act("可承受")} 之后最低余额 ${fmtY(a.min_balance_after)}（不低于缓冲 ${fmtY(a.buffer)}）。</p>`
          : `<p>${act("有风险", "bad")} 将有 ${esc(a.weeks_below_buffer)} 周低于缓冲，最早 ${esc(a.first_breach_date || "")}；之后最低余额 ${fmtY(a.min_balance_after)}。</p>`;
      } catch (e) { out.textContent = (e.data && e.data.error) || e.message; }
    });

    $("cpStress").addEventListener("submit", async (e) => {
      e.preventDefault();
      const out = $("cpScenOut"); out.textContent = "运行中…";
      const levers = {
        sales_delta_pct: Number(($("cpLvSales").value || "0").trim()),
        rebate_delay_days: Number(($("cpLvRebate").value || "0").trim()),
        po_delay_weeks: Number(($("cpLvPo").value || "0").trim()),
      };
      try {
        const r = await api.cashScenario(levers);
        const fc = r.forecast_end;
        const line = (name, one) => `<div><span><b>${name}</b><small>现金紧张：${one.crunch ? esc(one.crunch.date) : "无"}</small></span><span class="v">${
          fmtY(one.min_balance)}<small>最低余额</small></span></div>`;
        out.innerHTML = `<div class="rows two">${line("基准", r.baseline)}${line("情景", r.scenario)}</div>
          <p class="muted">最低余额变化 ${fmtY(r.min_balance_delta)}${
          fc ? `；预测期末（低置信度）：基准 ${fmtY(fc.baseline)} → 情景 ${fmtY(fc.scenario)}` : ""}</p>`;
      } catch (e) { out.textContent = (e.data && e.data.error) || e.message; }
    });
  }

  return () => { if (pollTimer) clearInterval(pollTimer); };
}

// ---- result view ----------------------------------------------------------
async function mountResult(el, ctx, runId) {
  const back = [ctx.base, "现金位置"];
  el.innerHTML = skeleton({ title: true, lines: 6 });
  let r;
  try { r = await api.getCashResult(runId); } catch (e) {
    ctx.head({ back, title: `现金位置 #${runId} 打不开。`, say: esc((e.data && e.data.error) || e.message) });
    el.innerHTML = "";
    return;
  }

  const sum = r.summary || {};
  const pos = r.position || {};
  const dc = r.data_completeness || {};
  const runway = r.runway || {}, weekly = runway.weekly || [];
  ctx.head({ back, ...headOf(pos, sum, r.crunch, runway.horizon_weeks || weekly.length),
    say: stateHTML(["现在能动用的钱", sum.period_label || dc.settlements_through], r.status) });

  el.innerHTML = `${(pos.available_now ?? sum["可动用现金"]) == null ? "" : figuresHTML(positionFigures(pos, sum, r.crunch))}
    ${gapsHTML(dc)}
    ${r.download_url ? `<div class="acts"><a class="go" href="${esc(r.download_url)}">下载 PDF</a></div>` : ""}
    <section class="sec">
      <h2>资金跑道（按周）</h2>
      <p>「流入」为已承诺/在途的回款与退税（确定性）；销售预测驱动的远期区间为后续版本提供。</p>
      ${weekly.length ? `<div class="rows">${weekly.map((w) => rowHTML({
    act: Number(w.available) < Number(sum["现金缓冲"] || 0) ? act("低于缓冲", "bad") : act("够用", "off"),
    name: `第 ${w.week + 1} 周`, why: w.start, value: fmtY(w.available), unit: "周末可动用",
    more: factsHTML([["本周流入", fmtY(w.committed_in)], ["本周流出", fmtY(w.out)], ["仍锁定", fmtY(w.locked)]]) })).join("")}</div>` : `<p class="muted">暂无</p>`}
    </section>
    <section class="sec"><h2>现金位置报告</h2>
      <div class="prose">${r.final_report ? renderMarkdown(r.final_report, { anchors: true })
    : `<p class="muted">报告正文尚未生成。</p>`}</div>
      ${sourcesHTML(r.sources, (by) => (/_engine$/.test(by) ? "系统引擎" : by))}
    </section>`;
  wireAnchors(el);
}
