// ===========================================================================
// views/landing.js — the front page for visitors ("/").
//
// It shows the product by what it says: four questions a seller would ask and the answers of the
// running app, for a made-up shop (the page says so). Nothing here may promise more than the app
// does: no customers, reviews, numbers or features that do not exist.
//
// The page draws its own top and bottom; main.js hides the frame of the app here
// (body.landing-mode). Styles: .lp-* in style.css. The moving picture: sky.js.
//
// 开始使用 → /chat, which opens sign-up on a new install and sign-in on any other (auth.openEntryModal),
// so it leads somewhere in every sign-up mode. 自己安装一份 → the README of the repository
// (from META.issues_url), else the help page.
// ===========================================================================
import { state } from "../state.js";
import { esc } from "../components.js";
import { paintSky } from "../sky.js";
import { openLoginModal, signupMode } from "./auth.js";

const MARK = `<span class="brand-mark" aria-hidden="true"><svg viewBox="0 0 26 26" fill="none" stroke-width="2.2" stroke-linecap="round"><path d="M3 24A15 15 0 0 1 25 12.5" stroke="#edf3ff"/><path d="M1 13.4 24 3" stroke="#a9caff"/></svg></span>`;

// Who gets in here, said before the click.
const WHO = {
  first_owner: "这台服务器还没有账户，第一个注册的人就是所有者。",
  invite_only: "有账户或者收到了邀请，就能从这里进来。没有也没关系，可以自己装一份，免费。",
  closed: "有账户的请登录。收到了邀请链接，直接打开链接就行。没有也没关系，可以自己装一份，免费。",
};

// Copied from the running app, for a made-up shop. tone: the colours of the verdicts in chat.js.
const ANSWERS = [
  { ask: "哪些广告在浪费钱？", head: "6 个搜索词需要处理：停投 1 个，降价 2 个，单独投放 3 个。", basis: "依据：Amazon 广告报告、成本表", items: [
    { verdict: "停投", tone: "pill-error", name: "yoga mat", why: "40 次点击，没有订单。至少要 7.3% 的点击下单才不亏。", how: "在这个广告组添加「否定精准」关键词",
      figures: [["花费", "US$32.00"], ["点击", "40 次"], ["订单", "0 单"], ["广告后利润", "-US$32.00"]] },
    { verdict: "单独投放", tone: "pill-done", name: "yoga mat non slip", why: "70 次点击带来 19 单，转化率 27.1%，只需要 13.3% 就能留住你想要的利润。", how: "新建一个精准关键词，出价 US$1.00",
      figures: [["花费", "US$56.00"], ["点击", "70 次"], ["订单", "19 单"], ["广告后利润", "US$153.00"]] }] },
  { ask: "哪些商品在流失买家？", head: "2 个商品需要处理：没购买 1 个，缺货 1 个。", basis: "依据：Amazon 业务报告、搜索词报告、成本表", items: [
    { verdict: "没购买", tone: "pill-error", name: "瑜伽垫", why: "少卖约 100 件：转化下降约占 94 件，访客减少约占 6 件。", how: "先改五点描述，处理差评里的问题，再试优惠券。",
      figures: [["销量", "190 件"], ["之前的销量", "290 件"], ["转化率", "4.6%"], ["估计少赚", "US$1,100.00"]] },
    { verdict: "缺货", tone: "pill-error", name: "折叠台灯", why: "成本表里的库存是 0。", how: "先补货，到货前暂停它的广告。",
      figures: [["销量", "12 件"], ["之前的销量", "50 件"], ["转化率", "2.4%"], ["估计少赚", "US$527.50"]] }] },
  { ask: "哪些达人值得合作？", head: "3 个达人需要处理：加大合作 1 个，查退款 1 个，降佣金 1 个。", basis: "依据：TikTok Shop 联盟订单、成本表", items: [
    { verdict: "加大合作", tone: "pill-done", name: "@yogajane", why: "平均每件赚 US$6.21，达到了你想留的 US$5.00。", how: "优先给这个达人寄新品、发定向邀请。",
      figures: [["利润（未含广告费）", "US$211.25"], ["已结算订单", "34 单"], ["佣金比例", "15.0%"], ["退款", "1 件"]] },
    { verdict: "查退款", tone: "pill-error", name: "@mat_reviews", why: "20 件里退了 9 件（45.0%），就算佣金是 0，平均每件也只会亏 US$1.65。", how: "先看退款原因：视频里说的尺寸、材质和效果，和实物是不是一样。",
      figures: [["利润（未含广告费）", "-US$74.25"], ["已结算订单", "20 单"], ["佣金比例", "15.0%"], ["退款", "9 件"]] }] },
  { ask: "财务上有什么要核对？", head: "7 件事要处理：对账 1 件，应收 4 件，三流合一 2 件。", basis: "依据：平台结算单、银行流水、应收台账、报关单", items: [
    { verdict: "对账", tone: "pill-queued", name: "平台和银行", why: "应收 ¥2,210.00，到账 ¥2,106.00。",
      figures: [["要处理", "1 件"], ["未解释差异", "¥225.00"]] },
    { verdict: "应收", tone: "pill-error", name: "逾期应收", why: "应收账款总额 ¥15,000.00，全部已经逾期。",
      figures: [["要处理", "4 件"], ["逾期总额", "¥15,000.00"]] }] },
];

const DOES = [
  ["问问你的店铺", "一个输入框。用一句话问，或者把报表拖进来。先给结论，再给原因和依据。"],
  ["广告和买家", "每个 Amazon 搜索词按扣掉成本后的利润判断：停投、降价、加价。每个掉销量的商品，找出一个先改的地方。"],
  ["达人", "TikTok Shop 达人按你真正留下的钱排名，不按销售额。谁该催、谁该问，每天列好。"],
  ["标题、图片和视频", "标题里的每个数字都要能在商品资料里找到。图片只用你自己拍的照片，AI 不画商品。"],
  ["跨境财务", "平台、银行和账本三边核对。应收、发票、退税和现金，对不上的一笔一笔列出来。"],
  ["新品", "利润、需求、能不能卖、市场挤不挤、小批试卖。一步没过，就不用再花钱。"],
];

const issuesUrl = () => (state.meta && state.meta.issues_url) || "";
// The repository is the address for issues minus "/issues".
const repoUrl = () => (/^(https?:\/\/.+)\/issues\/?$/.exec(issuesUrl()) || [])[1] || "";
const outside = (href, label, cls = "") => (href
  ? `<a${cls ? ` class="${cls}"` : ""} href="${esc(href)}" target="_blank" rel="noopener">${label}</a>` : "");
const install = (cls) => (repoUrl() ? outside(`${repoUrl()}#quick-start`, "自己安装一份", cls)
  : `<a class="${cls}" href="/help/quickstart">自己安装一份</a>`);

// 问题反馈 for somebody without an account: what the owner of this site has set up, or nothing.
const help = () => {
  const { url, contact } = (state.meta && state.meta.visitors_help) || {};
  return url ? outside(url, "问题反馈") : contact ? `<span>问题反馈：${esc(contact)}</span>` : "";
};

const itemHTML = (i) => `<li class="chat-item"><span class="pill ${i.tone}">${i.verdict}</span>
    <div class="chat-item-text"><b>${i.name}</b><p>${i.why}</p>${i.how ? `<p class="how">${i.how}</p>` : ""}</div>
    <ul class="chat-figures">${i.figures.map(([k, v]) => `<li><span>${k}</span><b>${v}</b></li>`).join("")}</ul></li>`;

const answerHTML = (a) => `<h3>${a.head}</h3><ol>${a.items.map(itemHTML).join("")}</ol>
    <p class="lp-base"><span>${a.basis}</span><span>示例店铺，数字是虚构的</span></p>`;

function html() {
  const mode = signupMode();
  // Where nobody can sign up, a copy of one's own is the way in for most visitors.
  const [enter, own] = mode === "closed" ? ["ghost-btn", "run-btn"] : ["run-btn", "ghost-btn"];
  return `<div class="lp">
  <header class="lp-nav"><nav class="lp-wrap" aria-label="主导航">
    <a class="brand" href="/" data-nav>${MARK}<span>Tangent AI</span></a>
    <div class="lp-links"><a href="#does">能做什么</a><a href="#proof">数怎么算</a><a href="#own">装在自己电脑上</a></div>
    <div class="lp-enter"><button type="button" class="lp-login">登录</button>
      <a class="run-btn" href="/chat" data-nav>开始使用</a></div>
  </nav></header>

  <div class="lp-hero"><canvas class="lp-sky" aria-hidden="true"></canvas><div class="lp-wrap">
    <h1><span>你睡着的时候，</span><span>店铺在对岸开着。</span></h1>
    <p class="lp-sub">把 Amazon 和 TikTok Shop 的报表拖进来，问一句话。Tangent AI 告诉你哪条广告该停、哪个货先补、哪笔钱还没到，每个结论都写明依据。</p>
    <div class="lp-cta"><a class="${enter}" href="/chat" data-nav>开始使用</a>${install(own)}</div>
    <p class="lp-note">${WHO[mode]}</p>
    <div class="lp-panel">
      <div class="lp-asks" role="group" aria-label="示例问题">${ANSWERS.map((a, n) =>
    `<button type="button" class="tab" data-ask="${n}">${a.ask}</button>`).join("")}</div>
      <div class="lp-answer" aria-live="polite"></div>
    </div>
  </div></div>

  <section id="does"><div class="lp-wrap">
    <h2>一个人要做的事，它一件一件帮你看。</h2>
    <ul class="lp-does">${DOES.map(([title, what]) => `<li><h3>${title}</h3><p>${what}</p></li>`).join("")}</ul>
  </div></section>

  <section class="lp-proof" id="proof"><div class="lp-wrap lp-split">
    <div><h2>数由程序算。<br>AI 只负责说清楚。</h2>
      <p>每单最多能花多少广告费，是用你填的成本一步一步算出来的，不是模型猜的。缺一项成本，它就说缺，不会编一个数给你。</p></div>
    <dl class="lp-calc">${[["售价", "US$25.00"], ["商品成本", "− 6.00"], ["运费", "− 4.25"], ["平台费 15%", "− 3.75"], ["你想留的利润", "− 5.00"]].map(([k, v]) =>
    `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("")}
      <div class="sum"><dt>每单最多花</dt><dd>US$6.00</dd></div></dl>
  </div></section>

  <section class="lp-end" id="own"><div class="lp-wrap">
    <h2>装在你自己的电脑上，<br>数据就在你手里。</h2>
    <ul class="lp-own">
      <li><b>免费，MIT 开源</b><span>没有套餐，也没有用量限制。源代码谁都能看、能改。</span></li>
      <li><b>用你自己的模型密钥</b><span>模型费用由你直接付给服务商。现成的问题和读文件都不用密钥。</span></li>
      <li><b>改动由你来做</b><span>它只给建议。广告、图片和给达人的消息，都由你自己改、自己发。</span></li>
    </ul>
    <div class="lp-cta"><a class="${enter}" href="/chat" data-nav>开始使用</a>${install(own)}</div>
  </div></section>

  <footer class="lp-foot"><div class="lp-wrap">
    <a class="brand" href="/" data-nav>${MARK}<span>Tangent AI</span></a>
    <a href="/help">帮助中心</a><a href="/changelog">更新日志</a>${help()}${
  outside(repoUrl(), "源代码")}${repoUrl() ? outside(`${repoUrl()}/blob/main/LICENSE`, "MIT 许可证") : ""}
  </div></footer>
</div>`;
}

export async function mount(el) {
  el.innerHTML = html();
  el.querySelector(".lp-login").addEventListener("click", () => openLoginModal());
  // Down the page without a new address: the router would draw the page again from the top.
  el.querySelector(".lp-links").addEventListener("click", (e) => {
    const to = e.target.closest("a") && el.querySelector(e.target.closest("a").getAttribute("href"));
    if (!to) return;
    e.preventDefault();
    to.scrollIntoView();
  });

  const show = (n) => {
    el.querySelectorAll("[data-ask]").forEach((b) => {
      const on = Number(b.dataset.ask) === n;
      b.classList.toggle("on", on);
      b.setAttribute("aria-pressed", String(on));
    });
    el.querySelector(".lp-answer").innerHTML = answerHTML(ANSWERS[n]);
  };
  el.querySelector(".lp-asks").addEventListener("click", (e) => {
    const ask = e.target.closest("[data-ask]");
    if (ask) show(Number(ask.dataset.ask));
  });
  show(0);

  return paintSky(el.querySelector(".lp-sky"));
}
