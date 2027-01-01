// ===========================================================================
// cross_border.js — 跨境财务 (cross-border finance hub).
//
// ONE section for every check of the money, the invoices and the taxes. The seller picks their 贸易方式
// (trade mode) once, stored in the company brain; it decides which checks stand under the line. This file
// draws what they share: the head with the one large amount, the line, the choice of a check and the mode.
// Each check is a view of its own (cash_position.js, recon.js, ar.js, and cb_engine.js for the four
// evidence engines). It is mounted into the body and says through `ctx.head(…)` what stands on top.
//
// Customer-safe throughout: this view only calls /api/cross-border/settings plus
// the customer-safe /api/recon|ar|cash|crossborder/* endpoints — no models, tokens, or ¥ COGS.
// ===========================================================================
import * as api from "../api.js";
import { esc } from "../components.js";
import { headHTML } from "../finance.js";
import * as recon from "./recon.js";
import * as ar from "./ar.js";
import * as cbEngine from "./cb_engine.js";
import * as cashPosition from "./cash_position.js";

// 贸易方式 options (value mirrors metrics_store.CROSS_BORDER_MODES).
const MODES = [
  { key: "9810", label: "9810 海外仓" },
  { key: "general", label: "一般贸易" },
  { key: "9710", label: "9710 B2B" },
  { key: "9610", label: "9610 综试区零售" },
  { key: "1210", label: "1210 保税" },
];

const SUBTABS = {
  cash: "现金位置 / 资金跑道", recon: "回款核对 + 收汇结汇", threeflow: "三流合一核验", rebate: "退税核算",
  vatexempt: "无票免税 + 核定征收", invoice: "发票审核", ar: "账龄 + 催收",
};

// 贸易方式 → the checks that belong to it, in order. 现金位置 leads in every mode: it uses what the others
// have reconciled. 回款核对 + 三流合一 are universal too; the tax/AR facet is mode-specific.
const GATING = {
  "9810":    ["cash", "recon", "threeflow", "rebate", "invoice"],
  "general": ["cash", "recon", "threeflow", "rebate", "invoice"],
  "9710":    ["cash", "recon", "threeflow", "ar", "invoice"],
  "9610":    ["cash", "recon", "threeflow", "vatexempt", "invoice"],
  "1210":    ["cash", "recon", "threeflow", "invoice"],
};
const DEFAULT_MODE = "9810";   // 海外仓 / Amazon FBA — the first customer
const DEFAULT_TAB = "cash";    // the forward cash position — the seller's daily-decision lead screen

// ---------------------------------------------------------------------------
export async function mount(el, ctx) {
  const params = ctx.params || {};
  const activeTab = SUBTABS[params.tab] ? params.tab : DEFAULT_TAB;
  const runId = params.runId || null;

  // The seller's 贸易方式 lives in the company brain; default to 9810 海外仓.
  let mode = DEFAULT_MODE;
  try {
    const s = (await api.getCrossBorderSettings()).settings || {};
    if (s.mode) mode = s.mode;
  } catch (e) { /* unavailable — fall back to the default mode */ }

  // A result has a way back in its head instead of the choices.
  el.innerHTML = `<div class="page fin" data-camera="today">
    <header id="cbfHead"></header>
    <div class="stage" data-stage></div>
    ${runId ? "" : `<nav id="cbfTabs" class="choices" aria-label="跨境财务"></nav>
    <label class="cbf-mode"><span>贸易方式</span><span class="pick"><select id="cbfMode" class="field-input">
      ${MODES.map((m) => `<option value="${esc(m.key)}" ${m.key === mode ? "selected" : ""}>${esc(m.label)}</option>`).join("")}
    </select></span></label>`}
    <div id="cbfBody" class="cover"></div>
  </div>`;
  const page = el.firstElementChild;
  const bodyHost = el.querySelector("#cbfBody");

  if (!runId) {
    const tabsHost = el.querySelector("#cbfTabs");
    const renderTabs = (m) => {
      tabsHost.innerHTML = tabKeysFor(m, activeTab).map((k) =>
        `<a href="/cross-border/${k}" data-nav${k === activeTab ? ' aria-current="page"' : ""}>${esc(SUBTABS[k])}</a>`).join("");
    };
    renderTabs(mode);

    // 贸易方式 change → persist to the brain, draw the choices again; if the open one
    // does not belong to the new mode, go to the first.
    el.querySelector("#cbfMode").addEventListener("change", async (e) => {
      const newMode = e.target.value;
      try { await api.saveCrossBorderSettings({ mode: newMode }); } catch (ex) { /* best-effort */ }
      renderTabs(newMode);
      const allowed = GATING[newMode] || GATING[DEFAULT_MODE];
      if (!allowed.includes(activeTab) && activeTab !== DEFAULT_TAB) {
        ctx.navigate(`/cross-border/${DEFAULT_TAB}`);
      }
    });
  }

  const subCtx = {
    params: { runId }, navigate: ctx.navigate, base: `/cross-border/${activeTab}`,
    // What stands above the line, and the city it touches (js/market.js) once there is a figure.
    head(h) { page.dataset.city = h.city || ""; el.querySelector("#cbfHead").innerHTML = headHTML(h); },
  };
  let subCleanup = null;
  if (activeTab === "cash") subCleanup = await cashPosition.mount(bodyHost, subCtx);
  else if (activeTab === "recon") subCleanup = await recon.mount(bodyHost, subCtx);
  else if (activeTab === "ar") subCleanup = await ar.mount(bodyHost, subCtx);
  else subCleanup = await cbEngine.mount(bodyHost, subCtx, activeTab);

  return () => { if (typeof subCleanup === "function") subCleanup(); };
}

// The mode's checks, with the open one always among them (so a deep link to one that
// the mode wouldn't otherwise show, e.g. /cross-border/ar while in 9810, still has its place).
function tabKeysFor(mode, activeTab) {
  const base = GATING[mode] || GATING[DEFAULT_MODE];
  return base.includes(activeTab) ? base : [...base, activeTab];
}
