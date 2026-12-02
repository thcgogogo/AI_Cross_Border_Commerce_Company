# Platform Data Connectors — Architecture Draft

> Direct data pulls from selling platforms (Amazon SP-API, TikTok Shop, Temu, Shopee)
> so 对账 / AR / 现金位置 run on *continuous* platform data instead of uploaded Excel.

## 1. Design principles (grounded in what already works here)

The codebase already contains the exact pattern we want, twice:

- **`agent_team/market_intel_search.py`** — ONE provider-agnostic entry point
  (`search(query, start_date, max_results)`) returning *normalized* structured records;
  every backend **degrades gracefully** (a failed pull contributes nothing, never
  crashes the weekly run); a `mock` backend for smoke runs; tests inject their own.
- **`agent_team/settlement_engine.py` + `templates_platforms/*/pack.yaml`** — the 对账
  engine consumes canonical `NormalizedTxn` dicts produced through a per-platform
  `column_map`. `templates_platforms/` already ships `amazon`, `pingpong`, `alipay`,
  `wechat_pay` packs.

So the connector layer has one job: **turn provider APIs into the same canonical
rows the deterministic engines already eat.** The engines never change; the LLM
never sees raw provider payloads; arithmetic stays in Python.

Invariants:

1. **Determinism first** — connectors normalize + hash raw payloads; engines only see
   canonical rows. Raw payloads are snapshotted for audit/replay, never for LLM context.
2. **Graceful degradation** — a failed/partial pull = "no new data this cycle", with a
   flag, not a failed report.
3. **Provider-agnostic core** — one sync loop, one quota/throttle model, one quarantine;
   providers are swappable adapters.
4. **Hermetic tests** — no network in the suite (project convention); recorded fixtures.
5. **China-deployable** — every provider endpoint overridable via `<PREFIX>_BASE_URL`
   (same mechanism as `config.provider_base_url()`), because SP-API needs an
   overseas-egress path from a mainland deployment.

## 2. Module layout

```
agent_team/connectors/
  __init__.py
  base.py          # ConnectorAdapter ABC; canonical row schemas (NormalizedTxn, NormalizedOrder)
  registry.py      # CONNECTORS: id -> adapter class, capabilities, env knobs
  auth_store.py    # ConnectorAccount CRUD; Fernet-encrypted credentials; OAuth token refresh
  sync.py          # pull planner: full vs incremental, cursors/watermarks, idempotent upsert
  quarantine.py    # malformed-row quarantine + manual reprocess
  errors.py        # ConnectorError taxonomy (AuthExpired, RateLimited, ProviderDown, PartialData)
  amazon_spapi.py  # Amazon SP-API (Orders + Finances/Reports)
  tiktok_shop.py   # TikTok Shop (Orders + Settlement APIs, app-secret signing)
  temu.py          # Temu seller APIs (where open); CSV/webhook fallback otherwise
  shopee.py        # Shopee Open Platform (Orders + Transaction/Finance APIs)
  csv_import.py    # generic CSV/Excel adapter — makes the current upload path a first-class connector
```

Reuse, don't rewrite:

| Existing module | Reused for |
|---|---|
| `crypto.py` | Fernet-encrypt credentials + raw snapshots at rest |
| `config.py` env-knob functions | `CONNECTOR_*_API_KEY`, `CONNECTOR_*_BASE_URL`, `connector_enabled()` |
| `scheduler.py` (the one that survives the merge — see OSS plan) | scheduled pull cadence per account |
| `settlement_engine.py` `NormalizedTxn` | the canonical settlement row the 对账 engine consumes |
| `ar_aging_engine.py` | canonical order/payment rows → aging/DSO |
| `metrics_store.latest_settlement_summary` | feeds 现金位置 directly |
| `platform_guard.py` breaker | per-provider circuit breaker + spend guard |
| `alerts.py` | new flags after a sync → 企业微信/email push |
| `audit_log` | every pull logged (who/what/when/rows) |

## 3. Data model (new tables, one migration)

```python
class ConnectorAccount(Base):
    # id, company_id, provider ("amazon_spapi"|"tiktok"|...), name,
    # credentials_enc (Fernet JSON: tokens/keys; masked in every API response),
    # state (connected|auth_expired|paused|error), last_error,
    # cursor_json (provider pagination token + last watermark),
    # created_at, updated_at

class ConnectorSyncLog(Base):
    # id, account_id, started_at, finished_at, mode (full|incremental),
    # status (ok|partial|failed), rows_fetched, rows_applied, rows_quarantined,
    # errors_json, trigger (schedule|manual|webhook)

class ConnectorSnapshot(Base):
    # id, account_id, kind, period_start, period_end,
    # payload_enc (raw response), sha256, created_at   # audit + replay, never LLM-visible
```

Credentials: Amazon LWA refresh token · TikTok app key + access token · Temu/Shopee
developer-app keys. All Fernet-encrypted at rest; rotated on re-auth; **never logged**.

## 4. The sync loop

```
scheduler tick per account ──► auth_store.ensure_valid_token()
  ──► adapter.fetch(since=cursor)           # incremental, honors provider pagination
  ──► adapter.normalize(rows)               # → canonical NormalizedTxn / NormalizedOrder
  ──► quarantine (malformed rows aside)     # with reason; manual reprocess endpoint
  ──► idempotent upsert keyed (provider, external_id, sha256)
  ──► run engines on new rows               # 对账 flags, AR aging, cash summary refresh
  ──► alerts.push(new flags)                # proactive, instead of on-demand only
  ──► ConnectorSyncLog + AuditLog
```

- **Incremental-first**: every adapter exposes `fetch(since_cursor)`; full backfill only
  on first connect or explicit user action.
- **Idempotency**: upsert keyed by provider's `external_id` + content hash — a retried
  or overlapping pull can never double-count a transaction (the same discipline as the
  AR engine's no-double-dun claim).
- **FX**: normalized to CNY via a per-company FX table (config-driven rate or
  provider-reported), with the same disclosure discipline as the cash engine.

## 5. Reliability & throttling

- **Per-provider rate limiter** (token bucket on the adapter, memory or redis) + jittered
  exponential backoff; `429` handling is the adapter's job, not the loop's.
- **Circuit breaker** per provider (reuse the platform-breaker shape): 3 consecutive
  failures → open for a cooldown → sync marked `failed`, everything else keeps running.
- **PartialData** is a first-class outcome: pull 80% of a period → apply it, record
  `status=partial` + the coverage window, surface it in the UI. Never silently pass
  partial data off as complete (this is a 对账 integrity requirement).
- **Quarantine** holds unparseable rows with a machine-readable reason and a
  `POST /api/connectors/quarantine/<id>/reprocess` escape hatch. Nothing is dropped.

## 6. Customer API surface

```
GET    /api/connectors                      # list accounts + state + last sync (credentials masked)
POST   /api/connectors/amazon_spapi         # store OAuth credentials (or start OAuth dance)
GET    /api/connectors/amazon_spapi/callback# OAuth redirect
POST   /api/connectors/<id>/sync            # pull now
POST   /api/connectors/<id>/pause|resume|delete
GET    /api/connectors/<id>/logs
POST   /api/connectors/quarantine/<id>/reprocess
```

UI: a **数据连接** card in the 跨境财务 hub (and the report workbench) — "connect a
platform, or keep uploading Excel". Connectors and uploads coexist; the engines see one
canonical stream. In the OSS release, this ships with the `csv_import` adapter out of
the box and optional providers enabled by env key.

## 7. Testing strategy (hermetic, per project convention)

- **Recorded cassettes**: per provider, JSON fixtures of real anonymized API responses
  (committed under `tests/fixtures/connectors/<provider>/`); adapters read them via an
  injectable HTTP transport. Zero network in the suite.
- **Mock adapter** (`csv_import` doubles as the mock in smoke runs: `CONNECTORS_ENABLED=0`).
- Contract tests: every adapter must satisfy `base.py`'s schema test (normalized rows
  validated against the canonical schema — same idea as the chassis self-audits).
- Engine integration: feed a recorded Amazon settlement pull through
  `settlement_engine` end-to-end and assert flags — proves connector ↔ engine wiring.
- Degradation tests: auth-expired, 429 storm, truncated JSON, empty period.

## 8. Phasing

| Phase | Scope | Why first |
|---|---|---|
| **P0** | `csv_import` adapter — the existing Excel upload path becomes a connector (one canonical stream, zero external auth) | Unifies code paths immediately; everything downstream already works |
| **P1** | **Amazon SP-API** (Orders + Finances), OAuth via LWA, incremental | The highest-volume platform for the target sellers; proves the OAuth/refresh/watermark machinery |
| **P2** | **TikTok Shop** (app-secret signing + settlement API) | Second-largest for 跨境电商 sellers; different auth shape exercises the abstraction |
| **P3** | **Temu, Shopee** (dev-app keys; CSV/webhook fallback where open APIs are thin) | Completes coverage; webhook fallback keeps the adapter contract honest |
| **P4** | Cross-feed: connector data → 市场情报 benchmarks; scheduled auto-sync + proactive flag alerts | Turns connectors from plumbing into a product moat |

## 9. Open questions for later

- SP-API **seller onboarding** (approval flow) UX — per-connector OAuth dance vs
  copy-paste credentials v1 (v1: copy-paste, like the MI search key).
- Whether **PingPong/连连/万里汇** (payment-service FX data) become connectors too —
  they'd reuse the same `NormalizedTxn` path (the `pingpong` pack already exists).
- Retention policy for `ConnectorSnapshot` (encrypted raw) — align with the PIPL
  deletion cascade (see `docs/open-source-plan.md` §security).
