// ===========================================================================
// auth.js — 登录 / 注册 / 重置密码 modals, the account button and the links on the account sheet.
//
// Sign-up follows the server's policy (/api/meta → signup.mode): the first
// account becomes the site owner; after that sellers join with a link from the
// owner (join.js), and only emails in SIGNUP_ALLOWED_EMAILS may register here.
// With no such list the sign-up buttons are hidden. A forgotten password: a link
// by email when the server can send mail (/api/meta → password_by_email), an SMS
// code when it turned SMS on (PHONE_VERIFICATION=1); with neither, the reset
// modal says to ask the owner for a link.
// ===========================================================================
import * as api from "../api.js";
import { needsHttps, NEEDS_HTTPS } from "../errors.js";
import { state, setAccount, loadChangelogState, loadMeta, bus } from "../state.js";
import { esc } from "../components.js";
import { NOT_TICKED, termsBox, ticked } from "../terms.js";
import { NOTICE, NOTICE_MORE } from "../usage.js";

const $ = (id) => document.getElementById(id);

// main.js hands us callbacks so auth changes re-render the shell and kick off
// the post-login flows (onboarding auto-open, /login redirect …).
let onLogin = () => {};
let onLogout = () => {};

export function init(hooks = {}) {
  onLogin = hooks.onLogin || onLogin;
  onLogout = hooks.onLogout || onLogout;
  const root = $("modalRoot");
  root.innerHTML = loginModalHTML() + resetModalHTML() + signupModalHTML();
  wireLoginModal();
  wireResetModal();
  wireSignupModal();
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!$("signupModal").hidden) return closeSignupModal();
    if (!$("resetModal").hidden) return closeResetModal();
    if (!$("loginModal").hidden) return closeLoginModal();
  });
  // Error catalogue (Phase 10 B2): any view hitting a 401 asks for the login
  // modal over the bus — the expired session also drops the stale account so
  // the shell chrome flips to logged-out at the same moment.
  bus.addEventListener("auth-required", () => {
    if (state.account) setAccount(null);
    openLoginModal();
  });
}

// ---------------------------------------------------------------------------
// Sign-up policy (from /api/meta)
// ---------------------------------------------------------------------------
// "first_owner" — no accounts yet: the first sign-up becomes the site owner;
// "invite_only" — only emails in SIGNUP_ALLOWED_EMAILS; "closed" — nobody.
export function signupMode() {
  const mode = state.meta && state.meta.signup && state.meta.signup.mode;
  return mode === "first_owner" || mode === "invite_only" ? mode : "closed";
}
export const signupOpen = () => signupMode() !== "closed";
export const signupLabel = () => (signupMode() === "first_owner" ? "创建所有者账户" : "注册");

// For a page that needs an account: on a new install nobody has one yet.
export const openEntryModal = () => (signupMode() === "first_owner" ? openSignupModal() : openLoginModal());

const SIGNUP_COPY = {
  first_owner: {
    title: "创建所有者账户",
    sub: "这是本站的第一个账户，它将成为站点所有者。之后别人要用，需要你在站点管理页面（/owner）给他一个邀请链接。",
  },
  invite_only: {
    title: "注册",
    sub: "本站只接受受邀邮箱注册 — 请使用站点所有者为你添加的邮箱。",
  },
  closed: {
    title: "注册",
    sub: "本站未开放注册。需要账户请向站点所有者要一个邀请链接。",
  },
};

// ---------------------------------------------------------------------------
// Account widget (top-right)
// ---------------------------------------------------------------------------
const FACE = `<span class="round"><svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="7.4" r="3"/><path d="M4.4 16.4a6.2 6.2 0 0 1 11.2 0"/></svg></span>`;

// `help`: the lines of the sheet about help and news, which main.js knows.
export function renderAccountWidget(help = "") {
  const el = $("account");
  if (!el) return;
  if (state.account) {
    const owner = state.usage && state.usage.is_owner;
    el.innerHTML = `<button type="button" class="me" data-sheet aria-haspopup="dialog" aria-label="账户和设置"><b>${esc(state.account.name)}</b>${FACE}</button>`;
    $("mineLinks").innerHTML = `<li><a href="/settings" data-nav>设置</a></li>
      ${owner ? `<li><a href="/owner" data-nav lang="en">Owner page</a></li>` : ""}
      ${help}
      ${(state.meta && state.meta.fusion) || owner ? `<li><a href="/fusion" data-nav>Fusion 多模型对话</a></li>` : ""}
      <li><button type="button" data-logout>退出登录</button></li>`;
    $("mineLinks").querySelector("[data-logout]").addEventListener("click", doLogout);
  } else {
    $("mineLinks").innerHTML = "";
    el.innerHTML = `
      <button type="button" class="quiet s" id="acctLogin">登录</button>
      ${signupOpen() ? `<button type="button" class="go s" id="acctSignup">${esc(signupLabel())}</button>` : ""}`;
    $("acctLogin").addEventListener("click", openLoginModal);
    const su = $("acctSignup");
    if (su) su.addEventListener("click", openSignupModal);
  }
}

export async function doLogout() {
  try { await api.logout(); } catch (e) { /* drop local state regardless */ }
  setAccount(null);
  onLogout();
}

// ---------------------------------------------------------------------------
// Shared modal helpers
// ---------------------------------------------------------------------------
function openModal(id, focusId) {
  const m = $(id);
  if (!m) return;
  m.hidden = false;
  m.setAttribute("aria-hidden", "false");
  if (focusId) setTimeout(() => { const f = $(focusId); if (f) f.focus(); }, 60);
}

function closeModal(id) {
  const m = $(id);
  if (!m) return;
  m.hidden = true;
  m.setAttribute("aria-hidden", "true");
}

function showEl(id, msg) { const el = $(id); if (el) { el.textContent = msg; el.hidden = false; } }
function hideEl(id) { const el = $(id); if (el) { el.hidden = true; el.textContent = ""; } }

// Whether the server turned on phone + SMS verification (/api/meta; off by default).
const phoneVerifyOn = () => !!(state.meta && state.meta.phone_verification);
// Whether the server sends a link for a new password by email.
export const passwordByEmail = () => !!(state.meta && state.meta.password_by_email);

// Request an SMS code + run the 60s cooldown (server also rate-caps sends).
async function requestSmsCode({ phone, email, purpose, btn, statusEl }) {
  const setStatus = (msg, ok) => {
    if (!statusEl) return;
    statusEl.textContent = msg || "";
    statusEl.hidden = !msg;
    statusEl.style.color = ok ? "var(--green)" : "var(--red)";
  };
  phone = (phone || "").trim();
  email = (email || "").trim();
  if (!phone && !(purpose === "reset" && email)) { setStatus("请输入手机号。", false); return; }
  if (btn) { btn.disabled = true; btn.textContent = "发送中…"; }
  try {
    await api.sendCode({ phone, email, purpose });
    setStatus("验证码已发送，请查收短信（5 分钟内有效）。", true);
    startSendCooldown(btn, 60);
  } catch (e) {
    setStatus(e.message, false);
    if (btn) { btn.disabled = false; btn.textContent = "发送验证码"; }
  }
}

function startSendCooldown(btn, secs) {
  if (!btn) return;
  let left = secs;
  btn.disabled = true;
  btn.textContent = `${left}s`;
  const tick = setInterval(() => {
    left -= 1;
    if (left <= 0) {
      clearInterval(tick);
      btn.disabled = false;
      btn.textContent = "发送验证码";
    } else {
      btn.textContent = `${left}s`;
    }
  }, 1000);
}

// ---------------------------------------------------------------------------
// 登录
// ---------------------------------------------------------------------------
function loginModalHTML() {
  return `
  <div id="loginModal" class="modal" aria-hidden="true" hidden>
    <div class="modal-backdrop" id="loginBackdrop"></div>
    <div class="modal-card" role="dialog" aria-modal="true" aria-label="登录">
      <div class="modal-head">
        <h2>登录</h2>
        <button id="loginClose" class="modal-close" aria-label="关闭">&times;</button>
      </div>
      <form id="loginForm" autocomplete="on">
        <label class="field-label" for="loginEmail">邮箱</label>
        <input class="modal-input" type="email" id="loginEmail" placeholder="you@company.com" autocomplete="email" />
        <label class="field-label" for="loginPassword">密码</label>
        <input class="modal-input" type="password" id="loginPassword" placeholder="请输入密码" autocomplete="current-password" />
        <p id="loginError" class="form-error" hidden></p>
        <button type="submit" class="run-btn" id="loginSubmit">登录</button>
      </form>
      <p class="modal-foot"><button type="button" class="link-btn" id="loginToReset">忘记密码？</button></p>
      <p class="modal-foot" id="loginSignupFoot"></p>
    </div>
  </div>`;
}

function wireLoginModal() {
  $("loginClose").addEventListener("click", closeLoginModal);
  $("loginBackdrop").addEventListener("click", closeLoginModal);
  $("loginForm").addEventListener("submit", (e) => {
    e.preventDefault();
    doLogin($("loginEmail").value, $("loginPassword").value);
  });
  $("loginToReset").addEventListener("click", () => {
    const email = ($("loginEmail").value || "").trim();
    closeLoginModal();
    openResetModal(email);
  });
}

export function openLoginModal() {
  hideEl("loginError");
  const form = $("loginForm");
  if (form) form.reset();
  // The sign-up line follows the current policy (it changes once the owner exists).
  const foot = $("loginSignupFoot");
  if (foot) {
    foot.innerHTML = signupOpen()
      ? `还没有账户？<button type="button" class="link-btn" id="loginToSignup">${esc(signupLabel())}</button>`
      : "需要账户？请向站点所有者要一个邀请链接。";
    const go = $("loginToSignup");
    if (go) go.addEventListener("click", () => { closeLoginModal(); openSignupModal(); });
  }
  openModal("loginModal", "loginEmail");
  if (needsHttps()) showEl("loginError", NEEDS_HTTPS);
}

export function closeLoginModal() { closeModal("loginModal"); }

async function doLogin(email, password) {
  email = (email || "").trim();
  hideEl("loginError");
  if (!email || !password) { showEl("loginError", "请输入邮箱和密码。"); return; }
  const btn = $("loginSubmit");
  btn.disabled = true; btn.textContent = "登录中…";
  try {
    const data = await api.login(email, password);
    setAccount(data.customer);
    closeLoginModal();
    loadChangelogState(); // the 新功能 badge is per-account
    onLogin();
  } catch (e) {
    showEl("loginError", e.message || "邮箱或密码不正确。");
  } finally {
    btn.disabled = false; btn.textContent = "登录";
  }
}

// ---------------------------------------------------------------------------
// 注册 — the first account becomes the owner; later only invited emails.
// ---------------------------------------------------------------------------
function signupModalHTML() {
  return `
  <div id="signupModal" class="modal" aria-hidden="true" hidden>
    <div class="modal-backdrop" id="signupBackdrop"></div>
    <div class="modal-card wide" role="dialog" aria-modal="true" aria-labelledby="signupTitle">
      <div class="modal-head">
        <h2 id="signupTitle">注册</h2>
        <button id="signupClose" class="modal-close" aria-label="关闭">&times;</button>
      </div>
      <p class="modal-sub" id="signupSub"></p>
      <form id="signupForm" autocomplete="on">
        <div class="modal-grid">
          <div>
            <label class="field-label" for="suName">姓名</label>
            <input class="modal-input" type="text" id="suName" placeholder="王老板" autocomplete="name" />
          </div>
          <div>
            <label class="field-label" for="suCompany">公司 <span class="field-optional">（选填）</span></label>
            <input class="modal-input" type="text" id="suCompany" placeholder="星河跨境贸易" autocomplete="organization" />
          </div>
          <div>
            <label class="field-label" for="suEmail">邮箱</label>
            <input class="modal-input" type="email" id="suEmail" placeholder="you@company.com" autocomplete="email" />
          </div>
          <div>
            <label class="field-label" for="suPassword">密码 <span class="field-optional">（至少 8 位）</span></label>
            <input class="modal-input" type="password" id="suPassword" placeholder="设置密码" autocomplete="new-password" />
          </div>
        </div>
        <div id="suPhoneBlock"></div>
        <p class="modal-hint" id="suNotice" hidden></p>
        <div id="suTermsBlock"></div>
        <p id="signupError" class="form-error" hidden></p>
        <button type="submit" class="run-btn" id="signupSubmit">创建账户</button>
      </form>
      <p class="modal-foot">已有账户？<button type="button" class="link-btn" id="signupToLogin">直接登录</button></p>
    </div>
  </div>`;
}

// 使用记录: the version of the notice this install shows, or null when it records nothing.
const usageNotice = () => (state.meta && state.meta.usage && state.meta.usage.notice) || null;

function phoneBlockHTML() {
  if (!phoneVerifyOn()) return "";
  return `
    <label class="field-label" for="suPhone">手机号</label>
    <input class="modal-input" type="tel" id="suPhone" placeholder="13800000000" autocomplete="tel" />
    <label class="field-label" for="suCode">短信验证码</label>
    <div class="code-row">
      <input class="modal-input code-input" type="text" id="suCode" inputmode="numeric" maxlength="6" placeholder="6 位验证码" autocomplete="one-time-code" />
      <button type="button" class="code-btn" id="suSendCode">发送验证码</button>
    </div>
    <p id="suCodeMsg" class="modal-hint" hidden></p>`;
}

function wireSignupModal() {
  $("signupClose").addEventListener("click", closeSignupModal);
  $("signupBackdrop").addEventListener("click", closeSignupModal);
  $("signupToLogin").addEventListener("click", () => { closeSignupModal(); openLoginModal(); });
  $("signupForm").addEventListener("submit", (e) => { e.preventDefault(); doSignup(); });
}

export function openSignupModal() {
  hideEl("signupError");
  const form = $("signupForm");
  if (form) form.reset();
  const mode = signupMode();
  $("signupTitle").textContent = SIGNUP_COPY[mode].title;
  $("signupSub").textContent = SIGNUP_COPY[mode].sub;
  if (form) form.hidden = mode === "closed";
  $("suNotice").hidden = !usageNotice();
  $("suNotice").innerHTML = `${NOTICE} 注册后可以随时在「设置」里关闭、下载或删除。${NOTICE_MORE}`;
  // 使用条款, when sellers of this site have to accept them. Never for the owner, whose terms they are.
  $("suTermsBlock").innerHTML = mode === "first_owner" ? "" : termsBox("suTerms");
  // The phone block depends on META (loaded by now); render it fresh each open.
  $("suPhoneBlock").innerHTML = phoneBlockHTML();
  const send = $("suSendCode");
  if (send) send.addEventListener("click", () => {
    requestSmsCode({
      phone: ($("suPhone") || {}).value,
      purpose: "signup",
      btn: send,
      statusEl: $("suCodeMsg"),
    });
  });
  openModal("signupModal", "suName");
}

export function closeSignupModal() { closeModal("signupModal"); }

async function doSignup() {
  const name = ($("suName").value || "").trim();
  const company = ($("suCompany").value || "").trim();
  const email = ($("suEmail").value || "").trim();
  const password = $("suPassword").value || "";
  const phone = (($("suPhone") || {}).value || "").trim();
  const code = (($("suCode") || {}).value || "").trim();
  hideEl("signupError");
  if (!name) return showEl("signupError", "请填写姓名。");
  if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) return showEl("signupError", "请输入有效的邮箱地址。");
  if (password.length < 8) return showEl("signupError", "密码至少 8 位。");
  if (phoneVerifyOn()) {
    if (!phone) return showEl("signupError", "请输入手机号。");
    if (!code) return showEl("signupError", "请输入收到的短信验证码。");
  }
  const terms = ticked("suTerms");
  if (terms === "") return showEl("signupError", NOT_TICKED);
  const btn = $("signupSubmit");
  btn.disabled = true; btn.textContent = "创建中…";
  try {
    // The server sets the session cookie and returns the new account.
    // `notice`: the version of the notice that was on the screen. Without it nothing is recorded.
    const data = await api.signup({ name, company, email, password, phone, code,
      notice: $("suNotice").hidden ? null : usageNotice(), terms });
    await loadMeta();   // the sign-up mode changes once the owner exists
    setAccount(data.customer);
    closeSignupModal();
    loadChangelogState();
    onLogin({ justSignedUp: true });
  } catch (e) {
    showEl("signupError", e.message || "注册失败，请稍后再试。");
    // signup_closed: the policy changed under us — refresh it for the next screen.
    if (e.data && e.data.code === "signup_closed") loadMeta();
  } finally {
    btn.disabled = false; btn.textContent = "创建账户";
  }
}

// ---------------------------------------------------------------------------
// 重置密码 — a link by email, an SMS code, or both, as the server allows; otherwise
// a link from the owner of the site. Every link opens join.js. The owner can always
// reset their own password on the server.
// ---------------------------------------------------------------------------
function resetModalHTML() {
  return `
  <div id="resetModal" class="modal" aria-hidden="true" hidden>
    <div class="modal-backdrop" id="resetBackdrop"></div>
    <div class="modal-card" role="dialog" aria-modal="true" aria-label="重置密码">
      <div class="modal-head">
        <h2>重置密码</h2>
        <button id="resetClose" class="modal-close" aria-label="关闭">&times;</button>
      </div>
      <form id="mailForm" hidden>
        <p class="modal-sub">填写账户的邮箱，会收到一封邮件，里面有设置新密码的链接。</p>
        <label class="field-label" for="mailEmail">邮箱</label>
        <input class="modal-input" type="email" id="mailEmail" placeholder="you@company.com" autocomplete="email" />
        <p id="mailError" class="form-error" role="alert" hidden></p>
        <button type="submit" class="run-btn" id="mailSubmit">发送邮件</button>
      </form>
      <p id="mailDone" class="modal-sub" role="status" tabindex="-1" hidden></p>
      <p class="modal-hint" id="resetOr" hidden>也可以用短信验证码重置：</p>
      <div id="resetHint" hidden>
        <p class="modal-sub" id="resetAsk">请联系站点所有者，要一个重置密码的链接。打开链接就能设置新密码；链接只能用一次，请收到后尽快使用。</p>
        <details class="td-group"><summary>我就是站点所有者</summary>
          <p class="modal-hint">在服务器的项目目录运行下面这一行，按提示输入两次新密码（至少 8 位）。重置后，这个账户在所有浏览器上都会退出登录。</p>
          <pre class="modal-code"><code>python scripts/reset_password.py 你的邮箱</code></pre></details>
      </div>
      <form id="resetForm" autocomplete="off">
        <label class="field-label" for="resetPhone">手机号</label>
        <input class="modal-input" type="tel" id="resetPhone" placeholder="13800000000" autocomplete="tel" />
        <p class="modal-hint">填手机号，或在下方填账户邮箱 — 验证码将发送至账户绑定的手机。</p>
        <label class="field-label" for="resetEmail">邮箱 <span class="field-optional">（可选）</span></label>
        <input class="modal-input" type="email" id="resetEmail" placeholder="you@company.com" autocomplete="email" />
        <label class="field-label" for="resetCode">短信验证码</label>
        <div class="code-row">
          <input class="modal-input code-input" type="text" id="resetCode" inputmode="numeric" maxlength="6" placeholder="6 位验证码" autocomplete="one-time-code" />
          <button type="button" class="code-btn" id="resetSendCode">发送验证码</button>
        </div>
        <label class="field-label" for="resetPassword">新密码</label>
        <input class="modal-input" type="password" id="resetPassword" placeholder="至少 8 位" autocomplete="new-password" />
        <p id="resetMsg" class="form-ok" hidden></p>
        <p id="resetError" class="form-error" hidden></p>
        <button type="submit" class="run-btn" id="resetSubmit">重置密码</button>
      </form>
      <p class="modal-foot">想起来了？<button type="button" class="link-btn" id="resetToLogin">返回登录</button></p>
    </div>
  </div>`;
}

function wireResetModal() {
  $("resetClose").addEventListener("click", closeResetModal);
  $("resetBackdrop").addEventListener("click", closeResetModal);
  $("resetToLogin").addEventListener("click", () => { closeResetModal(); openLoginModal(); });
  $("resetSendCode").addEventListener("click", () => {
    hideEl("resetError");
    requestSmsCode({
      phone: ($("resetPhone") || {}).value,
      email: ($("resetEmail") || {}).value,
      purpose: "reset",
      btn: $("resetSendCode"),
      statusEl: $("resetMsg"),
    });
  });
  $("resetForm").addEventListener("submit", (e) => { e.preventDefault(); doResetPassword(); });
  $("mailForm").addEventListener("submit", (e) => { e.preventDefault(); askForMail(); });
}

export function openResetModal(prefillEmail) {
  const form = $("resetForm");
  if (form) form.reset();
  $("mailForm").reset();
  ["resetError", "resetMsg", "mailError", "mailDone"].forEach(hideEl);
  const [mail, sms] = [passwordByEmail(), phoneVerifyOn()];
  $("mailForm").hidden = !mail;
  $("resetOr").hidden = !(mail && sms);
  $("resetHint").hidden = sms;
  $("resetAsk").hidden = mail;
  if (form) form.hidden = !sms;
  if (prefillEmail) $("mailEmail").value = $("resetEmail").value = prefillEmail;
  openModal("resetModal", mail ? "mailEmail" : sms ? "resetPhone" : "resetClose");
}

export function closeResetModal() { closeModal("resetModal"); }

// The server answers the same whether or not the address has an account, and so does this.
async function askForMail() {
  const email = ($("mailEmail").value || "").trim();
  hideEl("mailError");
  if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) return showEl("mailError", "请输入有效的邮箱地址。");
  const btn = $("mailSubmit");
  btn.disabled = true; btn.textContent = "发送中…";
  try {
    await api.forgotPassword(email);
    $("mailForm").hidden = true;
    showEl("mailDone", `如果 ${email} 在这里有账户，几分钟内会收到一封邮件。请尽快打开里面的链接，它很快会失效。没有收到的话，请看看垃圾邮件，或者向站点所有者要一个重置链接。`);
    $("mailDone").focus();
  } catch (e) {
    showEl("mailError", e.status ? e.message : "网络似乎断开了，请再试一次。");
  } finally {
    btn.disabled = false; btn.textContent = "发送邮件";
  }
}

async function doResetPassword() {
  const phone = ($("resetPhone").value || "").trim();
  const email = ($("resetEmail").value || "").trim();
  const code = ($("resetCode").value || "").trim();
  const newPassword = $("resetPassword").value || "";
  hideEl("resetError");
  if (!phone && !email) return showEl("resetError", "请填写手机号或账户邮箱。");
  if (!code) return showEl("resetError", "请输入验证码。");
  if (newPassword.length < 8) return showEl("resetError", "新密码至少 8 位。");
  const btn = $("resetSubmit");
  btn.disabled = true; btn.textContent = "重置中…";
  try {
    await api.resetPassword({ phone, email, code, new_password: newPassword });
    hideEl("resetMsg");
    showEl("resetMsg", "密码已重置，请用新密码登录。");
    setTimeout(() => { closeResetModal(); openLoginModal(); }, 1200);
  } catch (e) {
    showEl("resetError", e.message || "重置失败，请确认信息后重试。");
  } finally {
    btn.disabled = false; btn.textContent = "重置密码";
  }
}
