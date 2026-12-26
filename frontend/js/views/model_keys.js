// ===========================================================================
// model_keys.js — 模型密钥 (/model-keys): the seller's own API keys.
//
// The seller picks a provider's region, pastes a key and has it tested; only a key the provider
// accepts is stored. A key goes to the server and never comes back: the page gets its last four
// characters. It is not kept in shared state either, only in the input until it is saved.
// ===========================================================================
import * as api from "../api.js";
import { esc, pageHead, skeletonCard } from "../components.js";
import { isAuthError, renderErrorState, requestLogin } from "../errors.js";

// On a page without encryption, everyone on the way can read what is typed here.
const exposed = () => location.protocol === "http:"
  && !["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);

const link = (text, url) => `<a href="${esc(url)}" target="_blank" rel="noopener">${esc(text)}</a>`;

function savedHTML(p) {
  const s = p.saved;
  if (!s) {
    return `<p class="muted">还没有填你的密钥。${p.server ? "现在用的是服务器 .env 里的密钥。" : ""}</p>`;
  }
  if (s.unreadable) {
    return `<p class="acq-why">你存的密钥读不出来了，可能是服务器的加密设置变了。请重新填写，或者删除它。</p>
      <div class="acq-tools"><button type="button" class="link-btn acq-del" data-do="delete">删除</button></div>`;
  }
  return `<p class="mk-saved"><span class="pill ${s.ok ? "pill-done" : "pill-error"}">${s.ok ? "可以用" : "不能用"}</span>
      <b>•••• ${esc(s.last4)}</b> <span class="muted">${esc(s.region_label)}，${esc(s.checked_on)} 测试</span></p>
    ${s.ok ? "" : `<p class="acq-why">服务商现在不接受这个密钥。可能是你在服务商那里删除或限制了它，请换一个。</p>`}
    <div class="acq-tools"><button type="button" class="ghost-btn" data-do="check">再测一次</button>
      <button type="button" class="link-btn acq-del" data-do="delete">删除</button></div>`;
}

function formHTML(p) {
  const at = (p.saved && p.saved.region) || p.regions[0].key;
  const form = `<form class="mk-form" novalidate>
      <div class="acq-grid">
        <div class="field"><label class="field-label" for="mkR_${esc(p.key)}">密钥是在哪个地区创建的</label>
          <select class="field-input" id="mkR_${esc(p.key)}" name="region">${p.regions.map((r) =>
    `<option value="${esc(r.key)}" ${r.key === at ? "selected" : ""}>${esc(r.label)}</option>`).join("")}</select></div>
        <div class="field"><label class="field-label" for="mkK_${esc(p.key)}">API 密钥</label>
          <input class="field-input" id="mkK_${esc(p.key)}" name="api_key" type="password" autocomplete="off"
            autocapitalize="off" spellcheck="false" data-1p-ignore data-lpignore="true"></div></div>
      <div class="acq-tools"><button type="submit" class="run-btn">测试并保存</button>
        <span data-get></span></div></form>`;
  return p.saved && !p.saved.unreadable
    ? `<details class="acq-more"><summary>换一个密钥</summary>${form}</details>` : form;
}

const cardHTML = (p) => `<section class="card" data-provider="${esc(p.key)}">
    <h2 class="acq-h">${esc(p.label)}</h2>
    <p class="muted">${esc(p.uses)}</p>
    ${savedHTML(p)}${formHTML(p)}
    <div class="acq-msg" role="status"></div>
    <p class="muted acq-id">怕花太多：${link(p.limit[0], p.limit[1])}。这要在服务商的后台设，这里管不住它的账单。</p>
  </section>`;

function writerHTML(w) {
  if (!w) return "写文案、写消息和分类现在没有可用的模型，填好阿里云百炼的密钥就能用。";
  return `写文案、写消息和分类现在用 <b>${esc(w.label)}</b>，由${w.own ? "你的密钥" : "服务器 .env 里的密钥"}付费。`;
}

const pageHTML = (data) => `
    ${exposed() ? `<div class="card"><p class="acq-why">这个网址以 http 开头，没有加密，别人可能在网络上看到你输入的密钥。请先给网站开启 https，再来填写。</p></div>` : ""}
    <p class="mk-writer">${writerHTML(data.writer)}</p>
    ${data.providers.map(cardHTML).join("")}
    <section class="card"><h2 class="acq-h">密钥放在哪里，会怎么用</h2>
      <ul class="acq-notes">
        <li>密钥加密后存在你自己的服务器上，不进数据库，也不在数据库的备份里。</li>
        <li>保存以后只显示最后 4 位，谁都不能在页面上再看到完整的密钥。</li>
        <li>只有你的账号会用你的密钥。没有填的时候，用服务器 .env 里的密钥。</li>
        <li>能登录这台服务器的人，还是有办法读到它。不信任的服务器，请不要填。</li>
        <li>测试只向服务商要一份模型列表，不会生成任何内容。</li>
        <li>「可以用」是说服务商接受这个密钥，不代表账户里有余额，也不代表每个模型都已经开通。</li>
        <li>Fusion、报告和跨境财务不用这里的密钥，还是用服务器 .env 里的。</li>
      </ul></section>`;

export async function mount(el) {
  let data = null;
  let alive = true;
  el.innerHTML = `<div class="page page-narrow acq">${pageHead("模型密钥",
    "填你自己在模型服务商那里的 API 密钥。费用由服务商直接向你收取，这里不收钱，也不加价。")}
    <div id="mkBody">${skeletonCard()}</div></div>`;
  const body = el.querySelector("#mkBody");

  // The link to where a key is made follows the chosen region.
  const showGet = (card) => {
    const p = data.providers.find((x) => x.key === card.dataset.provider);
    const r = p.regions.find((x) => x.key === card.querySelector("select").value);
    card.querySelector("[data-get]").innerHTML = link("去服务商后台创建密钥", r.get);
  };
  const cardOf = (key) => body.querySelector(`[data-provider="${CSS.escape(key)}"]`);
  const say = (key, text, ok) => {
    const box = cardOf(key).querySelector(".acq-msg");
    box.innerHTML = text ? `<p class="${ok ? "form-ok" : "form-error"}">${esc(text)}</p>` : "";
  };
  const draw = (next) => {
    data = next;
    body.innerHTML = pageHTML(data);
    body.querySelectorAll("[data-provider]").forEach(showGet);
  };

  async function load() {
    try {
      const next = await api.getModelKeys();
      if (alive) draw(next);
    } catch (e) {
      if (alive) renderErrorState(body, e, load);
    }
  }

  // One request at a time: a second click would test, and store, twice.
  async function act(key, busy, call, done) {
    body.querySelectorAll("button").forEach((b) => { b.disabled = true; });
    say(key, busy, true);
    try {
      const next = await call();
      if (!alive) return;
      draw(next);
      say(key, done(next.providers.find((p) => p.key === key)), true);
    } catch (e) {
      if (!alive) return;
      body.querySelectorAll("button").forEach((b) => { b.disabled = false; });
      if (isAuthError(e)) { say(key, ""); requestLogin(); } else say(key, e.message || "没有成功，请再试一次。");
    }
  }

  body.addEventListener("change", (e) => {
    if (e.target.name === "region") showGet(e.target.closest("[data-provider]"));
  });
  body.addEventListener("submit", (e) => {
    e.preventDefault();
    const key = e.target.closest("[data-provider]").dataset.provider;
    const fields = Object.fromEntries(new FormData(e.target));
    act(key, "正在向服务商测试…", () => api.saveModelKey(key, fields), () => "测试通过，已保存。");
  });
  body.addEventListener("click", (e) => {
    const button = e.target.closest("[data-do]");
    if (!button) return;
    const key = button.closest("[data-provider]").dataset.provider;
    const p = data.providers.find((x) => x.key === key);
    if (button.dataset.do === "check") {
      act(key, "正在向服务商测试…", () => api.checkModelKey(key), (x) => (x.saved.ok ? "测试通过。" : ""));
    } else if (window.confirm(`删除你的${p.label}密钥？这里删除后，密钥在服务商那里仍然有效。`)) {
      act(key, "正在删除…", () => api.deleteModelKey(key), () => "已删除。不再用这个密钥的话，也请到服务商后台停用它。");
    }
  });

  await load();
  return () => { alive = false; };
}
