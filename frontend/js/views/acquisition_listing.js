// ===========================================================================
// acquisition_listing.js — 获客: the Listing 改进 card (Amazon).
//
// The seller types in the current text, the product facts and the reviews. Saving is free:
// Python checks the text and lists the searches it misses. 写新文案 starts a model in the
// background; this asks for the state until it is done, then shows the draft with every
// problem Python still finds. Everything is copied into Amazon by hand.
//
// The card is one element with its own listeners (data-do), kept while the page around it is
// drawn again, so typed text is never lost.
// ===========================================================================
import * as api from "../api.js";
import { esc } from "../components.js";
import { isAuthError, requestLogin } from "../errors.js";
import { day, money } from "./acquisition_ads.js";

const POLL_MS = 2500;
const BLANK = { title: "", highlights: "", bullets: [], facts: [], others: [], reviews: 0, left_out: 0 };

const problemsHTML = (list) => (list.length
  ? `<ul class="acq-problems">${list.map((p) => `<li class="${p.level === "must" ? "acq-why" : "muted"}">${esc(p.text)}</li>`).join("")}</ul>` : "");

// ---- 1. what the seller types in ------------------------------------------------
function formHTML(w) {
  const v = w.inputs || BLANK;
  const area = (name, label, value, rows, hint, more = "") => `<div class="field">
      <label class="field-label" for="acqL_${name}">${label}</label>
      <textarea class="field-input" id="acqL_${name}" name="${name}" rows="${rows}" ${more}>${esc(value)}</textarea>
      ${hint ? `<span class="muted acq-hint">${esc(hint)}</span>` : ""}</div>`;
  const optional = ' <span class="field-optional">选填</span>';
  return `<form class="acq-listing-form" novalidate>
      ${area("title", "现在的标题", v.title, 2, "")}
      ${area("highlights", `现在的商品亮点${optional}`, v.highlights, 2, "Amazon 标题下面的 Item Highlights，没有就不填")}
      ${area("bullets", "现在的五点描述", v.bullets.join("\n"), 6, "每行一条")}
      ${area("facts", "商品事实", v.facts.join("\n"), 6, "每行一条，中文英文都可以。新文案里的数字、材质、认证和功能只能来自这里，所以只写真实、能证明的内容。",
    `placeholder="尺寸：72 x 24 英寸&#10;厚度：6 mm&#10;材质：TPE，不含乳胶&#10;包装里有：1 张瑜伽垫，1 条绑带"`)}
      ${area("others", `其他品牌${optional}`, v.others.join("，"), 1, "不能出现在文案里的品牌名，用逗号分开")}
      ${area("reviews", `买家评论${optional}`, "", 5, v.reviews ? "新粘贴的会加到已保存的评论里，重复的不会再加"
    : "从商品页复制评论，直接粘贴进来，买家名字会自动去掉。自己整理的评论，每行一条。")}
      <div class="acq-tools">
        <label class="acq-inline">或上传评论文件 <input type="file" name="file" accept=".xlsx,.csv" class="field-input"></label>
        ${v.reviews ? `<span class="muted">已保存 ${esc(v.reviews)} 条评论${v.left_out ? `（最多 ${esc(w.max_reviews)} 条，有 ${esc(v.left_out)} 条没有用上）` : ""}</span>
          <label class="acq-inline"><input type="checkbox" name="clear_reviews" value="1"> 清空已保存的评论</label>` : ""}</div>
      <div class="acq-tools">
        <button type="submit" class="run-btn" data-do="write">${w.draft ? "重新写" : "写新文案"}</button>
        <button type="submit" class="ghost-btn" data-do="check">只保存和检查（免费）</button>
        ${w.inputs ? `<button type="button" class="link-btn acq-del" data-do="delete">删除这个商品的材料和文案</button>` : ""}</div>
      <p class="muted acq-id">「写新文案」会把上面的内容发给你自己配置的模型，费用由模型服务商直接向你收取。只保存和检查不调用模型。</p>
    </form>`;
}

// ---- 2. what is wrong now --------------------------------------------------------
function termsHTML(t) {
  if (!t.any) {
    return `<p class="muted">还没有带来订单的搜索词。上传广告报告或搜索查询报告后，这里会列出文案里漏掉的词。</p>`;
  }
  const from = (x) => [x.ads && `广告 ${x.ads} 单`, x.queries && `搜索 ${x.queries} 单`].filter(Boolean).join("，");
  const brands = t.brands.length ? `<p class="muted acq-id">含其他品牌的词不能写进文案：${esc(t.brands.join("、"))}。如果认错了，把这个词写进商品事实就可以用。</p>` : "";
  if (!t.missing.length) return `<p class="muted">带来订单的 ${esc(t.covered)} 个搜索词，文案里都有了。</p>${brands}`;
  return `<ul class="acq-notes">${t.missing.map((x) => `<li><b>${esc(x.term)}</b>
      <span class="muted">${esc(from(x))}，缺 ${esc(x.words.join("、"))}</span></li>`).join("")}</ul>
    ${t.more ? `<p class="muted acq-id">还有 ${esc(t.more)} 个。</p>` : ""}${brands}`;
}

function currentHTML(w) {
  const c = w.current;
  const rows = [["标题", c.title], ["商品亮点", c.highlights],
    ...c.bullets.map((b, i) => [`第 ${i + 1} 条描述`, b]), ["五点描述", { problems: c.all }]]
    .filter(([, x]) => x.problems.length);
  return `<h3 class="acq-sub">${w.live_on ? "已上线的文案" : "现在的文案"}</h3>
    ${rows.length ? `<ul class="acq-notes">${rows.map(([name, x]) => `<li><b>${esc(name)}</b>${problemsHTML(x.problems)}</li>`).join("")}</ul>
      <p class="muted acq-id">「不在商品事实里」的说法如果属实，请补进商品事实，新文案才能用。</p>`
    : `<p class="muted">没有发现违反 Amazon 规则的地方。</p>`}
    <h3 class="acq-sub">有订单、但文案里漏掉的搜索词</h3>${termsHTML(w.terms)}`;
}

function saidHTML(s) {
  if (!s) return "";
  const list = (title, points, hint) => (points.length ? `<h3 class="acq-sub">${esc(title)}</h3>
    ${hint ? `<p class="muted acq-id">${esc(hint)}</p>` : ""}
    <ul class="acq-notes">${points.map((p) => `<li><b>${esc(p.point)}</b> <span class="muted">至少 ${esc(p.reviews)} 条评论</span>
      ${p.quotes.map((q) => `<div class="acq-quote">${esc(q)}</div>`).join("")}</li>`).join("")}</ul>` : "");
  const none = !s.praise.length && !s.text.length && !s.product.length;
  return `<details class="acq-more" ${s.product.length ? "open" : ""}><summary>评论里说了什么</summary>
      ${list("产品要改", s.product, "这些是商品本身的问题，改文案解决不了，请找供应商处理。")}
      ${list("文案没讲清楚", s.text, "新文案会用商品事实把这些讲清楚。")}
      ${list("买家称赞", s.praise, "")}
      ${none ? `<p class="muted">没有找到反复提到的点。</p>` : ""}
      ${s.invented ? `<p class="muted acq-id">模型另外说了 ${esc(s.invented)} 点，但评论里找不到原话，已经去掉。</p>` : ""}
    </details>`;
}

// ---- 3. the draft ------------------------------------------------------------------
function draftHTML(w) {
  const d = w.draft;
  if (!d) return "";
  const facts = (w.inputs || BLANK).facts;
  const line = (name, label, x, most, rows) => `<div class="acq-line" data-line="${name}">
      <div class="acq-line-head"><label class="field-label" for="acqD_${name}">${label}</label>
        <span class="muted acq-id"><span data-count>${esc(x.length)}</span> / ${esc(most)}</span>
        <button type="button" class="link-btn" data-do="copy">复制</button></div>
      <textarea class="field-input" id="acqD_${name}" rows="${rows}">${esc(x.text)}</textarea>
      ${problemsHTML(x.problems)}
      ${x.facts.length ? `<div class="muted acq-id">依据：${esc(x.facts.map((n) => facts[n - 1]).filter(Boolean).join("；"))}</div>` : ""}</div>`;
  const added = d.added.length ? `<p class="muted">新写进了这些搜索词：${esc(d.added.join("、"))}。</p>` : "";
  return `<div class="acq-draft"><h3 class="acq-sub">新文案${d.edited ? "（你改过）" : ""}</h3>
      ${d.must ? `<p class="acq-why">还有 ${esc(d.must)} 处要改，已经标在下面。</p>`
    : `<p class="muted">已按 Amazon 规则和商品事实检查过。上线前请自己再读一遍。</p>`}
      ${added}${problemsHTML(d.all)}
      ${line("title", "标题", d.title, w.limits.title_chars, 2)}
      ${line("highlights", "商品亮点", d.highlights, w.limits.highlights_chars, 2)}
      ${d.bullets.map((b, i) => line(`b${i}`, `第 ${i + 1} 条描述`, b, w.limits.bullet_fewer_than - 1, 3)).join("")}
      <div class="acq-tools">
        <button type="button" class="ghost-btn" data-do="save-text">保存修改并检查</button>
        <button type="button" class="ghost-btn" data-do="live">已上线</button></div>
      <p class="muted acq-id">把文案复制到 Amazon 后台，改好后回来点「已上线」，「效果追踪」会对比前后的转化率。${w.cost == null
    ? "" : `这一稿的模型费用约 ${esc(money(w.cost, "CNY"))}（按目录价估算）。`}</p></div>`;
}

function workHTML(w) {
  if (w.state === "writing") {
    return `<p class="acq-block" role="status">正在读评论、写文案，一般要一两分钟。可以先去做别的，写完会留在这里。</p>`;
  }
  const failed = w.error ? `<p class="acq-why acq-block">${esc(w.error)}</p>` : "";
  const live = w.live_on ? `<p class="acq-block"><span class="pill pill-done">已上线</span> ${esc(day(w.live_on))} 起生效，结果会出现在
      <a href="/acquisition" data-nav>总览</a> 的「效果追踪」。</p>` : "";
  const open = !w.inputs || (!w.draft && !w.live_on);
  return `${failed}${live}${draftHTML(w)}
    ${w.inputs ? currentHTML(w) + saidHTML(w.said) : ""}
    <details class="acq-more"${open ? " open" : ""}><summary>${w.inputs ? "修改材料" : "填写材料"}</summary>${formHTML(w)}</details>`;
}

// ---------------------------------------------------------------------------
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (e) {                       // no clipboard on a plain http address
    const box = Object.assign(document.createElement("textarea"), { value: text });
    document.body.append(box);
    box.select();
    const done = document.execCommand("copy");
    box.remove();
    return done;
  }
}

// `product` is opened first when the seller has it; `onLive` runs after 已上线.
export function listingCard({ product, onLive }) {
  const el = Object.assign(document.createElement("section"), { className: "card acq-listing" });
  el.innerHTML = `<h2 class="acq-h">Listing 改进</h2>
    <p class="muted">用真正带来订单的搜索词和买家的评论，改写标题、商品亮点和五点描述。</p>
    <div class="field"><label class="field-label" for="acqListing">商品</label>
      <select class="field-input" id="acqListing"></select></div>
    <div class="acq-msg" role="alert"></div><div data-work></div>`;
  const pick = el.querySelector("select");
  const box = el.querySelector("[data-work]");
  const msg = el.querySelector(".acq-msg");
  let work = null;
  let timer = null;

  function say(text, ok = false) {
    msg.textContent = text;
    msg.className = `acq-msg ${ok ? "form-ok" : "form-error"}`;
  }

  function fail(e) {
    if (isAuthError(e)) requestLogin();
    const all = (e.data && e.data.errors) || [];
    say(all.length > 1 ? all.join(" ") : e.message);
    msg.scrollIntoView({ block: "center" });
  }

  function show(next) {
    work = next;
    clearTimeout(timer);
    box.innerHTML = workHTML(work);
    if (work.state === "writing") timer = setTimeout(poll, POLL_MS);
  }

  async function poll() {
    const id = pick.value;
    if (!el.isConnected) return;
    try {
      const { state } = await api.getAcqListingState(id);
      if (id !== pick.value) return;
      if (state !== "writing") { await load(); refresh(); return; }
    } catch (e) { /* a lost connection: ask again */ }
    timer = setTimeout(poll, POLL_MS);
  }

  async function load() {
    const id = pick.value;
    if (!id) return;
    try {
      const next = await api.getAcqListing(id);
      if (id === pick.value) show(next);
    } catch (e) { fail(e); }
  }

  // The product list again; the open product too, unless the seller may be typing in it.
  async function refresh() {
    let products;
    try {
      ({ products } = await api.getAcqListings());
    } catch (e) { fail(e); return; }
    const keep = pick.value || product;
    const tag = { writing: "正在写", draft: "有新文案", used: "已上线" };
    pick.innerHTML = products.map((p) => {
      const notes = [p.suggested && p.label, tag[p.state]].filter(Boolean).join("，");
      return `<option value="${esc(p.product_id)}">${esc(p.name)}${notes ? `（${esc(notes)}）` : ""}</option>`;
    }).join("");
    if (products.some((p) => p.product_id === keep)) pick.value = keep;
    if (!work || work.product.product_id !== pick.value) await load();
  }

  const typed = () => {
    const text = (name) => box.querySelector(`[data-line="${name}"] textarea`).value;
    return { title: text("title"), highlights: text("highlights"),
      bullets: [...box.querySelectorAll('[data-line^="b"] textarea')].map((t) => t.value) };
  };
  const changed = () => {
    if (!work || !work.draft) return false;
    const now = typed();
    return now.title !== work.draft.title.text || now.highlights !== work.draft.highlights.text
      || now.bullets.some((b, i) => b !== work.draft.bullets[i].text);
  };

  async function run(button, call) {
    button.disabled = true;
    say("");
    try { return await call(); } catch (e) { fail(e); return null; } finally { button.disabled = false; }
  }

  el.addEventListener("submit", async (e) => {
    e.preventDefault();
    e.stopPropagation();
    const button = e.submitter || e.target.querySelector('[data-do="check"]');
    const id = pick.value;
    const write = button.dataset.do === "write";
    if (write && work.draft && !window.confirm("重新写会替换现在的新文案，包括你改过的地方。继续吗？")) return;
    const form = new FormData(e.target);
    if (!form.get("file") || !form.get("file").size) form.delete("file");
    const next = await run(button, async () => {
      const saved = await api.saveAcqListing(id, form);
      if (!write) return saved;
      try {
        await api.draftAcqListing(id);
      } catch (err) {
        show(saved);                  // what was typed in is stored either way
        throw err;
      }
      return api.getAcqListing(id);
    });
    if (!next || id !== pick.value) return;
    show(next);
    if (!write) say("已保存。", true);
    refresh();
    el.scrollIntoView({ block: "start" });
  });

  el.addEventListener("click", async (e) => {
    const button = e.target.closest("[data-do]");
    if (!button || button.type === "submit") return;
    const id = pick.value;
    const act = button.dataset.do;
    if (act === "copy") {
      const done = await copyText(button.closest(".acq-line").querySelector("textarea").value);
      button.textContent = done ? "已复制" : "请手动复制";
      setTimeout(() => { button.textContent = "复制"; }, 1500);
    } else if (act === "save-text") {
      const next = await run(button, () => api.saveAcqListingText(id, typed()));
      if (next) { show(next); say("已保存。", true); }
    } else if (act === "live") {
      const left = work.draft.must ? `还有 ${work.draft.must} 处要改。` : "";
      if (!window.confirm(`${left}确认这份文案已经放到 Amazon 了？`)) return;
      const next = await run(button, async () => {
        if (changed()) await api.saveAcqListingText(id, typed());
        return api.putAcqListingLive(id);
      });
      if (next) { show(next); onLive(); }
    } else if (act === "delete" && window.confirm("删除这个商品保存的文案、商品事实和评论？")) {
      if (await run(button, () => api.deleteAcqListing(id))) { work = null; await refresh(); }
    }
  });

  el.addEventListener("input", (e) => {
    const line = e.target.closest(".acq-line");
    if (line) line.querySelector("[data-count]").textContent = [...e.target.value.trim()].length;
  });

  el.addEventListener("change", (e) => {
    if (e.target !== pick) return;
    if (changed() && !window.confirm("还有没保存的修改，换商品会丢掉。继续吗？")) {
      pick.value = work.product.product_id;
      return;
    }
    say("");
    box.innerHTML = "";
    load();
  });

  return {
    el,
    refresh,
    open(id) {
      if (pick.value !== id) { pick.value = id; pick.dispatchEvent(new Event("change", { bubbles: true })); }
      el.scrollIntoView({ block: "start", behavior: "smooth" });
    },
  };
}
