// ===========================================================================
// errors.js — the shared error catalogue (Phase 10 B2). One place decides how
// a failed fetch renders, so every view reacts the same way:
//   401 → re-open the login modal (the session is gone — a raw "请先登录"
//         paragraph strands the user with no way back in);
//   no .status (a bare TypeError — offline, DNS, server unreachable; ApiError
//         only covers parsed HTTP responses) → the reusable 重试 block;
//   anything else → an error card with the server's message + 重试.
// Views call renderErrorState(box, e, onRetry) and pass a loader to re-run. A seller can tell the
// owner of the site about it from the card (tellOwnerHTML); the code of the error goes along.
// ===========================================================================
import { esc } from "./components.js";
import { bus, state } from "./state.js";

export const isAuthError = (e) => !!e && e.status === 401;
// ApiError always carries the HTTP status; a rejected fetch() throws a bare
// TypeError with no .status — that's the network/offline signature.
export const isNetworkError = (e) => !!e && e.status == null;

// auth.js listens for this and opens the login modal (no import cycle:
// errors.js ← views, auth.js ← main.js, both share the state.js bus).
export function requestLogin() {
  bus.dispatchEvent(new Event("auth-required"));
}

// On a server the browser keeps a sign-in only over https. With this address it would be gone at
// the next click, so the pages say what is wrong instead of asking for the password once more.
export const NEEDS_HTTPS = "这个网址以 http 开头，没有加密，所以登录保存不下来。请把网址开头改成 https 再打开；打不开的话，请告诉站点所有者。";
export const needsHttps = () => !!(state.meta && state.meta.https_only) && location.protocol === "http:"
  && !["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);

// ---- HTML blocks (pure builders; renderErrorState wires the buttons) --------
export function networkRetryHTML(retryId = "errRetry") {
  return `<div class="empty err-state" style="border:none;padding:26px 10px;">
      <div class="empty-icon" aria-hidden="true"></div>
      <div class="empty-title">网络似乎断开了</div>
      <p class="empty-lead">数据暂时取不回来，可能是网络波动。检查一下网络，再试一次。</p>
      <button type="button" class="run-btn" id="${esc(retryId)}" style="max-width:240px;">重试</button>
    </div>`;
}

export function loginRequiredHTML() {
  if (needsHttps()) {
    return `<div class="empty err-state" style="border:none;padding:26px 10px;">
      <div class="empty-title">这个网址登录不了</div><p class="empty-lead">${NEEDS_HTTPS}</p></div>`;
  }
  return `<div class="empty err-state" style="border:none;padding:26px 10px;">
      <div class="empty-icon" aria-hidden="true"></div>
      <div class="empty-title">登录已过期</div>
      <p class="empty-lead">为了保护你的经营数据，长时间未操作需要重新登录。</p>
    </div>`;
}

// Opens the form of support.js. Nothing for the owner, who has nobody to tell.
export function tellOwnerHTML(code) {
  if (!state.account || !state.usage || state.usage.is_owner) return "";
  return `<span class="err-tell"><button type="button" class="link-btn" data-message="${esc(code)}">告诉站点所有者</button></span>`;
}

// The same message for whoever can act on it: the owner reads the exact setting, a seller that it
// is the owner's turn, with the way to tell them. Needs loadUsage() first; without it nobody is
// taken for the owner.
export const runsSite = () => !!(state.usage && state.usage.runs_site);
export const ownerOr = (owner, seller, code) => (runsSite() ? owner : `${seller}${tellOwnerHTML(code)}`);

export function errorRetryHTML(message, retryId = "errRetry", code = "") {
  return `<div class="empty err-state" style="border:none;padding:26px 10px;">
      <div class="empty-icon" aria-hidden="true"></div>
      <div class="empty-title">暂时无法加载</div>
      <p class="empty-lead">${esc(message || "出了点小问题，稍等片刻再试一次。")}</p>
      <button type="button" class="run-btn" id="${esc(retryId)}" style="max-width:240px;">重试</button>
      ${code ? tellOwnerHTML(code) : ""}
    </div>`;
}

// ---- the dispatcher -----------------------------------------------------------
// Renders the right block for `e` inside `box` (a card/container element) and
// wires 重试 to `onRetry`. On 401 it also pops the login modal via the bus.
export function renderErrorState(box, e, onRetry) {
  if (!box || !box.isConnected) return;
  if (isAuthError(e)) {
    box.innerHTML = `<div class="card">${loginRequiredHTML()}</div>`;
    requestLogin();
    return;
  }
  const html = isNetworkError(e) ? networkRetryHTML() : errorRetryHTML(e && e.message, "errRetry",
    (e && e.data && e.data.code) || `http_${e && e.status}`);
  box.innerHTML = `<div class="card">${html}</div>`;
  const btn = box.querySelector("#errRetry");
  if (btn && onRetry) btn.addEventListener("click", onRetry);
}
