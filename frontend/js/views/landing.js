// ===========================================================================
// views/landing.js — the project's public front page ("/").
//
// Recreated from the Tangent AI design handoff (Claude Design "Landing"): a
// long-scroll home — hero + static product mock, a dark "Fusion" concept band,
// two pillars (工作流 / Fusion), a dark 技术与算法 section (five capability
// cards), an open-source / self-hosting strip, a dark CTA, and the footer. The
// copy describes the open-source framework as it ships today: self-hosted, MIT,
// the seller brings their own model keys.
//
// This page renders its OWN nav + footer; main.js hides the shared app chrome on
// this route (body.landing-mode). Everything is styled by the .lp-* namespace in
// style.css. The only behaviours ported from the design's runtime are the
// --accent theming (now plain CSS) and the data-reveal scroll-in (below).
//
// CTAs: 开始使用 → /agents (the 工作流 sign-in intro); 登录 → the auth modal;
// 了解 Fusion → /fusion; 查看源代码 / 问题反馈 → the project's repository, derived
// from META.issues_url (ISSUES_URL; shown only when it is a …/issues address).
// ===========================================================================
import { state } from "../state.js";
import { esc } from "../components.js";
import { openLoginModal } from "./auth.js";

const MARK = `<span class="lp-logo-mark" aria-hidden="true">T</span>`;

const issuesUrl = () => (state.meta && state.meta.issues_url) || "";
// The repository is the issues address minus "/issues" (e.g. a GitHub repo).
function repoUrl() {
  const m = /^(https?:\/\/.+)\/issues\/?$/.exec(issuesUrl());
  return m ? m[1] : "";
}
function extLink(href, label, cls = "") {
  if (!href) return "";
  return `<a${cls ? ` class="${cls}"` : ""} href="${esc(href)}" target="_blank" rel="noopener">${label}</a>`;
}

function navActions() {
  // Logged-in members skip 登录 — they get a direct way into the workspace.
  if (state.account) return `<a class="lp-pill" href="/workflow" data-nav>进入工作台&nbsp;→</a>`;
  return `<button type="button" class="lp-login" id="lpLogin">登录</button>
        <a class="lp-pill" href="/fusion" data-nav>开始使用</a>`;
}

function html() {
  return `<div class="lp" id="lpRoot">

  <!-- NAV -->
  <header class="lp-nav">
    <nav class="lp-nav-inner" aria-label="主导航">
      <a class="lp-logo" href="/" data-nav>${MARK}<span class="lp-logo-name">Tangent&nbsp;AI</span></a>
      <div class="lp-nav-links">
        <a href="#fusion">Fusion</a>
        <a href="#workflows">工作流</a>
        <a href="#tech">技术</a>
        <a href="#open-source">开源</a>
      </div>
      <div class="lp-nav-actions">${navActions()}</div>
    </nav>
  </header>

  <!-- HERO -->
  <section class="lp-hero" id="top">
    <div class="lp-hero-glow"></div>
    <div class="lp-container lp-hero-inner">
      <div class="lp-eyebrow"><span class="lp-dot"></span>开源 · 一人跨境电商公司框架</div>
      <h1 class="lp-hero-title">一个人，也能运营一家跨境电商公司。</h1>
      <p class="lp-hero-sub">面向 Amazon 与 TikTok 卖家的开源框架：选品情报、平台对账、退税、回款与经营周报，由确定性引擎计算、多个模型协作解释 —— 每个数字都可溯源。</p>
      <div class="lp-hero-cta">
        <a class="lp-btn lp-btn-primary" href="/agents" data-nav>开始使用</a>
        ${extLink(repoUrl(), "查看源代码&nbsp;→", "lp-btn lp-btn-ghost")}
      </div>
      <p class="lp-hero-note">MIT 开源 · 自托管 · 自带模型密钥</p>

      <!-- PRODUCT MOCK -->
      <div class="lp-mock" data-reveal>
        <div class="lp-mock-card">
          <div class="lp-mock-input">
            <div class="lp-mock-input-text">帮我分析这个季度的销售数据，并标出对不上账的地方……</div>
            <span class="lp-mock-send" aria-hidden="true">↑</span>
          </div>
          <div class="lp-mock-panel">
            <div class="lp-mock-prow">
              <div class="lp-mock-tiers">
                <span class="lp-tier">高质量</span>
                <span class="lp-tier off">经济</span>
              </div>
              <span class="lp-mock-custom">自定义模型 ▾</span>
            </div>
            <div class="lp-mock-models">
              <span class="lp-chip">Opus 4.7&nbsp;&nbsp;×</span>
              <span class="lp-chip">GPT-5.1&nbsp;&nbsp;×</span>
              <span class="lp-chip">DeepSeek V4 Pro&nbsp;&nbsp;×</span>
              <span class="lp-mut">最多 5 个</span>
            </div>
          </div>
        </div>
        <div class="lp-mock-float">
          <span class="lp-check" aria-hidden="true">✓</span>
          <div>
            <div class="lp-float-t">3 个模型一致</div>
            <div class="lp-float-s">已核验 · 可溯源</div>
          </div>
        </div>
      </div>
    </div>
  </section>

  <!-- CONCEPT BAND (dark) -->
  <section class="lp-band" id="fusion" data-reveal>
    <div class="lp-container">
      <div class="lp-band-head">
        <div class="lp-eyebrow-d">Fusion</div>
        <h2>一个模型答错，<br>其它模型会纠正它。</h2>
        <p class="lp-band-sub">问一次，你配置的几个模型并行作答、相互核对、最终收敛。你不必看到中间的噪音 —— 只看到经得起推敲的结论。</p>
      </div>
      <div class="lp-flow">
        <div class="lp-flow-col">
          <div class="lp-flow-row"><span class="lp-flow-name">Opus 4.7</span><span class="lp-flow-tag ok">一致</span></div>
          <div class="lp-flow-row"><span class="lp-flow-name">GPT-5.1</span><span class="lp-flow-tag ok">一致</span></div>
          <div class="lp-flow-row"><span class="lp-flow-name">DeepSeek V4</span><span class="lp-flow-tag warn">质疑 Q3</span></div>
        </div>
        <span class="lp-flow-arrow" aria-hidden="true">→</span>
        <div class="lp-flow-fuse">
          <div class="lp-flow-fuse-k">共识</div>
          <div class="lp-flow-fuse-t">交叉核验 · 化解分歧</div>
        </div>
        <span class="lp-flow-arrow" aria-hidden="true">→</span>
        <div class="lp-flow-out">
          <div class="lp-check" aria-hidden="true">✓</div>
          <div class="lp-flow-out-t">已验证答案</div>
          <div class="lp-flow-out-s">附审计轨迹</div>
        </div>
      </div>
    </div>
  </section>

  <!-- FEATURES -->
  <section class="lp-features" id="workflows">
    <div class="lp-container">
      <div class="lp-section-head" data-reveal>
        <div class="lp-eyebrow-c">框架组成</div>
        <h2>确定性引擎 + 多模型协作，一条可信流水线。</h2>
      </div>

      <!-- Feature 1: Workflows → email delivery -->
      <div class="lp-feature" data-reveal>
        <div class="lp-feature-text">
          <div class="lp-feature-k">工作流</div>
          <h3>从数据到成品，自动送进你的邮箱。</h3>
          <p>上传平台结算、回款与经营数据：纯 Python 引擎完成对账、账龄、退税与现金测算，再由模型写成一页可转发的报告，按你设定的时间送到邮箱或企业微信。</p>
          <div class="lp-feature-list">
            <div><span class="d">—</span> 对账 · 应收催收 · 退税 · 现金位置</div>
            <div><span class="d">—</span> 跨境市场情报日报</div>
            <div><span class="d">—</span> 经营周报定时送达</div>
          </div>
          <a class="lp-feature-link" href="/agents" data-nav>了解工作流&nbsp;→</a>
        </div>
        <div class="lp-feature-visual">
          <div class="lp-panel">
            <div class="lp-panel-head">
              <span class="lp-panel-title">📧 收件箱 · Tangent</span>
              <span class="lp-badge-ok">已送达</span>
            </div>
            <div class="lp-mail">
              <div class="lp-mail-subject">您的 Q3 销售复盘报告已生成</div>
              <div class="lp-mail-meta">Tangent 引擎 · 今天 08:00 自动发送</div>
              <div class="lp-mail-body">已分析 3 份上传材料，生成 6 页报告并完成对账核验。分销渠道存在 1 处异常，详见正文。</div>
              <div class="lp-mail-attach">
                <span class="lp-mail-file">📄 Q3_销售复盘.pdf</span>
                <span class="lp-mail-size">1.2 MB</span>
              </div>
            </div>
            <div class="lp-panel-note">同一套流程也输出结算核对、应收账龄、现金跑道等成品 —— 按计划自动送达。</div>
          </div>
        </div>
      </div>

      <!-- Feature 2: Fusion -->
      <div class="lp-feature lp-feature-rev" data-reveal>
        <div class="lp-feature-text">
          <div class="lp-feature-k">Fusion</div>
          <h3>多个模型，一个站得住脚的答案。</h3>
          <p>选择质量档位或你自己的模型组合。Fusion 融合它们的推理，指出分歧所在并加以化解；还支持文件与图片输入、联网搜索和 Agent 模式。</p>
          <div class="lp-feature-list">
            <div><span class="d">—</span> 高质量与经济档位</div>
            <div><span class="d">—</span> 每次最多 5 个模型（可配置）</div>
            <div><span class="d">—</span> 自动择优融合</div>
          </div>
          <a class="lp-feature-link" href="/fusion" data-nav>了解 Fusion 如何运作&nbsp;→</a>
        </div>
        <div class="lp-feature-visual">
          <div class="lp-panel lp-panel-flex">
            <div class="lp-fbar"><span class="lp-fbar-name">Opus 4.7</span><span class="lp-fbar-meter" style="width:64%"></span></div>
            <div class="lp-fbar"><span class="lp-fbar-name">GPT-5.1</span><span class="lp-fbar-meter" style="width:78%"></span></div>
            <div class="lp-fbar"><span class="lp-fbar-name">DeepSeek V4 Pro</span><span class="lp-fbar-meter" style="width:52%"></span></div>
            <div class="lp-fbar-out">
              <span class="lp-check" aria-hidden="true">✓</span>
              <div>
                <div class="lp-fbar-out-t">融合答案已就绪</div>
                <div class="lp-fbar-out-s">择优 · 已化解 1 处分歧</div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  </section>

  <!-- TECH & ALGORITHM (dark) -->
  <section class="lp-tech" id="tech">
    <div class="lp-container">
      <div class="lp-tech-head" data-reveal>
        <div class="lp-eyebrow-d">技术与算法</div>
        <h2>引擎背后的五项核心能力。</h2>
        <p>不只是把模型拼在一起：数字由确定性引擎计算，模型只负责解释；历史会被记住，每个数字都能追溯到来源。</p>
      </div>

      <div class="lp-tech-grid" data-reveal>

        <!-- 0. Fusion architecture / reasoning -->
        <div class="lp-tech-hero">
          <div>
            <div class="lp-tech-tagrow">
              <span class="lp-tech-tag">Fusion 引擎架构</span>
              <span class="lp-tech-badge">交叉核验</span>
            </div>
            <h3>几个模型互相检查，单个模型的错误更难漏过。</h3>
            <p>Fusion 让几个模型并行作答、相互核对，再由一个模型融合出结论。高质量档与经济档可以混搭，在质量和成本之间由你自己取舍。</p>
          </div>
          <div class="lp-tech-meters">
            <div>
              <div class="lp-tech-meter-l"><span>并行作答</span><span class="v blue">多个模型</span></div>
              <div class="lp-tech-track"><span class="lp-tech-fill blue" style="width:96%"></span></div>
            </div>
            <div>
              <div class="lp-tech-meter-l"><span>融合输出</span><span class="v green">一个结论</span></div>
              <div class="lp-tech-track"><span class="lp-tech-fill green" style="width:42%"></span></div>
            </div>
          </div>
        </div>

        <!-- 1. Compounding memory -->
        <div class="lp-tech-card">
          <div class="lp-tech-tagrow">
            <span class="lp-tech-tag">企业大脑</span>
            <span class="lp-tech-badge">越用越懂你</span>
          </div>
          <h3>每次运行都存进你的企业大脑。</h3>
          <p>每份报告的指标都会存下来，之后的报告自动和历史对比；对账里你确认过的差异分类也会被记住，下次直接沿用。</p>
          <div class="lp-tech-warn">
            <span class="lp-tech-warn-i" aria-hidden="true">⚠</span>
            <div>
              <div class="lp-tech-warn-t">与 3 月相同的对账差异</div>
              <div class="lp-tech-warn-s">沿用你上次确认的分类：发票口径不一致</div>
            </div>
          </div>
        </div>

        <!-- 2. Traceability -->
        <div class="lp-tech-card" id="trace">
          <div class="lp-tech-tag">溯源</div>
          <h3>每个数字都能回到它的来源。</h3>
          <p>没有黑箱。报告里每个数字都带【N】编号，对应「数据来源与核验」表里的文件、字段与运行记录。</p>
          <div class="lp-tech-trace">
            <div class="lp-tech-trace-q">Q3 净营收达到 <span class="lp-tech-hl">$3.21M</span>，环比 Q2 增长 9%。</div>
            <div class="lp-tech-trace-rows">
              <div><span class="k">文件</span><span class="v">finance_q3.xlsx</span></div>
              <div><span class="k">单元格</span><span class="v">Summary!F14</span></div>
              <div><span class="k">运行</span><span class="v blue">#a3f9 · 3 个模型</span></div>
            </div>
          </div>
        </div>

        <!-- 3. Industry workflows -->
        <div class="lp-tech-card">
          <div class="lp-tech-tag">行业工作流</div>
          <h3>懂你的行业，成品自动送到手里。</h3>
          <p>内置跨境电商的流程模板（平台结算、退税、账龄）。你只需上传材料，引擎自动完成处理，把可交付的成品直接送到你手里。</p>
          <div class="lp-tech-flow">
            <div class="lp-tech-flow-step">
              <div class="lp-tech-flow-emoji" aria-hidden="true">📤</div>
              <div class="lp-tech-flow-l">上传材料</div>
            </div>
            <span class="lp-tech-flow-arrow" aria-hidden="true">→</span>
            <div class="lp-tech-flow-step b">
              <div class="lp-tech-flow-emoji" aria-hidden="true">⚙️</div>
              <div class="lp-tech-flow-l">自动处理</div>
            </div>
            <span class="lp-tech-flow-arrow" aria-hidden="true">→</span>
            <div class="lp-tech-flow-step g">
              <div class="lp-tech-flow-emoji" aria-hidden="true">📦</div>
              <div class="lp-tech-flow-l">成品送达</div>
            </div>
          </div>
        </div>

        <!-- 4. Data privacy -->
        <div class="lp-tech-card">
          <div class="lp-tech-tag">数据留在你手里</div>
          <h3>部署在你自己的服务器上。</h3>
          <p>数据存放在你自己的服务器；设置 FERNET_KEYS 后，上传的文件、报告与对话都加密保存。处理时只发给你配置的服务：模型服务商，以及你启用的邮件、企业微信与搜索。</p>
          <div class="lp-tech-priv">
            <span class="lp-tech-priv-i" aria-hidden="true">🔒</span>
            <div class="lp-tech-chips">
              <span class="lp-tech-chip">自托管</span>
              <span class="lp-tech-chip">可选加密存储</span>
              <span class="lp-tech-chip">自带模型密钥</span>
            </div>
          </div>
        </div>

      </div>
    </div>
  </section>

  <!-- OPEN SOURCE / SELF-HOSTING -->
  <section class="lp-ent" id="open-source" data-reveal>
    <div class="lp-container">
      <div class="lp-eyebrow-c">开源</div>
      <h2>装在你自己的机器上，归你所有。</h2>
      <div class="lp-ent-grid">
        <div class="lp-ent-tile">MIT 许可证</div>
        <div class="lp-ent-tile">自托管</div>
        <div class="lp-ent-tile">自带模型密钥</div>
        <div class="lp-ent-tile">SQLite / PostgreSQL</div>
        <div class="lp-ent-tile">Docker Compose</div>
      </div>
    </div>
  </section>

  <!-- CTA -->
  <section class="lp-cta" id="cta" data-reveal>
    <div class="lp-container">
      <div class="lp-cta-card">
        <div class="lp-cta-glow"></div>
        <div class="lp-cta-inner">
          <h2>把你最棘手的问题交给它。</h2>
          <p>开源、自托管：接入你自己的模型密钥和数据，在自己的电脑或服务器上就能跑起来。</p>
          <div class="lp-cta-actions">
            <a class="lp-btn lp-btn-light" href="/agents" data-nav>开始使用</a>
            ${extLink(repoUrl(), "查看源代码&nbsp;→", "lp-btn lp-btn-dghost")}
          </div>
        </div>
      </div>
    </div>
  </section>

  <!-- FOOTER -->
  <footer class="lp-footer">
    <div class="lp-footer-grid">
      <div>
        <a class="lp-footer-logo" href="/" data-nav>${MARK}<span class="lp-logo-name">Tangent&nbsp;AI</span></a>
        <p class="lp-footer-tag">一人跨境电商公司的开源框架。</p>
      </div>
      <div class="lp-footer-col">
        <span class="h">产品</span>
        <a href="#fusion">Fusion</a>
        <a href="#workflows">工作流</a>
        <a href="#trace">溯源</a>
        <a href="#tech">技术</a>
      </div>
      <div class="lp-footer-col">
        <span class="h">项目</span>
        ${extLink(repoUrl(), "源代码")}
        ${extLink(issuesUrl(), "问题反馈")}
        <a href="/changelog">更新日志</a>
      </div>
      <div class="lp-footer-col">
        <span class="h">文档</span>
        <a href="/help">帮助中心</a>
        ${extLink(repoUrl() && `${repoUrl()}/blob/main/LICENSE`, "MIT 许可证")}
      </div>
    </div>
    <div class="lp-footer-bar">
      <span>Tangent AI · MIT 许可证 · 每个数字可溯源。</span>
      <span class="lp-float-s">开源 · 自托管</span>
    </div>
  </footer>

</div>`;
}

export async function mount(el) {
  el.innerHTML = html();
  const root = el.querySelector("#lpRoot");

  // 登录 → the shared auth modal (lives outside this view, in #modalRoot).
  const login = el.querySelector("#lpLogin");
  if (login) login.addEventListener("click", () => openLoginModal());

  // Scroll-reveal — port of the design's IntersectionObserver. Armed only here, so
  // a no-JS / unsupported browser keeps everything visible (.reveal-on absent).
  let io = null;
  if (root && "IntersectionObserver" in window) {
    root.classList.add("reveal-on");
    io = new IntersectionObserver((entries) => {
      entries.forEach((e) => {
        if (e.isIntersecting) { e.target.classList.add("is-in"); io.unobserve(e.target); }
      });
    }, { threshold: 0.12 });
    root.querySelectorAll("[data-reveal]").forEach((node) => io.observe(node));
  }

  return () => { if (io) io.disconnect(); };
}
