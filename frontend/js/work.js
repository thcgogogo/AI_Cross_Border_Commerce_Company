// ===========================================================================
// work.js — 排队的工作 (server: agent_team/work_queue.py), as it runs beside every page.
//
// An account may have so many larger pieces of work running at a time; the next one waits and starts
// by itself. Whoever left its page finds it again here: a line on top of every page, for as long as
// something waits, and then until what had waited is done. Where nothing ever waits, it asks once.
// ===========================================================================
import * as api from "./api.js";
import { esc } from "./components.js";
import { bus, state } from "./state.js";

const EVERY_MS = 5000;
let timer = 0;
let never = false;              // this account has no limit, so nothing of it can wait

function draw(work) {
  const old = document.getElementById("workNotice");
  const shown = work.filter((w) => w.waited);
  if (!shown.length) { if (old) old.remove(); return; }
  const waiting = shown.filter((w) => w.state === "waiting").length;
  const titles = work.filter((w) => w.state === "running" && !w.waited).map((w) => w.title);
  const going = [...new Set(titles)].map((t) => {
    const n = titles.filter((x) => x === t).length;
    return n > 1 ? `${t}（${n} 项）` : t;
  });
  const html = `<div class="card"><p><b>${waiting ? `${waiting} 项工作在排队` : "排队的工作已经开始"}</b>${waiting
    ? `前面的做完一项，它就会自动开始，不用重新点，也不用留在页面上。${going.length ? `正在做：${esc(going.join("、"))}。` : ""}`
    : "做好以后，可以在它的页面上看到结果。"}</p>
    <ul class="td-pick-list">${shown.map((w) => `<li>${esc(w.title)}：${w.state === "waiting" ? "排队中" : "正在做"}
      <a class="acq-link" href="${esc(w.page)}" data-nav>去它的页面</a></li>`).join("")}</ul></div>`;
  if (old) { if (old.dataset.html !== html) { old.innerHTML = html; old.dataset.html = html; } return; }
  const bar = Object.assign(document.createElement("section"), { id: "workNotice", className: "usage-notice" });
  bar.setAttribute("aria-label", "排队的工作");
  bar.setAttribute("aria-live", "polite");
  bar.innerHTML = html;
  bar.dataset.html = html;
  document.getElementById("view").before(bar);
}

async function look() {
  clearTimeout(timer);
  const who = state.account;
  if (!who) { draw([]); return; }
  if (never) return;
  let standing;
  try {
    standing = await api.getWork();
  } catch (e) { return; }                       // the next page asks again
  if (state.account !== who) return;
  never = !standing.limit;
  draw(standing.work);
  clearTimeout(timer);
  if (standing.work.some((w) => w.waited)) timer = setTimeout(look, EVERY_MS);
}

new MutationObserver(look).observe(document.getElementById("view"), { childList: true });
bus.addEventListener("account", () => { never = false; look(); });
window.addEventListener("refused", (e) => { if (e.detail === "work_full") look(); });
// Work that was started without leaving the page: it takes a moment until it stands in the line.
window.addEventListener("started", () => { clearTimeout(timer); timer = setTimeout(look, 1200); });
