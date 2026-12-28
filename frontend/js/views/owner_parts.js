// ===========================================================================
// owner_parts.js — what the cards of the owner page share: times and tables, in English.
// ===========================================================================
import { esc } from "../components.js";

export const time = (iso) => (iso ? new Date(iso).toLocaleString("en-GB",
  { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" }) : "—");
export const nowrap = (text) => `<span style="white-space:nowrap">${esc(text)}</span>`;

// `columns`: [title, row → HTML, is it a number]. A row with `heading` fills the whole line, and so
// does what `under(row)` gives, below its row.
export function table(columns, rows, none = "Nothing in this period.", under = () => "") {
  if (!rows.length) return `<p class="muted">${none}</p>`;
  const cls = (c) => (c[2] ? ' class="num"' : "");
  const below = (html) => (html ? `<tr><td colspan="${columns.length}">${html}</td></tr>` : "");
  return `<div class="acq-scroll" tabindex="0"><table class="acq-table"><thead><tr>${
    columns.map((c) => `<th scope="col"${cls(c)}>${c[0]}</th>`).join("")}</tr></thead><tbody>${
    rows.map((r) => (r.heading ? `<tr class="owner-area"><td colspan="${columns.length}">${esc(r.heading)}</td></tr>`
      : `<tr>${columns.map((c) => `<td${cls(c)}>${c[1](r)}</td>`).join("")}</tr>${below(under(r))}`)).join("")}</tbody></table></div>`;
}
