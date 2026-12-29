// ===========================================================================
// studio_videos.js — 商品素材: the 商品视频 card, with the products of every platform.
//
// A video is put together from the finished pictures of 商品图片 and clips the seller filmed. The
// server says what each store's video shows and what is missing, and makes it after a click, in
// the background. No model is called; the seller uploads the finished file to the store by hand.
//
// The clips and the stores are drawn apart, so a finished video never clears what is being typed.
// ===========================================================================
import * as api from "../api.js";
import { esc } from "../components.js";
import { isAuthError, ownerOr, requestLogin } from "../errors.js";

const POLL_MS = 2500;
const keyOf = (p) => `${p.platform}:${p.product_id}`;      // the same ID may be on two platforms
const TIPS = ["拍商品用起来的样子、打开和关上、拿在手里有多大，每段几秒就够。",
  "手机竖着拍适合 TikTok Shop 和 Shopify，横着拍适合 Amazon。",
  "iPhone 拍之前先关掉 HDR，不然颜色会不准：设置 → 相机 → 录制视频 → HDR 视频。",
  "光线要亮，手要稳，画面里不要出现别的品牌。",
  "声音会去掉，视频里不放音乐。"];

// ---- 1. the clips ------------------------------------------------------------------
function clipHTML(c, i, w) {
  const field = (name, label, value, hint) => `<label class="field-label">${label}<input class="field-input" name="${name}"
      value="${esc(value)}" autocomplete="off" ${name === "caption" ? `placeholder="Leakproof lid"` : `inputmode="decimal"`}></label>${hint || ""}`;
  return `<li class="acq-photo" data-clip="${esc(c.id)}">
      <img src="${esc(api.studioClipURL(w.product, c.id))}" alt="${esc(c.name)}" loading="lazy">
      <div class="acq-photo-name">${esc(c.name)} <span class="muted acq-id">${esc(c.seconds)} 秒，${esc(c.size[0])} × ${esc(c.size[1])}</span></div>
      ${field("start", "从第几秒开始", c.start)}
      ${field("length", "用几秒", c.length)}
      ${field("caption", `字幕（英文）<span class="field-optional">选填</span>`, c.caption)}
      ${c.problems.length ? `<ul class="acq-problems">${c.problems.map((p) => `<li class="acq-why">${esc(p)}</li>`).join("")}</ul>` : ""}
      <p class="acq-photo-acts">${i ? `<button type="button" class="link-btn" data-do="up">往前移</button>` : ""}
        <button type="button" class="link-btn acq-del" data-do="remove">删除</button></p></li>`;
}

function clipsHTML(w) {
  const left = w.limits.max_clips - w.clips.length;
  return `<h3 class="acq-sub">1. 手机视频 <span class="field-optional">选填</span></h3>
    <details class="acq-more"><summary>拍什么</summary>
      <ul class="acq-notes">${TIPS.map((t) => `<li>${esc(t)}</li>`).join("")}</ul></details>
    ${left > 0 && w.tool ? `<div class="acq-tools"><label class="acq-inline">添加视频
        <input type="file" class="field-input" data-files multiple accept="video/mp4,video/quicktime,.mp4,.mov"></label>
      <span class="muted acq-id">MP4 或 MOV，每段最多 ${esc(w.limits.max_clip_mb)} MB、${esc(w.limits.max_clip_seconds)} 秒，还能加 ${esc(left)} 段。HDR 视频不能用。</span></div>` : ""}
    <p class="muted acq-id" data-progress role="status"></p>
    ${w.clips.length ? `<form novalidate><ul class="acq-photos">${w.clips.map((c, i) => clipHTML(c, i, w)).join("")}</ul>
      <p class="muted acq-id">视频按这个顺序放。字幕里的数字和功能必须在「商品图片」的商品事实里。</p>
      <button type="submit" class="ghost-btn acq-go">保存并检查</button></form>` : ""}`;
}

// ---- 2. a video for each store --------------------------------------------------------
function sceneHTML(s, store, w) {
  const src = s.kind === "clip" ? api.studioClipURL(w.product, s.id)
    : api.acqPictureURL(w.product, store.key, s.at, s.key);
  const clip = s.kind === "clip" && w.clips.find((c) => c.id === s.id);
  return `<li><img src="${esc(src)}" alt="${esc(clip ? clip.name : s.name)}" loading="lazy">
      <span class="acq-id">${clip ? "视频" : "图片"} ${esc(s.seconds)} 秒</span></li>`;
}

function videoHTML(s, w) {
  const v = s.video;
  const src = api.studioVideoURL(w.product, s.key, v.key || "");
  const ready = v.made ? `<div class="st-video${s.shape[0] > s.shape[1] ? " st-wide" : ""}">
      <video controls playsinline preload="metadata" src="${esc(src)}"></video></div>
      <p class="muted acq-id">${esc(v.seconds)} 秒，${esc(v.mb)} MB。</p>
      ${v.old ? `<p class="acq-why">照片、文字或手机视频后来改过，这个视频还是以前的。</p>` : ""}` : "";
  const label = v.state === "making" ? (v.waits ? "正在排队…" : "正在做…") : v.made ? "重新做" : `做 ${s.label} 的视频`;
  const can = w.tool && !s.why && v.state !== "making" && !w.stores.some((x) => x.video.state === "making");
  return `${v.error ? `<p class="acq-why" role="alert">${esc(v.error)}</p>` : ""}${ready}
    ${v.state === "making" ? `<p class="muted" role="status">${v.waits ? esc(v.waits) : "正在做视频，一般要一两分钟。你可以先做别的，做好了会留在这里。"}</p>` : ""}
    <div class="acq-tools">
      ${v.made ? `<a class="${v.old ? "ghost-btn" : "run-btn"}" href="${esc(`${src}&download=1`)}" download>下载这个视频</a>` : ""}
      ${v.made && !v.old ? "" : `<button type="button" class="run-btn" data-do="make" data-key="${esc(s.key)}"${can ? "" : " disabled"}>${esc(label)}</button>`}</div>`;
}

function storesHTML(w, key) {
  const s = w.stores.find((x) => x.key === key) || w.stores[0];
  const photos = `<a href="/studio/pictures?product=${encodeURIComponent(w.product.product_id)}" data-nav>商品图片</a>`;
  return `<h3 class="acq-sub">2. 每个平台的视频</h3>
    <div class="tabs acq-filter">${w.stores.map((x) => `<button type="button" class="tab${x === s ? " on" : ""}"
      data-store="${esc(x.key)}" aria-pressed="${x === s}">${esc(x.label)}${x.video.made ? " ✓" : ""}</button>`).join("")}</div>
    ${w.photos ? "" : `<p class="acq-why">这个商品还没有照片。先到${photos}上传照片，视频会用那里做好的图片。</p>`}
    ${s.why && w.photos ? `<p class="acq-why">${esc(s.why)}</p>` : ""}
    ${s.scenes.length ? `<p class="muted">${s.why ? "现在有" : "视频会这样放，一共"} ${esc(s.seconds)} 秒，${s.shape[0] > s.shape[1] ? "横屏" : "竖屏"}：</p>
      <ol class="st-scenes">${s.scenes.map((x) => sceneHTML(x, s, w)).join("")}</ol>` : ""}
    ${s.left_out.length ? `<details class="acq-more"><summary>没有放进来的 ${esc(s.left_out.length)} 项</summary>
      <ul class="acq-notes">${s.left_out.map((x) => `<li><b>${esc(x.what)}</b><div class="acq-why acq-id">${esc(x.why)}</div></li>`).join("")}</ul></details>` : ""}
    ${s.unused && w.photos ? `<p class="muted acq-id">还有 ${esc(s.unused)} 张图没有做成，原因写在${photos}的 ${esc(s.label)} 那一套下面。</p>` : ""}
    ${videoHTML(s, w)}
    <ul class="acq-notes muted acq-id">${s.notes.map((n) => `<li>${esc(n)}</li>`).join("")}</ul>
    <p class="muted acq-id"><a class="acq-link" href="${esc(s.source)}" target="_blank" rel="noopener">${esc(s.label)} 的视频规则</a>
      下载后请自己上传到店铺，App 不会改动你的商品页。</p>`;
}

// ---------------------------------------------------------------------------
// `platforms` are [{key, label}]; `product` is the ID to open first when it is in the list.
export function videosCard({ platforms, product }) {
  const el = Object.assign(document.createElement("section"), { className: "card acq-videos" });
  el.innerHTML = `<h2 class="acq-h">商品视频</h2>
    <p class="muted">用做好的商品图片和你自己拍的手机视频，给每个平台拼一段视频。商品永远是照片里的真实样子，不用 AI，也不收费。视频只存在这台服务器上。</p>
    <div class="field"><label class="field-label" for="acqVideos">商品</label>
      <select class="field-input" id="acqVideos"></select></div>
    <div class="acq-msg" role="alert"></div>
    <div data-part="tool"></div><div data-part="clips"></div><div data-part="stores"></div>
    <div class="acq-tools"><button type="button" class="link-btn acq-del" data-do="delete" hidden>删除这个商品的视频</button></div>`;
  const part = (name) => el.querySelector(`[data-part="${name}"]`);
  const pick = el.querySelector("select");
  const msg = el.querySelector(".acq-msg");
  let products = [];
  let work = null;
  let store = "";
  let touched = false;               // clip settings typed and not saved
  let busy = false;
  let timer = null;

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

  // While a video is being made the card asks again, as long as somebody can see it.
  function watch() {
    clearTimeout(timer);
    if (!work || !work.stores.some((s) => s.video.state === "making")) return;
    timer = setTimeout(async () => {
      if (!el.isConnected || busy) { if (el.isConnected) watch(); return; }
      const id = pick.value;
      try {
        const next = await api.getStudioVideos(work.product);
        if (id === pick.value && !busy) show(next, false);
      } catch (e) { if (isAuthError(e)) { requestLogin(); return; } watch(); }
    }, POLL_MS);
  }

  // `clips` redraws the form too. Playing goes on when nothing about the videos has changed.
  function show(next, clips = true) {
    const before = work && JSON.stringify([work.stores, store]);
    work = next;
    // How to install it is only sent to the owner.
    part("tool").innerHTML = work.tool ? "" : `<div class="acq-why"><p>${work.install.length
      ? "这台服务器还没有安装做视频的工具 ffmpeg。装好以后就能用："
      : ownerOr("", "这个站点还没有装好做视频的工具，要由站点所有者来装。照片和片段可以先准备好。", "no_video_tool")}</p>
      <ul class="acq-notes">${work.install.map((t) => `<li>${esc(t)}</li>`).join("")}</ul></div>`;
    if (clips) {
      part("clips").innerHTML = clipsHTML(work);
      touched = false;
    }
    if (JSON.stringify([work.stores, store]) !== before || clips) part("stores").innerHTML = storesHTML(work, store);
    el.querySelector('[data-do="delete"]').hidden = !work.clips.length && !work.stores.some((s) => s.video.made);
    watch();
  }

  async function load(clips = true) {
    const key = pick.value;
    const p = products.find((x) => keyOf(x) === key);
    if (!p) return;
    try {
      const next = await api.getStudioVideos(p);
      if (key !== pick.value) return;
      if (!work) store = p.platform;
      show(next, clips);
    } catch (e) { fail(e); }
  }

  async function refresh() {
    try {
      const lists = await Promise.all(platforms.map((x) => api.getStudioVideoProducts(x.key)));
      products = lists.flatMap((l, i) => l.products.map((p) => (
        { ...p, platform: platforms[i].key, label: platforms[i].label })));
    } catch (e) { fail(e); return; }
    const first = products.find((p) => p.product_id === product);
    const keep = pick.value || (first && keyOf(first));
    pick.innerHTML = products.map((p) => `<option value="${esc(keyOf(p))}"${keyOf(p) === keep ? " selected" : ""}>${
      esc(`${p.name}（${p.label}${p.photos ? `，${p.photos} 张照片` : ""}${p.videos ? `，${p.videos} 个视频` : ""}）`)}</option>`).join("");
    // The pictures may have changed on the other tab, so the plan is always read again.
    if (work && keyOf(work.product) !== pick.value) { work = null; touched = false; }
    await load(!touched);
  }

  // One change at a time; what comes back is the whole page of this product.
  async function change(call, clips = true) {
    if (busy) return null;
    busy = true;
    el.setAttribute("aria-busy", "true");
    say("");
    const id = pick.value;
    try {
      const next = await call();
      if (id === pick.value) show(next, clips);
      return next;
    } catch (e) {
      fail(e);
      return null;
    } finally {
      busy = false;
      el.removeAttribute("aria-busy");
      watch();
    }
  }

  const typed = () => [...el.querySelectorAll("[data-clip]")].map((row) => ({
    id: row.dataset.clip, ...Object.fromEntries([...row.querySelectorAll("input")].map((x) => [x.name, x.value])) }));

  async function upload(files) {
    if (busy) return;
    if (touched && !window.confirm("还有没保存的修改，添加视频会丢掉。继续吗？")) { show(work); return; }
    const target = work.product;
    const failed = [];
    busy = true;
    say("");
    let next = null;
    for (const [i, file] of files.entries()) {
      const line = part("clips").querySelector("[data-progress]");
      if (line) line.textContent = `正在上传第 ${i + 1} / ${files.length} 段，请不要关掉页面…`;
      if (file.size > work.limits.max_clip_mb * 1024 * 1024) {
        failed.push(`${file.name}：超过 ${work.limits.max_clip_mb} MB。请先在手机里剪短，或者用 1080p 拍。`);
        continue;
      }
      try {
        next = await api.addStudioClip(target, file);
      } catch (e) {
        if (isAuthError(e)) { requestLogin(); break; }
        failed.push(`${file.name}：${e.message}`);
      }
    }
    busy = false;
    if (pick.value === keyOf(target)) show(next || work);
    if (failed.length) say(failed.join(" "));
  }

  el.addEventListener("change", (e) => {
    if (e.target === pick) {
      if (touched && !window.confirm("还有没保存的修改，换商品会丢掉。继续吗？")) {
        pick.value = keyOf(work.product);
        return;
      }
      say("");
      work = null;
      touched = false;
      load();
    } else if (e.target.matches("[data-files]") && e.target.files.length) upload([...e.target.files]);
  });

  part("clips").addEventListener("input", (e) => { if (!e.target.matches("[data-files]")) touched = true; });

  el.addEventListener("submit", async (e) => {
    e.preventDefault();
    e.stopPropagation();
    const next = await change(() => api.saveStudioClips(work.product, typed()));
    if (next) say(next.clips.some((c) => c.problems.length) ? "已保存。有的字幕要改，已经标在下面。" : "已保存。", true);
  });

  el.addEventListener("click", async (e) => {
    const tab = e.target.closest("[data-store]");
    if (tab) { store = tab.dataset.store; part("stores").innerHTML = storesHTML(work, store); return; }
    const button = e.target.closest("[data-do]");
    if (!button || !work) return;
    const act = button.dataset.do;
    const row = button.closest("[data-clip]");
    if (act === "up") {
      const rows = typed();
      const at = rows.findIndex((r) => r.id === row.dataset.clip);
      rows.splice(at - 1, 0, ...rows.splice(at, 1));
      change(() => api.saveStudioClips(work.product, rows));
    } else if (act === "remove") {
      const clip = work.clips.find((c) => c.id === row.dataset.clip);
      if (window.confirm(`删除视频「${clip.name}」？${touched ? "没保存的修改也会丢掉。" : ""}`)) {
        change(() => api.deleteStudioClip(work.product, clip.id));
      }
    } else if (act === "make") {
      if (touched && !window.confirm("还有没保存的修改，不会用在这个视频里。继续吗？")) return;
      change(() => api.makeStudioVideo(work.product, button.dataset.key), false);
    } else if (act === "delete" && window.confirm("删除这个商品的全部手机视频和做好的视频？照片会留着。删除后不能恢复。")) {
      if (await change(() => api.deleteStudioVideos(work.product))) refresh();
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
      touched = false;
      pick.replaceChildren();
      say("");
      await refresh();
    },
    // The open product has another ID now; clip settings typed but not saved stay.
    async moved(id) {
      if (!touched) { await card.open(id); return; }
      product = id;
      work.product = { ...work.product, product_id: id };
      pick.replaceChildren();
      await refresh();
    },
  };
  return card;
}
