// ===========================================================================
// owner_parts.js — what the parts of the owner page share: times and tables, in English.
// ===========================================================================
import { esc, factsHTML } from "../components.js";

export const time = (iso) => (iso ? new Date(iso).toLocaleString("en-GB",
  { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" }) : "—");
export const nowrap = (text) => `<span class="nowrap">${esc(text)}</span>`;

// `columns`: [title, row → HTML, is it a number, is it the one that matters most]. A row with `heading`
// starts a new group, and what `under(row)` gives stands below its row. A table of up to four columns
// stays one; a wider one becomes a list that shows the first column and the one that matters most, and
// a click on a row opens the rest. There a column without a title is the state, or the buttons if it is
// marked as a number, and a row that has something under it stands open.
export function table(columns, rows, none = "Nothing in this period.", under = () => "") {
  if (!rows.length) return `<p class="muted">${none}</p>`;
  if (columns.length > 4) return listHTML(columns, rows, under);
  const cls = (c) => (c[2] ? ' class="num"' : "");
  const below = (html) => (html ? `<tr><td colspan="${columns.length}">${html}</td></tr>` : "");
  return `<div class="acq-scroll" tabindex="0"><table class="acq-table"><thead><tr>${
    columns.map((c) => `<th scope="col"${cls(c)}>${c[0]}</th>`).join("")}</tr></thead><tbody>${
    rows.map((r) => (r.heading ? `<tr class="owner-area"><td colspan="${columns.length}">${esc(r.heading)}</td></tr>`
      : `<tr>${columns.map((c) => `<td${cls(c)}>${c[1](r)}</td>`).join("")}</tr>${below(under(r))}`)).join("")}</tbody></table></div>`;
}

function listHTML([first, ...others], rows, under) {
  const named = others.filter((c) => c[0]);
  const main = named.find((c) => c[3]) || named.find((c) => c[2]);
  const more = named.filter((c) => c !== main);
  const [state, buttons] = [false, true].map((number) => others.filter((c) => !c[0] && !!c[2] === number));
  const all = (list, r) => list.map((c) => c[1](r)).join("");
  const row = (r) => {
    const [acts, below] = [all(buttons, r), under(r)];
    return `<details${below ? " open" : ""}><summary><span class="owner-name">${first[1](r)} ${all(state, r)}</span><span class="v">${
      main[1](r)}<small>${main[0]}</small></span></summary>
      <div class="more">${factsHTML(more.map((c) => [c[0], c[1](r)]))}${acts ? `<div class="usage-acts">${acts}</div>` : ""}${below}</div></details>`;
  };
  let out = "", part = [];
  const close = () => { if (part.length) out += `<div class="rows two">${part.join("")}</div>`; part = []; };
  rows.forEach((r) => {
    if (r.heading) { close(); out += `<h3 class="owner-area">${esc(r.heading)}</h3>`; } else part.push(row(r));
  });
  close();
  return out;
}
