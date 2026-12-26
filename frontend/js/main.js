// ===========================================================================
// main.js — boot, path router (History API) and shell wiring (plan §5).
//
// IA: Fusion (multi-model chat, /fusion) and the 工作流 tab — the hub of the
// report workflow (ONE page, "数据分析+报告生成", views/workflow.js), 跨境财务
// (/cross-border) and 市场情报 (/markets) — plus 今日 (/today), the morning page of
// lasting items to act on, 获客 (/acquisition), winning more customers for the products
// the seller already sells, 商品素材 (/studio), writing a product's text and making its
// pictures, and 聊天 (/chat), one box to ask about all of it. Logged-out visitors see the landing page.
// ===========================================================================
import { state, bus, loadMeta, loadMe, loadChangelogState } from "./state.js";
import { esc } from "./components.js";
import * as auth from "./views/auth.js";
import * as onboarding from "./views/onboarding.js";
import * as landing from "./views/landing.js";
import * as fusion from "./views/fusion.js";
import * as reportView from "./views/report_view.js";
import * as workflow from "./views/workflow.js";
import * as workflowHub from "./views/workflow_hub.js";
import * as crossBorder from "./views/cross_border.js";
import * as marketIntel from "./views/market_intel.js";
import * as today from "./views/today.js";
import * as acquisition from "./views/acquisition.js";
import * as studio from "./views/studio.js";
import * as modelKeys from "./views/model_keys.js";
import * as chat from "./views/chat.js";

const $ = (id) => document.getElementById(id);

// ---------------------------------------------------------------------------
// Navigation model
// ---------------------------------------------------------------------------
// The report/analytics product — the whole data→report→deliver workflow now lives on
// ONE page ("数据分析+报告生成") under the "工作流" nav tab. The old per-view paths
// (/new /reports /schedule /brain) still route to that page with the matching
// in-page tab pre-selected (see ROUTES + views/workflow.js), so deep links keep working.
// Every sub-path the one workflow page owns — used to light the 工作流 nav as active.
const AGENTS_PATHS = ["/workflow", "/agents", "/new", "/reports", "/schedule", "/brain",
  "/cross-border", "/markets"];
// The landing page is "/" and the Fusion chat is "/fusion".

const ROUTES = [
  { pattern: /^\/$/, view: () => landing, chromeless: true },    // landing page (its own nav/footer)
  { pattern: /^\/fusion$/, view: () => fusion },                 // Fusion chat (shows a sign-in card when logged out)
  // 聊天 — ask about the shop, get a short report.
  { pattern: /^\/chat(?:\/(\d+))?$/, view: () => chat, auth: true, params: (m) => ({ chatId: m[1] }) },
  // 今日 — the morning page: the lasting items to act on, ranked by Python.
  { pattern: /^\/today$/, view: () => today, auth: true, params: () => ({}) },
  // 获客 — its own section, one tab per platform the seller sells on.
  { pattern: /^\/acquisition$/, view: () => acquisition, auth: true, params: () => ({ tab: "overview" }) },
  { pattern: /^\/acquisition\/([a-z]+)$/, view: () => acquisition, auth: true, params: (m) => ({ tab: m[1] }) },
  // 商品素材 — its own section: listing text and pictures, one tab each.
  { pattern: /^\/studio(?:\/([a-z]+))?$/, view: () => studio, auth: true, params: (m) => ({ tab: m[1] }) },
  // 模型密钥 — the seller's own API keys; opened from the account area.
  { pattern: /^\/model-keys$/, view: () => modelKeys, auth: true, params: () => ({}) },
  // 工作流 hub: a page presenting the two work surfaces (reports + 对账) as cards.
  { pattern: /^\/workflow$/, view: () => workflowHub, auth: true, params: () => ({}) },
  // The whole report workflow on one page; each legacy path selects its in-page tab.
  { pattern: /^\/agents$/, view: () => workflow, auth: true, params: () => ({ tab: "home" }) },
  { pattern: /^\/new$/, view: () => workflow, auth: true, params: () => ({ tab: "generate" }) },
  { pattern: /^\/reports$/, view: () => workflow, auth: true, params: () => ({ tab: "history" }) },
  { pattern: /^\/reports\/(\d+)$/, view: () => reportView, auth: true, params: (m) => ({ runId: m[1] }) },
  // 市场情报周报 — its OWN 工作流 section (a dedicated 跨境电商 product), NOT a tab inside the
  // report product. A standalone view, like the 跨境财务 hub. /markets/<runId> opens one report.
  { pattern: /^\/markets$/, view: () => marketIntel, auth: true, params: () => ({}) },
  // 送达设置 — market-intel's OWN delivery subpage (NOT the report product's /schedule).
  { pattern: /^\/markets\/settings$/, view: () => marketIntel, auth: true, params: () => ({ settings: true }) },
  { pattern: /^\/markets\/(\d+)$/, view: () => marketIntel, auth: true, params: (m) => ({ runId: m[1] }) },
  // 跨境财务 hub: ONE section, 贸易方式 selector + mode-gated sub-tabs. The legacy
  // /recon + /ar deep links are rewritten into its sub-tabs in render() (below).
  { pattern: /^\/cross-border$/, view: () => crossBorder, auth: true, params: () => ({ tab: "cash" }) },
  { pattern: /^\/cross-border\/([a-z]+)$/, view: () => crossBorder, auth: true, params: (m) => ({ tab: m[1] }) },
  { pattern: /^\/cross-border\/([a-z]+)\/(\d+)$/, view: () => crossBorder, auth: true,
    params: (m) => ({ tab: m[1], runId: m[2] }) },
  { pattern: /^\/schedule$/, view: () => workflow, auth: true, params: () => ({ tab: "schedule" }) },
  { pattern: /^\/brain$/, view: () => workflow, auth: true, params: () => ({ tab: "brain" }) },
];

let cleanup = null;   // the mounted view's teardown (timers etc.)
let renderSeq = 0;    // guards against out-of-order async mounts

// A page opened from the chat keeps a way back to it on top, until the seller goes back or
// chooses another section in the menu.
const CHAT = /^\/chat(?:\/\d+)?$/;
let shownPath = "";
let chatPath = "";

function drawWayBack(path) {
  if (!path || CHAT.test(path)) chatPath = "";
  else if (CHAT.test(shownPath)) chatPath = shownPath;
  shownPath = path;
  let bar = $("backToChat");
  if (bar) bar.remove();
  if (!chatPath) return;
  bar = Object.assign(document.createElement("div"), { id: "backToChat", className: "back-to-chat" });
  bar.innerHTML = `<a href="${esc(chatPath)}" data-nav>← 回到聊天</a>`;
  $("view").before(bar);
}

export function navigate(path, { replace = false } = {}) {
  if (CHAT.test(location.pathname)) shownPath = location.pathname;   // a new chat got its number here
  if (location.pathname !== path) {
    history[replace ? "replaceState" : "pushState"]({}, "", path);
  }
  closeNavSheet();
  render();
}

// The topbar 返回 button: go back through in-app history; on a direct load with no
// history, fall back to a sensible parent (/x/y → /x; an agents sub-path → the hub).
function goBack() {
  if (history.length > 1) { history.back(); return; }
  const p = location.pathname;
  const m = p.match(/^(\/[^/]+)\/[^/]+$/);
  navigate(m ? m[1] : (AGENTS_PATHS.includes(p) ? "/workflow" : "/"));
}

async function render() {
  const seq = ++renderSeq;
  const el = $("view");
  if (typeof cleanup === "function") { try { cleanup(); } catch (e) { /* view teardown */ } }
  cleanup = null;

  let path = location.pathname;
  if (path === "/company-brain") { // legacy deep link → the new 企业大脑 path
    history.replaceState({}, "", "/brain");
    path = "/brain";
  }
  // Legacy 对账/应收 deep links → the consolidated 跨境财务 sub-tabs (preserve old
  // URLs; replaceState so the redirect doesn't pollute back-history).
  const cb = path.match(/^\/(recon|ar)(\/\d+)?$/);
  if (cb) {
    path = `/cross-border/${cb[1]}${cb[2] || ""}`;
    history.replaceState({}, "", path);
  }
  if (path === "/login") path = "/"; // the landing renders; boot opens the modal

  let matched = null;
  let params = {};
  for (const r of ROUTES) {
    const m = path.match(r.pattern);
    if (m) { matched = r; params = r.params ? r.params(m) : {}; break; }
  }

  // The marketing landing renders its own nav + footer — hide the shared app
  // chrome on chromeless routes (CSS: body.landing-mode .topbar/.footer { none }).
  document.body.classList.toggle("landing-mode", !!(matched && matched.chromeless));
  renderNav();
  drawWayBack(matched && !matched.chromeless ? path : "");
  // Show 返回 on every page except the home landing (where there's nowhere back to).
  const backBtn = $("backBtn");
  if (backBtn) backBtn.hidden = (path === "/");
  window.scrollTo(0, 0);

  if (!matched) {
    el.innerHTML = `<div class="page page-narrow">
      <div class="empty" style="margin-top:40px;">
        <div class="empty-icon">🧭</div>
        <div class="empty-title">页面不存在</div>
        <p class="empty-lead">这个地址没有对应的页面。</p>
        <button type="button" class="run-btn" id="nfHome">回到首页</button>
      </div>
    </div>`;
    el.querySelector("#nfHome").addEventListener("click", () => navigate("/"));
    return;
  }

  if (matched.auth && !state.account) {
    // Logged-out hit on an Agents (report-product) route: show the section's sign-in
    // intro. A deep feature route also pops the login modal (they meant to use it);
    // the /agents section landing lets them read first.
    mountAgentsGate(el);
    if (path !== "/agents") auth.openLoginModal();
    return;
  }

  const mod = matched.view();
  const ret = await mod.mount(el, { params, navigate });
  if (seq === renderSeq) cleanup = (typeof ret === "function") ? ret : null;
}

// Logged-out intro for the 工作流 section: a short description + sign-in.
function mountAgentsGate(el) {
  el.innerHTML = `<div class="page page-narrow">
    <div class="agents-gate">
      <div class="empty-icon">🤖</div>
      <h1>AI 经营分析团队</h1>
      <p class="empty-lead">一支 AI 团队替你把杂乱的 Excel 变成每周一早上自动送达的、每个数字可溯源的经营周报。
        登录后即可生成报告、导入历史数据、设置定时送达。</p>
      <div class="agents-gate-actions">
        ${auth.signupOpen() ? `<button type="button" class="run-btn" id="agentsSignup">${esc(auth.signupLabel())}</button>` : ""}
        <button type="button" class="${auth.signupOpen() ? "btn-ghost" : "run-btn"}" id="agentsLogin">登录</button>
      </div>
      <p class="muted" style="margin-top:18px">登录后也可以使用 <a href="/fusion" data-nav>Fusion 多模型对话</a>。</p>
    </div>
  </div>`;
  const s = $("agentsSignup"); if (s) s.addEventListener("click", () => auth.openSignupModal());
  const l = $("agentsLogin"); if (l) l.addEventListener("click", () => auth.openLoginModal());
}

// ---------------------------------------------------------------------------
// Shell: brand, nav (top + mobile sheet), account widget, footer
// ---------------------------------------------------------------------------
function productName() { return (state.meta && state.meta.product_name) || "Tangent AI"; }

function applyMeta() {
  const name = productName();
  const tagline = (state.meta && state.meta.product_tagline) || "";
  document.title = tagline ? `${name} · ${tagline}` : name;
  $("brandName").textContent = name;
  $("brandMark").textContent = name.charAt(0) || "报";
}

function navLinkHTML(item, current) {
  const active = item.path === "/" ? current === "/" : current.startsWith(item.path);
  return `<a class="nav-link ${active ? "active" : ""}" href="${esc(item.path)}" data-nav>${esc(item.label)}</a>`;
}

function renderNav() {
  const nav = $("mainNav");
  const current = location.pathname;
  // Fusion (the chat front door) is at /fusion — always shown. 工作流 is a dropdown
  // holding the single consolidated workflow page when logged in, a single link
  // (→ the sign-in gate) out. The brand mark (→ /) returns to the marketing landing.
  let html = navLinkHTML({ path: "/fusion", label: "Fusion" }, current);
  if (state.account) {
    html += navLinkHTML({ path: "/chat", label: "聊天" }, current);
    html += navLinkHTML({ path: "/today", label: "今日" }, current);
    const open = AGENTS_PATHS.some((p) => (p === "/agents" ? current === "/agents" : current.startsWith(p)));
    // 工作流 is a plain link to the hub page; the two sub-pages live on the hub.
    html += `<a class="nav-link ${open ? "active" : ""}" href="/workflow" data-nav>工作流</a>`;
    html += navLinkHTML({ path: "/acquisition", label: "获客" }, current);
    html += navLinkHTML({ path: "/studio", label: "商品素材" }, current);
  } else {
    html += navLinkHTML({ path: "/agents", label: "工作流" }, current);
  }
  nav.innerHTML = html;
  // Always available — the top nav (Fusion + Agents) is hidden by CSS at mobile
  // widths, so the hamburger must work even logged out (CSS hides it on desktop).
  $("navToggle").hidden = false;
  renderNavSheet();
}

function renderNavSheet() {
  const sheet = $("navSheet");
  const current = location.pathname;
  let html = navLinkHTML({ path: "/fusion", label: "Fusion" }, current);
  if (state.account) {
    html += navLinkHTML({ path: "/chat", label: "聊天" }, current);
    html += navLinkHTML({ path: "/today", label: "今日" }, current);
    html += navLinkHTML({ path: "/workflow", label: "工作流" }, current);
    html += navLinkHTML({ path: "/acquisition", label: "获客" }, current);
    html += navLinkHTML({ path: "/studio", label: "商品素材" }, current);
  } else {
    html += navLinkHTML({ path: "/agents", label: "工作流" }, current);
  }
  if (state.account) {
    html += `<div class="nav-sheet-group">账号</div>`
      + navLinkHTML({ path: "/model-keys", label: "模型密钥" }, current);
  }
  html += `<div class="nav-sheet-group">帮助</div>
    <a class="nav-link" href="/help">帮助中心</a>
    <a class="nav-link" href="/changelog">更新日志${state.changelogHasNew ? '<span class="menu-badge">新功能</span>' : ""}</a>
    ${issuesLinkHTML("nav-link")}`;
  sheet.innerHTML = html;
}

function openNavSheet() {
  $("navSheetBackdrop").hidden = false;
  requestAnimationFrame(() => {
    $("navSheetBackdrop").classList.add("show");
    $("navSheet").classList.add("open");
  });
  $("navSheet").setAttribute("aria-hidden", "false");
  $("navToggle").setAttribute("aria-expanded", "true");
}

function closeNavSheet() {
  const backdrop = $("navSheetBackdrop");
  const sheet = $("navSheet");
  sheet.classList.remove("open");
  backdrop.classList.remove("show");
  sheet.setAttribute("aria-hidden", "true");
  $("navToggle").setAttribute("aria-expanded", "false");
  setTimeout(() => { if (!sheet.classList.contains("open")) backdrop.hidden = true; }, 220);
}

function renderFooter() {
  const byline = (state.meta && state.meta.product_byline)
    || `由 ${productName()} AI 团队生成 · 每个数字可溯源`;
  const issues = issuesLinkHTML("");
  $("footer").innerHTML = `
    <div class="footer-brandline">${esc(byline)}</div>
    <div>
      <a href="/help">帮助中心</a>·
      <a href="/changelog">更新日志${state.changelogHasNew ? '<span class="menu-badge">新功能</span>' : ""}</a>${issues ? "·" + issues : ""}
    </div>`;
}

// 问题反馈 → the project's issue tracker (META.issues_url; "" before META loads).
function issuesLinkHTML(cls) {
  const url = state.meta && state.meta.issues_url;
  if (!url) return "";
  return `<a${cls ? ` class="${cls}"` : ""} href="${esc(url)}" target="_blank" rel="noopener">问题反馈</a>`;
}

function renderShell() {
  applyMeta();
  renderNav();
  auth.renderAccountWidget();
  renderFooter();
}

// ---------------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------------
async function boot() {
  await Promise.all([loadMeta(), loadMe(), loadChangelogState()]);

  auth.init({
    onLogin() {
      // A fresh login from the public surfaces (marketing landing / the /login
      // entry) takes the member into the product; a re-auth (session expired on a
      // protected page) re-renders in place so they keep their spot.
      const fromPublic = location.pathname === "/" || location.pathname === "/login";
      if (fromPublic) navigate("/today", { replace: true });
      else render();
      const wantsDemo = new URLSearchParams(location.search).get("onboarding") === "demo";
      if (wantsDemo) onboarding.openOnboarding({ demo: true });
      else onboarding.maybeAutoOpenOnboarding();
    },
    onLogout() {
      onboarding.closeOnboarding();
      navigate("/", { replace: true });
    },
  });
  onboarding.init();
  renderShell();
  $("backBtn").addEventListener("click", goBack);

  // Shell chrome reacts to session / badge changes.
  bus.addEventListener("account", renderShell);
  bus.addEventListener("changelog", () => { renderFooter(); renderNavSheet(); });

  // Mobile nav sheet.
  $("navToggle").addEventListener("click", openNavSheet);
  $("navSheetBackdrop").addEventListener("click", closeNavSheet);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && $("navSheet").classList.contains("open")) closeNavSheet();
  });

  // SPA link navigation (any <a data-nav>).
  document.addEventListener("click", (e) => {
    const a = e.target.closest("a[data-nav]");
    if (!a) return;
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    if (a.classList.contains("nav-link")) shownPath = chatPath = "";
    navigate(a.getAttribute("href"));
  });
  window.addEventListener("popstate", render);

  await render();

  // Honour the URL the page was opened at (ported from the old routeFromPath).
  const params = new URLSearchParams(location.search);
  const wantsDemo = params.get("onboarding") === "demo";
  if (location.pathname === "/login" && !state.account) {
    auth.openLoginModal();
  } else if (wantsDemo) {
    if (state.account) onboarding.openOnboarding({ demo: true });
    else auth.openLoginModal();
  } else if (state.account) {
    onboarding.maybeAutoOpenOnboarding(); // first login → the wizard, until done/dismissed
  }
}

boot();
