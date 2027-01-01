// ===========================================================================
// finance.js — what the pages of 跨境财务 (and the report pages) have in common: the head with its one very
// large amount, a line per file to upload, the list of earlier runs, the findings with their buttons, the
// table of sources, and the feed of a run. The amounts come from the engines; nothing is worked out here.
// ===========================================================================
import { act, cny, esc, factsHTML, glide, phrases, rowHTML, statusPillHTML } from "./components.js";

// title: what came out, in one sentence. figure: the one amount it is about. say: what the amount is.
// A run that was cut off or failed holds no figures: `NOTHING` is its title, and the line touches nothing.
export const NOTHING = "这一次没有得出数字。";
export const headHTML = ({ title, figure = "", say = "", back = null }) => `
  ${back ? `<a class="back" href="${esc(back[0])}" data-nav><span class="round" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M14.5 5 8 12l6.5 7"/></svg></span>${esc(back[1])}</a>` : ""}
  <h1${figure ? ' class="lesser"' : ""}>${phrases(title)}</h1>
  ${figure ? `<p class="big m">${esc(figure)}</p>` : ""}
  ${say ? `<p class="say">${say}</p>` : ""}`;

// The figures of a run beside each other; `warn` marks one that needs a look. [[label, text, warn], …]
export const figuresHTML = (list) => `<div class="figs">${factsHTML(list.map(([label, value, warn]) =>
  [label, warn ? `<span class="warn">${esc(value)}</span>` : esc(value)]))}</div>`;

// One file to choose: what it is, and the name of what was chosen (js/shell.js writes it).
export const fileField = ({ label, required = false, note = "", attrs = "" }) => `<label class="take">
    <span>${esc(label)}${required ? "" : `<small>${esc(note || "可选")}</small>`}</span><em class="quiet s" data-chosen>选择文件</em>
    <input type="file" class="sr" accept=".xlsx,.xls,.csv"${required ? " required" : ""} ${attrs}></label>`;

// Earlier runs. [{ href, name, why, value, unit }, …]
export const historyHTML = (runs, empty) => (runs.length ? `<div class="rows two">${runs.map((r) =>
  `<a href="${esc(r.href)}" data-nav><span><b>${esc(r.name)}</b>${r.why ? `<small>${esc(r.why)}</small>` : ""}</span><span class="v">${
    esc(r.value)}${r.unit ? `<small>${esc(r.unit)}</small>` : ""}</span></a>`).join("")}</div>` : `<p class="muted">${esc(empty)}</p>`);

// The feed of a run that is under way (js/poll.js fills it).
export const progressHTML = (id, feedId, title) => `<div id="${id}" class="sec fin-progress" hidden>
    <h2><span class="spinner" aria-hidden="true"></span>${esc(title)}</h2><div id="${feedId}" class="recon-feed" aria-live="polite"></div></div>`;

export const bannerHTML = (title, text) => `<div class="fin-warn"><p class="lead">${act(title, "bad")}</p><p class="muted">${esc(text)}</p></div>`;

// A finding with what the seller can say about it. word: [text, look] of its dot while it is open.
export function findingHTML({ id, word, name, detail, amount, facts = [], done, options }) {
  const buttons = done ? "" : `<div class="acts fin-say">${options.map((o) =>
    `<button type="button" class="exc-classify quiet s" data-label="${esc(o.label)}">${esc(o.text)}</button>`).join("")}</div>`;
  const said = done && ((options.find((o) => o.label === done) || {}).text || done);
  const more = `${factsHTML(facts)}${buttons}<p class="exc-msg form-error" role="alert" hidden></p>`;
  return rowHTML({ act: done ? act("已分类", "off") : act(...word), name, why: detail, mark: said && said !== name ? `<span class="td-badge">${esc(said)}</span>` : "",
    value: amount == null ? "" : cny(amount), more: buttons || facts.length ? more : "", open: !done && options.open,
    attrs: ` class="exc-row" data-id="${esc(id)}"` });
}

// The buttons of a list of findings: send the answer, draw that one row again.
export function wireFindings(host, options, send, draw) {
  host.addEventListener("click", async (e) => {
    const btn = e.target.closest(".exc-classify");
    if (!btn) return;
    const row = btn.closest(".exc-row");
    const all = [...row.querySelectorAll(".exc-classify")];
    all.forEach((b) => { b.disabled = true; });
    btn.textContent = "处理中…";
    try {
      row.outerHTML = draw(await send(row.dataset.id, btn.dataset.label));
    } catch (ex) {
      all.forEach((b) => { b.disabled = false; });
      btn.textContent = (options.find((o) => o.label === btn.dataset.label) || {}).text || "分类";
      const msg = row.querySelector(".exc-msg");
      msg.hidden = false; msg.textContent = ex.message;
    }
  });
}

// 数据来源与核验: each 【N】 of the report and where its figure comes from. `by` names who worked it out.
export const sourcesHTML = (rows, by) => (rows && rows.length ? `<details class="sources-block" data-sources>
    <summary>数据来源与核验（${rows.length}）</summary>
    <div class="rows two">${rows.map((s) => `<div data-source="${esc(s.anchor)}"><span><b>${s.anchor != null ? `<i class="num">【${esc(s.anchor)}】</i>` : ""}${
      esc(s.claim_cn || "—")}</b><small>${esc([s.source_file, s.source_detail].filter(Boolean).join(" · ") || "—")}</small></span><span class="v"><small>${
      esc(by(s.computed_by || "") || "—")}</small></span></div>`).join("")}</div></details>` : "");

// A 【N】 in the text opens the table of sources at its line.
export function wireAnchors(el) {
  el.addEventListener("click", (e) => {
    const chip = e.target.closest(".anchor-chip");
    if (!chip) return;
    const row = el.querySelector(`[data-source="${CSS.escape(String(chip.dataset.anchor))}"]`);
    if (!row) return;
    row.closest("details").open = true;
    row.scrollIntoView({ behavior: glide(), block: "center" });
    row.classList.add("flash");
    setTimeout(() => row.classList.remove("flash"), 1600);
  });
}

// Under the title of a result: what the amount is, its period, and its state unless it is simply done
export const stateHTML = (parts, status) => [...parts.filter(Boolean).map(esc), ...(["succeeded", "done"].includes(status) ? [] : [statusPillHTML(status)])].join(" · ");
