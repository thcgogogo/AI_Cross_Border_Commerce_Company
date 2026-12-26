// ===========================================================================
// acquisition_ideas.js — 获客: 找点子, the first part of 发现新品.
//
// The seller brings Google's list of rising searches for a category. One model call sorts it,
// only after 分类 is clicked; they look up the strongest product words in Google Trends, and
// Python says which ones are 值得查 (GET /api/acquisition/discover/ideas). This card lays that
// out and sends back what the seller decides. Every answer holds the whole page again.
//
// One list per category; the category picked above decides which one is shown.
// ===========================================================================
import * as api from "../api.js";
import { esc, skeletonCard } from "../components.js";
import { isAuthError, renderErrorState, requestLogin } from "../errors.js";
import { errorHTML, money } from "./acquisition_ads.js";
import { trendCells, trendHead } from "./acquisition_discover.js";

const POLL_MS = 2000;
const TYPED = "#ideasText, #ideasWeeks, #ideasBranded";       // stays when the card is drawn again

const grown = (w) => (w.breakout ? "飙升" : w.growth == null ? "" : `+${w.growth.toLocaleString("en-US")}%`);
const words = (list, group) => list.words.filter((w) => w.group === group);

// ---- the list and how to get one ----------------------------------------------------
function bringHTML(category, list) {
  return `<details class="acq-more" data-keep="bring"${list ? "" : " open"}><summary>${list ? "换一份新的列表" : "拿这个类目的搜索列表"}</summary>
      <ol class="acq-notes">
        <li><a href="${esc(category.url)}" target="_blank" rel="noopener">打开 Google Trends</a>。类目、美国、过去 12 个月和「Google 购物」应该已经选好，不对的话请改过来。</li>
        <li>在「热度上升的搜索」上面点下载 CSV 文件，选「热度上升的查询」。</li>
        <li>回到这里上传，不要改文件名。也可以把列表复制下来，粘贴到下面。</li></ol>
      <div class="acq-tools"><button type="button" class="${list ? "ghost-btn" : "run-btn"}" data-do="file">上传列表</button>
        <input type="file" accept=".csv,.xlsx" data-send="list" hidden></div>
      <div class="field"><label class="field-label" for="ideasText">粘贴列表</label>
        <textarea class="field-input" id="ideasText" rows="4"></textarea>
        <div class="muted acq-id">每行一个英文搜索词，后面可以带涨幅，例如 portable blender +250%</div></div>
      <div class="acq-tools"><button type="button" class="ghost-btn" data-do="paste">保存粘贴的列表</button></div></details>`;
}

function stateHTML(list) {
  const left = list.left_out ? `另有 ${list.left_out} 个没有收：没有在涨、不是英文，或者重复了。` : "";
  if (list.state === "writing") {
    return `<p class="acq-block" role="status">正在分类，一般不到一分钟。可以先去做别的，分完会留在这里。</p>`;
  }
  const failed = list.error ? `<p class="acq-why">${esc(list.error)}</p>` : "";
  if (list.words.every((w) => w.kind)) return failed;
  const open = list.words.filter((w) => !w.kind).length;
  return `<div class="acq-block">${failed}<p>${open === list.words.length ? `共 ${esc(open)} 个词，还没有分类。`
    : `还有 ${esc(open)} 个词没有分类。`}${esc(left)}</p>
      <div class="acq-tools"><button type="button" class="run-btn" data-do="sort">分类</button></div>
      <p class="muted acq-id">会调用一次你自己配置的模型，把词分成商品、品牌或 IP、不是商品。也可以在「分类结果」里自己选。<a href="/model-keys" data-nav>模型密钥</a></p></div>`;
}

// ---- the products -------------------------------------------------------------------
function settingsHTML(mine) {
  const choice = (value, label, picked) => `<option value="${value}"${picked ? " selected" : ""}>${label}</option>`;
  return `<form data-form="settings"><div class="acq-grid">
      <div class="field"><label class="field-label" for="ideasWeeks">进货后多少周能开卖</label>
        <input class="field-input" id="ideasWeeks" name="lead_weeks" inputmode="numeric" autocomplete="off" value="${esc(mine.lead_weeks ?? "")}">
        <div class="muted acq-id">用来预测到货时还有没有人搜</div></div>
      <div class="field"><label class="field-label" for="ideasBranded">用自己的品牌卖吗</label>
        <select class="field-input" id="ideasBranded" name="branded">${choice("", "请选择", mine.branded == null)}
          ${choice("yes", "用自己的品牌", mine.branded === true)}${choice("no", "不用品牌", mine.branded === false)}</select>
        <div class="muted acq-id">加入候选清单时会带过去，以后可以改</div></div></div>
      <div class="acq-tools"><button type="submit" class="ghost-btn">保存</button></div></form>`;
}

function lookUpHTML(list) {
  if (!list.next.length) return "";
  const count = list.next.reduce((n, l) => n + l.words.length, 0);
  return `<h3 class="acq-sub">查走势</h3>
      <p>涨得最多的 ${esc(count)} 个商品词还没有查。打开链接，下载「热度随时间变化的趋势」，再一起上传：</p>
      <ul class="acq-notes">${list.next.map((l) => `<li><a href="${esc(l.url)}" target="_blank" rel="noopener">${
        esc(l.words.join("、"))}</a></li>`).join("")}</ul>`;
}

function wordRow(w) {
  const t = w.trend;
  const why = t && (!t.forecast || t.answer === "no") ? `<div class="muted acq-id">${esc(t.reason)}${
    t.short === "small" ? ` <a href="${esc(w.url)}" target="_blank" rel="noopener">单独查这个词</a>` : ""}</div>` : "";
  return `<tr data-word="${esc(w.word)}"><td>${esc(w.word)}${why}</td><td class="num">${esc(grown(w))}</td>
      ${t ? trendCells(t) : ""}
      <td class="acq-row-acts">${w.added ? `<span class="muted">已在候选清单</span>`
    : `<button type="button" class="link-btn" data-do="add">加入候选清单</button>
        <button type="button" class="link-btn acq-del" data-do="hide">不要</button>`}</td></tr>`;
}

function tableHTML(rows) {
  const judged = rows.filter((w) => w.trend).map((w) => w.trend);
  return `<div class="acq-scroll"><table class="acq-table"><thead><tr><th>搜索词</th><th class="num">列表里<br>的涨幅</th>
      ${judged.length ? trendHead(judged) : ""}<th></th></tr></thead><tbody>${rows.map(wordRow).join("")}</tbody></table></div>`;
}

function groupsHTML(list, labels) {
  const found = (key) => words(list, key);
  const folded = (key) => (found(key).length ? `<details class="acq-more" data-keep="${key}"><summary>${esc(labels[key])}（${
    found(key).length}）</summary>${tableHTML(found(key))}</details>` : "");
  const judged = ["worth", "burst", "rest"].some((key) => found(key).length);
  return `${judged ? `<h3 class="acq-sub">${esc(labels.worth)}</h3>${found("worth").length ? tableHTML(found("worth"))
    : `<p class="muted">查过走势的词里，还没有值得查的。</p>`}` : ""}
      ${found("burst").length ? `<h3 class="acq-sub">${esc(labels.burst)}</h3>
        <p class="muted">最近才突然涨起来，可能只是一阵热度。</p>${tableHTML(found("burst"))}` : ""}
      ${folded("rest")}${folded("waiting")}`;
}

// ---- every word, to correct --------------------------------------------------------
function sortedHTML(list, kinds) {
  const count = (kind) => list.words.filter((w) => w.kind === kind).length;
  const counts = kinds.map(([k, label]) => `${label} ${count(k)}`).join(" · ");
  const rows = list.words.map((w) => `<tr data-word="${esc(w.word)}"><td>${esc(w.word)}</td><td class="num">${esc(grown(w))}</td>
      <td><select class="field-input" data-send="kind" aria-label="${esc(w.word)} 是哪一类">${w.kind ? "" : `<option value="">没分</option>`}${
    kinds.map(([k, label]) => `<option value="${k}"${w.kind === k ? " selected" : ""}>${esc(label)}</option>`).join("")}</select></td></tr>`).join("");
  return `<details class="acq-more" data-keep="sorted"><summary>分类结果，可以改（${esc(counts)}）</summary>
      <div class="acq-scroll"><table class="acq-table"><thead><tr><th>搜索词</th><th class="num">涨幅</th><th>是什么</th></tr></thead><tbody>${rows}</tbody></table></div></details>`;
}

function hiddenHTML(list) {
  const gone = list.words.filter((w) => w.hidden);
  return gone.length ? `<details class="acq-more" data-keep="hidden"><summary>不要的词（${gone.length}）</summary>
      <ul class="acq-notes">${gone.map((w) => `<li data-word="${esc(w.word)}">${esc(w.word)}
        <button type="button" class="link-btn" data-do="show">恢复</button></li>`).join("")}</ul></details>` : "";
}

function notesHTML(list) {
  return `<ul class="acq-notes muted">
      <li>「值得查」只说明搜的人越来越多，不等于值得做。50 个词里，可能有 1 到 3 个只是碰巧在涨。</li>
      <li>品牌和 IP 是模型判断的，可能漏掉。别人的品牌和角色不能拿来卖，加入候选清单前请自己再看一眼。</li>
      ${list.invented ? `<li>模型写了 ${esc(list.invented)} 个列表里没有的词，已经去掉。</li>` : ""}
      ${list.cost == null ? "" : `<li>这次分类的模型费用约 ${esc(money(list.cost, "CNY"))}（按目录价估算）。</li>`}
      <li>数据来源：Google Trends${list.until ? `，美国，到 ${esc(list.until)}` : "，由你粘贴"}。</li></ul>`;
}

function listHTML(page, list) {
  if (list.state === "writing") return stateHTML(list);
  const products = list.words.some((w) => w.kind === "product");
  return `${stateHTML(list)}
      ${products ? `${settingsHTML(page.settings)}${lookUpHTML(list)}
        <div class="acq-tools"><button type="button" class="ghost-btn" data-do="file">上传走势文件</button>
          <input type="file" accept=".csv,.xlsx" multiple data-send="trends" hidden></div>
        ${groupsHTML(list, page.groups)}` : ""}
      ${sortedHTML(list, page.kinds)}${hiddenHTML(list)}
      ${list.words.some((w) => w.kind) ? notesHTML(list) : ""}
      <div class="acq-tools"><button type="button" class="link-btn acq-del" data-do="delete">删除这份列表</button></div>`;
}

// ---------------------------------------------------------------------------
// `onAdded` runs after a word went to the 候选清单.
export function ideasCard({ onAdded }) {
  const el = Object.assign(document.createElement("div"), { className: "acq-ideas" });
  el.innerHTML = skeletonCard();
  let page = null;
  let category = null;
  let timer = null;

  const shown = () => page.lists.find((l) => l.category === category);

  function say(html, ok = false) {
    const box = el.querySelector(".acq-msg");
    box.innerHTML = html;
    box.className = `acq-msg ${ok ? "form-ok" : "form-error"}`;
  }

  function draw() {
    clearTimeout(timer);
    const open = new Map([...el.querySelectorAll("details[data-keep]")].map((d) => [d.dataset.keep, d.open]));
    const typed = [...el.querySelectorAll(TYPED)].map((field) => [field.id, field.value]);
    const list = shown();
    const have = new Map(page.lists.map((l) => [l.category, l.words.length]));
    el.innerHTML = `<section class="card"><h2 class="acq-h">找点子</h2>
      <p class="muted">从美国人在 Google 购物上越搜越多的词里找商品，再看它们是真的在涨，还是一阵风。</p>
      <div class="field"><label class="field-label" for="ideasCategory">类目</label>
        <select class="field-input" id="ideasCategory">${page.categories.map((c) => `<option value="${esc(c.id)}"${
    c.id === category ? " selected" : ""}>${esc(c.name)}${have.has(c.id) ? `（${esc(have.get(c.id))} 个词）` : ""}</option>`).join("")}</select></div>
      <div class="acq-msg" role="status"></div>
      ${list ? listHTML(page, list) : ""}
      ${list && list.state === "writing" ? "" : bringHTML(page.categories.find((c) => c.id === category), list)}</section>`;
    for (const d of el.querySelectorAll("details[data-keep]")) {
      if (open.has(d.dataset.keep)) d.open = open.get(d.dataset.keep);
    }
    for (const [id, value] of typed) {
      const field = el.querySelector(`#${id}`);
      if (field) field.value = value;
    }
    if (list && list.state === "writing") timer = setTimeout(() => poll(list.id), POLL_MS);
  }

  function show(next) {
    page = next;
    if (!category) category = (page.lists[0] || page.categories[0]).category || page.categories[0].id;
    draw();
  }

  async function load() {
    try {
      show(await api.getIdeas());
      return true;
    } catch (e) {
      renderErrorState(el, e, load);
      return false;
    }
  }

  async function poll(id) {
    if (!el.isConnected) return;
    try {
      const { state } = await api.getIdeasState(id);
      if (!shown() || shown().id !== id) return;
      if (state !== "writing") { await load(); return; }
    } catch (e) {                    // a lost connection: ask again; a deleted list: look again
      if (e.status === 404) { await load(); return; }
    }
    timer = setTimeout(() => poll(id), POLL_MS);
  }

  // Ask for one change and show the page it answers with.
  async function send(call, said, button) {
    if (button) button.disabled = true;
    try {
      const next = await call();
      show(next);
      if (said) say(esc(said), true);
      return next;
    } catch (e) {
      if (isAuthError(e)) requestLogin();
      say(errorHTML(e));
      el.querySelector(".acq-msg").scrollIntoView({ block: "center" });
      return null;
    } finally {
      if (button) button.disabled = false;
    }
  }

  // What the seller sees in the two settings is what counts, saved or not.
  async function settled(call) {
    await api.saveIdeasSettings(Object.fromEntries(new FormData(el.querySelector("[data-form=settings]"))));
    return call();
  }

  function fresh() {                 // another list: nothing typed or unfolded stays
    for (const d of el.querySelectorAll("details[data-keep]")) d.removeAttribute("data-keep");
    const text = el.querySelector("#ideasText");
    if (text) text.value = "";
  }

  el.addEventListener("change", async (e) => {
    const field = e.target;
    if (field.id === "ideasCategory") { category = Number(field.value); fresh(); draw(); return; }
    const list = shown();
    if (field.dataset.send === "kind" && field.value) {
      send(() => api.changeIdea(list.id, { word: field.closest("[data-word]").dataset.word, kind: field.value }));
      return;
    }
    if (field.type !== "file" || !field.files.length) return;
    const form = new FormData();
    for (const f of field.files) form.append("files", f);
    const what = field.dataset.send;
    field.value = "";
    if (what === "trends") {
      send(() => settled(() => api.importIdeasTrends(list.id, form)), "走势已经读好了。");
    } else {
      form.append("category", category);
      if (await send(() => api.saveIdeas(form))) { fresh(); draw(); say("列表已经保存。", true); }
    }
  });

  el.addEventListener("submit", (e) => {
    if (e.target.dataset.form !== "settings") return;
    e.preventDefault();
    send(() => api.saveIdeasSettings(Object.fromEntries(new FormData(e.target))), "已保存。",
      e.target.querySelector("[type=submit]"));
  });

  el.addEventListener("click", async (e) => {
    const button = e.target.closest("[data-do]");
    if (!button) return;
    const what = button.dataset.do;
    const list = shown();
    const row = button.closest("[data-word]");
    const word = row && row.dataset.word;
    if (what === "file") { button.nextElementSibling.click(); return; }
    if (what === "paste") {
      const form = new FormData();
      form.append("category", category);
      form.append("text", el.querySelector("#ideasText").value);
      if (await send(() => api.saveIdeas(form), "", button)) { fresh(); draw(); say("列表已经保存。", true); }
    } else if (what === "sort") {
      await send(async () => { await api.sortIdeas(list.id); return api.getIdeas(); }, "", button);
    } else if (what === "add") {
      if (await send(() => settled(() => api.changeIdea(list.id, { word, do: what })),
        `「${word}」已加入下面的候选清单，请去补上价格和成本。`, button)) onAdded();
    } else if (what === "hide" || what === "show") {
      send(() => api.changeIdea(list.id, { word, do: what }), "", button);
    } else if (what === "delete" && window.confirm(`删除「${list.name}」的列表和分类结果？查过的走势和候选清单不受影响。`)) {
      if (await send(() => api.deleteIdeas(list.id), "", button)) { fresh(); draw(); say("已删除。", true); }
    }
  });

  return { el, refresh: load };
}
