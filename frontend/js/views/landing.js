// ===========================================================================
// views/landing.js — the front page for visitors ("/"): the night-time earth to play with, four
// questions a seller would ask, the arithmetic behind one answer, and how to get in.
//
// The figures are of a made-up shop and the page says so (示例数据). Nothing here may promise more than
// the app does: no customers, reviews, numbers or features that do not exist. The limit per order in
// the example is what acq_costs.limit gives for EXAMPLE (tests/test_new_look.py checks it).
//
// The page draws its own top and bottom; main.js hides the frame of the app here
// (body.landing-mode). Styles: "the public page" in style.css. The earth: planet.js, mountSite.
//
// 开始使用 → /chat, which opens sign-up on a new install and sign-in on any other (auth.openEntryModal),
// so it leads somewhere in every sign-up mode. 自己安装一份 → the README of the repository
// (from META.issues_url), else the help page.
// ===========================================================================
import { esc, glide } from "../components.js";
import { mountSite, ready } from "../planet.js";
import { state } from "../state.js";
import { openLoginModal, signupMode } from "./auth.js";

const MARK = `<svg class="mark" viewBox="0 0 40 40" aria-hidden="true"><path d="M5.6 39A29 29 0 0 1 38 9.3"/><line x1="2.6" y1="19" x2="35.5" y2="3.7"/></svg>`;

// Who gets in here, said before the click.
const WHO = {
  first_owner: "这台服务器还没有账户，第一个注册的人就是所有者。",
  invite_only: "有账户或者收到了邀请，就能从这里进来。没有也没关系，自己装一份就能用。",
  closed: "收到了邀请链接，直接打开链接就行。没有账户也没关系，自己装一份就能用。",
};

const ASKS = [
  { city: "纽约", shop: "美国站", ask: "哪些广告在浪费钱？", head: "6 个搜索词需要处理：停投 1 个，降价 2 个，单独投放 3 个。",
    why: "先停 yoga mat：40 次点击，没有订单，花了 US$32.00。" },
  { city: "伦敦", shop: "英国站", ask: "哪些商品在流失买家？", head: "1 个商品要改页面：240 人看过，只有 4 人下单。",
    why: "同店其他商品每 100 人看过约有 5 单，这个不到 2 单。" },
  { city: "雅加达", shop: "印尼 TikTok Shop", ask: "哪些达人值得合作？", head: "12 位达人里，3 位值得续约。",
    why: "只有这 3 位带来的利润，超过了佣金加样品的成本。" },
  { city: "东京", shop: "日本站", ask: "财务上有什么要核对？", head: "1 笔回款还没到：¥184,200。",
    why: "结算报告写着 12 月 15 日已转出，银行流水里还没有这一笔。" },
];

// One order: the price minus the goods, freight and delivery, and the fee of the platform is what may go
// into ads. A click costs CPC, so CPC ÷ limit is the share of clicks that has to buy.
const EXAMPLE = { price: 29.99, product: 7.20, freight: 7.33, fee: 0.15, limit: 10.96 };
const CPC = 0.8;
// search term, clicks, orders, and where its name stands beside the point
const TERMS = [["yoga mat", 40, 0, 0, -16, "middle"], ["thick mat", 57, 3, 0, -16, "middle"], ["gym mat", 48, 3, 0, 28, "middle"],
  ["6mm mat", 34, 5, 0, -16, "middle"], ["travel mat", 21, 3, -14, 5, "end"], ["pilates mat", 26, 4, -14, 5, "end"]];

const issuesUrl = () => (state.meta && state.meta.issues_url) || "";
// The repository is the address for issues minus "/issues".
const repoUrl = () => (/^(https?:\/\/.+)\/issues\/?$/.exec(issuesUrl()) || [])[1] || "";
const outside = (href, label, cls = "") => (href
  ? `<a${cls ? ` class="${cls}"` : ""} href="${esc(href)}" target="_blank" rel="noopener">${label}</a>` : "");
const install = (cls) => (repoUrl() ? outside(`${repoUrl()}#quick-start`, "自己安装一份", cls)
  : `<a class="${cls}" href="/help/site-owner">自己安装一份</a>`);

// 问题反馈 for somebody without an account: what the owner of this site has set up, or nothing.
const help = () => {
  const { url, contact } = (state.meta && state.meta.visitors_help) || {};
  return url ? outside(url, "问题反馈") : contact ? `<span>问题反馈：${esc(contact)}</span>` : "";
};

const askHTML = (a, n) => `<li><button type="button" data-ask="${n}" aria-expanded="false">${a.ask}<small>${a.shop}</small></button>
    <div class="a"><div><b>${a.head}</b><p>${a.why}</p></div></div></li>`;

function html() {
  const mode = signupMode();
  // Where nobody can sign up, a copy of one's own is the way in for most visitors.
  const [enter, own] = mode === "closed" ? ["quiet", "go"] : ["go", "quiet"];
  return `<div class="lp">
  <header class="lp-top">
    <a class="brand" href="/" data-nav aria-label="Tangent AI 首页">${MARK}Tangent AI</a>
    <nav aria-label="页面导航"><a href="#ask">能做什么</a><a href="#math">数怎么算</a><a href="#own">装在自己电脑上</a></nav>
    <button type="button" class="in" data-login>登录</button>
    <a class="go s" href="/chat" data-nav>开始使用</a>
  </header>

  <section id="top">
    <div class="keep">
      <h1>你睡着的时候，<br>店铺在对岸开着。</h1>
      <p class="say">把 Amazon 和 TikTok Shop 的报表拖进来，问一句话，就知道下一步该做什么。</p>
      <div class="acts"><a class="${enter}" href="/chat" data-nav>开始使用</a>${install(own)}</div>
    </div>
    <p id="hint">拖动地球，点一座城市。</p>
  </section>
  <div id="here" aria-live="polite"><p class="n"></p><p class="t"></p><p class="d"></p>
    <div class="b"><button class="round" type="button" data-step="-1" aria-label="往西下一座城市"><svg viewBox="0 0 20 20"><path d="M12 4 6 10l6 6"/></svg></button>
      <button class="round" type="button" data-step="1" aria-label="往东下一座城市"><svg viewBox="0 0 20 20"><path d="m8 4 6 6-6 6"/></svg></button></div></div>

  <section id="ask">
    <h2><span>哪条广告该停，</span><span>哪个货先补，</span><span>哪笔钱还没到。</span></h2>
    <ul id="qs">${ASKS.map(askHTML).join("")}</ul>
    <p class="sample">以上为示例数据。</p>
  </section>

  <section id="math">
    <div>
      <h2>每个结论都写明依据。</h2>
      <p>点一次广告花的钱，除以卖一单赚的钱，就是不亏的底线。</p>
      <p class="eq">US$${CPC.toFixed(2)} <i>÷</i> <span data-limit></span></p>
      <p class="eq most"><i>=</i> <span data-rate></span></p>
      <p class="per">每 100 次点击，至少要有 <span data-each></span> 次下单。</p>
      <label for="profit">拖动看看：一单赚多少</label>
      <input type="range" id="profit" min="4" max="24" step="0.04" value="${EXAMPLE.limit}">
    </div>
    <div>
      <svg id="plot" role="group" aria-label="六个搜索词的点击和订单，斜线是不亏线，线上方赚钱，线下方亏钱"></svg>
      <p id="term" aria-live="polite"></p>
      <p class="sample">示例数据。线上方赚钱，线下方亏钱。</p>
      <div data-table></div>
    </div>
  </section>

  <section id="own">
    <h2>装在自己电脑上，免费。</h2>
    <p>${WHO[mode]}</p>
    <div class="acts">${install(mode === "first_owner" ? "quiet" : "go")}${mode === "first_owner"
    ? `<a class="go" href="/chat" data-nav>开始使用</a>` : `<button type="button" class="quiet" data-login>我有账户</button>`}</div>
    <p class="word" aria-hidden="true">Tangent AI</p>
  </section>
  <footer class="lp-foot"><span>地图：NASA 夜光影像、Natural Earth 道路与城区、GeoNames 城市。</span>
    <a href="/help">帮助中心</a><a href="/changelog">更新日志</a>${help()}${
  outside(repoUrl(), "源代码")}${repoUrl() ? outside(`${repoUrl()}/blob/main/LICENSE`, "MIT 许可证") : ""}</footer>
</div>`;
}

// ---------------------------------------------------------------------------
// The time in the chosen city, from the time zones the browser knows
// ---------------------------------------------------------------------------
const PARTS = [[5, "凌晨"], [8, "清晨"], [12, "上午"], [13, "中午"], [18, "下午"], [24, "晚上"]];
function offset(zone, now) {
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-US", { timeZone: zone, hourCycle: "h23", year: "numeric", month: "numeric",
    day: "numeric", hour: "numeric", minute: "numeric", second: "numeric" }).formatToParts(now).map((x) => [x.type, Number(x.value)]));
  return Math.round((Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second) - now) / 9e5) / 4;
}
function local(c) {
  const now = new Date();
  const time = new Intl.DateTimeFormat("zh-CN", { timeZone: c.tz, hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(now);
  const day = new Intl.DateTimeFormat("zh-CN", { timeZone: c.tz, weekday: "short" }).format(now);
  const hour = Number(time.slice(0, 2)), away = offset(c.tz, now) + now.getTimezoneOffset() / 60;
  return { time, hour: hour + Number(time.slice(3)) / 60, line: `${day}${PARTS.find(([to]) => hour < to)[1]}，${
    away === 0 ? "和你同一时间" : `比你${away < 0 ? "慢" : "快"} ${Math.abs(away)} 小时`}` };
}

// ---------------------------------------------------------------------------
// The line below which a search term loses money: orders = clicks × cost of a click ÷ what an order earns
// ---------------------------------------------------------------------------
const usd = (v) => `${v < 0 ? "−" : ""}US$${Math.abs(v).toFixed(2)}`;
const verdict = ([, clicks, orders], rate) => (orders === 0 ? "停投" : orders / clicks < rate ? "降价" : "单独投放");

function plotter(el) {
  const svg = el.querySelector("#plot"), slider = el.querySelector("#profit");
  let chosen = 0;
  const draw = () => {
    const W = svg.clientWidth, H = svg.clientHeight, left = 26, low = 40, top = 16, right = 8;
    const limit = Number(slider.value), rate = CPC / limit;
    const x = (v) => left + (v / 64) * (W - left - right), y = (v) => H - low - (v / 6) * (H - low - top);
    const percent = (rate * 100).toFixed(1);
    el.querySelector("[data-limit]").textContent = usd(limit);
    el.querySelector("[data-rate]").textContent = `${percent}%`;
    el.querySelector("[data-each]").textContent = percent;
    if (!W) return;
    const ex = Math.min(64, 6.2 / rate), ey = ex * rate, early = ex < 50;
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    svg.innerHTML = `<defs><linearGradient id="beam" gradientUnits="userSpaceOnUse" x1="${x(0)}" y1="${y(0)}" x2="${x(ex)}" y2="${y(ey)}"><stop class="b1"/><stop class="b2" offset=".55"/><stop class="b3" offset="1"/></linearGradient></defs>
      <path class="axes" d="M${left} ${top}V${H - low}H${W - right}"/>
      ${[20, 40, 60].map((v) => `<text x="${x(v)}" y="${H - 10}" text-anchor="middle">${v}</text>`).join("")}<text x="${W - right}" y="${H - low - 9}" text-anchor="end">点击</text>
      ${[2, 4, 6].map((v) => `<text x="${left - 10}" y="${y(v) + 5}" text-anchor="end">${v}</text>`).join("")}<text x="${left + 10}" y="${top + 6}">订单</text>
      <line x1="${x(0)}" y1="${y(0)}" x2="${x(ex)}" y2="${y(ey)}" stroke="url(#beam)" stroke-width="2"/>
      <text class="nm" x="${x(ex) + (early ? 12 : 0)}" y="${y(ey) + (early ? 14 : -14)}" text-anchor="${early ? "start" : "end"}">不亏线</text>
      ${TERMS.map((t, i) => {
    const what = verdict(t, rate), X = x(t[1]), Y = y(t[2]);
    return `<g tabindex="0" role="button" data-i="${i}" aria-label="${t[0]}，${what}"><circle class="hit" cx="${X}" cy="${Y}" r="22"/>${
      i === chosen ? `<circle class="ring" cx="${X}" cy="${Y}" r="12"/>` : ""}<circle class="${
      what === "单独投放" ? "up" : what === "停投" ? "stop" : "down"}" cx="${X}" cy="${Y}" r="6"/><text class="nm" x="${X + t[3]}" y="${Y + t[4]}" text-anchor="${t[5]}">${t[0]}</text></g>`;
  }).join("")}`;
    const t = TERMS[chosen], net = t[2] * limit - t[1] * CPC;
    el.querySelector("#term").textContent = `${t[0]}：${verdict(t, rate)}。${t[1]} 次点击，${t[2] ? `${t[2]} 单` : "没有订单"}，花了 ${usd(t[1] * CPC)}，${net < 0 ? "亏" : "赚"} ${usd(Math.abs(net))}。`;
    el.querySelector("[data-table]").innerHTML = `<table class="sr"><caption>搜索词明细</caption><tr><th>搜索词</th><th>点击</th><th>订单</th><th>花费</th><th>处理</th></tr>${
      TERMS.map((m) => `<tr><td>${m[0]}</td><td>${m[1]}</td><td>${m[2]}</td><td>${usd(m[1] * CPC)}</td><td>${verdict(m, rate)}</td></tr>`).join("")}</table>`;
  };
  const choose = (e, focus) => {
    const g = e.target.closest && e.target.closest("g[data-i]");
    if (!g || Number(g.dataset.i) === chosen) return;
    chosen = Number(g.dataset.i);
    draw();
    if (focus) svg.querySelector(`g[data-i="${chosen}"]`).focus();
  };
  svg.addEventListener("pointerover", (e) => choose(e));
  svg.addEventListener("click", (e) => choose(e));
  svg.addEventListener("focusin", (e) => choose(e, true));
  slider.addEventListener("input", draw);
  const sizes = new ResizeObserver(draw);
  sizes.observe(svg);
  draw();
  return () => sizes.disconnect();
}

// ---------------------------------------------------------------------------
export async function mount(el) {
  el.innerHTML = html();
  const $ = (selector) => el.querySelector(selector);
  el.querySelectorAll("[data-login]").forEach((b) => b.addEventListener("click", () => openLoginModal()));
  // Down the page without a new address: the router would draw the page again from the top.
  $(".lp-top nav").addEventListener("click", (e) => {
    const a = e.target.closest("a");
    if (!a) return;
    e.preventDefault();
    $(a.getAttribute("href")).scrollIntoView({ behavior: glide() });
  });
  const unplot = plotter(el);

  // what is said about the city the line touches
  const here = $("#here"), head = $("#top .keep"), qs = $("#qs");
  let city = null, box = { w: 270, h: 250 }, globe = null, gone = false;
  const read = () => {
    if (!city) return;
    const now = local(city), shops = [city.a, city.t && "TikTok Shop"].filter(Boolean).join(" 和 ");
    here.querySelector(".n").innerHTML = `${esc(city.n)}<span>${esc(city.c)}</span>`;
    here.querySelector(".t").textContent = now.time;
    here.querySelector(".d").innerHTML = `${esc(now.line)}<br>${shops ? `可以开 ${esc(shops)}` : "货从这里出发"}`;
    box = { w: here.offsetWidth, h: here.offsetHeight };
  };
  const clock = setInterval(read, 5000);

  const onFrame = (s) => {
    const seen = s.city ? Math.max(0, s.amt) * Math.max(0, 1 - s.sect * 3.2) : 0;
    here.style.opacity = seen.toFixed(3);
    here.style.visibility = seen < 0.05 ? "hidden" : "visible";
    if (s.at) {
      const x = s.narrow ? Math.min(Math.max(s.at.x - 40, 24), s.w - box.w - 12) : Math.min(s.at.x + 66, s.w - box.w - 20);
      const y = Math.min(s.at.y + 34, s.h - box.h - 18);
      here.style.transform = `translate(${x.toFixed(1)}px,${y.toFixed(1)}px)`;
      s.quiet("uQB", seen > 0.05 ? { x: x + box.w * 0.46, y: y + box.h * 0.48, rx: box.w * 0.82, ry: box.h * 0.78 } : null);
    } else s.quiet("uQB", null);
    const r = head.getBoundingClientRect(), b = qs.getBoundingClientRect();
    s.quiet("uQA", s.sect < 0.9 ? { x: r.left + r.width * 0.45, y: r.top + r.height * 0.5, rx: r.width * 0.72, ry: r.height * 0.72 }
      : s.narrow && s.sect <= 2.3 ? { x: s.w * 0.5, y: b.top + b.height * 0.56, rx: s.w * 1.4, ry: b.height * 0.74 } : null);
  };
  const leave = mountSite({ sections: () => [...el.querySelectorAll("section")], dock: () => qs,
    keep: () => [head, here, $(".lp-top")], onFrame, onSelect: (c) => { city = c; read(); } });

  // the four questions: choosing one turns the earth to its market
  const buttons = [...el.querySelectorAll("[data-ask]")];
  const pick = (n) => {
    buttons.forEach((b, i) => { b.setAttribute("aria-expanded", String(i === n)); b.closest("li").classList.toggle("open", i === n); });
    if (globe) globe.select(globe.cities.find((c) => c.n === ASKS[n].city));
  };
  buttons.forEach((b, n) => b.addEventListener("click", () => pick(n)));
  buttons[0].setAttribute("aria-expanded", "true");
  buttons[0].closest("li").classList.add("open");
  let seen = false;
  const watch = new IntersectionObserver(([e]) => {
    if (e.isIntersecting && !seen) pick(buttons.findIndex((b) => b.getAttribute("aria-expanded") === "true"));
    seen = e.isIntersecting;
  }, { threshold: 0.45 });
  watch.observe($("#ask"));

  ready.then((started) => {
    if (gone) return;
    globe = started;
    if (!globe) {                       // no WebGL: the first city stands still beside the words
      if (!window.TANGENT) { here.hidden = true; return; }
      [city] = window.TANGENT.cities;
      here.classList.add("still");
      read();
      return;
    }
    here.querySelectorAll("[data-step]").forEach((b) => b.addEventListener("click", () => globe.step(Number(b.dataset.step))));
    // First to the shore where it is afternoon at this moment.
    const awake = ["纽约", "洛杉矶", "伦敦", "柏林", "东京"].map((n) => globe.cities.find((c) => c.n === n))
      .sort((a, b) => Math.abs(local(a).hour - 15) - Math.abs(local(b).hour - 15))[0];
    setTimeout(() => { if (!gone && !seen) globe.select(awake); }, glide() === "auto" ? 0 : 350);
  });

  return () => {
    gone = true;
    clearInterval(clock);
    watch.disconnect();
    unplot();
    leave();
    document.body.classList.remove("moved");
  };
}
