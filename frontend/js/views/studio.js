// ===========================================================================
// studio.js — 商品素材 (/studio, /studio/pictures, /studio/videos): writing a product's listing text and
// making its pictures and videos.
//
// Two states of one page:
//   the shelf      a name typed on the line adds a product; every product with what can be made for it;
//   one product    ?product=<ID>: its name, the three pieces of work, and the card of the chosen one.
//
// A section of its own. The products of the 产品成本表 are on the shelf from the start; others are
// added here, with a name and no costs, also before they are in the store. Three cards do the
// work: Listing 改进 (studio_listing.js, Amazon), 商品图片 (studio_pictures.js) and 商品视频
// (studio_videos.js). They stay in memory while the seller goes from one to the other and back to the
// shelf, so typed text is never lost. The chat shows the same cards.
// ===========================================================================
import * as api from "../api.js";
import { esc, phrases, skeleton } from "../components.js";
import { isAuthError, renderErrorState, requestLogin } from "../errors.js";
import { flare } from "../planet.js";
import { emit } from "../state.js";
import { listingCard } from "./studio_listing.js";
import { picturesCard } from "./studio_pictures.js";
import { videosCard } from "./studio_videos.js";

const LISTING = "listing";
const PICTURES = "pictures";
const VIDEOS = "videos";
const TABS = [{ key: LISTING, label: "Listing 改进", does: "写标题", title: "写标题和五点描述" },
  { key: PICTURES, label: "商品图片", does: "做图片", title: "用你拍的照片，做整套图片" },
  { key: VIDEOS, label: "商品视频", does: "做视频", title: "用图片和手机片段，拼成视频" }];
const AMAZON = "amazon";            // the only platform with rules for the text
const BACK = `<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M12 4 6 10l6 6"/></svg>`;

const platformOf = (data, key) => data.platforms.find((x) => x.key === key);
const address = (tab, id) => `/studio${tab === LISTING ? "" : `/${tab}`}${id ? `?product=${encodeURIComponent(id)}` : ""}`;

// ---- the shelf -------------------------------------------------------------------
function addHTML(data) {
  const first = data.platforms[0];
  return `<form id="make" autocomplete="off" novalidate data-form><div class="stage" data-stage></div>
      <label class="sr" for="sku">商品名称</label>
      <input id="sku" name="name" data-touch maxlength="255" placeholder="500 毫升不锈钢保温杯" enterkeyhint="done">
      <div class="under"><fieldset><legend class="sr">平台</legend>${data.platforms.map((x) =>
    `<label><input type="radio" name="platform" value="${esc(x.key)}"${x === first ? " checked" : ""}>${esc(x.label)}</label>`).join("")}</fieldset>
        <label class="field" for="st_new_id"><span class="sr" data-id-label>${esc(first.id_label)}</span>
          <input id="st_new_id" name="product_id" placeholder="${esc(first.id_label)}，可以不填"></label></div>
      <button type="submit" class="go">添加商品</button></form>`;
}

// A product that is changed on the shelf. One of the 产品成本表 is changed there.
function editHTML(data, p) {
  const id = `st_${p.product_id}`;
  return `<form class="st-edit" novalidate data-form>
      <label class="field" for="${esc(id)}_name">商品名称<input id="${esc(id)}_name" name="name" maxlength="255" autocomplete="off" value="${esc(p.name)}"></label>
      <label class="field" for="${esc(id)}_id">${esc(platformOf(data, p.platform).id_label)}，还没有上架就先不填
        <input id="${esc(id)}_id" name="product_id" autocomplete="off" value="${esc(p.no_id ? "" : p.product_id)}"></label>
      <div class="acts"><button type="submit" class="quiet s">保存</button>
        <button type="button" class="link-btn" data-do="cancel">取消</button></div></form>`;
}

function rowHTML(p, data) {
  const { id_label: label } = platformOf(data, p.platform);
  const jobs = TABS.filter((t) => t.key !== LISTING || p.platform === AMAZON).map((t) =>
    `<a class="quiet" href="${esc(address(t.key, p.product_id))}" data-open="${t.key}">${t.does}</a>`).join("");
  return `<li data-platform="${esc(p.platform)}" data-product="${esc(p.product_id)}"><span><b>${esc(p.name)}</b>
      <small>${esc(p.platform_label)}，${p.no_id ? `还没有${label === "ASIN" ? " ASIN" : esc(label)}` : `${esc(label)} ${esc(p.product_id)}`}</small>
      <small>${p.in_sheet ? `来自「获客」的 <a href="/acquisition" data-nav>产品成本表</a>`
    : `<button type="button" class="link-btn" data-do="edit">${p.no_id ? `填 ${esc(label)}` : "修改"}</button>
        <button type="button" class="link-btn" data-do="remove">删除</button>`}</small></span><span class="do">${jobs}</span></li>`;
}

const shelfHTML = (data) => (data.products.length
  ? `<ul class="rows" id="shelf">${data.products.map((p) => rowHTML(p, data)).join("")}</ul>` : "");

// ---------------------------------------------------------------------------
export async function mount(el, ctx) {
  let tab = TABS.some((t) => t.key === ctx.params.tab) ? ctx.params.tab : LISTING;
  let open = new URLSearchParams(location.search).get("product");      // the product being worked on, by its ID
  let data = null;
  const cards = {};

  el.innerHTML = `<div class="page studio" data-camera="assets"><div data-part="head">${skeleton()}</div>
    <div class="acq-msg" role="alert"></div><div class="cover" data-part="body"></div></div>`;
  const page = el.firstElementChild;
  const part = (name) => page.querySelector(`:scope > [data-part="${name}"]`);

  const has = (key, id) => data.products.some((p) => (key !== LISTING || p.platform === AMAZON)
    && (id === undefined || p.product_id === id));

  function say(text, ok = false) {
    const msg = page.querySelector(":scope > .acq-msg");
    msg.textContent = text;
    msg.className = `acq-msg ${ok ? "form-ok" : "form-error"}`;
  }

  function drawShelf() {
    part("head").innerHTML = `<h1>${phrases(TABS.find((t) => t.key === tab).title)}</h1>
      <p class="say">先写商品名称，或者在下面选一个。</p>${addHTML(data)}`;
    part("body").innerHTML = `${shelfHTML(data)}
      <p class="sample">不用填成本，还没有上架的商品也可以加。「获客」产品成本表里的商品会自动出现在这里。</p>`;
  }

  function drawHead(p) {
    const jobs = TABS.filter((t) => t.key !== LISTING || p.platform === AMAZON);
    part("head").innerHTML = `<a class="back" href="${esc(address(tab))}" data-shelf><span class="round">${BACK}</span><span>全部商品</span></a>
      <h1>${esc(p.name)}</h1>
      <div class="choices" role="group" aria-label="要做什么">${jobs.map((t) =>
    `<a href="${esc(address(t.key, p.product_id))}" data-open="${t.key}"${t.key === tab ? ' aria-current="page"' : ""}>${t.label}</a>`).join("")}</div>
      <div class="stage flat" data-stage></div>`;
  }

  // Shows the page as `tab` and `open` say.
  async function show() {
    const p = open && data.products.find((x) => x.product_id === open);
    page.dataset.camera = p ? "soon" : "assets";
    page.classList.toggle("is-open", !!p);
    if (!p) { open = null; drawShelf(); return; }
    if (tab === LISTING && p.platform !== AMAZON) {       // an address that was typed or kept
      drawHead(p);
      part("body").innerHTML = `<p class="muted">Listing 改进按 Amazon 的规则写和检查，现在只能用于 Amazon 的商品。</p>`;
      return;
    }
    drawHead(p);
    const first = !cards[tab];
    if (first) {
      cards[tab] = tab === LISTING ? listingCard({ product: open })
        : tab === PICTURES ? picturesCard({ product: open, platforms: data.platforms })
          : videosCard({ product: open, platforms: data.platforms });
    }
    const card = cards[tab];
    if (!card.el.isConnected) part("body").replaceChildren(card.el);
    const other = !first && card.product() !== open;
    if (other && card.unsaved() && !window.confirm("还有没保存的修改，换商品会丢掉。继续吗？")) {
      open = card.product();
      history.replaceState({}, "", address(tab, open));
      emit("place");
      drawHead(data.products.find((x) => x.product_id === open));
      return;
    }
    await (other ? card.open(open) : card.refresh());
  }

  const load = async () => {
    try {
      data = await api.getStudio();
    } catch (e) { part("head").innerHTML = "<h1>商品素材</h1>"; renderErrorState(part("body"), e, load); return; }
    if (page.isConnected) await show();
  };

  // One change to the list; the cards in memory then hear of it. `was` is the ID the product had.
  async function change(button, call, done, was) {
    button.disabled = true;
    say("");
    try {
      data = await call();
    } catch (e) {
      if (isAuthError(e)) requestLogin();
      const all = (e.data && e.data.errors) || [];
      say(all.length > 1 ? all.join(" ") : e.message);
      button.disabled = false;
      return;
    }
    if (!page.isConnected) return;
    drawShelf();
    say(done, true);
    const id = data.product_id || undefined;
    for (const key of Object.keys(cards)) {
      const card = cards[key];
      if (!has(key)) { card.el.remove(); delete cards[key]; }
      else if (was && was !== id && card.product() === was) await (id ? card.moved(id) : card.open(null));
      else await card.refresh();
    }
  }

  const productOf = (node) => {
    const row = node.closest("[data-product]");
    return row && data.products.find((p) => p.product_id === row.dataset.product && p.platform === row.dataset.platform);
  };

  page.addEventListener("change", (e) => {
    if (e.target.name !== "platform" || !e.target.closest("#make")) return;
    const { id_label: label } = platformOf(data, e.target.value);
    page.querySelector("#make [data-id-label]").textContent = label;
    page.querySelector("#st_new_id").placeholder = `${label}，可以不填`;
  });

  page.addEventListener("submit", (e) => {
    if (!e.target.matches("[data-form]")) return;
    e.preventDefault();
    const values = Object.fromEntries(new FormData(e.target));
    const button = e.target.querySelector("[type=submit]");
    const p = productOf(e.target);
    if (p) { change(button, () => api.editStudioProduct(p, values), "已保存。", p.product_id); return; }
    if (!values.name.trim()) { say("先写商品名称。"); page.querySelector("#sku").focus(); return; }
    flare(0.6);
    change(button, () => api.addStudioProduct(values), `已添加「${values.name.trim()}」。`);
  });

  page.addEventListener("click", (e) => {
    const go = e.target.closest("[data-open], [data-shelf]");
    if (go) {
      if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
      e.preventDefault();
      if (go.dataset.open) {
        const p = productOf(go);
        tab = go.dataset.open;
        if (p) open = p.product_id;
      } else open = null;
      history.pushState({}, "", address(tab, open));
      emit("place");
      say("");
      show();
      window.scrollTo(0, 0);
      return;
    }
    const button = e.target.closest("#shelf [data-do]");
    if (!button) return;
    const p = productOf(button);
    const row = button.closest("li");
    if (button.dataset.do === "edit") {
      row.innerHTML = editHTML(data, p);
      row.querySelector(p.no_id ? "[name=product_id]" : "[name=name]").focus();
    } else if (button.dataset.do === "cancel") {
      row.outerHTML = rowHTML(p, data);
    } else if (window.confirm(`删除「${p.name}」？它的文案、商品事实、评论、照片和视频会一起删除，不能恢复。`)) {
      change(button, () => api.deleteStudioProduct(p), `已删除「${p.name}」。`, p.product_id);
    }
  });

  await load();
}
