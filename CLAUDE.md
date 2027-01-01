# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Tangent AI is an **MIT-licensed, self-hosted framework for a one-person cross-border
e-commerce company** (Amazon / TikTok sellers). One seller runs it on their own
computer or server and brings their own model API keys. There are no plans, prices,
balances or paid quotas anywhere: every feature is on for every account (on a server with a limit of room and work, see "Limits of one account"), and model costs
are paid directly by the seller's keys (each run records its cost at catalog prices). On a server with
several accounts each seller's own key pays for the AI they use (see "Who pays").

Five surfaces, all sign-in required. The first is the front page, the others are reached from it:

- **聊天** (`/chat`) — one box to ask about the shop, drop files into, or open a piece of work in; short
  reports from the same engines the pages use (see "聊天"). A typed line is a goal for the **代理** (agent), which does the
  steps itself, unless the seller switched to 手动 (see "代理").
- **Fusion** (`/fusion`) — a multi-turn, multi-model chat: one question fans out to
  several models and one fused answer is reconciled from them. Conversations are
  account-owned and persisted (`fusion_conversations`/`fusion_messages`), with file and
  image attachments, pin/search/Markdown export, live web search, Agent mode (one model
  runs a tool loop that generates files), per-conversation personas (角色), and a
  hand-off that turns a conversation into a full report run (`Run(kind="fusion_seed")`).
  Only models whose key is configured are used; none → 400 `no_models_configured`. Where every seller's
  own key pays it is the owner's alone (`app._council_for_the_owner`: 403 `owner_only`).
- **工作流** (`/workflow`) — the source-verified workflows: the report team (Excel →
  a one-page weekly report with every number traceable, delivered on a schedule) on one
  page, **数据分析+报告生成**; the **跨境财务** hub (对账, 应收账款+催收, 三流合一, 发票审核,
  退税, 无票免税, and its lead tab **现金位置/资金跑道**); and the daily **跨境市场情报** report
  (`/markets`).

- **获客** (`/acquisition`) — winning more customers for products the seller already sells,
  one tab per platform (Amazon, TikTok Shop). Kept apart from 工作流. Built so far: the
  产品成本表, each product's limit per order, TikTok Shop 达人利润榜, 邀请与样品跟进 and 佣金 +
  广告上限, Amazon 流失诊断 and 广告词清理, 本周行动 and 效果追踪 (see "AI 获客").
  Its tab **发现新品** (`/acquisition/discover`) is about products not sold yet; all six steps are built.

- **商品素材** (`/studio`) — writing a product's listing text and making its pictures and videos, one tab
  each: **Listing 改进** (Amazon), **商品图片** and **商品视频** (Amazon, TikTok Shop, Shopify). A section of
  its own, not a part of 获客, which only links to it (see "商品素材").

`/` is the landing page for visitors; a signed-in seller always starts at 聊天. The menu is pulled down
from the top edge of every page: a new page goes into `PAGES` in `js/shell.js` and into `pages` in `chat.yaml` (the links
of the chat), or nobody finds it; a test compares the two. **设置** (`/settings`) is in the account sheet. The owner of the install also has **Owner page** (`/owner`), the only screen in English: who can sign in
and what went wrong (see "Accounts") and how every account uses the app (see "Usage records"). The README's 8-stage loop (选品 → 上架定价 → 订单入账 →
对账 → 开票 → 税务 → 回款与资金 → 经营报告) is only partly built — see "Shipped vs planned".

## Commands

```bash
# Setup (once)
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt     # runtime deps + pytest/aiosmtpd
cp .env.example .env                    # paste at least one model key

# Run (dev: SQLite, no email, SMS off — all zero-config)
python app.py                           # http://localhost:8000  (PORT=8001 python app.py to move it)

# Tests — hermetic: no network, no real model calls, never touches your .env or data/
.venv/bin/python -m pytest -q
.venv/bin/python -m pytest tests/test_signup_policy.py              # one file
.venv/bin/python -m pytest tests/test_signup_policy.py::test_name   # one test
.venv/bin/python -m pytest -k fusion                                # by keyword

# Frontend syntax check (no build step, no linter)
for f in frontend/js/*.js frontend/js/views/*.js; do node --input-type=module --check < "$f" || echo "FAIL $f"; done

# Accounts
python scripts/reset_password.py you@example.com    # the owner's forgotten password; a seller gets a link from /owner

# Server
docker compose up -d                    # nginx → gunicorn app + scheduler worker + Postgres 16 + redis
alembic upgrade head                    # Postgres schema; head = 0028_agent
./scripts/backup.sh                     # database + files; ./scripts/restore.sh check, or a day to bring back
python3 scripts/load_test.py https://…  # how many sellers fit (makes test sellers and deletes them again)
```

There is **no configured linter/formatter**; match the surrounding style. `pytest` and
`aiosmtpd` live in `requirements-dev.txt`, not `requirements.txt`.

## Architecture

### The two big files
- **`app.py`** (~5700 lines, ~150 routes) — the whole Flask web layer: SPA page routes,
  the `/api/*` JSON API (auth, runs + `/api/status`, `/api/company-brain/*`,
  `/api/scheduled-jobs`, `/api/recon/*`, `/api/ar/*`, `/api/crossborder*`, `/api/cash/*`,
  `/api/market-intel/*`, `/api/fusion/*`, `/api/onboarding/*`, `/api/today*`,
  `/api/acquisition*`, `/api/chat*`, `/api/model-keys*`, `/api/usage*`, `/api/account/*`,
  `/api/agent*`, `/api/owner/*`, `/api/messages*`, `/api/storage*`, `/api/work`, `/api/terms`), the help pages and
  `/healthz`. Runs execute in **background threads**; the `JOBS` / `IMPORT_JOBS` dicts
  hold live in-memory `Memory` objects keyed by `job_id`, and the live feed polls
  `/api/status` (filtered by `_customer_safe_activity`, errors truncated and escaped).
  A server runs four web processes, and any of them may get the next request: what must be known or
  done once across them goes through the database, a file or `file_lock.take` (a lock on a file that
  ends with its process: imports, uploads, open photos, videos), never through a dict or a `threading.Lock` alone.
- **`agent_team/config.py`** — the control panel: the org chart (`AGENTS`: ceo →
  document_analyst / records_manager / research_agent / data_analyst / report_writer /
  media_producer), the model + provider catalog, report goal templates, product identity,
  and **every env knob** as a function (`database_url()`, `signup_allowed_emails()`,
  `fusion_model_cap()` …). `config.load_env()` loads `.env` (no-op when `SKIP_DOTENV=1`);
  handlers call it per request so a newly added model key applies without a restart.

### The report run
`orchestrator.py` is the CEO: **PLAN → DELEGATE → SYNTHESIZE**. Each specialist reads
shared `Memory` (`memory.py`) so it builds on teammates' output; everything streams to
memory, which the live feed reads. Two rules are enforced outside the LLM:
- **Trends are deterministic.** `trends.py` computes 环比/同比, streaks and 2σ anomalies
  in Python and injects them under a verbatim "PRE-COMPUTED … MUST NOT recompute" header.
- **Every figure is traceable.** `verification.py` requires a 【N】 anchor per number,
  backed by a 数据来源与核验 source table, with an auto-audit.

### Workflows that share one shape (deterministic engine + one LLM writer)
Linear workflows (not `Orchestrator` subclasses) that keep their writer out of `AGENTS`,
inject verbatim 【N】-anchored engine facts the LLM may explain but never recompute, and
share `workflow_chassis.finish_workflow_run` (branded PDF + run record):
- **对账** — `settlement_engine` + `settlement_orchestrator` + `settlement_templates`
  (`templates_platforms/*/pack.yaml`); `/api/recon/*`; `recon.js`.
- **应收账款 + 催收** — `ar_aging_engine` + `dunning` + `ar_orchestrator` + `ar_templates`
  (`templates_ar/*`); `/api/ar/*`; `ar.js`. 催收 drafts are **never auto-sent**: only a human
  reaches 'sent'. `config.own_mailbox_for_reminders()` (`OWN_MAILBOX_FOR_REMINDERS`, else on with
  `APP_ENV=production`) says how: with it `/api/ar/dunning/<id>/send` refuses email with 403 `own_mailbox` for everybody
  but the owner, because a complaint would freeze the site's mail address and every password link with it. The seller
  copies the text or opens it in their own mail program (`mail_link.js`: above 1,800 characters only the subject goes into the link)
  and clicks 标记为已发送 (`/mark-sent`, channel `by_hand`, with the text the page showed; it sets `sent_at` like a sent mail).
  `/undo-sent` takes back only such a mark, and only while nothing newer is there about that customer. The group of 企业微信 is the
  seller's own and stays. **Whatever sends mail must take an account's own address** and be listed in `SENDERS` in
  `tests/test_own_mailbox.py`. The writer marks each figure with 【N】 for the checks; the customer never sees that:
  `metrics_store._reminder` takes the marks off every open draft, in the table too, because `/mark-sent` compares the two
  texts (older drafts lose them when they are next read, sent ones stay as they were sent). After the audit by a model,
  `dunning.unknown_figures` warns the seller of any number, date or invoice number that is not in the facts.
- **跨境财务 hub** — `crossborder_orchestrator` + `crossborder_adapters` + `threeflow_engine`
  + `invoice_audit_engine` + `rebate_engine` + `vatexempt_engine`; `/api/crossborder*`;
  `cross_border.js` + `cb_engine.js` (贸易方式 selector + sub-tabs; 对账/AR re-homed here).
- **现金位置/资金跑道** — `cash_position_engine` (week-by-week cash roll, crunch alert,
  max-safe-restock solver) + `cash_position_orchestrator` + `cash_templates`; reads the
  hub's reconciled outputs via `metrics_store.latest_settlement_summary`. `/api/cash/run`
  is a real run; `/solve` + `/scenario` are synchronous, no-LLM what-ifs. `cash_position.js`.
- **跨境市场情报日报** — `market_intel_engine` + `market_intel_orchestrator` +
  `market_intel_search` (博查 via httpx; Python owns the recency gate — undated or stale
  results are dropped before the writer). A shared daily collection (`mi_collect`) feeds
  each account's report (`market_intel`). Off until `MI_ENABLED=1`. `market_intel.js`.

### Models & providers
`providers.py` → `ModelRouter`: Claude natively (`llm.py`), every other provider through
one OpenAI-compatible adapter (`openai` SDK), including a tool loop
(`gateway_chat_with_tools`) used by Agent mode and the report team's file tools. One
router per run; a `cost_listener` tallies ¥ per call into `runs.total_cost_yuan` (record
only — nothing is capped or billed). `config.cost_cny` returns 0 for unknown models.
- Each provider reads its key from `PROVIDERS[...]["env_key"]` — **the name must match
  exactly** (Qwen = `DASHSCOPE_API_KEY`, Kimi = `MOONSHOT_API_KEY`). Base URLs are
  overridable with `<PREFIX>_BASE_URL`; mainland-console keys need it (the catalog ships
  international endpoints).
- `TEAM_MODEL_PRESET=domestic` moves the team and the utility calls (extraction, audit,
  fuser, workflow writers) to DeepSeek; the Claude client is built lazily, so no
  Anthropic key is needed. Per-agent overrides (`memory_store/model_overrides.json`,
  `config.effective_model`) win over the preset.
- `LOCAL_MODEL_MODE=1` routes every agent to a local Ollama model (degraded, offline).
- The OpenAI-compatible adapter strips a leading `<think>…</think>` block, and tells the Alibaba models that would think
  first to answer at once (`config.MODELS_TOLD_NOT_TO_THINK`: their thinking counts towards `max_tokens`).
  Its errors go through `providers._told`, which adds the provider's code ("Arrearage"): newer `openai` packages leave it out of the
  text, and the `refusals` of `model_keys.yaml` need it. `requirements.txt` has no upper limits, so GitHub and a new server get newer packages than yours.
- `listed: False` in the catalogue is a model its provider no longer lists: Fusion's picker leaves it out, and the row stays for
  the names and costs of older chats and runs. `retires` is the day it is switched off; nothing reads it. The first model of a
  provider is the one picked by its key (the writers on an own key, the workflows), so keep a listed one there. Only the Alibaba
  models were checked (2026-12-27).
- **Who pays** (`config.sellers_pay()`: `SELLERS_PAY_FOR_AI`, else on with `APP_ENV=production`). The keys in `.env` pay for the
  owner's account and for nobody else's. `providers.server_key` is the only door to them, and gives none unless the call runs
  inside `with model_keys.account(company_id)` of the owner; **a call that does not say for whom it runs is refused**. A new
  thread and every timed job must open it themselves (`app._run_for` does for runs), and a new piece of work that needs a model
  asks `app._needs_key` before it starts and before it reads files. For a seller `providers.payable` puts the models of
  `model_keys.yaml` in the place of those their key cannot pay for (`write` / `small` inside `small_job()` / `search`), and the
  cost listener gets the model that ran. `workflow_chassis.run_models` gives None without a key: the report then holds the figures
  and `no_words`. A refusal of Alibaba arrives as `KeyRefused` in Chinese. Sellers never get the council of `FUSION_WORKFLOWS`.
  After timed work `app._tell_key` tells a seller once that no key worked (`model_keys.start_notice`, a file beside the keys);
  a model that answers on their key, or a new key, ends it. The site's own `MI_SEARCH_API_KEY` still collects the market news.
  `tests/test_sellers_pay*.py` run every feature as an invented seller and fail when a new file asks a model.
- **模型密钥** (on `/settings`; `/model-keys` still opens it; `model_keys.py`): an account's own keys for Alibaba (`qwen`) and
  ByteDance (`bytedance`, no feature uses it yet). A key is tested by asking for the provider's list
  of models, which runs none, and stored only when accepted; no clear answer is a 502, never "wrong
  key". It goes only to the addresses in `acquisition_packs/model_keys.yaml`, and an answer holds at
  most its last four characters. One encrypted file per account and provider in
  `<MEMORY_DIR>/model_keys/` (`FERNET_KEYS`, else a generated `.secret` beside them), bound to the
  account's email, read again on every use because several processes share it. Never put a key in
  `os.environ` (`load_env` overrides it and every account shares it), in the database or in
  `profile_json` (which goes to the browser). `model_keys.payer` makes the
  `providers.Payer` that the calls inside `account` use; the threads of `fusion_runtime.run_council` carry the caller's context.
  With the rule off, and for the owner, only the three writers of 商品素材 and 获客 and 聊天 use an own key (`payer(…, own=True)`):
  they write with a model it pays for (`acq_writer.model`), and one that cannot be read stops them instead of spending the
  server's. 聊天 never uses the server's key at all. 设置 also shows how to get a key (`guide` in `model_keys.yaml`, read from
  Alibaba's pages on 2026-12-29) and what the AI has cost the account this month (`model_keys.cost`: its runs, at list prices).

### Data (the company brain)
`db.py` + `models.py` (SQLAlchemy) + `metrics_store.py`: every metric from every run is
persisted per company so later runs compare against history. Fusion data is
account-owned, not company-scoped. `crypto.py` encrypts uploads, PDFs and Fusion
content at rest **only when `FERNET_KEYS` is set** (otherwise pass-through).
- **SQLite (default, zero-config):** `db.init_db` drops the retired SaaS-era tables and
  columns (`RETIRED_TABLES` / `RETIRED_COLUMNS`, rebuilding tables with Alembic batch
  ops), then `create_all`, then adds missing columns. Must run before the first insert.
- **Postgres:** Alembic only (`migrations/versions/`, head `0028_agent`).
  Migrations use frozen literals, never imports of current constants. 0020's lists must
  equal `db.py`'s (a test enforces it). Schema changes: add a migration AND keep the
  SQLite boot path working.
- **Lasting items (daily operator):** each finance engine dates its
  exceptions and records what its files cover (`coverage.py` → `upload_coverage`).
  After each save, `workflow_chassis.ingest_items` → `operator_items.ingest_run` turns the
  run's exceptions into lasting `operator_items` with an append-only
  `operator_item_events` history (对账, 应收, the four 跨境 engines, the 现金位置 crunch). An
  item closes only when a later file covering its date lacks it (应收 and 现金位置 are
  complete lists); suspicious closures are held for the seller. Files are cut by their
  own dates and arrive in any order, so a paper or payout whose order predates the file
  is not a problem (三流合一 `order` / `orders_from`, 对账 `更早订单到账`), and an older file
  uploaded late creates nothing a newer one covers. An order whose papers may still be on
  their way (`waiting` on 三流合一 缺流 and 退税 收汇缺失: within the delay 95% of the file's
  orders took, `coverage.may_still_arrive`) is not listed until it is later than that, or
  until the files leave it behind (judged by the `orders` / `arrived` each result stores).
  Papers that arrive after their order has left the files close its item
  (`_papers_came`); a 退税 upload without the file that would show a problem closes nothing
  (`rebate_engine.SHOWN_BY`). An unpaid 退税 export carries the 收汇 deadline, 30 April of
  the next year (`rebate_engine.payment_deadline`, with its legal sources), and is raised
  again `config.operator_tax_deadline_days` (30) ahead even when no file reaches it any
  more (`operator_items.due_now`).
  Thresholds are
  `config.operator_*` env knobs. The **今日** page (`/today`: `operator_today.build`,
  `/api/today*`, `views/today.js`) ranks them and acts on them with the same classify
  functions the old worklists use; a classify on an old worklist page decides the item too
  (`operator_items.decide_from_worklist`). Its dates follow `APP_TIMEZONE`.
  **今日晨报** (`operator_digest`, `/api/today/digest`) sends the same facts by email or
  企业微信 each morning: one `scheduled_jobs` row per account with
  `engine_kind="today_digest"`, off by default, no run and no model call, at most once per
  fire and channel (`delivery.deliver_digest`), nothing on a quiet morning.
  **自动收取文件** (`file_pickup`, `/api/today/pickup`) watches one folder per account
  (`config.pickup_dir()/<company id>`), off by default: one `scheduled_jobs` row with
  `engine_kind="file_pickup"`, every 5 minutes. It recognises exports by the columns each
  engine needs, runs them with `facts_only=True` (no router, no 催收 drafts) and holds back
  rather than guess: files of a run cover the same days, a file the last run used is waited
  for, two shops in one role stop that workflow. Never twice: used files are known by their
  `upload_coverage` digest, tried combinations by `runs.report_path` (a fixed `pickup-…` job
  id). It only ever reads the seller's files. The folder is on the
  computer the app runs on, so `file_pickup.offered` (`PICKUP_FOR_EVERYONE`, else everyone except with `APP_ENV=production`)
  leaves it to the owner alone on a server: a seller finds no card, note or job of it, `chat_facts.pack_for` leaves it out of
  what 设置 is said to hold, a request gets 403 `owner_only`, and a folder that was on before is not opened. An 应收 list counts for the day its file was
  saved (`saved_on`, which the upload form also sends), so an unchanged list of a later day
  is a new one.
  The Company Lab scores the items and the page over simulated 30-day months
  (`improvement/simulator/month.py`, `lab.py run --scope operator`; see `improvement/LAB.md`).

### AI 获客
`acq_costs.py` owns the 产品成本表 (`acq_products`: one row per company, platform, product ID
and SKU) and the maths every later 获客 feature uses: `limit` (the most a product can spend
to win one order: price after refunds, minus every cost, minus the profit to keep) and
`tiktok` (that limit split between creator commission and GMV Max ads; `ad_share` is the
exact figure). A missing cost gives no limit, never a guess; ceilings round down and return
targets round up. `even_price` is the lowest price that loses nothing before ads (only 聊天 shows it). Input is read strictly and a file is all or nothing. Platform names, ID
formats and column names are in `acquisition_packs/*.yaml`, checked at boot. Synchronous, no
model call, no run record.

**广告词清理** (Amazon) judges every search term by profit after ads. `acq_imports.py` reads
the two ad reports (search terms by day, advertised products) into `acq_search_terms`
(`source` = `ads` / `products`; `market_json` holds `{country, as_of}`, `as_of` being the
last day of the row's file). Uploads overlap and arrive in any order: the same day again
replaces the row, an older file never replaces a newer one, and a day counts only once a file
reaches 7 days past it. `acq_amazon_engine.py` is pure: exact binomial tests at 5% against
the conversion needed to break even and to keep the profit → 停投 / 降价 / 加价 / 单独投放 /
观察. An ad group with several products uses the strictest; one with a missing cost, another
currency or no room for ads gets a reason instead of verdicts. `acq_actions.py` recomputes
all of it per request and stores only the seller's answers (`acq_actions`): 已做 keeps the
figures of that moment in `baseline_json` and judges the term on later clicks only. 本周行动
is the top five by money at stake, across ad verdicts, diagnoses and creators. Brand words are in `profile_json["acquisition"]`. Thresholds
and column names are in `amazon_ads.yaml`; the names are **provisional** until checked against
a seller's own export (public copies were read in 2026-12). Amazon's new report page has one
"Date range" per line instead of a day, so a search term report without the Date column is
refused with how to add it. Nothing here changes an ad.

**流失诊断** (Amazon) compares a product's latest four weeks with the four before and names one
thing to fix. `acq_imports.py` reads the traffic report by child item into `acq_traffic` and
the search query report into `acq_search_terms` (`source` = `queries`, everyone's totals in
`market_json`). Both hold totals of a period **the seller enters**, so anything the file does
say is checked against it, the same file under other dates is refused, and so is another sales
currency (one marketplace at a time; there is no country column). `acq_traffic_engine.py` is
pure: 缺货 → 丢了购买按钮 → 没有下降 → 数据不足 → 访客减少 / 转化下降, the last two split into
没曝光 / 没点击 / 没购买 by comparing each search with the product's share of the step before. A
fall must be 15% and pass an exact 5% test. `acq_diagnosis.py` joins reports, cost sheet and
answers: 已做 counts until a report starts after that day, 不做 until both periods do. A product
that is 缺货 or 丢了购买按钮 gets no 加价 / 单独投放 in 本周行动. Rules are in
`amazon_traffic.yaml`; its column names are provisional too.

**效果追踪** is recomputed like everything else (`outcome_json` stays empty): ads by profit per
day on settled days after the change (`acq_amazon_engine.follow` / `outcome`; 单独投放 in the
whole account, because its orders move to a new keyword), diagnoses and creators by the figure
the fix was meant to move (`AIMS` in `acq_traffic_engine` and `acq_tiktok_engine`; 暂停 is not
followed). It says what followed, never what caused it.

**达人利润榜** (TikTok Shop) ranks creators by what the seller keeps. `acq_imports.py` reads the
affiliate order export into `acq_creator_orders` (one row per order and SKU, no buyer data):
the line that is further along wins (`_progress`: final status, more refunded, commission
known), so files overlap and arrive in any order. A cancelled order costs nothing, a refunded
one its full cost, and an unknown status word waits and is named on the page.
`acq_tiktok_engine.py` is pure: profit per creator → 加大合作 / 降佣金 / 查退款 / 暂停, or 观察 when
the refunds may be chance, or 数据不足 under 10 settled orders. `acq_creators.py` joins orders of
the last 90 days, cost sheet, samples (`acq_creators`, a total the seller enters) and answers:
after 已做 only later orders and samples are judged (after 降佣金, orders from 30 days later).
Samples "without an order" are judged only when a file reaches past them. A creator who also
sells a product without costs gets no profit. `fill_share` turns a product's total sales into
the creator share for 佣金 + 广告上限. No ad cost per creator exists, so every profit says
未含广告费. Rules are in `tiktok_orders.yaml`; its column names are provisional too.

**邀请与样品跟进** (TikTok Shop) says who to write to today. `acq_outreach_engine.py` is pure:
`follow` (no reply after 3 days → one reminder → closed 3 days later; a sample without a video
after 14 days → check-in, after 30 → 样品落空), `first_post` (an order from a video or live first
seen after the invitation or sample shows that something was posted; no file lists videos),
`quota` (distinct new creators written to since Sunday's refresh; the seller enters the limit,
`invite_quota` in `profile_json["acquisition"]`) and `check`, which holds a message to the
product facts, the offered commission and the sample offer. `acq_outreach.py` stores it without
any new column: an `invite` row of `acq_drafts` per round (its `facts_json` is the offer),
`reminder` / `checkin` rows when due, and one `facts` row per product. `acq_creators` is shared:
`product_id`, `currency`, `samples` and `updated_at` belong to the sample total of 达人利润榜, where
a sample costs from the day it is entered, so 样品落空 never adds it again. Nothing is written
at night: stages follow from dates on every request. An offer above the product's limit, or for a
product without one, is refused. The app never sends a message; the seller marks 已发送. Rules are in
`tiktok_outreach.yaml`, which says which ones TikTok itself does not confirm.

**发现新品** judges products the seller does not sell yet, for Amazon US. `disc_candidates.py` keeps the
候选清单 (`disc_candidates`, not `acq_products`: an idea has no ASIN) and answers 利润和本金 with
the maths of `acq_costs`, at the lower of the seller's price and the middle one of five similar
prices they typed: 赚不到 (no room, or the limit pays for fewer than `min_clicks` ad clicks, our own
rule), 还不知道 (names what is missing) or 可以继续查. `freight_cost` is paid before the first sale and `delivery_cost` on it, so the most that
can be lost is units × (goods + freight) + one-off costs. No total score, no model call, no run
record. Rules are in `discover.yaml`.

**需求走势和预测** is its second check, from the Google Trends file the seller uploads for an idea's
search words (US, five years; the page gives the link). `disc_trends.py` reads both pages Google runs:
the old one gives weeks, the new one months and names the country only in the file name. A file for
another country, an unknown word or a bad cell is refused whole; the period that has not ended is
dropped. Every file has its own 0-100 scale, so a new one replaces all points of its words
(`disc_trend_points`) and an older one replaces nothing. `disc_trends_engine.py` is pure: the label
compares with the same weeks a year before (上升, 突然爆发, 需求在降, 没有明显变化, 数据不足), and the forecast
for the day the stock arrives uses last year's season only when that beat "the same as now" in enough
tries on the word's own past (5% test); the range is the worst miss of those tries. A range more than
`max_width` times as wide as its bottom (a Christmas product at its peak) says 还不知道, never a pass.
Forecasts are kept in `disc_forecasts` when a file or an idea is saved, and checked when a later file
reaches their date. The first search word decides. Rules are in `google_trends.yaml`; no file
of the seller's own has been read yet.

**能不能卖** asks what could stop a product in the US: someone else's brand, a design patent, the
seller's own brand name (own brands only), and the papers for children's products, button batteries,
electronics, cosmetics and germ or pest claims. Questions, papers, official links and the day each
was checked are in `discover_rules.yaml` (marked old after 180 days). `disc_rules_engine.py` is pure:
先别卖, 还不知道 (a question or a search is open), 先办证 or 没发现问题, which never means "safe".
`disc_rules.py` keeps the answers in `disc_candidates.rules_json` and looks up past recalls: the only
time 发现新品 goes online, after a click, to the US safety agency (CPSC) with one product word. The
agency ignores a parameter it does not know and then returns everything, and it finds "fan" in
"infant", so only whole words count. A search that fails is an error (502) and never "no recalls";
recalls decide nothing.

**Amazon 市场检查** asks whether a new seller gets anywhere with this kind of product. It needs an Amazon
Professional account, so an idea can go on without it. The seller uploads the two files of one niche in
Product Opportunity Explorer (Products, Search Terms) and types two launch numbers that Amazon shows only
on screen. `disc_market.py` reads them strictly (US dollars, English headers, shares as fractions) into
`disc_market_rows`, with the niche and the numbers in `disc_candidates.market_json`. One idea has one
niche: files of another one replace everything and must come together; an older file replaces nothing.
`disc_market_engine.py` is pure: 太挤 only when an exact 5% test shows that fewer than 1 launch in 10
succeeds, else 新品有机会 or 看不出来; the middle price weighted by clicks (it replaces the five typed
prices in 利润和本金); who gets the clicks; orders = searches × conversion; and a first batch from what a
typical new product of the list sells in 90 days. Rules and column names are in `amazon_niche.yaml`; the
names are **provisional** (from an open-source tool, not from Amazon).

**试卖和交接** reads whether people buy. The seller enters the ASIN and the day its ads start; that fixes two
click counts in `disc_candidates.test_json`, and the test is judged only there (looking every day makes luck
look like proof). `disc_test_engine.py` is pure: no order by the first count (40 for the $25 example) is 停;
at the second (104) an exact 5% test against breaking even says 补货, 停 or 继续. The counts come from the costs
at the start and stay; the result uses the current costs and what the clicks really cost. `disc_test.py`
reads the ad reports of 广告词清理 on every request (`acq_amazon_engine.by_day`): only ad groups that sell this
product alone, and only days that are complete, a week after them. Once the ads stop no file has a later day,
so an ad upload also sends the day each file was saved (`saved_on` in `market_json`); 广告词清理 does not use it.
交接 (`disc_candidates.hand_over`) copies the product and its costs, with their date, into 产品成本表 and never
over a product that is there. Rules are in `discover_test.yaml`, all ours.

`disc_candidates.verdict` joins the checks: the first one failed is the answer (赚不到, 先别卖, then 需求在降 /
突然爆发 / 到货时已过季, then 太挤, then 停); then 补货 or 试卖中 / 继续 for an idea on test sale; then 还不知道,
可以继续查 (能不能卖 still open), 先办证, 可以试卖 (a small test order). Papers cost money, so they are asked for only
when profit and demand pass.

**找点子** suggests products, from Google's list of rising searches (one category, Google Shopping, US,
12 months) that the seller uploads or pastes; nothing is fetched. `disc_ideas.py` keeps one list per
category in `acq_drafts` (kind `ideas`; states, claim and cost as in Listing 改进): the words and the
seller's own answers in `facts_json`, the model's in `body`. 分类 is the only model call of 发现新品 and runs
after a click (`acq_writer.sort_words`): product / brand / other. `disc_ideas_engine.py` is pure and drops
any word that is not in the list, and a brand named in one word sets aside every word with it. The
seller's answer always wins, and sorting by hand needs no model. The ten strongest product words are
then looked up and judged by 需求走势 with one wait and one brand choice for all of them
(`profile_json["acquisition"]["ideas"]`): 值得查 (rising and not past its season, highest low end of the
forecast first), 突然爆发 apart, 先不看. It never says 值得做: of 50 words, one to three can look like growth
by luck. Adding a word makes a `disc_candidates` row with source `trends`; 不要 keeps one with state
`rejected`, which the 候选清单 never shows. Rules and categories are in `discover_ideas.yaml`; both file layouts
were taken from public exports, none of the seller's own has been read yet.

### 商品素材
`/studio` (`views/studio.js`; its cards are `studio_listing.js` and `studio_pictures.js`) is a section of
its own. `studio.py` owns its list of products: every product of the 产品成本表, and those the seller adds
here with a platform and a name. One added here is an `acq_drafts` row of kind `product`; it needs no
costs and never appears in 获客. Before it is in the store it has no ID but a stand-in (`NEW-…`,
`studio.no_id`). `studio.edit` gives it the real one and moves its text and photos along; 已上线 waits for
that, because 效果追踪 finds a product by its ASIN. `/api/studio*` serves the list. The work itself keeps its
older addresses (`/api/acquisition/listing*`, `/api/acquisition/pictures*`) and module names (`acq_*`),
which existing tests use. What 获客 knows is only read: which searches bring orders, and which product
lost buyers.

**Listing 改进** (Amazon) calls a model, and only after a click.
`acq_listing.py` keeps one `acq_drafts` row per round of work (`saved` → `writing` → `draft` →
`used`; `acq_drafts.py` owns the states, the claim of a row for one run and the cost): the current text, product facts, other brands and pasted reviews in `facts_json`, the
model's draft in `body`, the seller's in `edited_body`, all encrypted when the install has keys.
Saving is free and checks the current text; `begin` claims the row for one run and `write`
drafts in a background thread. `acq_writer.py` is the only caller of a model
(`config.acq_writer_model()`, else any configured one): one call sorts the reviews, one writes,
one more when the draft breaks a rule. Cost is kept on a `Run(kind="acq_draft")`.
`acq_listing_engine.py` is pure and has the last word: a quote must be in a review, a number
(with its unit) and a claim must be in the product facts, other brands stay out, and Amazon's
rules hold; problems are shown, never silently fixed. Reviews are data: names, addresses and
order numbers are removed first, only short verified quotes reach the writing call, and a
complaint with a `product_faults` word goes to 产品要改, not into the text. Rules, claim and unit
words are in `amazon_listing.yaml` (each source beside it). The one writing call also gives up to
three titles: `engine.leads` picks what each starts with (the search with most orders that is true
and names no brand, or the seller's own `keyword` while there are none; what at least 2 reviews
praise; the main specification) and leaves one out, with the reason, when there is nothing to base
it on. The one with the fewest problems is used first and the seller picks; there is no score.
What Amazon refuses in a title is a MUST, what it only recommends (brand first, no capitals,
numerals) a HINT. `fresh` in `facts_json` is a product that is not on Amazon yet: no current text,
written in English. 从资料里找事实 (`begin(..., task=SUPPLIER)`) is a call of its own on the same row: it
suggests facts from a supplier's text (contacts removed before it is stored). `engine.check_facts`
runs on every request and drops a fact whose quote is not in the text or says less than the fact;
ticking one only adds a line to 商品事实, and nothing else counts. `body["run_id"]` and
`found["run_id"]` keep the two costs apart. 已上线 stores an `acq_actions` row of
kind `listing`, which counts as 已做 for the diagnoses in `acq_traffic_engine.LISTING_FIXES` and is
followed by 效果追踪.

**商品图片** makes a set of pictures for Amazon, TikTok Shop and Shopify from the seller's
own photos. No model, no network, no new dependency (Pillow and numpy were already installed): the
product is cut out, made smaller and put on white, never enlarged and never drawn.
`acq_pictures_engine.py` is pure: `measure` / `warnings` / `rank` (blur, darkness, size, near-equal
photos: they order and warn, and never remove a photo), `suggest` (an outline, only on a white or one
smooth background), `plan` (which pictures a store gets and why one is left out) and `render` (one
finished picture). An outline is used only after the seller has checked it; a soft shadow stays in the
suggestion and is clicked away. Text goes through the fact check of Listing 改进 and is set only beside
the product. A colour that differs from the main picture is a question, never a verdict; similar shades
are not noticed. `acq_pictures.py` keeps one `acq_drafts` row of kind `pictures` per product (changed
by compare-and-swap, because photos arrive one by one) and the photos in
`DATA_DIR/pictures/<company id>/`: upright, in sRGB, without metadata, encrypted when the install has
keys. HEIC, animated, 16-bit and AI-marked files are refused. Store sets are planned and drawn again on
each request; nothing is uploaded to a store. `studio_outline.js` is the outline editor (click
away, erase, restore, draw around). Limits and store rules, each with its source, are in
`product_pictures.yaml`; no seller's own product photo has been tried yet.

**商品视频** (`/studio/videos`, `/api/studio/videos*`) puts one video per store together from the finished
pictures of that store's set and the seller's own clips. No model, no network; ffmpeg runs on the server
(`config.video_tools`, in the Dockerfile; without it the page still plans and says how to install it).
`acq_videos_engine.py` is pure and runs nothing: `storyboard` (scenes, seconds, what is left out, or what
is missing: Amazon wants a minute), `stage` / `frames` (a slow zoom that never enlarges a picture beyond
its pixels), `caption`, the arguments for ffmpeg, `clip_facts` (what is refused: HDR, too long, too small)
and `broken`, the last look at the finished file. A clip is always opened as MP4/MOV from this computer
(`_IN`), because other formats can name addresses ffmpeg would visit. `acq_videos.py` keeps one
`acq_drafts` row of kind `videos` per product (the storage helpers are those of `acq_pictures`), clips
without sound, place and phone, and per store the last video with a `stamp` of what it showed, so the page
can say that it is out of date. `begin` claims a store's video, `make` runs in a thread, one at a time on
the whole server; a run that a restart cut off can start again after `stuck_minutes`. TikTok Shop gets no captions,
to be careful: its rule names pictures only. Rules are in `product_videos.yaml`. No real photo or phone
clip of a seller has been tried, and no silent video has been uploaded to Amazon.

### 聊天
`/chat` (`views/chat.js`, `/api/chat*`) answers eleven topics: today, ads, buyers, creators, costs, and
those with work behind them: titles, pictures, videos, messages, finance, ideas. It is not Fusion and shares no table
with it. `chat_facts.py` is pure reading: `look(company_id, topic, about)` asks the engines of the pages and puts their answer into one shape (headline, items, figures written out
as text, notes for what is missing or old, basis); it never judges anything itself. A name that is not there
gives the closest one in Latin letters (`_closest`: one or two slips, the same digits) and says so, and is looked for,
spelt exactly, in the other topics (`_elsewhere`: "stop bigdeals" can mean a search or a creator). "The first one" is
resolved by Python from the list under the last answer (`_pointed`). A **ready-made
question** is that report as it is: no model, no key. A **typed one** goes to `chat_agent.py`: at most 4
calls and 2 looks within one deadline of 90 seconds, each reply one JSON object (`look` / `answer` / `ask` /
`open` a page / `cannot`). It has its own small loop because the provider's tool loop ignores a deadline
and loses the cost of a failed run. The model sees numbered things and figures and writes `{F3}`; Python
prints the figure, without its label where the sentence says it already (`_printed`); `{R1}` / `{H1}` print the app's own
reason and advice word for word. Each of these ends its sentence, whatever the model writes next, and gets the name of its
thing in front when the words before it are about something else (`QUOTED`, `parts`). Each count in a conclusion is a `{C1}`,
offered inside its own words ("{C1} 个达人需要处理") and refused with any others (`Seen._counts`, `_miscounted`). `problems` refuses its own numbers (digits or words; an order number the seller typed
may be repeated), a figure beside the wrong name, a
verdict, trend or profit turned round, advice that goes further than the verdict (查退款 is not "stop working with them"; 观察 is
not "stop it"), links, promises, "I have done it", "all is well" while something
waits or a note says data is missing, profit or loss of "the others", "the most urgent" of anything but the first item,
a button that was not shown (what each opens is `buttons` in `chat.yaml`) and that the app sends anything. One repair, then its words are dropped and the page says so; what was
looked up is always shown. The app's conclusion stands on top, the model's words under it as AI 说明. It can only
look: 已做 / 不做 / 稍后 are the seller's clicks on `/api/acquisition/actions`, finance items link to 今日.
**Files** dropped into the chat go to `chat_files.py` (`POST /api/chat/files`), which needs no model and no key.
`_recognise` tells by the column names what a file is (each reader module has a small `recognise`); six kinds
of reports are read here by the strict readers of 获客, buyers' reviews are named and their page is linked,
anything unknown is refused. All reports of one drop are stored in one transaction or none, so the importers
of `acq_costs` and `acq_imports` have a `save_*` half that takes a session. What a file does not say (`ProductError.missing`:
currency, period, product), and a cost sheet that would change saved figures, raise `Question`: nothing is
stored, the page keeps the files and sends them again with the answer. The answer lists what was read and
`chat_facts.changes` between the reports before and after (`state`, never stored), also for topics the file only
moves (`FEEDS`: a cost sheet moves the ads). The name of a file never reaches a model.
**Files for a piece of work** go to `chat_work.py`, after the reports: `prepare` asks everything first and
returns steps, which then run one by one, so a refused photo or a failed check is a line in the answer and
undoes nothing. Finance exports run like 自动收取文件 (`file_pickup.inspect` / `run`, `facts_only`, job id
`chat-…`): every check that has all its needed files; it asks first (`_doubts`) when a file used last time is
missing or the files share no day. Photos go to the product, Google Trends, niche and rising-search files to
the idea or category the seller names.
**Work buttons**: an item or report may carry `work` = `{kind, label, platform, product_id}`. `CARDS` in
`chat.js` opens the very card of 商品素材 / 获客 inside the chat (`[data-part="work"]`), kept in memory while the
chat page is open; opening starts nothing, and no model can press it. The page ignores events from inside a
card (`mine`), and a link away asks first while a card has unsaved work. 存成 PDF is `chat.pdf`: made on
request from the stored answer, no copy kept.
**The first visit** (`first_steps.py`, `start` in `chat.yaml`): on top of the chat a new account finds three things to do, costs,
a first report, an own key. The list begins on the first visit of an account that has done none of them, each step ticks itself
from what is stored (`model_keys.works`: a refused key is no tick), and `profile_json["first_steps"]` only keeps whether it is
still there. `chat._first_steps` never fails the page; on an empty shop the list stands in the place of today's summary (`instead`).
**The front page**: `main.js` sends a signed-in seller from `/` and `/login` to `/chat`. `chat.home` must never fail, because every page is reached from it: a summary that cannot be
made (`chat._start`) or a chat that cannot be decrypted (`chat._facts`) leaves the rest standing. 今日 is no longer
seen first, so `chat_facts._today` also says what waits for a word there (`_held`) and what 自动收取文件 cannot
settle alone (`_folder`, counts only). A page the app names in 「」 becomes a link through `pages` and `names` in
`chat.yaml` (a test checks that they are there).
Model: `config.chat_model()` (`CHAT_MODEL`, default `qwen4-max`), only on the account's own key. `chat.py`
keeps one `acq_drafts` row of kind `chat` per question (`product_id` = ID of the chat = its first row;
`edited_body` says what is being looked at while a model works); reports keep the figures of their day, the
seller's answers are read fresh. The `Run` is titled 聊天提问, never the question. Rules and word lists are in
`chat.yaml`, all ours. Forty questions of our own, and then sixty, were put to one real model (`qwen4-max`, a made-up shop) on
2026-12-27 and the faults corrected each time, then ten of them again (nine right). The counts `{C1}` came after that and have
only been run against the saved answers. No other model and no seller's own questions have been tried. When Alibaba refuses a call,
`acq_writer._refusal` says why in plain Chinese for every feature that writes (`refusals` in `model_keys.yaml`, each
code with its source); its links go to the page as `outside`, never into `names`, which holds pages of the app only.

### 代理
The seller types a goal on the front page of 聊天; `agent.py` works out the steps, does them with the tools of the app and reports
(`/agent`, `/agent/<id>`, `/api/agent*`). Its own small loop over `providers.chat_once`, no agent framework. **Everything it does can
still be done by hand**: a new feature gets its page first and a tool second. Three things are held by our code and never by the model:
- **What it may do**: `agent_rules.TABLE` gives every tool `ALONE`, `PAID` (writes texts, within the limit), `ASK` or `NEVER`; a name
  that is not there is refused. The tool itself writes the question (`agent_tools.py`), with the whole text of a letter. A yes is kept as `mark` (tool,
  arguments, question), counts once, and the question is made again in the line before the tool acts: another text asks again.
  A yes is never taken from the goal, from a file or from a model.
- **What it may cost**: `agent_money.Door` is the only way to a model, for the writers of texts too. It books the worst cost of a call in
  `agent_days` before the call and settles afterwards, over all processes. 1 US dollar a day, changed by the seller
  (`profile_json["agent"]`); one yes allows 0.50 more for that goal. A model without a price is refused. Own key only, like 聊天.
- **What it may say**: `agent_rules.check_words` holds every number, its currency, whose it is, and every "done" against what the tools
  returned. Texts of strangers (reviews, files) and drafts are no facts, and nothing in them is an order. Two repairs, then
  the page shows our own record (`_did`). It compares values and words, so a known number in a wrong sense or a wrong cause still gets
  through: never promise more than that to a seller. Every sentence that fooled it stands in `tests/test_agent.py` (`NEVER_DONE`, `SAID_RIGHTLY`);
  add the next one there, with a true one beside it. What must be said whatever the model writes is a note of our code (`Session.notes`,
  `Tools._warn`: a draft or letter with a fault), and the question before a yes names the fault too. A price or commission on the list for
  Amazon or TikTok comes from the seller or a tool (`Tools._given`): 20% is no price, "20% less" is not "down to 20%".
  `_limit_as_loss` knows where the loss begins: above 每单最多花 and 佣金最高 the seller only keeps less than they want, above 每单赚 they lose.

It ends by itself after a fixed number of rounds, calls or cents, or after three rounds that found nothing new (`agent.yaml`). One goal
of an account works at a time. `agent_store.py` keeps the whole goal in its row after every step, encrypted like the chat, and changes it by
compare-and-swap on `version`; the thread holds nothing. A file lock per account means a worker is alive: a free lock and the
state `working` is a goal that was cut off, and its seller is asked whether to go on (`cut_off`), because a mail may have left. A mail whose
fate is unknown is never sent again. With `own_mailbox` a seller has no `send_reminder`: the agent writes the draft, the seller sends it.
A new tool needs a row in `TABLE`, its schema, and for `ASK` a question and, where it can be, an undo.

`js/agent.js` runs beside every page: the switch 代理 / 手动, the bar at the bottom, and the only polling. **Taking over**: what the
agent works on has names (`Session.holds`), the cards of those things carry the same name in `data-thing`, and a click or a key there
pauses the agent and asks. It is noticed in the browser only, by clicks of a person (`isTrusted`). A spoken goal, yes, no or stop can come through the same door later:
`POST /api/agent/goals` `{text, ask, mark}` takes all four (`agent.say`), and a spoken yes counts only with the `mark` of the question on the screen.
Under an answer of 聊天 (「接着问」) and for the ready-made questions the chat answers as before.
Twenty goals were put twice to `qwen4-max` in a trial on 2027-01-01 (19 right the second time), before this was built into the app. In the app 18 goals were put three times to a small model, `qwen4-35b-a3b`, on
2027-01-02 (2, 15 and 17 right; each fault corrected in between, the last ones only tested with prepared answers). **The default, `qwen4-max`, has not
been run in the app.** The tests use prepared answers (`tests/agent_goals.py`, `agent_plays.py`, `agent_shops.py`, `fixtures/agent_replay.json`), which refuse a
conversation that Alibaba would refuse (`agent_plays.refused`). `scripts/agent_paid_run.py` (`--model`) asks a real model and is started by the user alone.

### Accounts
`customers.py` + the auth routes. The **first** account on an install is the owner;
after that sellers join with a one-time link of the owner, and emails in `SIGNUP_ALLOWED_EMAILS` may sign up (else 403
`signup_closed`). `/api/meta` exposes `signup.mode` (`first_owner` / `invite_only` /
`closed`), never the list. SMS verification is off unless `PHONE_VERIFICATION=1`; with it
off, `/api/send-code` and `/api/reset-password` return 404 `sms_disabled` and passwords
are reset with a link by email or of the owner (the owner's own with `scripts/reset_password.py`).

`access.py` is what the owner does on `/owner` (`owner_accounts.js`, `/api/owner/accounts*`, `/api/owner/invitations*`,
`/api/owner/history`). **Links** (`account_links`): `<APP_BASE_URL>/login#invite=<secret>` or `#reset=…`. The secret stands after the
"#", because the request log writes paths; `main.js` takes it out of the address and `join.js` posts it. Never put it in a
path, a query, a log or the detail of an audit row, and never build a link from the Host header. Only its hash is
stored, the newest link of a kind for an address is the only one that works, and it is taken in the transaction that uses it
(`CustomerStore.create_account` / `set_password`, `within`). A dead link gets one answer whatever the reason (410 `link_gone`).
**Blocked** (`accounts.status = suspended`, `CustomerStore.set_blocked`): `app._current_customer` answers
None, so every route sees a visitor. Timed work asks for itself: a **new built-in job that works for an account must use
`app._timed_customer`**, and whatever sends goes through `delivery._send_each_once`, which checks once more. Nothing is
switched off, so unblocking brings everything back. **History** is the audit log in English words; the owner's actions are stored
as `block cus_…` or `invite link:12`, without an address. The texts of `access.py` are English, those of `app.py` Chinese.

**Who reads a message.** A seller on somebody else's site has no `.env` and no terminal. A text that names a setting, a command or a
restart is written twice: `site_owner.said(company_id, owner=…, seller=…)`, `app._mail_error` / `delivery.for_seller` for mail, and
`ownerOr(…)` in `errors.js` (after `loadUsage()`), which adds 「告诉站点所有者」 (the key and market pages, whose helpers a test fixes, get `seller` in their answer). Who reads the setting is `site_owner.runs_it`
(`runs_site` in `/api/usage`): the owner, and everybody without `APP_ENV=production`, because there the app runs on their own computer. The help pages are split the same way: only
`docs/help/site-owner.md` names settings. **`tests/test_plain_words.py` reads every Chinese text of the app and fails** on a server word
that is not in its list of texts for the owner. On plain http a browser keeps no sign-in with `APP_ENV=production` (`https_only` in
`/api/meta`): the sign-in box and the invitation say so before anything is sent (`needsHttps`).

**Nobody reaches another account's things.** `tests/test_two_sellers.py` builds two shops with everything in them and sends
every request of the app as the other seller, the owner, a visitor and a blocked seller. **A new route must be entered in one
of its tables**, with a request that works for its own seller, or the test fails and says so.

**Mail about accounts** is `account_mail.py`: 忘记密码 (`/api/forgot`), invitations, a note after every new password, the owner's
test. Off without `SMTP_HOST`, and then all of the above works as it is; `/api/meta` says `password_by_email`, off too on a server
without `APP_BASE_URL`. A link that is asked for has a kind of its own (`LINK_FORGOT`, same page `#reset=`) and replaces no other,
because a stranger can ask for one; a new password ends them all (`access.end_password_links`, the `within` of every way to set
one). The answer leaves first (`call_on_close`), then a thread looks the address up: **never do anything in that route that depends
on the account**. `account_links` is the log for the limits (`RESET_MAILS_PER_ADDRESS`, `RESET_MAILS_PER_DAY`). What became of each mail is
a `deliveries` row with a channel `mail_…`, written before the server is called and never with an address; `/owner` shows the
failures in English (`_why`). `mailed_at` is set only when the mail server took it, and a mailed link is not in the answer to the
owner, so its use confirms the address. The texts hold no name, no address and no contact: Alibaba refuses mail that mentions
WeChat or QQ. No real mail service has been tried.

**Limits of one account** (all blank = on with `APP_ENV=production`, none on one's own computer).
`storage.py`: the files of an account may take `STORAGE_LIMIT_GB` (2). The rule stands in one place, `app._room_for_files`: **every
request with a file in it** is asked before its page sees it (413 `storage_full`), and so is a product video, the one large file
the app makes itself (`_MAKES_LARGE_FILES`). Everything else goes on when an account is full (reading, reports, timed work, the copy
of the data, deleting), running work finishes, and nothing is ever deleted but by a click (`storage.tidy`: old uploads, never what a
schedule, a run or the inbox still needs). Which files count is `account_data._places`, so a new per-account folder is counted once
it is entered there. What is on its way (`coming`) counts too, so many uploads at once do not get past the limit. The owner has none.
`work_queue.py`: `WORK_AT_ONCE` (2) larger pieces of work run at a time, `WORK_WAITING` (5) more wait and start by themselves, over
all processes and without redis: one ticket per piece in `<DATA_DIR>/work/<company>/`, whose lock (`file_lock`) its process holds, so a
dead process leaves nothing behind. A new kind of work waits in `app._run_for` or `work_queue.turn` and **its route belongs in
`app._STARTS_WORK`** (409 `work_full`; a test fails otherwise). A waiting run keeps the row `running`, its state says `waiting`, and
`memory.touch()` keeps `run_repair` away. Timed reports run under `timed()`: they neither wait nor count, and
`SCHEDULES_PER_ACCOUNT` (5, half the places of the scheduler) bounds them instead. `storage.js` and `work.js` draw the notice on top of
every page; `api.js` tells them of a refusal, a start and an upload with events on `window`.

**Terms of use** (`terms.py`, `/help/terms`, `/help/terms/en`). Sellers accept `docs/terms.md` (Chinese; `docs/terms.en.md` is the same for the
owner and a lawyer) before they work on somebody else's site. **Every sentence must be true of the app: a change that makes one
untrue changes the text**, in both files, and then `version` and `fingerprint` in `terms.yaml`, which asks everybody again.
`in_force()` is False while there is an open point (`TERMS_OPERATOR`, `TERMS_ADDRESS`, `TERMS_LAW`, `SITE_CONTACT` empty, a text changed under
its old date, `SELLERS_PAY_FOR_AI` or `OWN_MAILBOX_FOR_REMINDERS` off): nobody is asked then, and `/owner` says why. A sign-up that sends no
version still works, and the account is asked by the panel of `terms.js`; the server holds it (`app._terms_first`: 403
`terms_needed` for everything that is not a GET, a DELETE or in `_WITHOUT_TERMS`, the ways to leave). Timed work goes on. The owner is never
asked. An acceptance is a row of `terms_acceptances`, never changed, deleted with the account. **No lawyer has checked the text**, and
nothing may say so.

**Problems reach the owner.** `owner_watch.py` looks every five minutes (built-in job `owner-watch`; with `RUN_SCHEDULER=0` also
every web process after `/healthz`, because the worker cannot report its own death; `marks.claim` lets one of them win). It
ends work that was cut off, then sends the owner at most one email an hour (`ALERT` of `account_mail.py`, else the owner's
own 企业微信 group): counts and kinds only. The same facts are "Problems" on `/owner` (`standing`). What failed is read from
`runs`, `acq_drafts`, `scheduled_jobs` and `deliveries`, **never from `usage_*`**, and `_reason` turns an error into plain English:
the text of an error never leaves that function. A fault of the seller's own (`KeyRefused`, a message without a class name in
front) is shown and never sent, so **a workflow that refuses a file must keep raising it that way**. `marks.py` keeps names with a
time in `scheduler_heartbeat`, for everything that must hold over processes and restarts. On a server the last good backup is one of
the things it watches: `backup.sh` leaves its time in `memory_store/last_backup` when all of it worked, `restore.sh` the day it brought
back, and the copy itself leaves the file out (`BACKUP_LATE_HOURS`, 36).
`run_repair.py` ends a run after `RUN_SILENT_MINUTES` without a sign of life: the time of its stored state, which every step
writes. There is no status "interrupted" in the table: the row is `failed`, and `was_cut` knows it by `interrupted` in the stored
state or by `-cut` at the end of `report_path`. A new kind of run needs a stored state, or must end within the hour.
**Messages** (`support.py`, `js/support.js`, `views/owner_problems.js`): one conversation per account in `support_messages`,
encrypted. 问题反馈, error cards and failed runs open the form (`data-message="<code>"`, or any link to `#messages`); the page and
the code go along, nothing else. The owner's answer is translated first and kept as one row with `page = "unsent"`, which the
seller and the copy of the data never see; `send` sends exactly the text the owner saw (`_version`). A translation runs only
after a click, on the owner's keys, and never twice for a text. The email about an answer says only that there is one. Visitors
get `ISSUES_URL` or `SITE_CONTACT`, never the project's page (`visitors_help` in `/api/meta`).

### Usage records
使用记录 on screen; `docs/usage-records.md` has the rules and the reasons. What accounts do with the app, for the
owner of the install (`CustomerStore.owner_id`: `OWNER_EMAIL`, else the first account) on `/owner` (`owner.js`,
`usage_report.py`, `/api/owner/usage*`). `usage.py` writes four tables: `usage_choices`, `usage_events`,
`usage_model_calls`, `sales_totals`. **Nothing is recorded before the account has seen the current notice** (sign-up form,
or a bar on top for an older account: `js/usage.js`), nor while its switch in 设置 → 我的数据 (`my_data.js`) is off; a change
of what is recorded needs a new `notice` date in `usage.yaml`. Only names from `usage.yaml` are stored, never what was
typed, a file name or the message of an error. **A new route that is no GET must be listed there** (`areas` or `ignored`),
and a new page in `pages`; `tests/test_usage_catalogue.py` fails otherwise. `app._record_request` (after every request),
`metrics_store.finish_run` and the `cost_listener` of each writer (`usage.model_call(run_id, …)`) do the recording; a fault in it
never reaches the seller (`usage.quietly`). `sales_totals.py` works out sales by month, platform and currency again from the
stored rows after each upload: sources are never added together, and an unknown figure is None. `account_data.py` makes the copy
(`GET /api/account/export`) and deletes an account (`POST /api/account/delete`, with the password; never the owner's): **a new
table or per-account folder needs an answer in `_mine` / `_places`**, or `tests/test_account_data.py` fails. The `companies` row
of a deleted account stays without its data, so that its number is never given again. A nightly job deletes what is older than
`USAGE_KEEP_DAYS`. The wording of the notice has not been checked by a lawyer.

### Frontend
`frontend/` is a vanilla-JS ES-module SPA with no build step: `index.html`, three style sheets
and `js/` (router in `js/main.js`, the frame in `js/shell.js`, every server call in `js/api.js`, shared state in
`js/state.js`, error catalogue in `js/errors.js`). `js/views/workflow.js` hosts the report
product's sections in one page (workbench / report_new / reports / schedule / brain);
the legacy paths `/agents` `/new` `/reports` `/schedule` `/brain` still pre-select one. That page, not
signing in, opens the 新手引导 wizard the first time. `settings.js` is 设置, in four parts (`?part=data` opens one): `model_keys.js`, a link to the
产品成本表, 自动收取文件, 今日晨报, 修改密码 (`password.js`) and 我的数据. `usage.js` runs beside every page; `main.js` may import new modules but not use a new
name while it starts, because `tests/test_page_shell.py` runs it with a fixed set. Each page is mounted into an element of its own inside `#view`, thrown away
when it is left; what a view adds to `document` or `window` it must remove itself.
`landing.js` renders its own top and bottom (`body.landing-mode`).

**The look** (2026-12; dark only): one straight line touches one curve, the edge of the earth at night, at the one thing that matters on the
page. The earth is one WebGL canvas behind every page (`planet/globe.js`, three.js r160, city lights of NASA) that is never loaded again; only
its camera moves. `js/planet.js` is the only script that talks to it, and a page asks for things in its markup (listed on top of that file):
`data-camera` (`chat`, `answer`, `today`, `assets`, `soon`), `data-city` (`market.js` knows which city stands for a country or currency; **without a figure
to show there is no city, and the line touches nothing**), `data-stage` (the empty band whose lower edge is the line), `data-touch`, and class
`cover` on words that stand over land, which dims the lights behind them. The rules for a page:
- the title says what came out, not what the page is called, and at most one short sentence stands under it;
- no cards, filled panels or boxed inputs: structure is space and lines one pixel wide;
- one `.go` (the main button) on a screen, everything else is `.quiet`, `.round` or a plain row;
- everything on the centre axis; only rows have text on the left and figures on the right, at most three columns, and the rest opens in the row;
- `--lamp` (gold) is chosen, on or earning, `--loss` (coral) is losing money, `--air` (blue) is the line, and a word stands beside each colour.

`ui.css` holds the tokens and the parts every page is made of, `style.css` the pages, `fonts.css` Noto Sans SC in slices (a page loads the slices of
its characters). A colour written out in `style.css` fails `tests/test_new_look.py`. Sora is limited to Latin by `unicode-range`: its narrow glyphs for
，。「」 squeeze Chinese text. `finance.js` holds what the finance pages share (title with a large figure, rows, history, progress), `groupsHTML` / `showGroup` in
`components.js` cut a long page into parts. The help pages, the changelog and the 404 that `app._public_page` draws (`body.doc`) use the same sheets and planet.
Without WebGL the body has the class `nogl` and the line is drawn by the style sheet; with "reduce motion" the earth stands still. No coloured emoji in the
pages: icons are drawn as lines. Fusion's three scripts are baseline files: they are dressed by `style.css` and `planet.js` alone. A script that scrolls asks
`components.glide()`. The credit for the map (`地图：NASA …`) must stay on the landing page and in the account sheet.
What the landing page says must be true: only shipped features, the example answers are for a made-up shop and
say so, the cost example is checked against `acq_costs.limit`, and `WHO` tells the visitor who may sign up here (`signup.mode`).
`scripts/gen_brand_assets.py` draws the icon and the picture for shared links.

### Other modules
`industry_packs.py` + `templates_industry/*/pack.yaml` (per-industry KPI/section packs) ·
`pdf_report.py` (branded CJK PDF) · `delivery.py` + `scheduler.py` (email / 企业微信 webhook,
cron in Asia/Shanghai; root `scheduler.py` is the separate worker for docker; add a built-in
job in `app.register_system_jobs`, which both processes call; the worker reads the sellers' keys too, so it needs `MEMORY_DIR`) ·
`deliverables.py` + `file_tools.py` (generate / parse files) · `workspace.py` (approved
folders: a 定时任务's pinned files must be the account's uploads or inside `TANGENT_WORKSPACE_ROOTS`) · `onboarding.py` (the 6-step
wizard state) · `helpdocs.py` (`docs/help/*.md` → `/help`) · `security.py` `sms.py`.

## Shipped vs planned

Shipped: Fusion; the report team + company brain + scheduled delivery; 对账, AR + 催收,
三流合一, 发票审核, 退税, 无票免税, 现金位置; the 市场情报 daily digest (news/policy, no
product scoring); domestic-model mode; 获客 steps 1-6 (costs, limits, TikTok Shop 达人利润榜,
邀请与样品跟进 and 佣金 + 广告上限, Amazon 流失诊断 and 广告词清理, 本周行动, 效果追踪);
商品素材 (Listing 改进, 商品图片, 商品视频); 聊天 (the front page, eleven topics, work buttons, report / finance / photo / new-product files, PDF); 代理 (a typed goal, done step by step; no voice yet);
发现新品 (候选清单 + 利润和本金, 需求走势和预测, 找点子, 能不能卖, Amazon 市场检查, 试卖和交接); 模型密钥
(own keys for 聊天 and the writers of 商品素材 and 获客, and on a server for everything a seller does with AI); usage records with the owner page, a copy of an account's data and its
deletion; invitations, blocking and reset links from the owner page; password links, invitations and notes by email; messages to the
owner, warnings by email and the repair of interrupted work; the first steps of a new
seller on 聊天, and help pages for sellers and for the owner; a limit of storage, of work at a time and of schedules per
account, and the terms of use sellers accept (not checked by a lawyer yet). Planned (no code
yet): Amazon
SP-API / TikTok Shop connectors (data comes in as uploads today), listing & margin-safe pricing,
invoicing, the "Experience Architecture", a setup wizard for keys, an action ledger.

## Conventions & gotchas

- **Tests are hermetic.** `tests/conftest.py` sets `SKIP_DOTENV=1`, scrubs model/
  delivery/deployment env vars, points `DATA_DIR`/`UPLOAD_DIR`/`OUTPUT_DIR`/`MEMORY_DIR`
  at a temp root, and fails the run if the checkout's `data/`, `memory_store/`,
  `uploads/` or `outputs/` change. Never write a test that needs network or a real key.
- **A test has the same name every day.** The evaluator pins the names, and a parametrised test without `ids` is named after its
  values: give it `ids` when a value comes from today's date (`tests/test_fixed_test_names.py` checks). Five that did not made
  baseline v8 measurable on one day only.
- `docker-compose.yml` gives `app` and `scheduler` the same volumes; a new folder of the app needs one in both and a place in
  `backup_common.sh` (`tests/test_backup_scripts.py` runs the backup scripts with a stand-in for Docker).
- GitHub runs the test files in four parts at once (`regression.yml`); a new test file needs nothing, but may not depend on another.
- **Never make real model calls while developing**: the local `.env` may hold paid keys.
  Smoke runs use `SKIP_DOTENV=1` and no keys.
- Keep `APP_ENV=production` out of a local `.env` — an empty `SECRET_KEY` refuses to boot.
- Raw run errors reach the user: truncate and escape them, never echo keys.
- `stopped_budget` is a legacy run status (older versions had a spend budget); keep
  handling it for old rows, never set it.
- A merge of this branch into `main` conflicts on CLAUDE.md (deleted there) — keep this file.

## Where to read more

`README.md` (overview, quick start, the 8-stage loop) · `docs/ops.md` (deploy, backup,
restore, monitoring) · `docs/connector-architecture.md` (planned platform connectors) · `docs/terms.en.md` (what sellers accept) · `docs/usage-records.md` (what is recorded about accounts) ·
`docs/product-brief.md` (positioning) · `CHANGELOG.md` (rendered at `/changelog`).
