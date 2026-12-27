// ===========================================================================
// views/fusion.js — the SIGN-IN-REQUIRED, multi-turn Fusion chatbot.
//
// Run one prompt across several models, then fuse the single best, fact-checked
// answer — as a conversation. Login is required; each chat is a persistent,
// account-owned conversation (encrypted at rest when FERNET_KEYS is set), so history survives
// reloads and a sign-out/sign-in. A logged-out visitor sees a sign-in card, and a
// server with no model key configured shows how to add one, not a broken chat.
//
// Design ("Consensus", 2026 redesign): the ask box is the hero (ask immediately);
// presets default with the model picker behind a 自定义 reveal; the page's signature
// is the CONSENSUS STACK — the per-model voices visibly converge into one verified
// fused answer; and a left rail lists the account's saved conversations.
// ===========================================================================
import * as api from "../api.js";
import { state, loadFusionModels, fusionModelById } from "../state.js";
import { esc, renderMarkdown } from "../components.js";
import { workflowLauncherHTML, wireWorkflowLauncher } from "./fusion_workflows.js";
import { requestLogin } from "../errors.js";
import { openLoginModal, openSignupModal, signupLabel, signupOpen } from "./auth.js";

// Preset councils (filtered to whatever the server actually has keys for, so the
// first run always works regardless of which providers are configured).
const QUALITY = ["claude-opus-4-7", "gpt-5.1", "gemini-2.5-pro", "deepseek-v4-pro", "qwen4-max"];
const BUDGET = ["deepseek-v4-flash", "qwen3.7-plus", "gemini-2.5-flash", "gpt-5-mini", "claude-haiku-4-5"];
// Models per turn (FUSION_MODEL_CAP), read from the server. Falls back to 5.
const maxModels = () => state.fusionModelCap || 5;

// A few concrete first questions for the boss audience (beat the blank page).
const EXAMPLES = ["帮我分析这季度的销售数据", "写一封专业的催款邮件", "解释一下这条合同条款"];

// Module-level state — persists across in-session navigation.
let selected = [];          // ordered model ids in the council
let fuser = "auto";         // which model reconciles them
let preset = "budget";      // quality | budget | custom
let advanced = false;       // is the model picker revealed?
let webSearch = false;      // live web search toggle (Claude + Qwen actually search)
let agentMode = false;
let lastAgentRequest = null;
let personas = [];          // preset personas (lazy-loaded)
let personaOpen = false;    // is the persona panel open?
let activePersona = "";     // the current conversation's persona (system prompt), if set
let messages = [];          // [{role:"user"|"assistant", content, by_label?, answers?, note?}]
let sending = false;
let error = "";
let draft = "";             // composer text, kept across re-renders
let pendingAttachments = [];// files staged for the next turn [{id, filename, char_count}]
let conversations = [];     // the account's saved conversations (rail) [{id,title,...}]
let conversationId = null;  // the open conversation's id (null = a fresh, unsaved chat)
let loadingConvo = false;   // rehydrating a conversation from the server
let lastAccountId = null;   // reset the open chat when the signed-in account changes
let convoQuery = "";        // rail search filter (client-side, by title)
let modelsForAccount;       // which account the model list was loaded for
let handoff = null;         // R6 report hand-off: {convoId, jobId, runId, status, error}
let handoffTimer = null;    // poll timer for an in-flight hand-off

const available = () => state.fusionModels.filter((m) => m.available);

function clearPrivateState() {
  if (handoffTimer) clearTimeout(handoffTimer);
  handoffTimer = null;
  handoff = null;
  lastAgentRequest = null;
  conversationId = null;
  messages = [];
  conversations = [];
  pendingAttachments = [];
  activePersona = "";
  personaOpen = false;
  convoQuery = "";
  draft = "";
  error = "";
  loadingConvo = false;
  sending = false;
}

function applyPreset(key) {
  const ids = key === "quality" ? QUALITY : BUDGET;
  let pick = ids.filter((id) => { const m = fusionModelById(id); return m && m.available; }).slice(0, maxModels());
  if (!pick.length) pick = available().slice(0, maxModels()).map((m) => m.id);
  if (!pick.length) pick = state.fusionModels.slice(0, maxModels()).map((m) => m.id); // all keyless: still show
  selected = pick;
  if (fuser !== "auto" && !selected.includes(fuser)) fuser = "auto";
}

export async function mount(el, ctx) {
  el.innerHTML = `<div class="fusion-page"><p class="muted" style="padding:48px 0;text-align:center">加载…</p></div>`;
  if (!state.account) {
    // Signed out: forget the previous account's chat, then show the sign-in card.
    lastAccountId = null; modelsForAccount = undefined;
    clearPrivateState();
    render(el, ctx);
    return () => {};
  }
  // Which models have a key on this server (and the per-turn cap). Refetch when the
  // account changed, so a key added since the last visit shows up.
  const acctKey = state.account.email || state.account.id || "?";
  if (acctKey !== lastAccountId) {
    clearPrivateState();
    lastAccountId = acctKey;
  }
  if (acctKey !== modelsForAccount) {
    await loadFusionModels(true);
    modelsForAccount = acctKey;
    applyPreset(preset);
  } else {
    await loadFusionModels();
    if (!selected.length) applyPreset(preset);
  }
  if (acctKey !== lastAccountId) return () => {};
  await refreshConversations();
  render(el, ctx);
  return () => {}; // no timers/listeners outside `el`
}

function render(el, ctx) {
  if (!state.account) {
    el.innerHTML = `<div class="fusion-page landing"><div class="fusion-main">${signInHTML()}</div></div>`;
    wireGate(el, ctx);
    return;
  }
  const conversing = messages.length || sending;
  const main = loadingConvo
    ? `<div class="fusion-loading muted"><span class="spinner"></span> 加载对话…</div>`
    : (conversing ? threadLayout() : heroLayout());
  const previousLauncher = el.querySelector(".fusion-workflows");
  const owner = state.account.id || state.account.email;
  el.innerHTML = `<div class="fusion-page ${conversing ? "conversing" : "landing"} signed-in">
      <div class="fusion-app">
        ${railHTML()}
        <div class="fusion-main">${main}${workflowLauncherHTML()}</div>
      </div>
    </div>`;
  const launcher = el.querySelector(".fusion-workflows");
  if (previousLauncher && previousLauncher.dataset.owner === owner) {
    launcher.replaceWith(previousLauncher); // preserve role-labelled file inputs and an in-flight run
  } else {
    launcher.dataset.owner = owner;
  }
  wireRail(el, ctx);
  wire(el, ctx);
  wireGate(el, ctx);
  if (conversing && !loadingConvo) scrollThread(el);
  else { const i = el.querySelector("#fusionInput"); if (i) i.focus(); }
}

// ---- the sign-in card, the no-models notice, and the input area switch -------
const noModels = () => !available().length;

function heroIntroHTML() {
  return `<div class="fusion-hero">
      <div class="fusion-eyebrow">多模型协作 · 一个可信答案</div>
      <h1 class="fusion-headline">问一次，几个模型一起作答</h1>
      <p class="fusion-subhead">一个模型答错，其它模型会纠正它 — 你只看到核验后的结论。</p>
    </div>`;
}

function signInHTML() {
  return `${heroIntroHTML()}
    <div class="fusion-gate">
      <p class="fusion-gate-title">登录后使用 Fusion</p>
      <p class="fusion-gate-sub">对话保存在你自己的服务器上，模型调用使用你在 .env 里配置的密钥。</p>
      <button type="button" class="fusion-splash-btn" id="fusionGateLogin">登录</button>
      ${signupOpen() ? `<p class="fusion-gate-alt">还没有账户？<button type="button" class="link-btn" id="fusionGateSignup">${esc(signupLabel())}</button></p>` : ""}
    </div>`;
}

function noModelsHTML() {
  return `<div class="fusion-gate">
      <p class="fusion-gate-title">还没有可用的模型</p>
      <p class="fusion-gate-sub">在服务器的 <code>.env</code> 里至少填一个模型密钥，例如
        <code>ANTHROPIC_API_KEY</code>、<code>DEEPSEEK_API_KEY</code> 或 <code>DASHSCOPE_API_KEY</code>，保存后点「重新检测」。</p>
      <button type="button" class="fusion-splash-btn" id="fusionRecheck">重新检测</button>
    </div>`;
}

// The composer, or — when no model has a key — the notice that says how to add one.
function inputAreaHTML(placeholder) {
  return noModels() ? noModelsHTML() : composerHTML(placeholder);
}

function wireGate(el, ctx) {
  const login = el.querySelector("#fusionGateLogin");
  if (login) login.addEventListener("click", () => openLoginModal());
  const signup = el.querySelector("#fusionGateSignup");
  if (signup) signup.addEventListener("click", () => openSignupModal());
  const recheck = el.querySelector("#fusionRecheck");
  if (recheck) recheck.addEventListener("click", async () => {
    recheck.disabled = true; recheck.textContent = "检测中…";
    await loadFusionModels(true);
    applyPreset(preset);
    error = "";
    render(el, ctx);
  });
}

// ---- conversation rail (the account's saved chats) --------------------------
function railHTML() {
  const q = convoQuery.trim().toLowerCase();
  const list = q ? conversations.filter((c) => (c.title || "").toLowerCase().includes(q))
                 : conversations;
  const items = list.map((c) => {
    const on = c.id === conversationId ? " on" : "";
    const title = c.title || "新对话";
    return `<li class="fusion-convo${on}${c.is_pinned ? " pinned" : ""}">
      <button type="button" class="fc-open" data-cid="${c.id}" title="${esc(title)}">${c.is_pinned ? "📌 " : ""}${esc(title)}</button>
      <span class="fc-actions">
        <button type="button" class="fc-pin" data-cid="${c.id}" data-pinned="${c.is_pinned ? 1 : 0}" aria-label="置顶" title="${c.is_pinned ? "取消置顶" : "置顶"}">${c.is_pinned ? "📌" : "📍"}</button>
        <button type="button" class="fc-exp" data-cid="${c.id}" aria-label="导出" title="导出 Markdown">⬇</button>
        <button type="button" class="fc-ren" data-cid="${c.id}" aria-label="重命名" title="重命名">✎</button>
        <button type="button" class="fc-del" data-cid="${c.id}" aria-label="删除" title="删除">×</button>
      </span>
    </li>`;
  }).join("");
  return `<aside class="fusion-rail">
    <button type="button" class="fusion-new-convo" data-new><span class="fusion-new-plus" aria-hidden="true">＋</span> 新对话</button>
    <div class="fusion-search-wrap">
      <span class="fusion-search-ic" aria-hidden="true">⌕</span>
      <input type="search" class="fusion-search" id="fusionSearch" placeholder="搜索对话…" value="${esc(convoQuery)}">
    </div>
    <ul class="fusion-convos">${items || `<li class="fusion-convos-empty muted">${q ? "没有匹配的对话" : "还没有对话"}</li>`}</ul>
  </aside>`;
}

function downloadExport(id) {
  const a = document.createElement("a");
  a.href = `/api/fusion/conversations/${id}/export`;
  a.download = "";
  document.body.appendChild(a);
  a.click();
  a.remove();
}

function downloadAttachment(cid, aid) {
  const a = document.createElement("a");
  a.href = `/api/fusion/conversations/${cid}/attachments/${aid}/download`;
  a.download = "";
  document.body.appendChild(a);
  a.click();
  a.remove();
}

// One attachment chip, downloadable (uploads on a user turn, generated files on an
// assistant turn). cid is needed for the download route.
function attachChipHTML(cid, a) {
  const icon = a.kind === "image" ? "🖼" : (a.kind === "file" ? "📄" : "📎");
  const dl = cid && a.id ? ` data-cid="${cid}" data-aid="${a.id}"` : "";
  return `<button type="button" class="ft-attach${dl ? " dl" : ""}"${dl} title="下载">${icon} ${esc(a.filename)}${dl ? " ⬇" : ""}</button>`;
}

async function refreshConversations() {
  const owner = lastAccountId;
  try {
    const r = await api.getFusionConversations();
    if (owner !== lastAccountId) return;
    conversations = (r && r.conversations) || [];
  } catch (e) { /* keep the stale list — a rail blip must not break the chat */ }
}

// Map a stored server turn into the view's render shape.
function fromServerMsg(m) {
  if (m.role === "user") return { role: "user", content: m.content || "", attachments: m.attachments || [] };
  const failed = m.status === "failed";
  const fused = m.fused || {};
  return {
    role: "assistant",
    content: failed ? "_本轮所有模型未作答，请重试。_" : (m.content || ""),
    answers: m.answers || [],
    note: fused.note || "",
    by_label: fused.by_label || "",
    attachments: m.attachments || [],   // agent-generated files (R5)
  };
}

function newConversation(el, ctx) {
  if (sending) return;
  conversationId = null;
  pendingAttachments = [];
  lastAgentRequest = null;
  messages = [];
  error = "";
  draft = "";
  activePersona = "";
  personaOpen = false;
  render(el, ctx);
}

async function openConversation(el, ctx, id, { reload = false } = {}) {
  if (!reload && (sending || id === conversationId)) return;
  const owner = lastAccountId;
  loadingConvo = true;
  conversationId = id;
  pendingAttachments = [];
  messages = [];
  error = "";
  render(el, ctx);
  try {
    const r = await api.getFusionConversation(id);
    if (owner !== lastAccountId || id !== conversationId) return;
    messages = (r.messages || []).map(fromServerMsg);
    activePersona = r.system_prompt || "";
    personaOpen = false;
  } catch (e) {
    if (owner !== lastAccountId || id !== conversationId) return;
    error = (e && e.message) || "加载对话失败。";
    conversationId = null;
  } finally {
    if (owner === lastAccountId && (id === conversationId || conversationId === null)) {
      loadingConvo = false;
      render(el, ctx);
    }
  }
}

async function renameConvo(el, ctx, id) {
  const cur = (conversations.find((c) => c.id === id) || {}).title || "";
  const next = window.prompt("重命名对话", cur);
  if (next == null) return;
  const title = next.trim();
  if (!title) return;
  try { await api.renameFusionConversation(id, title); await refreshConversations(); }
  catch (e) { error = (e && e.message) || "重命名失败。"; }
  render(el, ctx);
}

async function deleteConvo(el, ctx, id) {
  if (!window.confirm("删除这个对话？删除后将从列表中移除。")) return;
  try {
    await api.deleteFusionConversation(id);
    if (id === conversationId) { conversationId = null; messages = []; }
    await refreshConversations();
  } catch (e) { error = (e && e.message) || "删除失败。"; }
  render(el, ctx);
}

function wireRail(el, ctx) {
  el.querySelectorAll(".fusion-new-convo").forEach((b) =>
    b.addEventListener("click", () => newConversation(el, ctx)));
  el.querySelectorAll(".fc-open").forEach((b) =>
    b.addEventListener("click", () => openConversation(el, ctx, Number(b.dataset.cid))));
  el.querySelectorAll(".fc-ren").forEach((b) =>
    b.addEventListener("click", (e) => { e.stopPropagation(); renameConvo(el, ctx, Number(b.dataset.cid)); }));
  el.querySelectorAll(".fc-del").forEach((b) =>
    b.addEventListener("click", (e) => { e.stopPropagation(); deleteConvo(el, ctx, Number(b.dataset.cid)); }));
  el.querySelectorAll(".fc-exp").forEach((b) =>
    b.addEventListener("click", (e) => { e.stopPropagation(); downloadExport(Number(b.dataset.cid)); }));
  el.querySelectorAll(".fc-pin").forEach((b) =>
    b.addEventListener("click", async (e) => {
      e.stopPropagation();
      try { await api.pinFusionConversation(Number(b.dataset.cid), b.dataset.pinned !== "1"); await refreshConversations(); }
      catch (err) { error = (err && err.message) || "操作失败。"; }
      render(el, ctx);
    }));
  // Search filters the loaded rail in-place (no re-render → the input keeps focus).
  const search = el.querySelector("#fusionSearch");
  if (search) search.addEventListener("input", () => {
    convoQuery = search.value;
    const q = convoQuery.trim().toLowerCase();
    el.querySelectorAll(".fusion-convo").forEach((li) => {
      const t = ((li.querySelector(".fc-open") || {}).textContent || "").toLowerCase();
      li.style.display = (!q || t.includes(q)) ? "" : "none";
    });
  });
}

function footHTML() {
  return `<p class="fusion-foot muted">融合 ${selected.length} 个模型 · 对话自动保存 · 结果由 AI 生成，请自行核实。</p>`;
}

// ---- landing (empty) layout: the ask box IS the hero -------------------------
function heroLayout() {
  const blocked = noModels();
  return `${heroIntroHTML()}
    ${inputAreaHTML("问任何问题，例如：帮我分析这段销售数据…")}
    ${blocked ? "" : controlsHTML()}
    ${blocked ? "" : `<div class="fusion-examples">
      ${EXAMPLES.map((q) => `<button type="button" class="fusion-example" data-ex="${esc(q)}">${esc(q)}</button>`).join("")}
    </div>`}
    ${error ? `<div class="fusion-error">${esc(error)}</div>` : ""}
    ${footHTML()}`;
}

// ---- conversing layout: thread + a docked composer (or the no-models notice) --
function threadLayout() {
  const blocked = noModels();
  const canHandoff = conversationId && messages.some((m) => m.role === "assistant");
  return `<div class="fusion-topline">
      <span class="fusion-mark">Model Fusion</span>
      ${canHandoff ? `<button type="button" class="fusion-handoff-btn" data-handoff
        title="把这段对话交给报告团队，生成一页式、可溯源的 PDF 报告"${handoff && handoff.status === "running" ? " disabled" : ""}>📄 生成完整报告</button>` : ""}
      <button type="button" class="fusion-new" data-new>＋ 新对话</button>
    </div>
    ${handoffBarHTML()}
    <div class="fusion-thread" id="fusionThread">${threadHTML()}</div>
    <div class="fusion-dock">
      ${blocked ? "" : controlsHTML()}
      ${inputAreaHTML("继续追问…")}
    </div>
    ${footHTML()}`;
}

// ---- persona panel (a per-conversation system instruction) ------------------
function personaPanelHTML() {
  if (!personaOpen) return "";
  const presets = personas.map((p) =>
    `<button type="button" class="fusion-persona-preset${activePersona === p.prompt ? " on" : ""}" data-persona-id="${esc(p.id)}">${esc(p.name)}</button>`).join("");
  return `<div class="fusion-persona-panel">
    <div class="fusion-persona-presets">${presets}<button type="button" class="fusion-persona-clear" data-persona-clear>清除角色</button></div>
    <textarea class="fusion-persona-custom" id="fusionPersonaCustom" rows="2" placeholder="或自定义角色指令，例如：你是一位资深财务顾问…">${esc(activePersona)}</textarea>
    <button type="button" class="fusion-persona-save" data-persona-save>保存</button>
  </div>`;
}

async function savePersona(el, ctx, prompt) {
  try {
    if (!conversationId) {                 // a persona needs a conversation to live in
      const r = await api.createFusionConversation();
      conversationId = r.conversation_id;
      await refreshConversations();
    }
    await api.setFusionPersona(conversationId, prompt);
    activePersona = (prompt || "").trim();
    personaOpen = false;
  } catch (e) { error = (e && e.message) || "保存失败。"; }
  render(el, ctx);
}

// ---- R6 report hand-off: turn this conversation into a full branded report ---
function handoffBarHTML() {
  if (!handoff || handoff.convoId !== conversationId) return "";
  if (handoff.status === "running") {
    return `<div class="fusion-handoff-bar running"><span class="spinner"></span>
      报告团队正在生成完整报告，约需 1–2 分钟，可继续对话…</div>`;
  }
  if (handoff.status === "error") {
    return `<div class="fusion-handoff-bar error">报告生成失败：${esc(handoff.error || "请稍后重试")}</div>`;
  }
  // done
  const link = handoff.runId
    ? `<a class="fusion-handoff-link" href="/reports/${handoff.runId}" data-nav>查看报告 →</a>`
    : "";
  return `<div class="fusion-handoff-bar done">✅ 完整报告已生成 ${link}</div>`;
}

async function startHandoff(el, ctx) {
  if (!conversationId || (handoff && handoff.status === "running")) return;
  handoff = { convoId: conversationId, status: "running" };
  const current = handoff;
  render(el, ctx);
  try {
    const r = await api.fusionConversationHandoff(conversationId);
    if (current !== handoff) return;
    handoff.jobId = r.job_id;
    handoff.runId = r.run_id;
  } catch (e) {
    if (current !== handoff) return;
    handoff.status = "error";
    handoff.error = (e && e.message) || "无法启动报告生成。";
    render(el, ctx);
    return;
  }
  render(el, ctx);
  pollHandoff(el, ctx);
}

function pollHandoff(el, ctx) {
  if (handoffTimer) clearTimeout(handoffTimer);
  const job = handoff && handoff.jobId;
  if (!job) return;
  handoffTimer = setTimeout(async () => {
    if (!handoff || handoff.jobId !== job) return;   // superseded / cleared
    let s;
    try { s = await api.getJobStatus(job); } catch (e) { pollHandoff(el, ctx); return; }
    if (!handoff || handoff.jobId !== job) return;
    const status = (s && s.status) || "running";
    if (status === "done") {
      handoff.status = "done";
      render(el, ctx);
    } else if (status === "error") {
      handoff.status = "error";
      handoff.error = (s && s.error) || "报告生成失败。";
      render(el, ctx);
    } else {
      pollHandoff(el, ctx);
    }
  }, 1500);
}

// ---- council controls (presets + the 自定义 model picker) --------------------
function controlsHTML() {
  if (!state.fusionModels.length) {
    return `<div class="fusion-controls"><p class="muted">模型目录暂不可用，请稍后重试。</p></div>`;
  }
  const presetChip = (k, label) =>
    `<button type="button" class="fusion-preset ${preset === k ? "on" : ""}" data-preset="${k}">${label}</button>`;

  let picker = "";
  if (advanced) {
    const chips = selected.map((id) => {
      const m = fusionModelById(id);
      const warn = m && !m.available ? ` title="该模型未配置密钥，本次将返回提示" data-warn="1"` : "";
      return `<span class="fusion-chip${m && !m.available ? " unavail" : ""}"${warn}>
        <span class="fc-label">${esc(m ? m.label : id)}${m && m.vision ? ` <span class="fc-vision" title="支持图片">👁</span>` : ""}</span>
        <button type="button" class="fc-rm" data-id="${esc(id)}" aria-label="移除">&times;</button>
      </span>`;
    }).join("");
    const addable = state.fusionModels.filter((m) => !selected.includes(m.id));
    let addControl = "";
    if (selected.length >= maxModels()) {
      addControl = `<span class="fusion-addfull">最多 ${maxModels()} 个</span>`;
    } else if (addable.length) {
      const opts = addable.map((m) =>
        `<option value="${esc(m.id)}">${esc(m.label)}${m.vision ? " 👁" : ""} · ${esc(m.provider_label || m.provider)}${m.available ? "" : "（未配置）"}</option>`).join("");
      addControl = `<select id="fusionAdd" class="fusion-add"><option value="">+ 添加模型</option>${opts}</select>`;
    }
    const fuserOpts = [`<option value="auto" ${fuser === "auto" ? "selected" : ""}>自动（择优）</option>`]
      .concat(selected.map((id) => {
        const m = fusionModelById(id);
        return `<option value="${esc(id)}" ${fuser === id ? "selected" : ""}>${esc(m ? m.label : id)}</option>`;
      })).join("");
    picker = `<div class="fusion-advanced">
      <div class="fusion-models">${chips}${addControl}</div>
      <div class="fusion-fuse-row">
        <label class="fusion-fuse-label" for="fusionFuser">融合模型</label>
        <select id="fusionFuser" class="fusion-fuser">${fuserOpts}</select>
      </div>
    </div>`;
  }

  // Decorative line-icons matching the Claude Design toolbar (accent stroke via CSS).
  const ICON_WEB = `<svg class="fusion-pic" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/></svg>`;
  const ICON_AGENT = `<svg class="fusion-pic" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M14 7l-1.5-1.5a2.1 2.1 0 0 0-3 0l-5 5a2.1 2.1 0 0 0 0 3L6 18a2.1 2.1 0 0 0 3 0l5-5"/><path d="M13 5l6 6"/></svg>`;
  const ICON_PERSONA = `<svg class="fusion-pic" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="8" r="4"/><path d="M5 20a7 7 0 0 1 14 0"/></svg>`;

  return `<div class="fusion-controls">
    <div class="fusion-presets">
      <div class="fusion-tierseg">
        ${presetChip("quality", "高质量")}
        ${presetChip("budget", "经济")}
      </div>
      <span class="fusion-div" aria-hidden="true"></span>
      <button type="button" class="fusion-adv-toggle ${advanced ? "on" : ""}" data-adv
        aria-expanded="${advanced ? "true" : "false"}">自定义模型 <span class="fusion-caret">${advanced ? "▴" : "▾"}</span></button>
      <button type="button" class="fusion-preset ${webSearch ? "on" : ""}" data-websearch aria-pressed="${webSearch}" title="部分模型支持（Claude / Qwen）">${ICON_WEB}联网搜索</button>
      <button type="button" class="fusion-preset ${agentMode ? "on" : ""}" data-agent aria-pressed="${agentMode}" title="使用工具生成 Excel / PDF / PPT / Word 文件">${ICON_AGENT}Agent</button>
      <button type="button" class="fusion-preset ${activePersona ? "on" : ""}" data-persona-toggle aria-pressed="${personaOpen}" title="给这个对话设定一个角色（系统指令），整组模型都会遵循">${ICON_PERSONA}角色${activePersona ? " ·已设" : ""}</button>
    </div>
    ${personaPanelHTML()}
    ${picker}
  </div>`;
}

// ---- conversation thread ----------------------------------------------------
function threadHTML() {
  let html = messages.map(turnHTML).join("");
  if (sending) {
    html += `<div class="ft-turn assistant"><div class="cs-thinking">
      <span class="spinner"></span> ${selected.length} 个模型作答中，正在融合…</div></div>`;
  }
  if (error) html += `<div class="fusion-error">${esc(error)}</div>`;
  return html;
}

function excerpt(t, n = 46) {
  const s = String(t || "").replace(/[#>*`_]/g, "").replace(/\s+/g, " ").trim();
  return s.length > n ? s.slice(0, n) + "…" : s;
}
// Show the 已纠正 chip only on a real reconciliation signal — never fabricated.
const isCorrected = (note) => /纠正|更正|修正|有误|不一致|分歧/.test(String(note || ""));

function turnHTML(m, i) {
  if (m.role === "user") {
    const atts = (m.attachments || []).map((a) => attachChipHTML(conversationId, a)).join("");
    return `<div class="ft-turn user"><div class="ft-bubble">${esc(m.content)}</div>${
      atts ? `<div class="ft-attachs">${atts}</div>` : ""}</div>`;
  }
  const answers = m.answers || [];
  const okCount = answers.filter((a) => a.ok).length;

  // The signature: the per-model "voices" converging into one verified answer.
  let voices = "";
  if (answers.length) {
    voices = `<div class="cs-voices">${answers.map((a) => `
      <div class="cs-voice ${a.ok ? "ok" : "off"}">
        <span class="cs-voice-icon" aria-hidden="true">${a.ok ? "✓" : "—"}</span>
        <span class="cs-voice-name">${esc(a.label)}</span>
        <span class="cs-voice-take">${a.ok ? esc(excerpt(a.text)) : "未作答"}</span>
      </div>`).join("")}</div>
      <div class="cs-merge" aria-hidden="true"><span class="cs-merge-label">融合</span></div>`;
  }

  // Full per-model answers stay one tap away (secondary).
  let detail = "";
  if (answers.length) {
    const cards = answers.map((a) => {
      const inner = a.ok
        ? `<div class="report-body fr-text">${renderMarkdown(a.text || "")}</div>`
        : `<div class="fr-error">⚠ ${esc(a.error || "未返回")}</div>`;
      return `<div class="fusion-answer ${a.ok ? "" : "failed"}">
        <div class="fa-head"><span class="fa-label">${esc(a.label)}</span>
          <span class="fa-state ${a.ok ? "ok" : "bad"}">${a.ok ? "已作答" : "不可用"}</span></div>
        ${inner}</div>`;
    }).join("");
    detail = `<details class="ft-detail"><summary>看各模型完整回答（${answers.length}）</summary>
      <div class="fusion-answers">${cards}</div></details>`;
  }

  const corrected = isCorrected(m.note);
  const chips = `<span class="cs-chip cs-chip-ok">✓ ${okCount} 模型已核验</span>`
    + (corrected ? `<span class="cs-chip cs-chip-warn">⚠ 已纠正分歧</span>` : "");

  // Agent-generated files (R5) — downloadable chips under the answer.
  const files = (m.attachments || []).filter((a) => a.kind === "file");
  const filesHTML = files.length
    ? `<div class="ft-files">${files.map((a) => attachChipHTML(conversationId, a)).join("")}</div>`
    : "";

  return `<div class="ft-turn assistant" data-i="${i}">
    <div class="consensus-stack">
      ${voices}
      <div class="cs-fused">
        <div class="cs-fused-head"><span class="cs-fused-title">融合答案</span>${chips}</div>
        <div class="report-body">${renderMarkdown(m.content || "")}</div>
        ${m.note && corrected ? `<div class="cs-note">融合说明：${esc(m.note)}</div>` : ""}
        ${filesHTML}
      </div>
      ${detail}
    </div>
  </div>`;
}

// ---- composer ---------------------------------------------------------------
// Staged-file chips above the composer (signed-in only).
function attachChipsHTML() {
  if (!pendingAttachments.length) return "";
  const chips = pendingAttachments.map((a, i) => `
    <span class="fusion-attach-chip"><span class="fa-name">${a.kind === "image" ? "🖼" : "📎"} ${esc(a.filename)}</span>
      <button type="button" class="fa-rm" data-i="${i}" aria-label="移除">&times;</button></span>`).join("");
  // Images need a vision-capable model; nudge the user before the server rejects the turn.
  const needsVision = pendingAttachments.some((a) => a.kind === "image")
    && !selected.some((id) => (fusionModelById(id) || {}).vision);
  const hint = needsVision
    ? `<div class="fusion-attach-hint">⚠ 已添加图片，请在“自定义模型”中加入支持视觉的模型（如 Qwen4 Max）。</div>`
    : "";
  return `<div class="fusion-attach-chips">${chips}</div>${hint}`;
}

function composerHTML(placeholder) {
  const disabled = sending ? "disabled" : "";
  const attach = `
    <input type="file" id="fusionFile" hidden multiple
      accept=".pdf,.docx,.xlsx,.xls,.csv,.json,.txt,.md,.markdown,.log,.png,.jpg,.jpeg,.gif,.webp">
    <button type="button" class="fusion-attach" id="fusionAttachBtn" ${disabled}
      title="附加文件或图片（PDF / Excel / CSV / Word / 文本 / 图片）" aria-label="附加文件">📎</button>`;
  return `${attachChipsHTML()}<form class="fusion-composer" id="fusionForm">
    ${attach}
    <textarea id="fusionInput" class="fusion-input" rows="1" placeholder="${esc(placeholder || "问任何问题…")}" ${disabled}>${esc(draft)}</textarea>
    <button type="submit" class="fusion-send" id="fusionSend" ${disabled} aria-label="发送">${sending ? "…" : "↑"}</button>
  </form>`;
}

// Upload staged files. An attachment needs a conversation to live in, so a fresh chat
// creates one first (it then appears in the rail).
async function uploadAttachments(el, ctx, files) {
  if (!files || !files.length) return;
  const owner = lastAccountId;
  error = "";
  try {
    if (!conversationId) {
      const r = await api.createFusionConversation();
      if (owner !== lastAccountId) return;
      conversationId = r.conversation_id;
      await refreshConversations();
    }
    const target = conversationId;
    for (const file of Array.from(files)) {
      if (owner !== lastAccountId || target !== conversationId) return;
      const r = await api.attachFusionFile(target, file);
      if (owner !== lastAccountId || target !== conversationId) return;
      if (r && r.attachment) pendingAttachments.push(r.attachment);
    }
  } catch (e) {
    error = (e && e.message) || "文件上传失败。";
  }
  render(el, ctx);
}

// ---- events -----------------------------------------------------------------
function wire(el, ctx) {
  el.openCommerceWorkflow = wireWorkflowLauncher(el);
  el.querySelectorAll(".fusion-preset").forEach((b) =>
    b.addEventListener("click", () => { preset = b.dataset.preset; applyPreset(preset); render(el, ctx); }));
  const adv = el.querySelector(".fusion-adv-toggle");
  if (adv) adv.addEventListener("click", () => { advanced = !advanced; render(el, ctx); });
  const ws = el.querySelector("[data-websearch]");
  if (ws) ws.addEventListener("click", () => { webSearch = !webSearch; render(el, ctx); });
  const ag = el.querySelector("[data-agent]");
  if (ag) ag.addEventListener("click", () => { agentMode = !agentMode; render(el, ctx); });
  const pt = el.querySelector("[data-persona-toggle]");
  if (pt) pt.addEventListener("click", async () => {
    personaOpen = !personaOpen;
    if (personaOpen && !personas.length) {
      try { const r = await api.getFusionPersonas(); personas = (r && r.personas) || []; } catch (e) { /* keep empty */ }
    }
    render(el, ctx);
  });
  el.querySelectorAll(".fusion-persona-preset").forEach((b) =>
    b.addEventListener("click", () => {
      const p = personas.find((x) => x.id === b.dataset.personaId);
      if (p) savePersona(el, ctx, p.prompt);
    }));
  const psave = el.querySelector("[data-persona-save]");
  if (psave) psave.addEventListener("click", () => {
    const ta = el.querySelector("#fusionPersonaCustom");
    savePersona(el, ctx, ta ? ta.value : "");
  });
  const pclear = el.querySelector("[data-persona-clear]");
  if (pclear) pclear.addEventListener("click", () => savePersona(el, ctx, ""));
  el.querySelectorAll(".ft-attach.dl").forEach((b) =>
    b.addEventListener("click", () => downloadAttachment(b.dataset.cid, b.dataset.aid)));

  el.querySelectorAll(".fusion-example").forEach((b) =>
    b.addEventListener("click", () => {
      draft = b.dataset.ex;
      const inp = el.querySelector("#fusionInput");
      if (inp) { inp.value = draft; inp.focus(); autoGrow(inp); }
    }));
  // The conversing view's topline ＋新对话 button.
  el.querySelectorAll(".fusion-new").forEach((b) =>
    b.addEventListener("click", () => newConversation(el, ctx)));
  const ho = el.querySelector("[data-handoff]");
  if (ho) ho.addEventListener("click", () => startHandoff(el, ctx));

  el.querySelectorAll(".fc-rm").forEach((b) =>
    b.addEventListener("click", () => {
      selected = selected.filter((id) => id !== b.dataset.id);
      preset = "custom";
      if (fuser === b.dataset.id) fuser = "auto";
      render(el, ctx);
    }));
  const add = el.querySelector("#fusionAdd");
  if (add) add.addEventListener("change", () => {
    const id = add.value;
    if (id && !selected.includes(id) && selected.length < maxModels()) { selected.push(id); preset = "custom"; }
    render(el, ctx);
  });
  const fuserSel = el.querySelector("#fusionFuser");
  if (fuserSel) fuserSel.addEventListener("change", () => { fuser = fuserSel.value; });

  const fileInput = el.querySelector("#fusionFile");
  const attachBtn = el.querySelector("#fusionAttachBtn");
  if (attachBtn && fileInput) {
    attachBtn.addEventListener("click", () => fileInput.click());
    fileInput.addEventListener("change", () => uploadAttachments(el, ctx, fileInput.files));
  }
  el.querySelectorAll(".fa-rm").forEach((b) =>
    b.addEventListener("click", () => { pendingAttachments.splice(Number(b.dataset.i), 1); render(el, ctx); }));

  const input = el.querySelector("#fusionInput");
  if (input) {
    autoGrow(input);
    input.addEventListener("input", () => { draft = input.value; autoGrow(input); });
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(el, ctx); }
    });
  }
  const form = el.querySelector("#fusionForm");
  if (form) form.addEventListener("submit", (e) => { e.preventDefault(); send(el, ctx); });
}

function autoGrow(t) { t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight, 200) + "px"; }
function scrollThread(el) { const t = el.querySelector("#fusionThread"); if (t) t.scrollTop = t.scrollHeight; }

async function send(el, ctx) {
  if (sending) return;
  const owner = lastAccountId;
  const input = el.querySelector("#fusionInput");
  if (input) draft = input.value;        // read the live value, not just the mirror
  const text = (draft || "").trim();
  error = "";
  if (!text) return;
  const workflow = text.match(/^\/workflow(?:\s+([^\s]+))?\s*$/i);
  if (workflow) {
    draft = "";
    if (input) input.value = "";
    el.openCommerceWorkflow(workflow[1] || "");
    return;
  }
  if (!selected.length) { error = "请至少选择一个模型。"; render(el, ctx); return; }

  const sentAtts = pendingAttachments.slice();
  pendingAttachments = [];
  messages.push({ role: "user", content: text, attachments: sentAtts });
  draft = "";
  sending = true;
  render(el, ctx);

  // Put the unsent turn back in the composer (its text + staged files).
  const unsend = () => { messages.pop(); draft = text; pendingAttachments = sentAtts; };
  try {
    // The SERVER is the source of truth: send the new user `text` + the conversation id
    // (null on the first turn → the server creates one + returns it); prior turns are
    // loaded from the stored conversation server-side.
    const payload = { conversation_id: conversationId, text, models: selected, fuser,
                      attachment_ids: sentAtts.map((a) => a.id), web_search: webSearch, agent: agentMode };
    if (agentMode) {
      const signature = JSON.stringify(payload);
      if (lastAgentRequest?.signature !== signature) {
        const id = Array.from(crypto.getRandomValues(new Uint8Array(16)),
                              n => n.toString(16).padStart(2, "0")).join("");
        lastAgentRequest = { signature, id };
      }
      payload.request_id = lastAgentRequest.id;
    }
    const res = await api.fusionChat(payload);
    if (owner !== lastAccountId) return;
    lastAgentRequest = null;
    if (res.conversation_id) conversationId = res.conversation_id;
    const fused = res.fused;
    if (fused && fused.text) {
      messages.push({ role: "assistant", content: fused.text, by_label: fused.by_label,
        answers: res.answers || [], note: fused.note, attachments: res.files || [] });
    } else {
      messages.push({ role: "assistant", failed: true,
        content: "_没有模型成功作答 — 检查这些模型的密钥是否有效、账户是否有余额，或换一个模型再试。_",
        answers: res.answers || [] });
    }
    await refreshConversations();   // surface the new/updated chat in the rail
  } catch (e) {
    if (owner !== lastAccountId) return;
    if (e.data?.code === "agent_request_exists") {
      lastAgentRequest = null;
      await openConversation(el, ctx, e.data.conversation_id, { reload: true });
    } else if (e.data && e.data.code === "no_models_configured") {
      // No picked model has a key: refresh the list so the notice says how to add one.
      unsend();
      await loadFusionModels(true);
      applyPreset(preset);
      error = e.message;
    } else if (e.status === 401) {
      unsend();
      error = "登录状态已过期，请重新登录后继续。";
      requestLogin();
    } else if (e.status === 429) {
      error = "请求过于频繁，请稍后再试。";
    } else {
      error = e.message || "运行失败，请重试。";
    }
  } finally {
    if (owner === lastAccountId) {
      sending = false;
      render(el, ctx);
    }
  }
}
