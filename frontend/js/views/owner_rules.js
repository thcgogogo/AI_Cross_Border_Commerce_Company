// ===========================================================================
// owner_rules.js — two parts of the owner page:
//
//   Storage        how much room every account takes, and another limit for one of them (storage.py)
//   Terms of use   whether sellers are asked to accept them, what is missing in the text, and who
//                  accepted which version (terms.py)
// ===========================================================================
import * as api from "../api.js";
import { esc } from "../components.js";
import { isAuthError, requestLogin } from "../errors.js";
import { size } from "../storage.js";
import { nowrap, table, time } from "./owner_parts.js";

const GB = 1024 ** 3;
const PARTS = { uploads: "uploads", pictures: "photos and videos", reports: "reports", other: "other" };
const STATES = { near: `<span class="pill pill-idle">Nearly full</span>`, full: `<span class="pill pill-error">Full</span>` };
const inGB = (bytes) => String(Number((bytes / GB).toFixed(2)));

// Loads the data of one card and draws it. The page above says it already when somebody may not look.
async function show(el, what, call, draw) {
  try {
    const d = await call();
    if (el.isConnected) draw(d);
  } catch (e) {
    if (!el.isConnected || isAuthError(e) || e.status === 403) return;
    el.innerHTML = `<section class="card"><p class="form-error">${what} could not be loaded. Please open this page again.</p></section>`;
  }
}

// ---- Storage -----------------------------------------------------------------------------------------
const parts = (r) => Object.entries(PARTS).filter(([key]) => r.parts[key])
  .map(([key, label]) => `${label} ${size(r.parts[key])}`).join(" · ");

const editHTML = (r) => `<form class="owner-link" data-id="${esc(r.id)}">
    <input class="field-input" type="number" min="0.1" max="10000" step="any" value="${inGB(r.limit)}" aria-label="Limit in GB for ${esc(r.email)}" required> <span>GB</span>
    <button type="submit" class="run-btn">Save</button>
    ${r.own ? `<button type="button" class="ghost-btn" data-do="same">Same as everybody</button>` : ""}
    <button type="button" class="link-btn" data-do="close">Cancel</button></form>`;

function storageHTML(rooms, open) {
  const limited = rooms.some((r) => r.limit);
  return `<section class="card"><h2 class="acq-h">Storage</h2>
    <p class="muted">${limited
    ? "How much room the files of each account take. At its limit an account cannot upload files or make product videos any more; everything else goes on, and nothing is deleted. The seller sees this in 设置 and can clear old uploads there. Your own account has no limit."
    : "How much room the files of each account take. There is no limit on this site (STORAGE_LIMIT_GB in the .env file)."}</p>
    <p class="form-error" role="alert" hidden></p>
    ${table([
    ["Account", (r) => esc(r.email)],
    ["Used", (r) => `${nowrap(size(r.used))}`, false, true],
    ["What takes the room", (r) => esc(parts(r)) || "—"],
    ["Limit", (r) => (r.limit ? `${nowrap(size(r.limit))}${r.own ? `<div class="muted acq-id">only this account</div>` : ""}` : `<span class="muted">none</span>`)],
    ["", (r) => STATES[r.state] || ""],
    ["", (r) => (r.limit ? `<button type="button" class="link-btn" data-do="edit" data-id="${esc(r.id)}" aria-expanded="${r.id === open}">Change limit</button>` : ""), true],
  ], rooms, "There are no accounts yet.", (r) => (r.id === open ? editHTML(r) : ""))}</section>`;
}

export async function mountStorage(el) {
  let rooms = [];
  let open = null;                      // the account whose limit is being changed

  const draw = () => { el.innerHTML = storageHTML(rooms, open); };

  async function save(form, gb) {
    form.querySelectorAll("button").forEach((b) => { b.disabled = true; });
    try {
      ({ rooms } = await api.setOwnerStorage(form.dataset.id, gb));
      open = null;
      if (el.isConnected) draw();
    } catch (e) {
      if (isAuthError(e)) { requestLogin(); return; }
      if (!el.isConnected) return;
      form.querySelectorAll("button").forEach((b) => { b.disabled = false; });
      const error = el.querySelector(".form-error");
      error.hidden = false;
      error.textContent = e.status ? e.message : "The server cannot be reached. Please try again.";
    }
  }

  el.addEventListener("submit", (e) => {
    e.preventDefault();
    save(e.target, Number(e.target.querySelector("input").value));
  });
  el.addEventListener("click", (e) => {
    const button = e.target.closest("[data-do]");
    if (!button) return;
    if (button.dataset.do === "same") { save(button.closest("form"), null); return; }
    open = button.dataset.do === "edit" && open !== button.dataset.id ? button.dataset.id : null;
    draw();
    const input = el.querySelector("form input");
    if (input) input.select();
  });

  await show(el, "The storage of the accounts", api.getOwnerStorage, (d) => { ({ rooms } = d); draw(); });
}

// ---- Terms of use ------------------------------------------------------------------------------------
function termsHTML(d) {
  const state = d.in_force
    ? `<p>Sellers have to accept version <b>${esc(d.version)}</b> before they can upload files or start work. Until then they can still read, download and delete.</p>`
    : d.wanted ? `<p class="form-error">Sellers are not asked yet, because the text has open points. Until they are closed, nobody can accept the terms.</p>
      <ul class="td-pick-list">${d.open.map((o) => `<li>${esc(o)}</li>`).join("")}</ul>
      <p class="muted">These are settings in the .env file. “Terms of use” in docs/ops.md explains each one. Restart the app afterwards.</p>`
      : `<p>Sellers are not asked to accept terms on this site (TERMS_OF_USE in the .env file).</p>`;
  return `<section class="card"><h2 class="acq-h">Terms of use</h2>${state}
    <p class="muted"><b>No lawyer has checked this text yet.</b> Let one read it together with the notice about usage records before you rely on it. <a href="/help/terms/en" target="_blank" rel="noopener">Read it in English</a> · <a href="/help/terms" target="_blank" rel="noopener">the Chinese text sellers accept</a></p>
    ${d.wanted && d.copies ? `<p class="muted">The terms say that backups are gone after 8 weeks. This site also copies them to other storage (BACKUP_REMOTE) and never deletes them there, so set a rule in that storage that deletes files after 8 weeks.</p>` : ""}
    ${d.wanted ? table([
    ["Account", (a) => esc(a.email)],
    ["Accepted version", (a) => (a.version ? nowrap(a.version) : `<span class="muted">none</span>`)],
    ["When", (a) => nowrap(time(a.at))],
    ["", (a) => (a.current ? `<span class="pill pill-done">Accepted</span>`
      : `<span class="pill pill-idle">${!d.in_force ? "Not asked yet" : a.version ? "Asked again" : "Asked"}</span>`)],
  ], d.accounts, "There are no sellers yet.") : ""}</section>`;
}

export const mountTerms = (el) => show(el, "The terms of use", api.getOwnerTerms, (d) => { el.innerHTML = termsHTML(d); });
