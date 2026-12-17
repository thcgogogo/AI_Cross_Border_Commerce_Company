# Open-Source Release Plan — Tangent AI (open core)

> **Superseded (2026-12-07). Kept for history only.** The release went a different way:
> the license is **MIT** (not AGPL-3.0), the existing repository was kept (no squashed
> baseline), and features are simply on for everyone (no `FEATURE_*` flags). What was
> actually removed is in `CHANGELOG.md` (the 2026-12-07 entry) and migration
> `0020_oss_drop_business`; the current state is in `README.md` and `CLAUDE.md`.

> Strip every business/monetization surface, remove dead code and redundancy,
> and ship a clean, self-hostable open-source product.

## 0. Principles

1. **Keep the product, drop the storefront.** The moat is the deterministic engines +
   verified-report workflows + domestic-model support. The storefront is: pricing,
   payments, quotas, per-token ¥, founder-only ops UI. Remove it.
2. **Open core, not open everything.** Founder ops pages, cost accounting, and the
   marketplace/device machinery are not product value for OSS users — remove rather
   than gate.
3. **No redundancy.** Every module survives this plan only if it has one owner and one
   job (see §5). Dead code is deleted, not commented out.
4. **China-readiness stays.** Domestic model preset, `<PREFIX>_BASE_URL` overrides,
   PIPL-aware deletion, hermetic tests — these are the differentiators, keep all.

## 1. Decisions to confirm before starting

| Decision | Recommendation | Alternative |
|---|---|---|
| **License** | **AGPL-3.0** — self-hosters get everything; a company reselling the engine as SaaS must open their changes. Best fit for a SaaS whose moat is workflows | MIT (max adoption, no protection) |
| **Repo** | **New public repo** with a **squashed clean baseline** (one "open-source initial release" commit). Reason: the existing history contains the payments code and the contributor-history rewrite; a squash removes both concerns at once | Flip the existing repo public (keeps history, requires scrubbing) |
| **Name/brand** | Keep "Tangent AI" | Rename at launch if the brand is tied to the SaaS |
| **Fusion** | Keep (it's a product feature, not a business surface) | Drop if you want a leaner v1 |
| **Desktop daemon** | Archive (`runner/`, `src-tauri`, `keyring`, `devices.py`) — it's the local-agents *business* direction and currently has no customer UI | Keep minimal loopback mode only |
| **39-model storefront** | Delete `MODEL_CHOICES` UI + per-token ¥; keep `PROVIDERS` + a small `config` model list (the router is core) | Keep a trimmed list |

## 2. Business surfaces to remove (file-level map)

### 2a. Payments & subscriptions (delete)

| Remove | Notes |
|---|---|
| `agent_team/payments.py` | Alipay RSA2 / WeChat APIv3 / mock — hand-rolled, no SDK deps, clean cut |
| `agent_team/reconciliation.py` | PSP reconciliation (founder ops) |
| `PLANS`, `PURCHASABLE_PLANS`, `plan_has()`, `_plan_gate()`, quota metering in `config.py` + `app.py` | Replace with **feature flags**: `FEATURE_SCHEDULED_DELIVERY=1`, `FEATURE_MARKET_INTEL=1`, `FEATURE_CASH_POSITION=1` — every feature becomes simply on/off |
| Routes: `/pay/*`, `/api/pay/*`, `/api/orders`, `/api/plans`, `/api/subscription/*`, `/api/fapiao/*` | Also `/pay/mock/*` |
| Tables: `Order`, `Subscription`, `FapiaoRequest` (+ their admin pages) | Removed in the squashed baseline migration |
| Tests: `test_phase9_payments.py`, payment-related cases in other files | |
| Frontend: account view subscription/payment panels, plan upsell UI | |

### 2b. COGS / token machinery (delete or convert)

| Remove | Notes |
|---|---|
| `agent_team/token_manager.py` (the "CFO" ¥ budgets) | Replace with one ops knob: `MAX_TOKENS_PER_RUN` (self-host cost guard, no ¥, no per-call accounting) |
| Routes `/api/tokens*`, `/api/models`, `/api/providers`, `/api/account/models`, `/api/fusion/quota` | Machinery UI is founder-gated; OSS needs none of it |
| `MODEL_CHOICES` (39 models) | Keep a `MODELS` shortlist in `config.py` (per-provider id + env key) |
| `frontend/js/founder/models.js`, `costs.js` | |

### 2c. Founder ops (delete)

| Remove | Notes |
|---|---|
| `/admin*` routes, `admin/queries.py`, feedback/reconciliation/fapiao/orders admin pages | |
| `agent_team/analytics.py` + `api/analytics` + `frontend/js/founder/analytics.js` | First-party operating-data capture is a SaaS concern; drop. If self-hosters want it, it can come back as a plugin later |
| Keep: `platform_guard.py` breaker + `alerts.py` (self-host ops value), `security.py`, `sms.py` (console mode default) | |

### 2d. Marketplace / local agents (archive)

| Remove | Notes |
|---|---|
| `agent_team/devices.py`, `runner/`, `RemoteRouter` in `providers.py` | The desktop-daemon *business* path; UI already removed — this finishes the job |
| Routes `/api/agents*`, `/api/devices*`, `/api/agents/model` | |
| Tables `Device`, `AgentCatalog`, `AgentInstall`, `AgentRun` | |
| `src-tauri/`, `build/agentcore.spec`, `requirements-desktop.txt`, `pyproject.toml` `[desktop]` extra | |
| The `/v1` gateway's device-token auth | Either delete the gateway with it, or keep a single static `V1_API_KEY` self-host opt-in. **Recommendation: delete in v1** — re-add as a real API product later (see connectors P4) |

### 2e. Retention in config

`PROVIDERS` (12), `AGENTS` org chart, `RUN_KINDS`, workflow engines, Fusion stack,
scheduler, delivery (email/企业微信), crypto, rate limiting, template packs, onboarding/
helpdocs/changelog, migrations machinery, docker/nginx, tests.

## 3. Secrets & hygiene pre-flight (must happen before ANY public visibility)

1. **Run `gitleaks` (or `trufflehog`) over full history** — initial scan of tracked
   files found no literal keys, but history may differ. Any hit → resolved by the
   squashed-baseline approach in §1 (new repo, no old history at all).
2. **`.claude/`** — `settings.local.json` (25 KB) is tracked and currently modified:
   review it, then `git rm` both files and gitignore `.claude/`. Replace `CLAUDE.md`
   with a tool-neutral **`AGENTS.md`** (same content value, no vendor lock-in).
3. **`outputs/`** — 4 tracked PDF/PPTX files (`git rm --cached`); *verify they contain
   no real customer data before untracking.*
4. **`.env.example`** — audit for anything beyond the documented keys; no defaults that
   look like real values.
5. **Dependency audit** (`pip-audit`) + pin `requirements.txt` versions for the release.
6. **Sample data** — `memory_store/`, `data/`, `uploads/` are ignored; confirm nothing
   real leaked into `assets/` (demo fonts: check licenses) or fixtures.
7. Delete `scripts/capture_screens.py`, `make_sample_assets.py` if they're founder
   tooling rather than product.

## 4. OSS packaging (what gets ADDED)

```
LICENSE                     # AGPL-3.0 (per §1 decision)
CONTRIBUTING.md             # runbook: setup, test command, architecture map
SECURITY.md                 # reporting + the key-handling model
AGENTS.md                   # replaces CLAUDE.md (AI-agent guidance)
.github/workflows/ci.yml    # GitHub Actions: pip install + pytest on push/PR
README.md                   # rewrite: what it is, quick start, docker, features, China mode
docs/ARCHITECTURE.md        # consolidated from CLAUDE.md + README "project layout" (see §5 docs)
docs/connector-architecture.md   # already drafted — ships with the repo
```

Also: `docker compose up -d` must work with zero env except provider API keys
(default SQLite is already the zero-config path — keep it as the OSS default).

## 5. Redundancy removal (the full list, as tasks)

| # | Task | Consequence |
|---|---|---|
| 1 | **Merge the two schedulers** — delete top-level `scheduler.py` (187 ln) worker, keep `agent_team/scheduler.py` engine, make the worker entrypoint a 10-line script over it | One cadence implementation |
| 2 | **Consolidate ops-data layers** — delete `admin/queries.py` (490) and `analytics.py` (66); audit `metrics_store.py` (4,314!) and delete dead functions | One persistence brain |
| 3 | **Delete marketplace/device surface** (§2d) — the biggest single dead-code block | −~2,000 lines, −tables, −tests |
| 4 | **`research_agent`** — wire it into the report team's plan for live-data questions, or delete it. *Recommendation: delete for v1* (market-intel already has its own search); re-add when a real use case exists | No half-wired agents |
| 5 | **One template pack loader** — unify `industry_packs.py`, `settlement_templates.py`, `ar_templates.py`, `cash_templates.py` into a single `packs.py` (schema + loader); the four template dirs remain as data | −3 loader modules |
| 6 | **Hub views** — `workflow.js` (73) vs `workflow_hub.js` (69): confirm which mounts at `/workflow`, delete the loser (inspect `main.js` routing first) | One hub |
| 7 | **`workspace.py` vs `file_tools.py`** — after removing the desktop daemon, `workspace.py` loses its consumer: delete it | Clear boundary |
| 8 | **Model catalog** — delete `MODEL_CHOICES` (39) + storefront UI; keep a ~10-row `MODELS` config | Router untouched, surface gone |
| 9 | **Tracked artifacts** — `git rm --cached outputs/*` (4 files), `build/agentcore.spec` (goes with §2d) | Clean tree |
| 10 | **Docs consolidation** — 6.1 MB/53 files → keep `ops.md`, `product-brief.md`, one architecture doc, one China guide (merge `launch-checklist.md` into `china-launch-guide.md`); archive the rest | One story per topic |
| 11 | **Migrations** — delete `migrations/versions/*` and generate a single fresh `0001_baseline` from the post-removal models (do this LAST, after all schema changes) | Clean OSS baseline |
| 12 | **Accounts** — after removing payments, `customers.py` (577) shrinks; fold `onboarding.py`/`lifecycle.py`/`helpdocs.py` responsibilities into one `accounts.py` if the seam is still muddy | One owner |

## 6. Execution phases (each ends green)

- **Phase 0 — Hygiene (no code):** secrets scan, `.claude/` removal + `AGENTS.md`, untrack artifacts, license decision, new-repo decision. *Safe to do on the private repo today.*
- **Phase 1 — Strip payments/plans:** delete §2a + convert gates to feature flags; `pytest` green with the payment tests removed; app boots with zero env.
- **Phase 2 — Strip machinery:** delete §2b/§2c/§2d (tokens, founder UI, marketplace, `/v1` gateway); prune `MODEL_CHOICES`.
- **Phase 3 — Redundancy pass:** tasks 1–8, 10, 12 from §5. *This is the "make sure there are no redundancy" pass.*
- **Phase 4 — OSS packaging:** LICENSE, README rewrite, CI, `AGENTS.md`, ARCHITECTURE.md, docker smoke test, `pip-audit`.
- **Phase 5 — Cut the release:** squash to one baseline commit + `0001_baseline` migration → push new public repo → tag `v1.0.0` → announce.

Rollback safety: each phase is a commit; `Phase 0` runs first and is fully reversible.

## 7. What the OSS repo looks like after (target shape)

```
app.py                     # routes only: product surfaces, no /pay /admin /api/tokens
agent_team/                # engines + router + scheduler + packs (no payments/CFO/devices)
  config.py                # PROVIDERS + MODELS + AGENTS + env knobs + FEATURE_* flags
  packs.py                 # the ONE template loader
  connectors/              # the connector architecture (csv_import first, providers opt-in)
frontend/                  # customer views + fusion + workflow hub (no founder/ machinery)
tests/                     # hermetic suite, no payment tests
migrations/versions/0001_baseline.py
LICENSE  README.md  CONTRIBUTING.md  SECURITY.md  AGENTS.md  docker-compose.yml  Dockerfile
```

**Post-launch continuity:** the connector architecture (`docs/connector-architecture.md`)
drafts where this goes next — continuous platform data, proactive alerts, and eventually
a reopened public API (the one business surface worth re-adding later, this time as a
product feature rather than founder machinery).
