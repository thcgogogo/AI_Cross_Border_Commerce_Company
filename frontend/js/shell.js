// ===========================================================================
// shell.js — the frame around every page: the menu that is pulled down from the top edge, the
// account sheet, the short note at the bottom, and the light on a button that follows the pointer.
//
// The menu is closed and shows only the name of the page one is on. It opens by a click on that name,
// by dragging it down, or by scrolling up over the top of the page; it closes the other way round, by a
// click beside it, with Escape, or by choosing a page. Closed, its links are `inert`.
//
// Pages of the app open it with [data-menu]. main.js gives every page an element of its own inside
// #view, so a new one there is a new page.
// ===========================================================================
import * as api from "./api.js";
import { esc } from "./components.js";
import { isAuthError, requestLogin } from "./errors.js";
import "./planet.js";
import { bus, state } from "./state.js";

const $ = (id) => document.getElementById(id);

// Address, name, and which other addresses belong to the page. A new page has to be added here and to
// `pages` in chat.yaml, or nobody finds it (tests/test_new_look.py compares the two).
export const PAGES = [
  ["/chat", "聊天"], ["/today", "今日"], ["/acquisition", "获客"], ["/acquisition/amazon", "Amazon 推广"],
  ["/acquisition/tiktok", "TikTok Shop 推广"], ["/acquisition/discover", "发现新品"],
  ["/studio/listing", "Listing 改进", "/studio"], ["/studio/pictures", "商品图片"], ["/studio/videos", "商品视频"],
  ["/cross-border", "跨境财务"], ["/agents", "经营报告", "/new", "/reports", "/schedule", "/brain"], ["/markets", "市场情报"]];
const OTHERS = [["/settings", "设置", "/model-keys"], ["/agent", "代理"], ["/owner", "Owner page"], ["/fusion", "Fusion 多模型对话"], ["/workflow", "工作流"]];

// ---- the menu ----------------------------------------------------------------------------------------
const menu = $("menu"), pull = $("pull"), pages = $("pages"), strip = $("strip");
let open = false, grab = null, moved = false, wheeled = 0, settle = 0;

export function setMenu(on, focus) {
  if (menu.hidden) on = false;
  open = on;
  menu.classList.remove("drag");
  menu.style.setProperty("--p", on ? 1 : 0);
  menu.classList.toggle("open", on);
  clearTimeout(settle);
  if (on) menu.classList.add("live"); else settle = setTimeout(() => menu.classList.remove("live"), 700);
  document.body.classList.toggle("pulled", on);
  pages.inert = !on;
  pull.setAttribute("aria-expanded", on);
  if (focus) pull.focus();
}

const down = (e) => {
  if (e.button) return;
  grab = { y: e.clientY, t: e.timeStamp, base: open ? 1 : 0, h: menu.offsetHeight };
  moved = false;
  e.currentTarget.setPointerCapture(e.pointerId);
};
const move = (e) => {
  if (!grab) return;
  const d = e.clientY - grab.y;
  if (Math.abs(d) > 5 && !moved) { moved = true; menu.classList.add("drag", "live"); }
  if (moved) menu.style.setProperty("--p", Math.max(0, Math.min(1.06, grab.base + d / grab.h)).toFixed(4));
};
const release = (e) => {
  if (!grab) return;
  const d = e.clientY - grab.y, speed = d / Math.max(1, e.timeStamp - grab.t), p = grab.base + d / grab.h;
  grab = null;
  setTimeout(() => { moved = false; });
  if (moved) setMenu(Math.abs(speed) > 0.45 ? speed > 0 : p > (open ? 0.75 : 0.25));
};
for (const el of [pull, strip]) {
  el.addEventListener("pointerdown", down);
  el.addEventListener("pointermove", move);
  el.addEventListener("pointerup", release);
  el.addEventListener("pointercancel", release);
}
pull.addEventListener("click", (e) => { if (!(moved && e.detail)) setMenu(!open); });
$("veil").addEventListener("click", () => setMenu(false));
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && open) setMenu(false, true); });
window.addEventListener("wheel", (e) => {
  const counts = open ? e.deltaY > 0 : e.clientY < 110 && e.deltaY < 0 && scrollY < 2 && !e.target.closest("dialog, .modal, .onboard");
  if (!counts) { wheeled = 0; return; }
  wheeled += e.deltaY;
  if (Math.abs(wheeled) > 60) { wheeled = 0; setMenu(!open); }
}, { passive: true });
// Once the page is scrolled its words run under the top edge: they fade there, and the strip lets go.
const far = () => document.body.classList.toggle("far", scrollY > 12);
window.addEventListener("scroll", far, { passive: true });

// ---- which page this is --------------------------------------------------------------------------------
const CHAT = /^\/chat(?:\/\d+)?$/;
let chat = "/chat";                     // 聊天 leads back to the chat one came from

const within = (path, at) => path === at || path.startsWith(`${at}/`);
function pageOf(path) {
  const all = [...PAGES, ...OTHERS].flatMap(([at, name, ...more]) => [at, ...more].map((a) => [a, name, at]));
  return all.filter(([at]) => within(path, at)).sort((a, b) => b[0].length - a[0].length)[0];
}

function arrived() {
  const path = location.pathname, here = pageOf(path);
  if (CHAT.test(path)) chat = path;
  menu.hidden = strip.hidden = !state.account || document.body.classList.contains("landing-mode");
  pull.firstElementChild.textContent = here ? here[1] : "全部页面";
  pages.innerHTML = PAGES.map(([at, name]) => `<a href="${at === "/chat" && !CHAT.test(path) ? esc(chat) : at}" data-nav${
    here && here[2] === at ? ' aria-current="page"' : ""}>${esc(name)}</a>`).join("");
  setMenu(false);
  far();
}
new MutationObserver(arrived).observe($("view"), { childList: true });
bus.addEventListener("account", () => { chat = "/chat"; arrived(); });
bus.addEventListener("place", arrived);          // a page that changed the address itself (商品素材)

// ---- the account sheet ---------------------------------------------------------------------------------
const sheet = $("mine");

async function drawPast() {
  const past = $("past"), who = state.account;
  past.innerHTML = "";
  let chats;
  try { ({ chats } = await api.getChatHome()); } catch (e) { return; }     // the sheet is complete without them
  if (state.account !== who || !chats.length) return;
  past.innerHTML = `<h2>以前的对话</h2><ul class="rows two">${chats.map((c) => `<li><a href="/chat/${c.id}" data-nav><b>${esc(c.title)}</b><small>${esc(c.date)}</small></a>
    <button type="button" class="link-btn" data-forget="${c.id}" aria-label="删除对话「${esc(c.title)}」">删除</button></li>`).join("")}</ul>
    <p class="form-error" role="alert" hidden></p>`;
}

async function forget(button) {
  if (!window.confirm("删除这个对话？里面的问题和报告都会删除，不能恢复。")) return;
  button.disabled = true;
  try {
    await api.deleteChat(button.dataset.forget);
    if (location.pathname === `/chat/${button.dataset.forget}`) {
      history.pushState({}, "", "/chat");
      window.dispatchEvent(new PopStateEvent("popstate"));
    }
    if (chat === `/chat/${button.dataset.forget}`) chat = "/chat";
    drawPast();
  } catch (e) {
    if (isAuthError(e)) { sheet.close(); requestLogin(); return; }
    button.disabled = false;
    const said = $("past").querySelector(".form-error");
    said.hidden = false;
    said.textContent = e.message;
  }
}

document.addEventListener("click", (e) => {
  if (e.target.closest("[data-sheet]")) { setMenu(false); sheet.showModal(); drawPast(); return; }
  if (e.target.closest("[data-menu]")) { setMenu(true); pull.focus(); }
});
sheet.addEventListener("click", (e) => {
  const button = e.target.closest("[data-forget]");
  if (button) { forget(button); return; }
  if (e.target === sheet || e.target.closest("a, [data-shut], [data-logout], [data-message]")) sheet.close();
});

// ---- small things ----------------------------------------------------------------------------------------
let fading = 0;
export function note(text) {
  const el = $("note");
  el.textContent = text;
  el.classList.add("on");
  clearTimeout(fading);
  fading = setTimeout(() => el.classList.remove("on"), 4200);
}

window.addEventListener("pointermove", (e) => {
  const b = e.target.closest && e.target.closest(".go, .run-btn, .quiet, .ghost-btn, .btn-ghost, .dl-btn");
  if (b) b.style.setProperty("--x", `${(e.clientX - b.getBoundingClientRect().left).toFixed(0)}px`);
}, { passive: true });

// A line that takes a file (finance.js fileField, .take) shows the name of what was chosen.
document.addEventListener("change", (e) => {
  const take = e.target.type === "file" && e.target.closest(".take");
  if (!take) return;
  const names = [...e.target.files].map((f) => f.name), chosen = take.querySelector("[data-chosen]");
  chosen.dataset.empty = chosen.dataset.empty || chosen.textContent;
  chosen.textContent = names.length > 1 ? `${names.length} 个文件` : names[0] || chosen.dataset.empty;
  take.classList.toggle("has", names.length > 0);
});
