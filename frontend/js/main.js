// ===========================================================================
// main.js — boot, path router (History API) and shell wiring (plan §5).
//
// IA: a signed-in seller starts at 聊天 (/chat), one box to ask about the shop. There is no menu
// of pages: a report links to the page behind it, 全部页面 beside the chat lists them all
// (chat.yaml), and every page but the chat has a way back to it on top. 设置 (/settings) is in the
// account area. The pages: 今日 (/today), 获客 (/acquisition), 商品素材 (/studio), 跨境财务
// (/cross-border), 市场情报 (/markets), the report workflow (ONE page, "数据分析+报告生成",
// views/workflow.js) and Fusion (/fusion). Logged-out visitors see the landing page.
// ===========================================================================
import { state, bus, loadMeta, loadMe, loadChangelogState } from "./state.js";
import "./usage.js";                    // 使用记录: the notice on top, and which page was opened
import "./support.js";                  // 给站点所有者留言: the form behind 问题反馈, and answers
import "./terms.js";                    // 使用条款: asks an account that has not accepted them
import "./storage.js";                  // 存储空间: the bar when it is nearly full
import "./work.js";                     // 排队的工作: the line while something waits its turn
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
import * as settings from "./views/settings.js";
import * as chat from "./views/chat.js";
import * as owner from "./views/owner.js";
import * as join from "./views/join.js";

const $ = (id) => document.getElementById(id);

// ---------------------------------------------------------------------------
// Navigation model
// ---------------------------------------------------------------------------
// Where a signed-in seller starts. "/" is the landing page of everyone else.
const HOME = "/chat";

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
  // 设置 — the seller's API keys, the watched folder and the morning email; from the account area.
  { pattern: /^\/(?:settings|model-keys)$/, view: () => settings, auth: true, params: () => ({}) },
  // How the accounts use the app: in English, for the owner alone; from the chat's 全部页面.
  { pattern: /^\/owner$/, view: () => owner, auth: true, params: () => ({}) },
  // The old 工作流 hub: the work surfaces (reports, finance, markets) as cards.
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

// Every page but the chat has a way back on top, to the chat the seller came from.
const CHAT = /^\/chat(?:\/\d+)?$/;
let chatPath = HOME;

function drawWayBack(show) {
  let bar = $("backToChat");
  if (bar) bar.remove();
  if (!show) return;
  bar = Object.assign(document.createElement("div"), { id: "backToChat", className: "back-to-chat" });
  bar.innerHTML = `<a href="${esc(chatPath)}" data-nav>${location.pathname === "/owner" ? "← Back to the chat" : "← 回到聊天"}</a>`;
  $("view").before(bar);
}

export function navigate(path, { replace = false } = {}) {
  if (CHAT.test(location.pathname)) chatPath = location.pathname;   // a new chat got its number here
  if (location.pathname !== path) {
    history[replace ? "replaceState" : "pushState"]({}, "", path);
  }
  closeNavSheet();
  render();
}

// The topbar 返回 button: go back through in-app history; on a direct load with no
// history, fall back to a sensible parent (/x/y → /x, else home).
function goBack() {
  if (history.length > 1) { history.back(); return; }
  const p = location.pathname;
  const m = p.match(/^(\/[^/]+)\/[^/]+$/);
  navigate(m ? m[1] : "/");
}

async function render() {
  const seq = ++renderSeq;
  if (typeof cleanup === "function") { try { cleanup(); } catch (e) { /* view teardown */ } }
  cleanup = null;
  // Every page gets an element of its own. One that was left takes its click handlers with it, and
  // one that was left before it had loaded draws itself where nobody sees it.
  const el = document.createElement("div");
  $("view").replaceChildren(el);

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
  // A one-time link of the owner (/login#invite=…): its secret leaves the address at once.
  const link = path === "/login" && (location.hash || "").match(/^#(invite|reset)=(.*)$/);
  if (link) history.replaceState({}, "", "/");
  else if (path === "/login") path = "/"; // the landing renders; boot opens the modal
  if (path === "/" && state.account) { // the landing page is for visitors
    path = HOME;
    history.replaceState({}, "", path);
  }

  let matched = link ? { view: () => join } : null;
  let params = link ? { kind: link[1], token: link[2] } : {};
  if (!link) for (const r of ROUTES) {
    const m = path.match(r.pattern);
    if (m) { matched = r; params = r.params ? r.params(m) : {}; break; }
  }

  // The marketing landing renders its own nav + footer — hide the shared app
  // chrome on chromeless routes (CSS: body.landing-mode .topbar/.footer { none }).
  document.body.classList.toggle("landing-mode", !!(matched && matched.chromeless));
  renderNav();
  if (CHAT.test(path)) chatPath = path;
  drawWayBack(!!state.account && !CHAT.test(path));
  // Show 返回 on every page except the first one (where there's nowhere back to).
  const backBtn = $("backBtn");
  if (backBtn) backBtn.hidden = (path === "/" || path === HOME || !!link);
  window.scrollTo(0, 0);

  if (!matched) {
    el.innerHTML = `<div class="page page-narrow">
      <div class="empty" style="margin-top:40px;">
        <div class="empty-icon" aria-hidden="true"></div>
        <div class="empty-title">页面不存在</div>
        <p class="empty-lead">这个地址没有对应的页面。</p>
        <button type="button" class="run-btn" id="nfHome">回到首页</button>
      </div>
    </div>`;
    el.querySelector("#nfHome").addEventListener("click", () => navigate("/"));
    return;
  }

  if (matched.auth && !state.account) {
    // Logged-out: a short intro with sign-in. A deep feature route also pops the login modal
    // (they meant to use it); the /agents section landing lets them read first.
    mountGate(el, path === "/agents" ? GATE_REPORTS : GATE_CHAT);
    if (path !== "/agents") auth.openEntryModal();
    return;
  }

  let done;
  try {
    done = await matched.view().mount(el, { params, navigate });
  } catch (e) {
    if (seq === renderSeq) throw e;     // a page that was left may not find its elements any more
  }
  if (typeof done !== "function") return;
  if (seq === renderSeq) cleanup = done; else done();
}

const GATE_CHAT = ["问问你的店铺",
  `一个输入框，管一家店。用一句话问，或者把平台报告拖进来，就会得到一份简短的报告：先做什么、为什么、依据是什么。
        数和判断都由程序算好，不会替你改店铺里的任何东西。`];
const GATE_REPORTS = ["AI 经营分析团队",
  `一支 AI 团队替你把杂乱的 Excel 变成每周一早上自动送达的、每个数字可溯源的经营周报。
        登录后即可生成报告、导入历史数据、设置定时送达。`];

function mountGate(el, [title, lead]) {
  el.innerHTML = `<div class="page page-narrow">
    <div class="agents-gate">
      <div class="empty-icon" aria-hidden="true"></div>
      <h1>${title}</h1>
      <p class="empty-lead">${lead}</p>
      <div class="agents-gate-actions">
        ${auth.signupOpen() ? `<button type="button" class="run-btn" id="agentsSignup">${esc(auth.signupLabel())}</button>` : ""}
        <button type="button" class="${auth.signupOpen() ? "btn-ghost" : "run-btn"}" id="agentsLogin">登录</button>
      </div>
      ${state.meta && state.meta.fusion ? `<p class="muted" style="margin-top:26px">登录后也可以使用 <a href="/fusion" data-nav>Fusion 多模型对话</a>。</p>` : ""}
    </div>
  </div>`;
  const s = $("agentsSignup"); if (s) s.addEventListener("click", () => auth.openSignupModal());
  const l = $("agentsLogin"); if (l) l.addEventListener("click", () => auth.openLoginModal());
}

// ---------------------------------------------------------------------------
// Shell: brand, account widget (a sheet on phones), footer
// ---------------------------------------------------------------------------
function productName() { return (state.meta && state.meta.product_name) || "Tangent AI"; }

function applyMeta() {
  const name = productName();
  const tagline = (state.meta && state.meta.product_tagline) || "";
  document.title = tagline ? `${name} · ${tagline}` : name;
  $("brandName").textContent = name;
  if (name !== "Tangent AI") $("brandMark").textContent = name.charAt(0);   // the drawn mark is Tangent's own
}

// The name leads home. On a phone the account area is in the sheet behind ☰; a visitor needs none.
function renderNav() {
  const here = location.pathname;
  const link = (path, label) => `<a class="nav-link ${here.startsWith(path) ? "active" : ""}" href="${path}" data-nav>${label}</a>`;
  document.querySelector(".brand").setAttribute("href", state.account ? HOME : "/");
  $("navToggle").hidden = !state.account;
  $("navSheet").innerHTML = state.account ? `${link(HOME, "聊天")}${link("/settings", "设置")}
    <div class="nav-sheet-group">帮助</div>
    <a class="nav-link" href="/help">帮助中心</a>
    <a class="nav-link" href="/changelog">更新日志${state.changelogHasNew ? '<span class="menu-badge">新功能</span>' : ""}</a>
    ${issuesLinkHTML("nav-link")}
    <div class="nav-sheet-group">${esc(state.account.email || state.account.name)}</div>
    <button type="button" class="nav-link" data-logout>退出登录</button>` : "";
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
      <a href="/help">帮助中心</a>·${state.meta && state.meta.terms ? `
      <a href="/help/terms">使用条款</a>·` : ""}
      <a href="/changelog">更新日志${state.changelogHasNew ? '<span class="menu-badge">新功能</span>' : ""}</a>${issues ? "·" + issues : ""}
    </div>`;
}

// 问题反馈: a seller writes to the owner of the site (support.js), the owner to the project
// (META.issues_url), and a visitor uses what the owner has set up (META.visitors_help).
function issuesLinkHTML(cls) {
  const attrs = cls ? ` class="${cls}"` : "";
  const owner = state.usage && state.usage.is_owner;
  if (state.account && !owner) return `<a${attrs} href="#messages" data-message>问题反馈</a>`;
  const help = (state.meta && state.meta.visitors_help) || {};
  const url = owner ? state.meta && state.meta.issues_url : help.url;
  if (url) return `<a${attrs} href="${esc(url)}" target="_blank" rel="noopener">问题反馈</a>`;
  return help.contact ? `<span${attrs}>问题反馈：${esc(help.contact)}</span>` : "";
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
  // Read before anything replaces the address.
  const wantsDemo = new URLSearchParams(location.search).get("onboarding") === "demo";
  await Promise.all([loadMeta(), loadMe(), loadChangelogState()]);

  auth.init({
    // The landing page becomes the chat; any other page is drawn again in place, so that a
    // session that ran out costs nobody their spot.
    onLogin() {
      closeNavSheet();
      render();
      if (wantsDemo) onboarding.openOnboarding({ demo: true });
    },
    onLogout() {
      onboarding.closeOnboarding();
      navigate("/", { replace: true });
      chatPath = HOME;                    // the next account has chats of its own
    },
  });
  onboarding.init();
  renderShell();
  $("backBtn").addEventListener("click", goBack);

  // Shell chrome reacts to session / badge changes.
  bus.addEventListener("account", renderShell);
  bus.addEventListener("changelog", () => { renderFooter(); renderNav(); });
  bus.addEventListener("usage", () => { renderFooter(); renderNav(); });   // says who the owner is

  // The sheet on phones.
  $("navSheet").addEventListener("click", (e) => {
    if (e.target.closest("[data-logout]")) { closeNavSheet(); auth.doLogout(); }
  });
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
    navigate(a.getAttribute("href"));
  });
  window.addEventListener("popstate", render);

  await render();

  if (location.pathname === "/login" && !state.account) {
    auth.openEntryModal();
  } else if (wantsDemo) {
    if (state.account) onboarding.openOnboarding({ demo: true });
    else auth.openLoginModal();
  }
}

boot();
