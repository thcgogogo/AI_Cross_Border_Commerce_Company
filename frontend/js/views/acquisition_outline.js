// ===========================================================================
// acquisition_outline.js — 获客, 商品图片: the editor for a product's outline.
//
// The server proposes an outline (white where the product is). Here the seller corrects it on
// the photo: click background away, rub out, paint back, or draw around the product. Nothing
// is guessed after that: what is saved is exactly what is shown.
//
// The mask is one byte per pixel at the size of the photo shown, which is the size the server
// works at, so it is sent back unscaled.
// ===========================================================================
import { esc } from "../components.js";

const UNDO_STEPS = 20;
const SCRAP = 3;            // leftovers up to twice this wide go with the background
const TOOLS = [
  ["wand", "点掉背景", "点一下背景或影子，相连的相近颜色会一起去掉。去不干净就多点几下，或者调大「颜色范围」。"],
  ["erase", "擦掉", "涂掉不是商品的地方，比如影子、把手中间的空处。"],
  ["restore", "补回", "把误删的商品部分涂回来。"],
  ["ring", "圈出商品", "沿着商品边缘一下一下点，也可以按住描。点「圈好了」后，圈外的都会去掉。"],
  ["move", "移动画面", "放大以后，用它拖动画面。"],
];

const load = (url) => new Promise((done, failed) => {
  const image = new Image();
  image.onload = () => done(image);
  image.onerror = () => failed(new Error("照片没有加载出来，请关掉后再试一次。"));
  image.src = url;
});

function pixels(image, w, h) {
  const c = Object.assign(document.createElement("canvas"), { width: w, height: h });
  const ctx = c.getContext("2d", { willReadFrequently: true });
  ctx.drawImage(image, 0, 0, w, h);
  return ctx.getImageData(0, 0, w, h);
}

// How many marked pixels are within `r` of each pixel, along rows and then along columns:
// `test` decides from that number whether the pixel is marked next.
function sweep(marks, w, h, r, test) {
  let from = marks;
  for (const [n, step, lines, next] of [[w, 1, h, w], [h, w, w, 1]]) {
    const to = new Uint8Array(from.length);
    for (let l = 0; l < lines; l += 1) {
      const start = l * next;
      let sum = 0;
      for (let i = 0; i < Math.min(r, n); i += 1) sum += from[start + i * step];
      for (let i = 0; i < n; i += 1) {
        if (i + r < n) sum += from[start + (i + r) * step];
        if (i - r - 1 >= 0) sum -= from[start + (i - r - 1) * step];
        to[start + i * step] = test(sum, Math.min(n - 1, i + r) - Math.max(0, i - r) + 1) ? 1 : 0;
      }
    }
    from = to;
  }
  return from;
}
const grown = (marks, w, h, r) => sweep(marks, w, h, r, (sum) => sum > 0);
const shrunk = (marks, w, h, r) => sweep(marks, w, h, r, (sum, all) => sum === all);

// `save(blob)` stores the outline, `again()` asks the server for a new proposal and returns
// its address; both may throw.
export function outlineEditor({ name, photo, mask, save, again, close }) {
  const el = Object.assign(document.createElement("div"), { className: "acq-outline" });
  el.innerHTML = `<div class="acq-line-head"><h3 class="acq-sub field-label">检查轮廓：${esc(name)}</h3>
      <button type="button" class="link-btn" data-act="close">关闭</button></div>
    <p class="muted acq-id">红色的地方会变成白底。请看清楚影子有没有去掉，商品有没有缺。</p>
    <div class="acq-tools" role="group" aria-label="工具">${TOOLS.map(([key, label]) =>
    `<button type="button" class="tab" data-tool="${key}" aria-pressed="false">${label}</button>`).join("")}</div>
    <p class="muted acq-id" data-hint></p>
    <div class="acq-tools">
      <label class="acq-inline" data-for="wand">颜色范围 <input type="range" min="4" max="90" value="28" data-range="reach"></label>
      <label class="acq-inline" data-for="erase restore">画笔大小 <input type="range" min="1" max="60" value="6" data-range="brush"></label>
      <button type="button" class="ghost-btn" data-act="ring" data-for="ring">圈好了</button>
      <button type="button" class="link-btn" data-act="undo">撤销</button>
      <button type="button" class="link-btn" data-act="out">缩小</button>
      <button type="button" class="link-btn" data-act="in">放大</button>
      <label class="acq-inline"><input type="checkbox" data-act="white"> 看白底效果</label></div>
    <div class="acq-stage"><canvas aria-label="商品照片和轮廓"></canvas></div>
    <div class="acq-msg form-error" role="alert"></div>
    <div class="acq-tools">
      <button type="button" class="run-btn" data-act="save">保存轮廓</button>
      <button type="button" class="link-btn" data-act="again">让 App 重新找轮廓</button></div>`;
  const canvas = el.querySelector("canvas");
  const ctx = canvas.getContext("2d");
  const msg = el.querySelector(".acq-msg");
  let w = 0;
  let h = 0;
  let src = null;               // the photo's pixels
  let on = null;                // 1 where the product is
  let steps = [];
  let tool = "wand";
  let zoom = 1;
  let white = false;
  let ring = [];                // the points drawn around the product
  let last = null;              // where the finger or mouse was, while it is down

  function paint(x0 = 0, y0 = 0, x1 = w, y1 = h) {
    x0 = Math.max(0, Math.floor(x0)); y0 = Math.max(0, Math.floor(y0));
    x1 = Math.min(w, Math.ceil(x1)); y1 = Math.min(h, Math.ceil(y1));
    if (x1 <= x0 || y1 <= y0) return;
    const part = ctx.createImageData(x1 - x0, y1 - y0);
    for (let y = y0, o = 0; y < y1; y += 1) {
      for (let x = x0; x < x1; x += 1, o += 4) {
        const i = y * w + x;
        const s = i * 4;
        const keep = on[i];
        for (let c = 0; c < 3; c += 1) {
          part.data[o + c] = keep ? src[s + c] : white ? 255 : src[s + c] * 0.35 + [230, 30, 80][c] * 0.65;
        }
        part.data[o + 3] = 255;
      }
    }
    ctx.putImageData(part, x0, y0);
  }

  function drawRing() {
    paint();
    if (!ring.length) return;
    ctx.beginPath();
    ring.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
    ctx.lineWidth = Math.max(2, w / 400);
    ctx.strokeStyle = "#0a5cff";
    ctx.stroke();
    ctx.fillStyle = "#0a5cff";
    ctx.fillRect(ring[0][0] - w / 150, ring[0][1] - w / 150, w / 75, w / 75);
  }

  const remember = () => { steps.push(on.slice()); if (steps.length > UNDO_STEPS) steps.shift(); };

  function stroke(from, to, value) {
    const r = Number(el.querySelector('[data-range="brush"]').value) / zoom * (w / 500);
    const n = Math.max(1, Math.ceil(Math.hypot(to[0] - from[0], to[1] - from[1]) / Math.max(1, r / 2)));
    for (let k = 0; k <= n; k += 1) {
      const cx = from[0] + (to[0] - from[0]) * k / n;
      const cy = from[1] + (to[1] - from[1]) * k / n;
      for (let y = Math.max(0, Math.ceil(cy - r)); y <= Math.min(h - 1, cy + r); y += 1) {
        const half = Math.sqrt(r * r - (y - cy) ** 2);
        const a = Math.max(0, Math.ceil(cx - half));
        const b = Math.min(w - 1, Math.floor(cx + half));
        if (b >= a) on.fill(value, y * w + a, y * w + b + 1);
      }
    }
    paint(Math.min(from[0], to[0]) - r - 1, Math.min(from[1], to[1]) - r - 1,
      Math.max(from[0], to[0]) + r + 2, Math.max(from[1], to[1]) + r + 2);
  }

  // Take away everything connected to one point that has nearly its colour.
  function wand([px, py]) {
    const start = Math.floor(py) * w + Math.floor(px);
    if (!on[start]) return;
    const reach = Number(el.querySelector('[data-range="reach"]').value);
    const [r, g, b] = src.subarray(start * 4, start * 4 + 3);
    const near = (i) => Math.max(Math.abs(src[i * 4] - r), Math.abs(src[i * 4 + 1] - g),
      Math.abs(src[i * 4 + 2] - b)) <= reach;
    const before = on.slice();
    const todo = [start];
    on[start] = 0;
    while (todo.length) {
      const i = todo.pop();
      const x = i % w;
      for (const j of [x > 0 ? i - 1 : -1, x < w - 1 ? i + 1 : -1, i - w, i + w]) {
        if (j >= 0 && j < on.length && on[j] && near(j)) { on[j] = 0; todo.push(j); }
      }
    }
    // The rim of a shadow is lighter than its middle and stays behind as a thin line. Thin
    // parts of the product away from this click are left alone.
    const beside = grown(before.map((v, i) => v && !on[i]), w, h, SCRAP * 2 + 1);
    const solid = grown(shrunk(on, w, h, SCRAP), w, h, SCRAP);
    for (let i = 0; i < on.length; i += 1) if (beside[i] && !solid[i]) on[i] = 0;
    paint();
  }

  function closeRing() {
    if (ring.length < 3) { msg.textContent = "至少要点三个点，才能圈出商品。"; return; }
    remember();
    const c = Object.assign(document.createElement("canvas"), { width: w, height: h });
    const area = c.getContext("2d", { willReadFrequently: true });
    area.beginPath();
    ring.forEach(([x, y], i) => (i ? area.lineTo(x, y) : area.moveTo(x, y)));
    area.closePath();
    area.fill();
    const got = area.getImageData(0, 0, w, h).data;
    for (let i = 0; i < on.length; i += 1) on[i] = got[i * 4 + 3] > 127 ? 1 : 0;
    ring = [];
    pick("erase");
    paint();
  }

  function pick(next) {
    tool = next;
    if (ring.length && tool !== "ring") { ring = []; paint(); }
    el.querySelectorAll("[data-tool]").forEach((b) => {
      b.classList.toggle("on", b.dataset.tool === tool);
      b.setAttribute("aria-pressed", String(b.dataset.tool === tool));
    });
    el.querySelectorAll("[data-for]").forEach((x) => { x.hidden = !x.dataset.for.split(" ").includes(tool); });
    el.querySelector("[data-hint]").textContent = TOOLS.find(([key]) => key === tool)[2];
    canvas.style.touchAction = tool === "move" ? "auto" : "none";
    canvas.style.cursor = tool === "move" ? "grab" : "crosshair";
  }

  function setZoom(next) {
    zoom = Math.min(4, Math.max(1, next));
    canvas.style.width = `${zoom * 100}%`;
    canvas.style.maxHeight = zoom === 1 ? "" : "none";
  }

  const at = (e) => {
    const box = canvas.getBoundingClientRect();
    return [(e.clientX - box.left) * w / box.width, (e.clientY - box.top) * h / box.height];
  };

  canvas.addEventListener("pointerdown", (e) => {
    if (!on || (e.pointerType === "mouse" && e.button !== 0)) return;
    msg.textContent = "";
    last = at(e);
    if (tool !== "move") { e.preventDefault(); canvas.setPointerCapture(e.pointerId); }
    if (tool === "move") {
      const stage = canvas.parentElement;
      last = [e.clientX + stage.scrollLeft, e.clientY + stage.scrollTop];
    } else if (tool === "wand") {
      remember();
      wand([Math.min(w - 1, Math.max(0, last[0])), Math.min(h - 1, Math.max(0, last[1]))]);
    } else if (tool === "ring") {
      ring.push(last);
      drawRing();
    } else {
      remember();
      stroke(last, last, tool === "restore" ? 1 : 0);
    }
  });
  canvas.addEventListener("pointermove", (e) => {
    if (!last) return;
    if (tool === "move") {
      if (e.pointerType !== "mouse") return;            // a finger scrolls by itself
      const stage = canvas.parentElement;
      stage.scrollLeft = last[0] - e.clientX;
      stage.scrollTop = last[1] - e.clientY;
      return;
    }
    const here = at(e);
    if (tool === "ring") {
      const [x, y] = ring[ring.length - 1];
      if (Math.hypot(here[0] - x, here[1] - y) > w / 120) { ring.push(here); drawRing(); }
    } else if (tool !== "wand") {
      stroke(last, here, tool === "restore" ? 1 : 0);
      last = here;
    }
  });
  ["pointerup", "pointercancel"].forEach((name_) => canvas.addEventListener(name_, () => { last = null; }));

  async function open(maskUrl) {
    try {
      const [a, b] = await Promise.all([load(photo), load(maskUrl)]);
      w = b.naturalWidth;
      h = b.naturalHeight;
      canvas.width = w;
      canvas.height = h;
      src = pixels(a, w, h).data;
      const m = pixels(b, w, h).data;
      on = new Uint8Array(w * h);
      for (let i = 0; i < on.length; i += 1) on[i] = m[i * 4] > 127 ? 1 : 0;
      steps = [];
      ring = [];
      pick(on.includes(1) ? "wand" : "ring");
      paint();
    } catch (e) { msg.textContent = e.message; }
  }

  async function act(button, name_) {
    if (name_ === "close") close();
    else if (name_ === "in") setZoom(zoom * 1.5);
    else if (name_ === "out") setZoom(zoom / 1.5);
    else if (name_ === "ring") closeRing();
    else if (name_ === "undo") {
      if (ring.length) { ring.pop(); drawRing(); } else if (steps.length) { on = steps.pop(); paint(); }
    } else if (on) {                                    // save or again: the server is asked
      msg.textContent = "";
      button.disabled = true;
      try {
        if (name_ === "again") {
          await open(await again());
        } else {
          const c = Object.assign(document.createElement("canvas"), { width: w, height: h });
          const out = c.getContext("2d").createImageData(w, h);
          for (let i = 0; i < on.length; i += 1) out.data.fill(on[i] ? 255 : 0, i * 4, i * 4 + 3);
          for (let i = 3; i < out.data.length; i += 4) out.data[i] = 255;
          c.getContext("2d").putImageData(out, 0, 0);
          await save(await new Promise((done) => c.toBlob(done, "image/png")));
        }
      } catch (e) { msg.textContent = e.message; } finally { button.disabled = false; }
    }
  }

  el.addEventListener("click", (e) => {
    const button = e.target.closest("button");
    if (!button) return;
    if (button.dataset.tool) pick(button.dataset.tool);
    else act(button, button.dataset.act);
  });
  el.querySelector('[data-act="white"]').addEventListener("change", (e) => {
    white = e.target.checked;
    if (on) drawRing();
  });
  pick("wand");
  setZoom(1);
  open(mask);
  return el;
}
