// ===========================================================================
// owner_problems.js — two parts of the owner page, in English:
//
//   Problems   whether timed work, email, the disk and the backup are fine, and which work failed for whom
//              (agent_team/owner_watch.py). What a seller can put right stands apart, folded.
//   Messages   what sellers wrote (agent_team/support.py). A click has it translated. The answer is
//              typed in English, and its Chinese is on the page before it goes out.
//
// Every change to the messages answers with all of them. Both tell the page how much there is (`told`).
// ===========================================================================
import * as api from "../api.js";
import { esc } from "../components.js";
import { isAuthError, requestLogin } from "../errors.js";
import { time } from "./owner_parts.js";

const quiet = (e) => isAuthError(e) || e.status === 403;      // the page says it already

// ---- problems --------------------------------------------------------------------------------------
const PARTS = { worker: "Timed work", email: "Email", disk: "Disk", backup: "Backup" };
const pill = (ok) => (ok ? `<span class="pill pill-done">Fine</span>` : ok === false
  ? `<span class="pill pill-error">Fault</span>` : `<span class="pill pill-idle">Not known</span>`);

// Lists and no tables: on a phone a table would hide what matters most at its right end.
const failuresHTML = (rows) => (rows.length ? `<ul class="owner-rows">${rows.map((f) =>
  `<li><div class="owner-top"><span><b>${esc(f.work)}</b> · ${esc(f.account)}</span><span class="muted">${esc(time(f.at))}</span></div>
    <p>${esc(f.why)}</p></li>`).join("")}</ul>` : `<p class="muted">None.</p>`);

function problemsHTML({ health, days, failed, more }) {
  const mine = failed.filter((f) => !f.seller);
  const theirs = failed.filter((f) => f.seller);
  return `<section class="card owner-who"><h2 class="acq-h">Problems</h2>
    <ul class="owner-health">${Object.entries(PARTS).filter(([key]) => health[key]).map(([key, name]) =>
    `<li>${pill(health[key].ok)}<b>${name}</b><span>${esc(health[key].text)}${health[key].at ? ` ${esc(time(health[key].at))}` : ""}</span></li>`).join("")}</ul>
    <h3 class="acq-h">Work that failed in the last ${days} days</h3>
    ${failuresHTML(mine)}
    ${theirs.length ? `<details class="td-group"><summary>${theirs.length} more that only the seller can put right</summary>
      <p class="muted">For example a file that did not fit, or their own AI key. The seller sees the reason. You get no email about these.</p>
      ${failuresHTML(theirs)}</details>` : ""}
    ${more ? `<p class="muted">Only the newest ${failed.length} are shown.</p>` : ""}</section>`;
}

export async function mountProblems(el, told) {
  try {
    const found = await api.getOwnerProblems();
    if (!el.isConnected) return;
    el.innerHTML = problemsHTML(found);
    told(Object.keys(PARTS).filter((key) => found.health[key] && found.health[key].ok === false).length
      + found.failed.filter((f) => !f.seller).length);
  } catch (e) {
    if (!el.isConnected || quiet(e)) return;
    el.innerHTML = `<section class="card"><p class="form-error">The problems could not be loaded. Please open this page again.</p></section>`;
  }
}

// ---- messages ----------------------------------------------------------------------------------------
const act = (what, id, label, cls = "ghost-btn") =>
  `<button type="button" class="${cls}" data-do="${what}" data-id="${esc(id)}">${label}</button>`;

function messageHTML(m) {
  const about = [m.page && `page ${m.page}`, m.code && `error code ${m.code}`].filter(Boolean).join(", ");
  return `<li class="${m.from_owner ? "from-owner" : ""}">
    <span class="muted">${m.from_owner ? "You" : "Seller"} · ${esc(time(m.at))}${about ? ` · ${esc(about)}` : ""}</span>
    ${m.english ? `<p>${esc(m.english)}</p><p class="muted" lang="zh">${esc(m.text)}</p>`
    : `<p>${esc(m.text)}</p>${m.from_owner ? "" : act("translate", m.id, "Translate to English", "link-btn")}`}</li>`;
}

function talkHTML(c, chars, mail, typed) {
  const id = esc(c.account);
  return `<ul class="talk" tabindex="0" aria-label="Messages">${c.messages.map(messageHTML).join("")}</ul>
    ${c.draft ? `<div class="owner-made" role="status" tabindex="-1"><b>The seller will read this</b>
        <p lang="zh">${esc(c.draft.text)}</p><p class="muted">${esc(c.draft.english)}</p>
        <p class="muted">${mail ? "They also get an email that says there is an answer, without its text." : "Email is not set up, so they see it only when they open the site."}</p>
        <div class="usage-acts">${act("send", c.account, "Send this answer", "run-btn")}</div></div>` : ""}
    <label class="field-label" for="answer-${id}">${c.draft ? "Change it" : "Your answer, in English"}</label>
    <textarea class="field-input" id="answer-${id}" data-answer="${id}" rows="3" maxlength="${chars}">${esc(typed)}</textarea>
    <div class="usage-acts">${act("prepare", c.account, "Translate to Chinese")}
      ${act("plain", c.account, "Send as written", "link-btn")}</div>`;
}

export async function mountMessages(el, told) {
  let list = null;
  let open = null;                      // the account whose messages are shown
  const typed = {};                     // answers that are being written, by account
  let said = null;                      // {ok, text} about the last click

  function draw() {
    const rows = list.conversations;
    const waiting = rows.reduce((n, c) => n + c.unread, 0);
    told(waiting);
    el.innerHTML = `<section class="card owner-who"><h2 class="acq-h">Messages${waiting ? ` <span class="pill pill-error">${waiting} new</span>` : ""}</h2>
      ${rows.length ? `<p class="muted">Translating sends the text to your AI provider and is paid with your key. The sellers know this.</p>
        ${said ? `<p class="${said.ok ? "form-ok" : "form-error"}" role="${said.ok ? "status" : "alert"}" tabindex="-1">${esc(said.text)}</p>` : ""}
        <ul class="owner-rows">${rows.map((c) => `<li><div class="owner-top">
          <span><b>${esc(c.name || c.email)}</b> · ${esc(c.email)}${c.unread ? ` <span class="pill pill-error">${c.unread} new</span>` : ""}</span>
          <span class="muted">${esc(time(c.last))} ${act("open", c.account, c.account === open ? "Close" : "Open", "link-btn")}</span></div>
          ${c.account === open ? talkHTML(c, list.chars, list.mail, typed[c.account] || "") : ""}</li>`).join("")}</ul>`
    : `<p class="muted">No messages. Sellers write to you with 问题反馈, behind the round button at the top right.</p>`}</section>`;
    const talk = el.querySelector(".talk");
    if (talk) talk.scrollTop = talk.scrollHeight;
  }

  async function run(button, call, done) {
    if (button) button.disabled = true;
    try {
      const { mailed, ...next } = await call();
      if (!el.isConnected) return;
      list = next;
      said = done ? { ok: true, text: done(mailed) } : null;
    } catch (e) {
      if (isAuthError(e)) { requestLogin(); return; }
      if (!el.isConnected) return;
      said = { ok: false, text: e.status ? e.message : "The server cannot be reached. Please try again." };
    }
    draw();
    const show = el.querySelector(said ? '[role="alert"], .form-ok' : ".owner-made");
    if (button && show) show.focus();
  }

  el.addEventListener("input", (e) => {
    if (e.target.dataset.answer) typed[e.target.dataset.answer] = e.target.value;
  });
  el.addEventListener("click", (e) => {
    const button = e.target.closest("[data-do]");
    if (!button) return;
    const { do: what, id } = button.dataset;
    const talk = list.conversations.find((c) => c.account === id);
    if (what === "open") {
      open = open === id ? null : id;
      said = null;
      if (open && talk.draft && typed[id] == null) typed[id] = talk.draft.english;
      draw();
      if (open && talk.unread) run(null, () => api.readOwnerMessages(id));
    } else if (what === "translate") run(button, () => api.translateMessage(Number(id)));
    else if (what === "prepare") run(button, () => api.translateAnswer(id, typed[id] || ""));
    else {
      const plain = what === "plain";
      if (plain && !window.confirm("Send your answer without a translation? The seller reads it exactly as you wrote it.")) return;
      run(button, async () => {
        const answer = await api.sendAnswer(id, plain ? { text: typed[id] || "" } : { draft: talk.draft.id });
        delete typed[id];
        return answer;
      }, (mailed) => (mailed.sent ? "Sent. The seller also got an email that says there is an answer."
        : `Sent. The seller sees it in the app, but got no email about it. ${mailed.why}`));
    }
  });

  try {
    list = await api.getOwnerMessages();
    if (el.isConnected) draw();
  } catch (e) {
    if (!el.isConnected || quiet(e)) return;
    el.innerHTML = `<section class="card"><p class="form-error">The messages could not be loaded. Please open this page again.</p></section>`;
  }
}
