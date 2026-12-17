// ===========================================================================
// run_feed.js — the shared live "AI 团队工作直播" (plan §3.3), reused by the
// 生成报告 view and the onboarding wizard's step 4.
//
// The feed shows the team's work, not its bookkeeping: context-block
// confirmations, metric-extraction notes and length-ceiling warnings are
// filtered out (the server's /api/status does the same; this is belt-and-braces).
// ===========================================================================
import * as api from "./api.js";
import { feedRowHTML } from "./components.js";

const MACHINERY_INFO_PREFIXES = [
  "Received COMPANY MEMORY",
  "Received KPI MAPPING",
  "Received INDUSTRY PACK",
  // Phase 8 — metric-extraction bookkeeping ("… output-token limit", "… LLM
  // call failed"); routine once history import fattens the extraction reply.
  "metric extraction ",
];

// Runs saved by older versions (which had a spend budget) may still carry
// token_manager lines and this budget notice.
const LEGACY_BUDGET_PREFIX = "Token budget reached";

export function filterActivity(activity) {
  const out = [];
  for (const a of activity || []) {
    if (a.agent === "token_manager") continue;
    const msg = String(a.message || "");
    if (a.type === "info" && MACHINERY_INFO_PREFIXES.some((p) => msg.startsWith(p))) continue;
    if (msg.startsWith("Output hit its length ceiling")) continue;
    if (msg.startsWith(LEGACY_BUDGET_PREFIX)) continue;
    out.push(a);
  }
  return out;
}

export function feedHTML(activity) {
  return filterActivity(activity).map(feedRowHTML).join("");
}

// Poll one job's snapshot every 900ms, repaint `listEl` (filtered, following
// the tail), and report progress upward. Returns stop() — the mounting view
// MUST call it from its cleanup so no timer outlives the page.
export function startRunFeed(jobId, { listEl, onUpdate = null, onDone = null, onError = null } = {}) {
  let lastKey = "";
  let stopped = false;

  const stop = () => { stopped = true; clearInterval(timer); };

  const tick = async () => {
    if (stopped) return;
    let snap;
    try {
      snap = await api.getJobStatus(jobId);
    } catch (e) {
      stop();
      if (onError) onError(e.message, null);
      return;
    }
    const rows = filterActivity(snap.activity);
    const key = `${rows.length}:${snap.status}`;
    if (listEl && key !== lastKey) {
      lastKey = key;
      listEl.innerHTML = rows.map(feedRowHTML).join("");
      listEl.scrollTop = listEl.scrollHeight; // follow the live feed
    }
    if (onUpdate) onUpdate(snap);
    if (snap.status === "done" || snap.status === "error") {
      stop();
      if (snap.status === "done" && onDone) onDone(snap);
      if (snap.status === "error" && onError) onError(snap.error || "未知错误", snap);
    }
  };

  const timer = setInterval(tick, 900);
  tick();
  return stop;
}
