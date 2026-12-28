# Product brief
*What Tangent AI is, who it is for, and the design rules that keep it worth using.
Context for contributors and for coding agents working in this repository.*

---

## Part 1 — What it is

### One-line definition
Tangent AI is an **MIT-licensed, self-hosted framework for a one-person cross-border
e-commerce company**. One Amazon / TikTok seller runs it on their own computer or server,
brings their own model API keys, and gets an AI team that does the back office: the
reports, the reconciliations, the tax paperwork checks, the cash outlook and the daily
market news.

There is nothing to buy. Every feature is on for every account; model costs are paid
directly by the seller's own keys, and each run records what it cost at catalog prices.

### Who it is for
A seller who runs the whole business alone or with a very small team, exports data from
their platforms and payment providers as Excel/CSV, and does not want to write prompts
or wire up workflows. The product's job is to turn those files into finished, checkable
work: a report to read, a list of gaps to chase, a draft to approve.

### What ships today

| Area | What it does | Where |
|---|---|---|
| **Fusion** (`/fusion`) | Multi-turn chat where one question fans out to several models and one fused answer is reconciled from them; files and images, web search, Agent mode (generates files), personas, pin/search/export, hand-off to a full report run | `fusion_*` routes, `fusion.js` |
| **经营报告** (report team) | Excel/CSV → a one-page weekly/monthly report, every number anchored to its source, delivered on a schedule by email or 企业微信 | `orchestrator.py`, `workflow.js` |
| **对账** | Platform ↔ bank ↔ ledger matching, every gap explained | `settlement_engine` |
| **应收账款 + 催收** | Aging, 确定/疑似 grading, dunning drafts that a human sends | `ar_aging_engine`, `dunning` |
| **三流合一 · 发票审核 · 退税 · 无票免税** | Export-compliance checks by 贸易方式 (9810 海外仓 · 9710 B2B · 9610 综试区零售) | `threeflow_engine`, `invoice_audit_engine`, `rebate_engine`, `vatexempt_engine` |
| **现金位置 / 资金跑道** | Week-by-week cash roll, crunch alert, max safe restock | `cash_position_engine` |
| **跨境市场情报日报** | A daily news/policy digest from fresh, dated web results | `market_intel_engine` |
| **Domestic models** | `TEAM_MODEL_PRESET=domestic` runs everything on DeepSeek, no Anthropic key | `config.py` |

### Planned (no code yet)
Amazon SP-API / TikTok Shop connectors (data comes in as uploads today, see
`docs/connector-architecture.md`) · listing copy and a margin-safe price floor ·
invoicing · 选品 scoring of products, markets and competitors · the "Experience
Architecture" (the system learning from each seller's history and feedback) · a setup
wizard for model keys · an action ledger.

### The deliverable
A **branded PDF** (the seller's logo and color) with a fixed section order per industry
or workflow, every number carrying a 【N】 anchor into a **数据来源与核验** table (which
file, which sheet, which rows; machine-computed numbers marked as such). The same output
is viewable in the web app. Scheduled runs push it to email or a 企业微信 webhook so the
seller does nothing on Monday morning.

---

## Part 2 — Design rules that keep it trustworthy

Raw model intelligence is rented from providers and gets cheaper every quarter; it is
not what makes this project useful. These three things are.

### Rule 1 — Python owns the numbers

Every workflow is a **deterministic engine plus one LLM writer**. The engine (pandas /
plain Python) does all the arithmetic: matching, aging, tax checks, cash roll, trend
deltas, streaks and 2σ anomalies. Its facts are injected into the writer's prompt under
a verbatim "PRE-COMPUTED … MUST NOT recompute" header. The writer may explain the
numbers; it may never produce them. An auto-audit flags any figure that cannot be traced
to a 【N】 anchor.

**Test:** pick any number in any report and find its source row in under a minute.

### Rule 2 — The company brain accumulates

Every metric from every run is stored per company with its period, dimension and
source, alongside the company profile, a glossary of the seller's own terms and their
report preferences. The next run compares against that history automatically, so a
report says "已连续三周下滑，环比 -12.4%" without anyone asking. A chat window starts
from zero every time; this gets more useful every week the seller runs it. Importing
6–12 months of past spreadsheets at setup makes that history exist in week one.

**Test:** a new report contains a correct 与历史对比 section with no extra input.

### Rule 3 — Vertical depth lives in editable packs

Per-industry and per-platform knowledge — required KPIs, section skeletons, column
mappings for each platform's export, analysis instructions — lives in YAML packs
(`templates_industry/`, `templates_platforms/`, `templates_ar/`), not in code. A seller
or contributor can improve a pack without touching the engines, and every improvement
benefits every install that pulls it.

**Test:** supporting a new platform's settlement export is a new `pack.yaml`, not a new
engine.

### What follows from these rules
- **Never auto-act on money or people.** 催收 drafts go out only by a human's hand: the
  `/send` route, or on a server the seller's own mailbox. The cash solver suggests, it does
  not order stock.
- **Degrade, don't fabricate.** A failed search, a missing column or an unreachable model
  yields "no data" with a visible flag, never a plausible-looking guess.
- **The seller's data stays theirs.** Files live on the seller's machine or server and
  go only to the model providers whose keys they configured; `FERNET_KEYS` encrypts them
  at rest.
