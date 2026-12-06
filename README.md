# Tangent AI — One person cross border e commerce company framework

**This is a one person e commerce company framework for cross border e commerce on Amazon and TikTok. It covers all the steps from the initial product selection to the final sales report generation. It has been already used by small businesses in Shenzhen, China.**

Open source (MIT) and self-hosted: you run it on your own computer or server, with your
own model API keys. There are no plans, prices or quotas.

> **Status labels in this README:** ✅ **Shipped** = in the code today · 🚧 **Planned** =
> not built yet. Five of the eight stages of the loop are shipped; see
> [The automation loop](#the-automation-loop).

---

## Require Inputs
User should input their desired model provider's API key along with API access to Amazon and TikTok. Make sure full access is granted.

- ✅ **A model API key** (required): Anthropic, DeepSeek, Qwen, Kimi, OpenAI, Gemini and
  others; at least one, in `.env`.
- 🚧 **Amazon / TikTok API access** (planned): the platform connectors are not built yet.
  Today you upload your platform exports (CSV / Excel, and Amazon's Settlement Flat File
  V2 for 对账).

---

## Core Architectures: Fusion + Experience Architecture

✅ **Fusion** (`/fusion`, sign-in required) is a multi-turn multi-model chatbot: ask a
question, several models answer, and one fused answer is reconciled from them (when one model
is wrong, the others catch it). Every chat is a **persisted, per-conversation memory** owned
by the account, with a conversation list to revisit past chats (encrypted at rest when
`FERNET_KEYS` is set). Only models whose key you configured take part; each account is
limited to `FUSION_ACCOUNT_RATE_LIMIT` turns (default 500 a day).

✅ **Fusion 2.0** (2026-06-21) makes the chat multimodal and agentic, reusing the report engine:
attach **documents** (PDF/Excel/CSV/Word — every model reads them) or **images** (vision-capable
models see them; `qwen-vl-max` gives a domestic vision path); **organize** with pin / title-search
/ Markdown-export; toggle **🌐 live web search** (Qwen `enable_search` + Claude's native tool); and
**🛠 Agent mode**, where one model runs a tool loop and **generates real files** (Excel / PDF / PPT
/ Word / SVG) you can download. Attachments are account/conversation-scoped (encrypted at
rest when `FERNET_KEYS` is set). Per-conversation personas (角色) and a hand-off that turns a
conversation into a full report are shipped too.

🚧 **Experience Architecture** (planned, not built yet; today's seeds are listed under
[How the engines stay trustworthy](#how-the-engines-stay-trustworthy))
Using Evolve R architecture. It treats experience not as a log to be stored, but as a living architecture that the agent continually builds and draws from. The system runs on a closed loop: during offline self-distillation, the agent reviews its own past trajectories—both wins and losses—and compresses them into a small set of reusable strategic principles. These principles are deduplicated, merged, and scored by how often they actually help, so the experience base stays lean and high-signal. In the online phase, the agent retrieves those principles on demand through a <search_experience> action, letting distilled wisdom shape its reasoning before it ever touches an external knowledge base.

Then reinforcement learning closes the cycle: trajectories generated under the guidance of these principles are used to update the policy, so the agent learns not just what to do, but when and which experience is worth leaning on. It's a fusion of reflection, retrieval, and reinforcement—all driven by the agent's own interactions rather than an external teacher.

---

## Quick start

**You need:** Python 3.9+, git, and at least one model API key — for example an Anthropic
key (https://console.anthropic.com/settings/keys) or a DeepSeek key. Treat keys like
passwords.

**Set up (once):**
```bash
git clone https://github.com/thcgogogo/AI_Cross_Border_Commerce_Company.git
cd AI_Cross_Border_Commerce_Company
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```
Open `.env` in any text editor and paste your key over `sk-ant-paste-your-key-here` (or
uncomment another provider's line). Save.

**Run (every time):**
```bash
source .venv/bin/activate   # if this Terminal is fresh
python app.py
```
Open **http://localhost:8000**. Press **Control+C** in the Terminal to stop.

**First use:** click **创建所有者账户** (top-right). The first account on an install is the
owner; after that sign-up is closed, except for emails you list in `SIGNUP_ALLOWED_EMAILS`
in `.env`. Forgot a password? Run `python scripts/reset_password.py you@example.com`. The
**新手引导** wizard opens automatically:

1. 公司与行业 — pick your industry (selects the report template pack)
2. 上传数据 — or click **用示例数据体验** (a bundled 12-week dataset; no file needed)
3. 确认指标 — KPI column guesses are pre-filled from your file's headers
4. 导入历史数据 — optional: import 6–12 months of old spreadsheets so the very
   first report already has 与历史对比 trend context
5. 生成第一份报告 — watch the live agent feed; read/download the branded PDF
6. 开启每周自动送达 — one click schedules every Monday 08:00 email/企业微信 delivery

**Navigation:** **Fusion** (the multi-model chat) / **工作流** (数据分析+报告生成 · 跨境财务 ·
跨境市场情报日报) / **帮助中心** / **更新日志** · bugs and questions: **问题反馈** (GitHub Issues).

## Configuration

Everything is optional except one model key. The full list with comments is in
[.env.example](.env.example); the ones you are most likely to set:

| Variable | What it does |
|---|---|
| `ANTHROPIC_API_KEY`, `DEEPSEEK_API_KEY`, `DASHSCOPE_API_KEY`, … | Model keys (at least one) |
| `TEAM_MODEL_PRESET=domestic` | Run the whole team on DeepSeek (no Anthropic key needed) |
| `SIGNUP_ALLOWED_EMAILS` | Who may sign up after the owner |
| `SMTP_HOST`, `SMTP_USER`, `SMTP_PASS`, … | Email delivery of scheduled reports |
| `MI_ENABLED=1`, `MI_SEARCH_API_KEY` | Turn on the daily 市场情报 report (博查 web search) |
| `FERNET_KEYS` | Encrypt uploads, PDFs and Fusion chats at rest |
| `PHONE_VERIFICATION=1` | SMS codes for sign-up and password reset (off by default) |

## The automation loop

One pipeline from product selection to the final report. Each shipped stage is a
**deterministic engine** (pure Python — the model never does the arithmetic) whose results
one writer model explains, and every stage's output feeds the next. Having the Fusion
council explain each stage is 🚧 planned.

| # | Stage | What it does | Status |
|---|---|---|---|
| 1 | **选品** Product research | A daily market & policy digest for your platforms, markets and category, from fresh web data. Scoring products, markets and competitors is 🚧 planned | ✅ shipped: the digest (`market_intel_engine`) |
| 2 | **上架定价** Listing & pricing | Draft listing copy; compute a margin-safe price floor | 🚧 roadmap (`margin_engine`) |
| 3 | **订单入账** Order capture | Pull Amazon / TikTok orders into one ledger automatically | 🚧 roadmap (SP-API + TikTok Shop connectors) |
| 4 | **对账** Settlement reconciliation | Match platform ↔ bank ↔ ledger; explain every gap; surface 未解释差异 | ✅ shipped (`settlement_engine`) |
| 5 | **开票** Invoicing | Generate a branded invoice per order | 🚧 roadmap |
| 6 | **税务** Tax & rebate | 退税 / 无票免税 / 发票审核 | ✅ shipped (`rebate_engine` · `vatexempt_engine` · `invoice_audit_engine`) |
| 7 | **回款与资金** AR & cash | Aging + 催收 drafts + cash position / runway | ✅ shipped (`ar_aging_engine` · `dunning` · `cash_position_engine`) |
| 8 | **经营报告** Reporting | Weekly/monthly synthesis with every number traceable | ✅ shipped (the report team) |

Until the platform connectors land, order and settlement data comes in as CSV/Excel
uploads — the same stream the shipped engines already read (Amazon Settlement Flat File V2
is supported today via `templates_platforms/amazon`).

## How the engines stay trustworthy

- **No LLM arithmetic.** Every number is computed in pure Python and injected under a
  "must not recompute" header; the Fusion council only explains what the engine decided.
- **Every figure traceable.** Each number carries a 【N】 anchor backed by a
  数据来源与核验 source table; an auto-audit flags any figure it cannot trace.
- **Deterministic trends.** 环比/同比, streaks and anomalies come from a real engine,
  never from a model.
- **Seeds of the learning loop** — 👍/👎 report feedback is collected (later runs don't use
  it yet), learned exception classifications are reused, and the company brain remembers
  KPIs, glossary terms and every metric. The Experience Architecture (🚧 planned) builds on
  these.

## Status & roadmap

**Shipped:** the Fusion council (chat, file/vision input, web search, agent mode,
personas), the deterministic finance engines (对账 / AR+催收 / 三流合一 / 退税 / 发票审核 /
无票免税 / 现金位置 / 市场情报), the report team + company brain, scheduled delivery, and
China/domestic mode.

**Roadmap** (in build order):

1. **Platform connectors** — Amazon SP-API + TikTok Shop (US/UK) live data pulls
   (see [docs/connector-architecture.md](docs/connector-architecture.md)).
2. **Setup wizard** — pick your council models, paste their keys, and connect your
   platforms from the UI (today: keys go in `.env`).
3. **Action ledger** — agents *propose* actions; only safe/read-only ones auto-execute;
   **payments and safety-relevant actions always require a human approval.**

## Running on domestic models (no Anthropic key)

The team defaults to Claude. To run entirely on domestic models:

```bash
TEAM_MODEL_PRESET=domestic     # every agent + metric extraction + the audit → DeepSeek
DEEPSEEK_API_KEY=sk-...        # the only model key you then need
```

For a per-agent mix, edit `memory_store/model_overrides.json` (an override wins over the
preset). Each provider reads its key from a specific env var — the name must match exactly
(Qwen = `DASHSCOPE_API_KEY`, Kimi = `MOONSHOT_API_KEY`), and mainland-console keys need the
`<PREFIX>_BASE_URL` endpoint override:

| Provider | Key env var | Mainland endpoint override |
|---|---|---|
| DeepSeek | `DEEPSEEK_API_KEY` | — (default works) |
| Alibaba Qwen | `DASHSCOPE_API_KEY` | `DASHSCOPE_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1` |
| Moonshot · Kimi | `MOONSHOT_API_KEY` | `MOONSHOT_BASE_URL=https://api.moonshot.cn/v1` |
| MiniMax | `MINIMAX_API_KEY` | — (`api.minimax.chat` default works) |

Note: mainland AI platforms require **实名认证** (real-name verification) before their API
will bill — a positive balance alone returns `402 insufficient_balance`. Reasoning models
(e.g. `MiniMax-M3`) are handled automatically: their `<think>…</think>` blocks are stripped
so raw chain-of-thought never reaches a deliverable.

## Deployment

Local use needs nothing beyond the Quick start (SQLite, no email, SMS off — all
zero-config). For a server:

```bash
docker compose up -d      # nginx → gunicorn app + scheduler worker + PostgreSQL 16 + redis
```

Set the production env (`SECRET_KEY`, `DATABASE_URL`, `SMTP_*`, `FERNET_KEYS` — all
documented in [.env.example](.env.example)), run `alembic upgrade head` (0001–0020), and
schedule `scripts/backup.sh`. Full runbook: **[docs/ops.md](docs/ops.md)**.

## Tests

```bash
pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q     # 465 passed
```

The suite is hermetic: no network, no real model calls (they are faked, and their cost is
still recorded through the real per-run path), and it never reads your `.env` or touches
your local `data/`.

## Troubleshooting

| Problem | Fix |
|---|---|
| `No ANTHROPIC_API_KEY found` | Create `.env` from `.env.example` and paste your real key. |
| `401` invalid key | An old key/redirect in your shell can shadow `.env`: `unset ANTHROPIC_API_KEY`. No quotes/spaces around the key. |
| Run needs `DEEPSEEK_API_KEY` | You set `TEAM_MODEL_PRESET=domestic` (China mode) but no DeepSeek key — add `DEEPSEEK_API_KEY` to `.env`. In this mode no Anthropic key is needed. |
| Kimi/Qwen `401` "invalid authentication" | The key env-var name must match `PROVIDERS[...]["env_key"]` (Qwen reads `DASHSCOPE_API_KEY`), and a mainland-console key needs the `*_BASE_URL` override to its `.cn` endpoint (see above). |
| MiniMax `402 insufficient_balance` | Mainland API billing requires **实名认证** (real-name verification) on the MiniMax console — not just a top-up. |
| Sign-up says it is closed | The owner account already exists. Add the email to `SIGNUP_ALLOWED_EMAILS` in `.env` and restart. |
| Forgot a password | On the server: `python scripts/reset_password.py you@example.com` |
| Fusion says no model is available | No model key is set: add one to `.env`, then click 重新检测. |
| Port 8000 busy | `PORT=8001 python app.py` |
| `ModuleNotFoundError` | `source .venv/bin/activate` then `pip install -r requirements.txt`. |
| Scheduled job didn't fire | The app (or the scheduler container) must be running; check cron validity and that the timezone is Asia/Shanghai. |
| Chinese PDF shows □□□ | Restore the bundled `assets/fonts/NotoSansSC-Regular.ttf`. |
| Email not sending | Set the `SMTP_*` vars in `.env`; unset SMTP is skipped on purpose. |

## Project layout

```
Company_Agent_Demo/
├── app.py                  ← the Flask app + JSON API + page shells (run this)
├── scheduler.py            ← standalone cron worker (production; in-process in dev)
├── agent_team/
│   ├── config.py           ← the org chart (AGENTS) + model catalog + every env knob
│   ├── orchestrator.py     ← the CEO: plan → delegate → synthesize → verify
│   ├── providers.py        ← ModelRouter — one client for every model provider
│   ├── base_agent.py / llm.py / memory.py / file_tools.py / deliverables.py
│   ├── settlement_engine.py / crossborder_adapters.py   ← 对账 (Amazon FFV2 adapter)
│   ├── ar_aging_engine.py / dunning.py                  ← 应收账款 + 催收
│   ├── cash_position_engine.py                          ← 现金位置 / 资金跑道
│   ├── rebate_engine.py / vatexempt_engine.py / invoice_audit_engine.py / threeflow_engine.py
│   ├── market_intel_engine.py / market_intel_search.py  ← 市场情报
│   ├── trends.py / verification.py / workflow_chassis.py
│   ├── db.py / models.py / metrics_store.py             ← the company brain
│   ├── crypto.py / security.py / sms.py
│   ├── pdf_report.py / delivery.py / scheduler.py
│   └── customers.py / onboarding.py / helpdocs.py / workspace.py
├── scripts/                ← reset_password.py · backup.sh · entrypoint.sh
├── migrations/             ← Alembic 0001–0020 (`alembic upgrade head`)
├── templates_industry/ templates_ar/ templates_platforms/  ← editable YAML packs (platforms: amazon + generic)
├── frontend/               ← vanilla-JS SPA: index.html + style.css + js/
├── docs/                   ← ops.md · product-brief.md · connector-architecture.md · help/
├── tests/                  ← hermetic pytest suites (465 passing)
├── LICENSE                 ← MIT
└── data/ uploads/ memory_store/ outputs/  ← your local state (git-ignored)
```

**Privacy & safety:** everything runs on your machine/server, and your data leaves it only
for the services you configure: the model providers (each run sends them what it
processes), plus SMTP, 企业微信 and 博查 search when you turn those on. Uploads, report PDFs
and Fusion chats are encrypted at rest when `FERNET_KEYS` is set; passwords are stored
only as salted hashes, SMS codes only as hashes; SMTP credentials and webhook URLs are
never logged; downloads require login + ownership checks; one account never sees another
company's data.

## License

MIT — see [LICENSE](LICENSE).
