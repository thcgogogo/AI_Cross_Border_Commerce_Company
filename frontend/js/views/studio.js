// ===========================================================================
// studio.js — 商品素材 (/studio): writing a product's listing text and making its pictures.
//
// A section of its own. The products of the 产品成本表 are in its list from the start; others are
// added here, with a name and no costs, also before they are in the store. Three cards do the
// work: Listing 改进 (studio_listing.js, Amazon), 商品图片 (studio_pictures.js) and 商品视频
// (studio_videos.js). They stay in memory while the seller changes tabs, so typed text is never lost.
// ===========================================================================
import * as api from "../api.js";
import { esc, pageHead, skeletonCard, tabsHTML } from "../components.js";
import { isAuthError, renderErrorState, requestLogin } from "../errors.js";
import { listingCard } from "./studio_listing.js";
import { picturesCard } from "./studio_pictures.js";
import { videosCard } from "./studio_videos.js";

const LISTING = "listing";
const PICTURES = "pictures";
const VIDEOS = "videos";
const TABS = [{ key: LISTING, label: "Listing 改进" }, { key: PICTURES, label: "商品图片" },
  { key: VIDEOS, label: "商品视频" }];
const AMAZON = "amazon";            // the only platform with rules for the text

// `p` is the product to change; without one the form adds a product.
function formHTML(data, p) {
  const id = p ? `st_${p.product_id}` : "st_new";
  const label = (key) => data.platforms.find((x) => x.key === key).id_label;
  const now = p ? p.platform : data.platforms[0].key;
  return `<form novalidate data-form>
      <div class="acq-grid">
        ${p ? "" : `<div class="field"><label class="field-label" for="${id}_platform">平台</label>
          <select class="field-input" id="${id}_platform" name="platform">${data.platforms.map((x) =>
    `<option value="${esc(x.key)}">${esc(x.label)}</option>`).join("")}</select></div>`}
        <div class="field"><label class="field-label" for="${id}_name">商品名称</label>
          <input class="field-input" id="${id}_name" name="name" maxlength="255" autocomplete="off" value="${esc(p ? p.name : "")}">
          <span class="muted acq-hint">写清楚是什么，例如 500 毫升不锈钢保温杯</span></div>
        <div class="field"><label class="field-label" for="${id}_id"><span data-id-label>${esc(label(now))}</span> <span class="field-optional">选填</span></label>
          <input class="field-input" id="${id}_id" name="product_id" autocomplete="off" value="${esc(p && !p.no_id ? p.product_id : "")}">
          <span class="muted acq-hint">还没有上架就先不填，上架以后再补</span></div></div>
      <div class="acq-tools"><button type="submit" class="${data.products.length ? "ghost-btn" : "run-btn"}">${p ? "保存" : "添加"}</button>
        ${p ? `<button type="button" class="link-btn" data-do="cancel">取消</button>` : ""}</div></form>`;
}

function rowHTML(p, data) {
  const { id_label: label } = data.platforms.find((x) => x.key === p.platform);
  return `<li data-platform="${esc(p.platform)}" data-product="${esc(p.product_id)}">
      <b>${esc(p.name)}</b> <span class="muted acq-id">${esc(p.platform_label)}，${p.no_id
    ? `还没有${label === "ASIN" ? " ASIN" : esc(label)}` : `${esc(label)} ${esc(p.product_id)}`}</span>
      ${p.in_sheet ? `<span class="muted acq-id">来自「获客」的 <a href="/acquisition" data-nav>产品成本表</a></span>`
    : `<button type="button" class="link-btn" data-do="edit">${p.no_id ? `填 ${esc(label)}` : "修改"}</button>
        <button type="button" class="link-btn acq-del" data-do="remove">删除</button>`}</li>`;
}

function productsHTML(data) {
  const n = data.products.length;
  return `<h2 class="acq-h">${n ? "商品" : "先添加一个商品"}</h2>
    <p class="muted">不用填成本，还没有上架的商品也可以加。「获客」产品成本表里的商品会自动出现在这里。</p>
    <div class="acq-msg" role="alert"></div>
    ${n ? `<details class="acq-more" data-part="list"><summary>全部商品（${esc(n)} 个）</summary>
      <ul class="st-products">${data.products.map((p) => rowHTML(p, data)).join("")}</ul></details>
      <details class="acq-more" data-part="add"><summary>添加商品</summary>${formHTML(data)}</details>` : formHTML(data)}`;
}

// ---------------------------------------------------------------------------
export async function mount(el, ctx) {
  let tab = TABS.some((t) => t.key === ctx.params.tab) ? ctx.params.tab : LISTING;
  let data = null;
  const wanted = new URLSearchParams(location.search).get("product");
  const cards = {};

  el.innerHTML = `<div class="page acq">
    ${pageHead("商品素材", "给商品写标题和五点描述，用你自己拍的照片做整套图片和视频。你检查以后，自己复制或上传到店铺。")}
    <section class="card" id="stProducts" hidden></section>
    <div id="stTabs"></div><div id="stBody">${skeletonCard()}</div></div>`;
  const list = el.querySelector("#stProducts");
  const tabs = el.querySelector("#stTabs");
  const body = el.querySelector("#stBody");

  const has = (key, id) => data.products.some((p) => (key !== LISTING || p.platform === AMAZON)
    && (id === undefined || p.product_id === id));

  // Shows the tab. `id` is a product to open in it, unless that would lose typed text.
  async function show(id) {
    tabs.innerHTML = data.products.length ? tabsHTML(TABS, tab) : "";
    if (!data.products.length) { body.replaceChildren(); return; }
    if (!has(tab)) {
      body.innerHTML = `<section class="card"><p class="muted">Listing 改进按 Amazon 的规则写和检查，现在只能用于 Amazon 的商品。请在上面添加一个，或者去「商品图片」。</p></section>`;
      return;
    }
    const first = !cards[tab];
    if (first) {
      cards[tab] = tab === LISTING ? listingCard({ product: id })
        : tab === PICTURES ? picturesCard({ product: id, platforms: data.platforms })
          : videosCard({ product: id, platforms: data.platforms });
    }
    const card = cards[tab];
    if (!card.el.isConnected) body.replaceChildren(card.el);
    const follow = !first && id && has(tab, id) && card.product() !== id && !card.unsaved();
    await (follow ? card.open(id) : card.refresh());
  }

  function drawList(open = "") {
    list.hidden = false;
    list.innerHTML = productsHTML(data);
    const part = open && list.querySelector(`[data-part="${open}"]`);
    if (part) part.open = true;
  }

  const load = async () => {
    try {
      data = await api.getStudio();
    } catch (e) { renderErrorState(body, e, load); return; }
    if (!body.isConnected) return;
    drawList();
    await show(wanted || undefined);
  };

  function say(text, ok = false) {
    const msg = list.querySelector(".acq-msg");
    msg.textContent = text;
    msg.className = `acq-msg ${ok ? "form-ok" : "form-error"}`;
  }

  // One change to the list; every card then shows the new list, and the open one `id`.
  async function change(button, call, open, done, was) {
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
    drawList(open);
    say(done, true);
    const id = data.product_id || undefined;
    for (const key of Object.keys(cards)) {
      const card = cards[key];
      if (!has(key)) { card.el.remove(); delete cards[key]; }
      else if (was && was !== id && card.product() === was) await (id ? card.moved(id) : card.open(null));
      else await card.refresh();
    }
    await show(id);
  }

  const productOf = (node) => {
    const row = node.closest("[data-product]");
    return row && data.products.find((p) => p.product_id === row.dataset.product && p.platform === row.dataset.platform);
  };

  list.addEventListener("change", (e) => {
    if (e.target.name !== "platform") return;
    const { id_label: label } = data.platforms.find((x) => x.key === e.target.value);
    e.target.form.querySelector("[data-id-label]").textContent = label;
  });

  list.addEventListener("submit", (e) => {
    e.preventDefault();
    const values = Object.fromEntries(new FormData(e.target));
    const button = e.target.querySelector("[type=submit]");
    const p = productOf(e.target);
    if (p) change(button, () => api.editStudioProduct(p, values), "list", "已保存。", p.product_id);
    else change(button, () => api.addStudioProduct(values), "", `已添加「${values.name.trim()}」。`);
  });

  list.addEventListener("click", (e) => {
    const button = e.target.closest("[data-do]");
    if (!button) return;
    const p = productOf(button);
    if (button.dataset.do === "edit") {
      const row = button.closest("li");
      row.innerHTML = formHTML(data, p);
      row.querySelector(p.no_id ? "[name=product_id]" : "[name=name]").focus();
    } else if (button.dataset.do === "cancel") {
      button.closest("li").outerHTML = rowHTML(p, data);
    } else if (window.confirm(`删除「${p.name}」？它的文案、商品事实、评论、照片和视频会一起删除，不能恢复。`)) {
      change(button, () => api.deleteStudioProduct(p), "list", `已删除「${p.name}」。`, p.product_id);
    }
  });

  tabs.addEventListener("click", (e) => {
    const button = e.target.closest(".tab");
    if (!button || button.dataset.tab === tab) return;
    const id = cards[tab] && cards[tab].product();
    tab = button.dataset.tab;
    history.replaceState({}, "", tab === LISTING ? "/studio" : `/studio/${tab}`);
    show(id);
  });

  await load();
}
