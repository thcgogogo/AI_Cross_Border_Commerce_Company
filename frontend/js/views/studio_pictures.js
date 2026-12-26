// ===========================================================================
// studio_pictures.js — 商品素材: the 商品图片 card, with the products of every platform.
//
// The seller uploads real photos, says what each one shows and checks the outline of the
// product. The server then plans a set of pictures per store and draws them. No model is
// called; the seller uploads the finished files to the store by hand.
//
// The three parts (photos, sizes and text, sets) are drawn apart, so a changed photo never
// clears what is being typed.
// ===========================================================================
import * as api from "../api.js";
import { esc } from "../components.js";
import { isAuthError, requestLogin } from "../errors.js";
import { outlineEditor } from "./studio_outline.js";

const HOW = { file: "文件自带的透明背景", white: "App 从白底里找的", plain: "App 从纯色背景里找的", hand: "你改过的" };
const TIPS = ["正对着商品拍一张，整个商品都在画面里，这张做主图。",
  "用纯色背景，和商品颜色分得开，光线均匀，影子越淡越好。",
  "再拍背面、侧面、细节、包装里的全部东西和使用场景，每个角度一张。",
  "不要加文字、logo 或边框。已经抠好的透明 PNG 最省事。"];

const keyOf = (p) => `${p.platform}:${p.product_id}`;      // the same ID may be on two platforms
const option = (value, label, now) => `<option value="${esc(value)}"${String(now ?? "") === String(value) ? " selected" : ""}>${esc(label)}</option>`;

// ---- 1. the photos ---------------------------------------------------------------
function outlineHTML(p) {
  const o = p.outline;
  if (o && o.ok) {
    return `<p class="acq-id"><span class="pill pill-done">轮廓已确认</span></p>
      <p><button type="button" class="link-btn" data-do="outline">修改</button>
        <button type="button" class="link-btn acq-del" data-do="no-outline">不抠图，用原照片</button></p>`;
  }
  return o ? `<p class="acq-id">轮廓待检查 <span class="muted">（${esc(HOW[o.how])}）</span></p>
      <p><button type="button" class="link-btn" data-do="outline">检查轮廓</button></p>`
    : `<p class="acq-id muted">背景太复杂，App 找不到轮廓</p>
      <p><button type="button" class="link-btn" data-do="outline">自己圈出商品</button></p>`;
}

function photoHTML(p, w) {
  const notes = [...p.warnings, p.twin && `和「${p.twin}」几乎一样`].filter(Boolean);
  return `<li class="acq-photo" data-photo="${esc(p.id)}">
      <img src="${esc(api.acqPhotoURL(w.product, p.id, "photo"))}" alt="${esc(p.name)}" loading="lazy">
      <div class="acq-photo-name">${p.main ? `<span class="pill pill-done">主图</span> ` : ""}${esc(p.name)}
        <span class="muted acq-id">${esc(p.original[0])} × ${esc(p.original[1])}</span></div>
      ${notes.length ? `<p class="acq-why acq-id">${esc(notes.join("，"))}</p>` : ""}
      <label class="field-label">角度<select class="field-input" data-set="angle">${option("", "请选", p.angle)}
        ${w.angles.map((a) => option(a.key, a.label, p.angle)).join("")}</select></label>
      <label class="field-label">后加的文字、logo、边框、水印<select class="field-input" data-set="marks">
        ${option("", "请选", p.marks)}${option("false", "没有", p.marks)}${option("true", "有", p.marks)}</select></label>
      ${outlineHTML(p)}
      <p class="acq-photo-acts">${p.main ? "" : `<button type="button" class="link-btn" data-do="main">用作主图</button>`}
        <button type="button" class="link-btn acq-del" data-do="remove">删除</button></p></li>`;
}

function photosHTML(w) {
  const left = w.limits.max_photos - w.photos.length;
  return `<h3 class="acq-sub">1. 真实照片</h3>
    <details class="acq-more"${w.photos.length ? "" : " open"}><summary>怎么拍</summary>
      <ul class="acq-notes">${TIPS.map((t) => `<li>${esc(t)}</li>`).join("")}</ul></details>
    ${left > 0 ? `<div class="acq-tools"><label class="acq-inline">添加照片
        <input type="file" class="field-input" data-files multiple accept="image/jpeg,image/png,image/webp"></label>
      <span class="muted acq-id">JPG、PNG 或 WebP，还能加 ${esc(left)} 张</span></div>` : ""}
    <p class="muted acq-id" data-progress role="status"></p>
    ${w.photos.length ? `<p class="muted acq-id">按清晰度、亮度和大小排好了，最好的在前面。</p>
      <ul class="acq-photos">${w.photos.map((p) => photoHTML(p, w)).join("")}</ul>` : ""}`;
}

// ---- 2. sizes and text -------------------------------------------------------------
const photoOptions = (w, now, none) => option("", none, now) + w.photos.map((p) => option(p.id, p.name, now)).join("");

function detailsHTML(w) {
  const d = w.details;
  const size = (key, label, more = "") => `<div class="field"><label class="field-label" for="acqP_${key}">${label}${more}</label>
      <input class="field-input" id="acqP_${key}" name="${key}" value="${esc(d[key])}" inputmode="decimal" autocomplete="off"></div>`;
  const optional = ' <span class="field-optional">选填</span>';
  const rows = Array.from({ length: w.limits.max_texts }, (_, i) => w.texts[i] || { text: "", photo: "", problems: [] });
  return `<h3 class="acq-sub">2. 尺寸和文字 <span class="field-optional">选填</span></h3>
    <p class="muted">填了才会有尺寸图和文字图。TikTok Shop 不允许图片上有文字，所以那一套里不会有。</p>
    <form novalidate>
      <div class="acq-five">${size("height", "高")}${size("width", "宽")}${size("depth", "深", optional)}
        <div class="field"><label class="field-label" for="acqP_unit">单位</label>
          <select class="field-input" id="acqP_unit" name="unit">${option("in", "英寸", d.unit)}${option("cm", "厘米", d.unit)}</select></div>
        <div class="field"><label class="field-label" for="acqP_size">尺寸图用</label>
          <select class="field-input" id="acqP_size" name="size_photo" data-photos="主图">${photoOptions(w, d.size_photo, "主图")}</select></div></div>
      ${rows.map((r, i) => `<div class="acq-text" data-text>
        <div class="field"><label class="field-label" for="acqP_t${i}">第 ${i + 1} 张文字图（英文）</label>
          <input class="field-input" id="acqP_t${i}" data-line value="${esc(r.text)}" autocomplete="off"
            ${i ? "" : `placeholder="Leakproof lid, tested upside down"`}></div>
        <div class="field"><label class="field-label" for="acqP_p${i}">配哪张照片</label>
          <select class="field-input" id="acqP_p${i}" data-photos="请选">${photoOptions(w, r.photo, "请选")}</select></div>
        ${r.problems.length ? `<ul class="acq-problems">${r.problems.map((p) => `<li class="acq-why">${esc(p)}</li>`).join("")}</ul>` : ""}</div>`).join("")}
      <div class="field"><label class="field-label" for="acqP_facts">商品事实${optional}</label>
        <textarea class="field-input" id="acqP_facts" name="facts" rows="3">${esc(w.facts.join("\n"))}</textarea>
        <span class="muted acq-hint">每行一条。图片文字里的数字和功能必须在商品事实里。${w.known.length
    ? `你在别处填过的 ${esc(w.known.length)} 条会自动用上。` : ""}</span></div>
      <button type="submit" class="ghost-btn acq-go">保存并检查</button>
    </form>`;
}

// ---- 3. the sets --------------------------------------------------------------------
const KIND = { main: "主图", size: "尺寸图", text: "文字图", photo: "照片" };

function pictureHTML(x, i, s, w) {
  const photo = w.photos.find((p) => p.id === x.photo);
  const cropped = s.square && x.kind === "photo" && !(photo.outline && photo.outline.ok) && photo.size[0] !== photo.size[1];
  const small = api.acqPictureURL(w.product, s.key, i, x.key);
  return `<li class="acq-photo"><a href="${esc(`${small}&full=1`)}" target="_blank" rel="noopener">
      <img src="${esc(small)}" alt="${esc(`${KIND[x.kind]}：${photo.name}`)}" loading="lazy"></a>
      <div class="acq-photo-name"><b>${KIND[x.kind]}</b> <span class="muted acq-id">${esc(x.name)}，${esc(x.size[0])} × ${esc(x.size[1])}</span></div>
      ${x.hints.length ? `<p class="acq-why acq-id">${esc(x.hints.join("，"))}</p>` : ""}
      ${cropped ? `<label class="acq-inline">裁剪位置 <input type="range" min="0" max="100" value="${esc(photo.crop)}" data-crop="${esc(photo.id)}"></label>` : ""}</li>`;
}

function storesHTML(w, key) {
  if (!w.photos.length) return "";
  const s = w.stores.find((x) => x.key === key) || w.stores[0];
  const name = (id) => (w.photos.find((p) => p.id === id) || {}).name;
  const advice = s.advised && s.pictures.length < s.advised
    ? `${esc(s.label)} 建议主图以外至少再放 ${esc(s.advised - 1)} 张，现在一共 ${esc(s.pictures.length)} 张。` : "";
  return `<h3 class="acq-sub">3. 每个平台的图</h3>
    <div class="tabs acq-filter">${w.stores.map((x) => `<button type="button" class="tab${x === s ? " on" : ""}"
      data-store="${esc(x.key)}" aria-pressed="${x === s}">${esc(x.label)} ${esc(x.pictures.length)}</button>`).join("")}</div>
    ${s.main ? `<p class="muted acq-id">主图请自己再看一眼：${esc(w.look.join("；"))}。</p>`
    : `<p class="acq-why">还没有主图：${esc((s.left_out.find((x) => x.what === "主图") || {}).why || "")}。</p>`}
    ${advice ? `<p class="muted acq-id">${advice}</p>` : ""}
    ${s.pictures.length ? `<ul class="acq-photos">${s.pictures.map((x, i) => pictureHTML(x, i, s, w)).join("")}</ul>` : ""}
    ${s.left_out.length ? `<details class="acq-more"><summary>没有放进来的 ${esc(s.left_out.length)} 项</summary>
      <ul class="acq-notes">${s.left_out.map((x) => `<li><b>${esc(x.what)}</b>${x.photo ? ` <span class="muted">${esc(name(x.photo))}</span>` : ""}
        <div class="acq-why acq-id">${esc(x.why)}</div></li>`).join("")}</ul></details>` : ""}
    <div class="acq-tools">${s.pictures.length ? `<button type="button" class="run-btn" data-do="zip" data-key="${esc(s.key)}">下载 ${esc(s.label)} 这一套</button>` : ""}
      <a class="acq-link" href="${esc(s.source)}" target="_blank" rel="noopener">${esc(s.label)} 的图片规则</a></div>
    <p class="muted acq-id">下载后请自己上传到店铺，App 不会改动你的商品页。</p>`;
}

// ---------------------------------------------------------------------------
// `platforms` are [{key, label}]; `product` is the ID to open first when it is in the list.
export function picturesCard({ platforms, product }) {
  const el = Object.assign(document.createElement("section"), { className: "card acq-pictures" });
  el.innerHTML = `<h2 class="acq-h">商品图片</h2>
    <p class="muted">上传你自己拍的照片，得到适合 Amazon、TikTok Shop 和 Shopify 的整套图片。商品永远是照片里的真实样子，不用 AI，也不收费。照片只存在这台服务器上。</p>
    <div class="field"><label class="field-label" for="acqPictures">商品</label>
      <select class="field-input" id="acqPictures"></select></div>
    <div class="acq-msg" role="alert"></div>
    <div data-part="photos"></div><div data-part="editor"></div>
    <div data-part="details"></div><div data-part="stores"></div>
    <div class="acq-tools"><button type="button" class="link-btn acq-del" data-do="delete" hidden>删除这个商品的照片和图片</button></div>`;
  const part = (name) => el.querySelector(`[data-part="${name}"]`);
  const pick = el.querySelector("select");
  const msg = el.querySelector(".acq-msg");
  let products = [];
  let work = null;
  let store = "";
  let touched = false;               // sizes or text typed and not saved
  let busy = false;

  function say(text, ok = false) {
    msg.textContent = text;
    msg.className = `acq-msg ${ok ? "form-ok" : "form-error"}`;
    if (text) msg.scrollIntoView({ block: "center" });
  }

  function fail(e) {
    if (isAuthError(e)) requestLogin();
    const all = (e.data && e.data.errors) || [];
    say(all.length > 1 ? all.join(" ") : e.message);
  }

  // `typed` redraws the form too; otherwise only its lists of photos follow.
  function show(next, typed = false) {
    work = next;
    part("photos").innerHTML = photosHTML(work);
    part("stores").innerHTML = storesHTML(work, store);
    el.querySelector('[data-do="delete"]').hidden = !work.photos.length;
    if (!work.photos.length) {
      part("details").innerHTML = "";
      touched = false;
    } else if (typed || !part("details").firstElementChild) {
      part("details").innerHTML = detailsHTML(work);
      touched = false;
    } else {
      part("details").querySelectorAll("[data-photos]").forEach((s) => {
        s.innerHTML = photoOptions(work, s.value, s.dataset.photos);
      });
    }
  }

  async function load() {
    const key = pick.value;
    const p = products.find((x) => keyOf(x) === key);
    if (!p) return;
    try {
      const next = await api.getAcqPictures(p.platform, p.product_id);
      if (key !== pick.value) return;
      part("editor").replaceChildren();
      store = p.platform;
      show(next, true);
    } catch (e) { fail(e); }
  }

  async function refresh() {
    try {
      const lists = await Promise.all(platforms.map((x) => api.getAcqPictureProducts(x.key)));
      products = lists.flatMap((l, i) => l.products.map((p) => (
        { ...p, platform: platforms[i].key, label: platforms[i].label })));
    } catch (e) { fail(e); return; }
    const first = products.find((p) => p.product_id === product);
    const keep = pick.value || (first && keyOf(first));
    pick.innerHTML = products.map((p) => option(keyOf(p),
      `${p.name}（${p.label}${p.photos ? `，${p.photos} 张照片` : ""}）`, keep)).join("");
    if (!work || keyOf(work.product) !== pick.value) await load();
  }

  // One change at a time; what comes back is the whole page of this product.
  async function change(call, typed = false) {
    if (busy) return null;
    busy = true;
    el.setAttribute("aria-busy", "true");
    say("");
    const id = pick.value;
    try {
      const next = await call();
      if (id === pick.value) show(next, typed);
      return next;
    } catch (e) {
      fail(e);
      if (id === pick.value && work) show(work);          // put changed lists back
      return null;
    } finally {
      busy = false;
      el.removeAttribute("aria-busy");
    }
  }

  async function upload(files) {
    const target = work.product;
    const failed = [];
    if (busy) return;
    busy = true;
    say("");
    let next = null;
    for (const [i, file] of files.entries()) {
      const line = part("photos").querySelector("[data-progress]");
      if (line) line.textContent = `正在处理第 ${i + 1} / ${files.length} 张，请不要关掉页面…`;
      try {
        next = await api.addAcqPhoto(target, file);
      } catch (e) {
        if (isAuthError(e)) { requestLogin(); break; }
        failed.push(`${file.name}：${e.message}`);
      }
    }
    busy = false;
    if (pick.value === keyOf(target)) show(next || work);
    if (failed.length) say(failed.join(" "));
    refresh();
  }

  function edit(photo) {
    const target = work.product;
    const address = (what, stamp) => api.acqPhotoURL(target, photo.id, what, stamp);
    const shut = () => {
      part("editor").replaceChildren();
      const back = el.querySelector(`[data-photo="${CSS.escape(photo.id)}"]`);
      if (back) back.scrollIntoView({ block: "center" });
    };
    const editor = outlineEditor({
      name: photo.name,
      photo: address("photo"),
      mask: address("outline", photo.outline ? photo.outline.file : "none"),
      close: shut,
      save: async (blob) => {
        const next = await api.saveAcqOutline(target, photo.id, blob);
        if (pick.value === keyOf(target)) show(next);
        shut();
      },
      again: async () => {
        const next = await api.suggestAcqOutline(target, photo.id);
        if (pick.value === keyOf(target)) show(next);
        const now = next.photos.find((p) => p.id === photo.id);
        if (!now.outline) throw new Error("App 在这张照片里找不到轮廓，请自己圈出商品。");
        return address("outline", now.outline.file);
      },
    });
    part("editor").replaceChildren(editor);
    editor.scrollIntoView({ block: "start" });
  }

  el.addEventListener("change", (e) => {
    const t = e.target;
    if (t === pick) {
      if (touched && !window.confirm("还有没保存的尺寸和文字，换商品会丢掉。继续吗？")) {
        pick.value = keyOf(work.product);
        return;
      }
      say("");
      work = null;
      touched = false;
      load();
      return;
    }
    if (t.matches("[data-files]")) { if (t.files.length) upload([...t.files]); return; }
    const id = t.dataset.crop || (t.closest("[data-photo]") || { dataset: {} }).dataset.photo;
    if (t.dataset.crop) change(() => api.setAcqPhoto(work.product, id, { crop: Number(t.value) }));
    else if (t.dataset.set === "angle") change(() => api.setAcqPhoto(work.product, id, { angle: t.value }));
    else if (t.dataset.set === "marks") {
      change(() => api.setAcqPhoto(work.product, id, { marks: t.value ? t.value === "true" : null }));
    }
  });

  part("details").addEventListener("input", () => { touched = true; });

  el.addEventListener("submit", async (e) => {
    e.preventDefault();
    e.stopPropagation();
    const form = e.target;
    const body = Object.fromEntries(new FormData(form));
    body.texts = [...form.querySelectorAll("[data-text]")].map((row) => ({
      text: row.querySelector("[data-line]").value, photo: row.querySelector("select").value }));
    const next = await change(() => api.saveAcqPictureDetails(work.product, body), true);
    if (next) say(next.texts.some((t) => t.problems.length) ? "已保存。有的文字要改，已经标在下面。" : "已保存。", true);
  });

  el.addEventListener("click", async (e) => {
    const tab = e.target.closest("[data-store]");
    if (tab) { store = tab.dataset.store; part("stores").innerHTML = storesHTML(work, store); return; }
    const button = e.target.closest("[data-do]");
    if (!button || !work) return;
    const act = button.dataset.do;
    const card = button.closest("[data-photo]");
    const photo = card && work.photos.find((p) => p.id === card.dataset.photo);
    if (act === "outline") edit(photo);
    else if (act === "no-outline") change(() => api.confirmAcqOutline(work.product, photo.id, false));
    else if (act === "main") change(() => api.setAcqPhoto(work.product, photo.id, { main: true }));
    else if (act === "remove" && window.confirm(`删除照片「${photo.name}」？`)) {
      if (await change(() => api.deleteAcqPhoto(work.product, photo.id))) { part("editor").replaceChildren(); refresh(); }
    } else if (act === "delete" && window.confirm("删除这个商品的全部照片、轮廓和图片文字？删除后不能恢复。")) {
      if (await change(() => api.deleteAcqPictures(work.product), true)) { part("editor").replaceChildren(); refresh(); }
    } else if (act === "zip") {
      button.disabled = true;
      const label = button.textContent;
      button.textContent = "正在生成图片…";
      try {
        const { blob, name } = await api.getAcqPictureSet(work.product, button.dataset.key);
        const link = Object.assign(document.createElement("a"), { href: URL.createObjectURL(blob), download: name });
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 60000);
      } catch (err) { fail(err); } finally { button.disabled = false; button.textContent = label; }
    }
  });

  const card = {
    el,
    refresh,
    product: () => pick.value.slice(pick.value.indexOf(":") + 1),
    unsaved: () => touched,
    // The list again, with one product opened.
    async open(id) {
      product = id;
      work = null;
      pick.replaceChildren();
      say("");
      await refresh();
    },
    // The open product has another ID now; sizes and text typed but not saved stay.
    async moved(id) {
      if (!touched) { await card.open(id); return; }
      product = id;
      work.product = { ...work.product, product_id: id };
      part("editor").replaceChildren();             // it would save to the old ID
      pick.replaceChildren();
      await refresh();
      show(work);
    },
  };
  return card;
}
