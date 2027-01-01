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
- **When others use your site**: on a server your keys pay for your own account only. Each other
  seller enters an Alibaba key of their own on `/settings` and pays Alibaba directly.
- 🚧 **Amazon / TikTok API access** (planned): the platform connectors are not built yet.
  Today you upload your platform exports (CSV / Excel, and Amazon's Settlement Flat File
  V2 for 对账).

---

## Core Architectures: Fusion + Experience Architecture

✅ **Fusion** (`/fusion`, sign-in required) is a multi-turn multi-model chatbot: ask a
question, several models answer, and a judge reconciles them against the evidence.
Every chat is a **persisted, per-conversation memory** owned
by the account, with a conversation list to revisit past chats (encrypted at rest when
`FERNET_KEYS` is set). Only models whose key you configured take part; each account is
limited to `FUSION_ACCOUNT_RATE_LIMIT` turns (default 500 a day).

✅ **Fusion 2.0** (2026-06-21) makes the chat multimodal and agentic, reusing the report engine:
attach **documents** (PDF/Excel/CSV/Word — every model reads them) or **images** (vision-capable
models see them; `qwen4-max` gives a domestic vision path); **organize** with pin / title-search
/ Markdown-export; toggle **🌐 live web search** (Qwen `enable_search` + Claude's native tool); and
**🛠 Agent mode**, where the selected workflow **generates real files** (Excel / PDF / PPT
/ Word / SVG) you can download. Attachments are account/conversation-scoped (encrypted at
rest when `FERNET_KEYS` is set). Per-conversation personas (角色) and a hand-off that turns a
conversation into a full report are shipped too.

**Commerce workflows** are available from the Fusion launcher or `/workflow settlement`.
Ten named tasks share the same authenticated routes as their dedicated pages. The operator
can enable council decisions for each workflow and for Agent mode. See the
[rollout guide](docs/fusion-workflows.md) and [settlement evaluation](docs/settlement-pilot.md).

**Private experience** is an opt-in adaptation of EvolveR. A user can submit a correction
for a completed Fusion step. An offline worker distills it into a reusable principle.
Future runs retrieve relevant principles from that account for the same workflow and step.
Explicit ratings update retrieval scores. Model weights stay fixed.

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

**First use:** click **开始使用** on the front page. The first account on an install is the
owner; after that sign-up is closed, and you let others in with a one-time link from the owner page
(the round button at the top right, then **Owner page**, in English), or by email once you set that up
([docs/ops.md](docs/ops.md), "Email"). Forgot your own password? Run
`python scripts/reset_password.py you@example.com`. The
app opens on **聊天**; drop in a report, or click a ready-made question. For the weekly report, open
**经营报告** from the menu at the top: the **新手引导** wizard opens there the first time:

1. 公司与行业 — pick your industry (selects the report template pack)
2. 上传数据 — or click **用示例数据体验** (a bundled 12-week dataset; no file needed)
3. 确认指标 — KPI column guesses are pre-filled from your file's headers
4. 导入历史数据 — optional: import 6–12 months of old spreadsheets so the very
   first report already has 与历史对比 trend context
5. 生成第一份报告 — watch the live agent feed; read/download the branded PDF
6. 开启每周自动送达 — one click schedules every Monday 08:00 email/企业微信 delivery

**Finding your way:** signing in opens **聊天**: ask about your own shop, drop in a file, or work on a
listing. The menu is at the top of every page: click the name of the page, or pull it down, to see all of them (今日, 获客, 商品素材,
跨境财务, 经营报告, 市场情报). The round button at the top right opens your account: **设置** (model keys, the watched
folder, the morning email), 帮助中心, 更新日志, your past chats and **Fusion** (the multi-model chat).
**问题反馈** there is a private message to the owner of the site; for the owner it opens
the GitHub Issues of this project.

### Several sellers on one server

If you invite others, the **owner page** (`/owner`, in English, behind the round button at the top right) shows how
each account uses the app: sign-ins, pages, features, uploads, AI calls and their cost, errors, and
monthly sales totals from the files they upload. Sellers are told before anything is recorded and can
switch it off, download their data or delete their account in 设置. Nothing leaves your server. See
[docs/usage-records.md](docs/usage-records.md), also for what you should check before inviting anyone.

## Configuration

Everything is optional except one model key. The full list with comments is in
[.env.example](.env.example); the ones you are most likely to set:

| Variable | What it does |
|---|---|
| `ANTHROPIC_API_KEY`, `DEEPSEEK_API_KEY`, `DASHSCOPE_API_KEY`, … | Model keys (at least one) |
| `SELLERS_PAY_FOR_AI` | `1`: the keys above pay for the owner's account only, and every other seller needs a key of their own. `0`: they pay for everybody. Left out: `1` with `APP_ENV=production`, else `0` |
| `TEAM_MODEL_PRESET=domestic` | Run the whole team on DeepSeek (no Anthropic key needed) |
| `APP_BASE_URL` | The address of your site; invitations and reset links start with it |
| `SIGNUP_ALLOWED_EMAILS` | Who may sign up without an invitation link |
| `OWNER_EMAIL`, `SITE_CONTACT` | Who may open the owner page (default: the first account), and whom sellers can ask about their data |
| `USAGE_RECORDS=0`, `USAGE_KEEP_DAYS` | Record nothing about how the app is used, or keep it for another time than 365 days |
| `SMTP_HOST`, `SMTP_USER`, `SMTP_PASS`, … | Email: password links, invitations and scheduled reports |
| `OWN_MAILBOX_FOR_REMINDERS` | `1`: every seller except the owner sends payment reminders (催收) from their own mailbox, and the address in `SMTP_FROM` never writes to their customers. `0`: the app sends them for everybody. Left out: `1` with `APP_ENV=production`, else `0` |
| `MI_ENABLED=1`, `MI_SEARCH_API_KEY` | Turn on the daily 市场情报 report (博查 web search) |
| `PICKUP_DIR` | Where 自动收取文件 (on the 设置 page) looks for your exports (default: `data/pickup`) |
| `PICKUP_FOR_EVERYONE` | `1`: every account has 自动收取文件. `0`: only the owner, because the folder is on the computer the app runs on. Left out: `0` with `APP_ENV=production`, else `1` |
| `FERNET_KEYS` | Encrypt uploads, PDFs and Fusion chats at rest |
| `PHONE_VERIFICATION=1` | SMS codes for sign-up and password reset (off by default) |

## The automation loop

Each shipped task has a dedicated pipeline. Python engines calculate the financial
figures. Fusion can review exceptions, explain the results, and run the report team.
Reconciliation and rebate results also feed cash projections.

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
- **Account controls** keep business records, glossary terms and KPIs separate from
  optional learned principles. Users select feedback for distillation and can disable,
  rate or delete their principles in 企业大脑.

## Status & roadmap

**Shipped:** the Fusion council (chat, file/vision input, web search, agent mode,
personas), the deterministic finance engines (对账 / AR+催收 / 三流合一 / 退税 / 发票审核 /
无票免税 / 现金位置 / 市场情报), the report team + company brain, scheduled delivery, the
first features of 获客 (`/acquisition`: product costs, the most each product can spend to
win an order, TikTok Shop commission + ad limits, TikTok Shop creators ranked by profit, who to
write to today and which samples led to nothing, Amazon search terms judged by profit, why a
product sells less, and what followed each fix), its 发现新品 tab for products not sold yet (product ideas from what Americans search for
more and more, whether an idea leaves enough profit, the most it can lose, which US papers,
brands or patents could stop it, past US recalls of similar products, whether people will
still search for it when the stock arrives, and, from Amazon's own niche files, whether new
sellers get anywhere with it and how big a first batch should be; then a small test sale that
says when to stop, go on or buy more), 商品素材 (`/studio`, a section of its own: an Amazon listing
with three titles to choose from, written only from facts the seller confirms, a set of
pictures for Amazon, TikTok Shop and Shopify made from the seller's own photos without any AI,
and a short video for each of these stores made from those pictures and the seller's own phone clips;
a product needs no costs there, and no ASIN before it is on Amazon), a page where a seller
enters, tests and removes their own model keys (`/settings`), 聊天 (`/chat`, the first page: one box to ask about
today's work, ads, lost buyers, creators, costs, titles, pictures, videos, creator messages, finance checks and
new product ideas; ready-made questions use no model, typed ones run on the seller's own key, and every
figure in an answer is printed by the app, never by the model; a button under an answer opens the work
inside the chat; report files, finance exports and photos can be dropped in, which the app reads itself;
an answer can be saved as a PDF), the agent (代理: type a goal in 聊天, and it works out the steps, does them
with the app's own tools and reports; it asks before it sends, deletes, marks or replaces anything, spends at most
1 US dollar a day unless the seller says otherwise, and can be switched to 手动 at any time), and China/domestic mode.

**Roadmap** (in build order):

1. **Platform connectors** — Amazon SP-API + TikTok Shop (US/UK) live data pulls
   (see [docs/connector-architecture.md](docs/connector-architecture.md)).
2. **Setup wizard** — pick your council models, paste their keys, and connect your
   platforms from the UI (today: an Alibaba key pasted on `/settings` pays for 聊天, 获客 and 商品素材, and
   for everything a seller who is not the owner does with AI on a server; the rest reads `.env`).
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
documented in [.env.example](.env.example)), run `alembic upgrade head` (0001–0022), and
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
| 聊天 says 免费额度用完了 | Alibaba's free allowance for that model is used up and "stop when it is used up" is on. Turn that switch off for the model in Alibaba's console (the message links to it), or set `CHAT_MODEL` to another Qwen model. |
| A seller is asked for a key, though `.env` has one | On a server your keys pay for the owner's account only. The seller enters their own on `/settings`, or you set `SELLERS_PAY_FOR_AI=0` and pay for everybody. |
| The owner is asked for a key too | The site does not know that account as the owner. Set `OWNER_EMAIL` in `.env` to its email, then restart. |
| MiniMax `402 insufficient_balance` | Mainland API billing requires **实名认证** (real-name verification) on the MiniMax console — not just a top-up. |
| Sign-up says it is closed | The owner account already exists. The owner makes an invitation link on `/owner`. |
| Forgot a password | 忘记密码 on the sign-in page sends a link when email is set up. Otherwise the owner makes a reset link on `/owner`. The owner's own, on the server: `python scripts/reset_password.py you@example.com` |
| An invitation opens nothing on another computer | It starts with `127.0.0.1` or `localhost`. Set `APP_BASE_URL` in `.env` to the address of your site, restart, and make a new link. |
| Fusion says no model is available | No model key is set: add one to `.env`, then click 重新检测. |
| Port 8000 busy | `PORT=8001 python app.py` |
| `ModuleNotFoundError` | `source .venv/bin/activate` then `pip install -r requirements.txt`. |
| 商品视频 says ffmpeg is missing | It is a free video tool: `brew install ffmpeg` on a Mac, `apt-get install ffmpeg` on Linux; the Docker image has it. Then restart the app. |
| Scheduled job didn't fire | The app (or the scheduler container) must be running; check cron validity and that the timezone is Asia/Shanghai. |
| Chinese PDF shows □□□ | Restore the bundled `assets/fonts/NotoSansSC-Regular.ttf`. |
| Email not sending | Open `/owner` and press **Send a test email**: it says which `SMTP_*` line in `.env` to look at. Without `SMTP_HOST` nothing is sent, on purpose. |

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
├── scripts/                ← reset_password.py · backup.sh · restore.sh · load_test.py · entrypoint.sh
├── migrations/             ← Alembic 0001–0022 (`alembic upgrade head`)
├── templates_industry/ templates_ar/ templates_platforms/  ← editable YAML packs (platforms: amazon + generic)
├── frontend/               ← vanilla-JS SPA: index.html + ui.css, style.css + js/ + planet/
├── docs/                   ← ops.md · product-brief.md · connector-architecture.md · help/
├── tests/                  ← hermetic pytest suites (465 passing)
├── LICENSE                 ← MIT
└── data/ uploads/ memory_store/ outputs/  ← your local state (git-ignored)
```

**Privacy & safety:** everything runs on your machine/server, and your data leaves it only
for the services you configure: the model providers (each run sends them what it
processes), plus SMTP, 企业微信 and 博查 search when you turn those on. Uploads, report PDFs
and Fusion chats are encrypted at rest when `FERNET_KEYS` is set; passwords are stored
only as salted hashes, SMS codes only as hashes; model keys entered in the app are always
encrypted, stay out of the database and are never shown again; SMTP credentials and webhook
URLs are never logged; downloads require login + ownership checks; one account never sees another
company's data.

## License

MIT — see [LICENSE](LICENSE).
