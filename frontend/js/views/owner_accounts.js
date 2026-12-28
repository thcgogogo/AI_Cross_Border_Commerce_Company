// ===========================================================================
// owner_accounts.js — "Who can sign in" on the owner page (access.py): invite a seller, make a
// link for a new password, block an account, and see what happened to it.
//
// The site sends nothing: the owner copies a link to the seller. A link is shown once, right after
// it was made, because the server keeps only its hash. Every change answers with the whole list.
// ===========================================================================
import * as api from "../api.js";
import { copyFrom } from "../clipboard.js";
import { esc, glide } from "../components.js";
import { isAuthError, requestLogin } from "../errors.js";
import { nowrap, table, time } from "./owner_parts.js";

const COPY = ["Copy", "Copied", "Please copy it by hand"];
const act = (what, id, label, danger) =>
  `<button type="button" class="link-btn${danger ? " acq-del" : ""}" data-do="${what}" data-id="${esc(id)}">${label}</button>`;

function madeHTML(made) {
  if (!made) return "";
  const what = made.kind === "invite" ? `Invitation for ${esc(made.email)}` : `New password for ${esc(made.email)}`;
  return `<div class="owner-made" role="status"><b>${what}</b>
      <div class="owner-link"><input class="field-input" type="text" value="${esc(made.link)}" aria-label="The link" readonly>
        <button type="button" class="run-btn" data-do="copy">${COPY[0]}</button></div>
      <p class="muted">Send this link to the seller yourself, for example by WeChat or email. It works once, until ${esc(time(made.until))}.
        Whoever has the link can use it. You cannot see it again here; if it is lost, make a new one.</p></div>`;
}

const waitingHTML = (rows) => (rows.length ? `<h3 class="acq-h">Open invitations</h3>${table([
  ["Email", (i) => esc(i.email)],
  ["Works until", (i) => (i.expired ? `<span class="pill pill-idle">Too old</span>` : nowrap(time(i.until)))],
  ["", (i) => act("again", i.email, "New link") + act("withdraw", i.id, i.expired ? "Remove" : "Withdraw", true), true],
], rows)}` : "");

const historyHTML = (lines) => `<ul class="td-pick-list owner-history" tabindex="0" aria-label="History">${lines.map((l) =>
  `<li><span class="muted">${esc(time(l.at))}</span> ${esc(l.what)}</li>`).join("")}</ul>`;

const accountsHTML = (rows, open) => `<h3 class="acq-h">Accounts</h3>${table([
  ["Account", (a) => `${esc(a.email)}<div class="muted acq-id">${esc([a.name, a.company].filter(Boolean).join(" · "))}</div>`],
  ["Joined", (a) => nowrap(time(a.joined).split(",")[0])],
  ["Last sign-in", (a) => nowrap(time(a.last_sign_in))],
  ["", (a) => (a.owner ? `<span class="pill pill-idle">You</span>`
    : a.blocked ? `<span class="pill pill-error">Blocked</span>` : `<span class="pill pill-done">Active</span>`)],
  ["", (a) => act("history", a.id, a.id === open.id ? "Close history" : "History") + (a.owner ? ""
    : act("reset", a.id, "Reset link") + act(a.blocked ? "unblock" : "block", a.id, a.blocked ? "Unblock" : "Block", !a.blocked)), true],
], rows, "", (a) => (a.id === open.id ? historyHTML(open.lines) : ""))}`;

export async function mountAccounts(el) {
  let list = null;
  let made = null;                      // the link of the last answer, until the next one
  let open = {};                        // the account whose history is shown

  function draw() {
    const typed = el.querySelector("#inviteEmail");
    const kept = typed ? typed.value : "";
    el.innerHTML = `<section class="card owner-who"><h2 class="acq-h">Who can sign in</h2>
      <p class="muted">Type the email address of a seller to get a link with which they create their account. Nobody can sign up without one, except addresses listed in SIGNUP_ALLOWED_EMAILS.</p>
      <form class="owner-link"><input class="field-input" type="email" id="inviteEmail" placeholder="seller@example.com" aria-label="Email address of the seller" autocomplete="off" required>
        <button type="submit" class="ghost-btn">Make an invitation</button></form>
      ${list.local ? `<p class="muted">Links start with ${esc(list.address)}, so they open on this computer only. For sellers, put the address of your site in APP_BASE_URL in the .env file and restart the app.</p>` : ""}
      <p class="form-error" role="alert" hidden></p>
      ${madeHTML(made)}${waitingHTML(list.invitations)}${accountsHTML(list.accounts, open)}</section>`;
    el.querySelector("#inviteEmail").value = kept;
  }

  function say(e) {
    if (isAuthError(e)) { requestLogin(); return; }
    const error = el.querySelector(".form-error");
    if (!error) return;
    error.hidden = false;
    error.textContent = e.status ? e.message : "The server cannot be reached. Please try again.";
  }

  // One change: the answer holds the new list, and the link if one was made.
  async function run(button, call) {
    button.disabled = true;
    try {
      const { made: link = null, ...next } = await call();
      if (!el.isConnected) return false;
      [list, made, open] = [next, link, {}];
      draw();
      if (made) {
        el.querySelector(".owner-made").scrollIntoView({ block: "nearest", behavior: glide() });
        el.querySelector('[data-do="copy"]').focus({ preventScroll: true });
      }
      return true;
    } catch (e) {
      button.disabled = false;
      if (el.isConnected) say(e);
      return false;
    }
  }

  async function showHistory(button, id) {
    if (open.id === id) { open = {}; draw(); return; }
    button.disabled = true;
    try {
      const { history } = await api.getOwnerHistory(id);
      if (!el.isConnected) return;
      open = { id, lines: history };
      draw();
    } catch (e) {
      button.disabled = false;
      if (el.isConnected) say(e);
    }
  }

  el.addEventListener("submit", async (e) => {
    e.preventDefault();
    const input = e.target.querySelector("input");
    if (await run(e.target.querySelector("button"), () => api.inviteSeller(input.value))) {
      el.querySelector("#inviteEmail").value = "";
    }
  });
  el.addEventListener("click", (e) => {
    const button = e.target.closest("[data-do]");
    if (!button) return;
    const { do: what, id } = button.dataset;
    const who = (list.accounts.find((a) => a.id === id) || {}).email;
    if (what === "copy") copyFrom(button, made.link, COPY);
    else if (what === "history") showHistory(button, id);
    else if (what === "again") run(button, () => api.inviteSeller(id));
    else if (what === "withdraw") run(button, () => api.withdrawInvite(id));
    else if (what === "reset") run(button, () => api.makeResetLink(id));
    else if (what === "unblock") run(button, () => api.setBlocked(id, false));
    else if (window.confirm(`Block ${who}? They are signed out everywhere at once and cannot sign in. Their timed work stops. Their data stays, and you can unblock them at any time.`)) {
      run(button, () => api.setBlocked(id, true));
    }
  });

  try {
    list = await api.getOwnerAccounts();
    if (el.isConnected) draw();
  } catch (e) {
    if (!el.isConnected || isAuthError(e) || e.status === 403) return;   // the page says it already
    el.innerHTML = `<section class="card"><p class="form-error">The list of accounts could not be loaded. Please open this page again.</p></section>`;
  }
}
