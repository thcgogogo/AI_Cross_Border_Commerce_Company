"""
app.py — The website + the "start a job" engine.

Run this file (python app.py) and open the printed URL in your browser.

What it does:
  - Serves the simple web UI in the frontend/ folder.
  - POST /api/run        : accepts your goal + uploaded files, then kicks off
                           the agent team in a BACKGROUND thread and immediately
                           returns a job_id (so the page never freezes).
  - GET  /api/status/ID  : the page polls this a few times a second to show the
                           live activity feed and, when finished, the report.
  - GET  /api/agents     : the org chart, so the UI draws your team automatically.
"""

import csv
import hashlib
import io
import json
import logging
import os
import re
import secrets
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from html import escape as _h
from urllib.parse import urlparse

from flask import (Flask, Response, g, jsonify, redirect, request, send_file,
                   send_from_directory, session)
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from limits import RateLimitItemPerMinute
from limits.storage import storage_from_string
from limits.strategies import MovingWindowRateLimiter
from sqlalchemy import text
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.utils import safe_join

from agent_team import config  # noqa: E402 — first, so .env loads before the rest

# The .env file is authoritative (override=True), so a stale ANTHROPIC_API_KEY left
# over in your shell (a very common cause of "401 invalid key") can't shadow it.
# Loaded before the other package imports so module-level paths (DATA_DIR) see it.
# SKIP_DOTENV=1 (tests, smoke runs) skips the file entirely.
config.load_env()

from agent_team import (  # noqa: E402
    alerts,
    ar_templates,
    cash_position_engine,
    cash_templates,
    config,
    crossborder_orchestrator,
    crypto,
    db,
    deliverables,
    delivery,
    fusion_attachments,
    helpdocs,
    industry_packs,
    lifecycle,
    market_intel_engine,
    metrics_store,
    onboarding,
    platform_guard,
    providers,
    security,
    settlement_templates,
    sms,
    trends,
    workflow_chassis,
)
from agent_team.customers import CustomerStore
from agent_team.file_tools import parse_file
from agent_team.memory import SharedMemory
from agent_team.models import (
    AUDIT_ADMIN,
    AUDIT_DOWNLOAD,
    AUDIT_LOGIN,
    AUDIT_PASSWORD_CHANGE,
    AUDIT_TOPUP,
    CODE_RESET,
    CODE_SIGNUP,
    DELIVERY_FAILED,
    DELIVERY_SENT,
    DUNNING_STATE_APPROVED,
    DUNNING_STATE_DISMISSED,
    DUNNING_STATE_SENT,
    DUNNING_TIER_HANDOFF,
    FAPIAO_ISSUED,
    FAPIAO_REJECTED,
    FAPIAO_REQUESTED,
    ONBOARDING_COMPLETED,
    ONBOARDING_LAST_STEP,
    ONBOARDING_SKIPPED,
    ONBOARDING_STARTED,
    ORDER_CREATED,
    ORDER_PAID,
    ORDER_SINGLE_REPORT,
    ORDER_SUBSCRIPTION,
    ORDER_TOPUP,
    QUOTA_RUN_KINDS,
    RUN_FAILED,
    RUN_KIND_CASH_POSITION,
    RUN_KIND_DEVICE,
    RUN_KIND_IMPORT,
    RUN_KIND_AR,
    RUN_KIND_CROSSBORDER,
    RUN_KIND_FUSION_SEED,
    RUN_KIND_MARKET_INTEL,
    RUN_KIND_MI_COLLECT,
    RUN_KIND_RECON,
    RUN_KIND_REPORT,
    RUN_STOPPED_BUDGET,
    RUN_SUCCEEDED,
    SOURCE_FIXED_FILES,
    SOURCE_LATEST_UPLOAD,
    VOTE_DOWN,
    VOTE_VALUES,
)
from agent_team.ar_orchestrator import AROrchestrator
from agent_team.cash_position_orchestrator import (CashPositionOrchestrator,
                                                   assemble_cash_inputs)
from agent_team.market_intel_orchestrator import MarketIntelOrchestrator
from agent_team.orchestrator import Orchestrator
from agent_team.providers import ModelRouter
from agent_team.settlement_orchestrator import SettlementOrchestrator
from agent_team.scheduler import ReportScheduler
from agent_team.token_manager import BudgetExceededError, TokenManager

# This app talks to Anthropic's Claude API. If your shell points the Anthropic SDK
# somewhere else — e.g. a DeepSeek/proxy redirect via ANTHROPIC_BASE_URL (common in
# "use model X with Claude Code" guides, usually added to ~/.zshrc) — then a perfectly
# valid Anthropic key gets delivered to that other server and bounces back as a 401.
# The override=True above can't catch this, because ANTHROPIC_BASE_URL isn't in .env.
# So we pin THIS process back to the official Anthropic API. Your shell and any
# Claude Code / DeepSeek setup are left completely untouched.
_base = os.environ.get("ANTHROPIC_BASE_URL", "").strip()
if _base and "api.anthropic.com" not in _base:
    print(f"  [i]  Ignoring ANTHROPIC_BASE_URL={_base!r} from your shell — this app "
          f"always uses the official Anthropic API with your .env key.")
    os.environ.pop("ANTHROPIC_BASE_URL", None)
    # Drop the matching proxy bearer token so only your .env key (x-api-key) is used.
    os.environ.pop("ANTHROPIC_AUTH_TOKEN", None)

# ---------------------------------------------------------------------------
# LOCAL_MODE — the desktop daemon ("Tangent Agent", agent_team/runner). When set,
# the SAME app runs as a loopback server on the customer's own machine. Three
# differences from the cloud server (all inert when LOCAL_MODE is off, so the
# production server + the full test suite behave identically):
#   1. founder machinery is fully locked (the desktop user is never an admin),
#   2. the server-only payment/scheduler surfaces are hidden (404),
#   3. mutating /api/* calls require a per-session CSRF/origin token, so a
#      malicious local page can't drive the paired daemon to spend the account.
# Read once at import; the supervisor sets the env BEFORE importing this module.
LOCAL_MODE = os.environ.get("LOCAL_MODE", "").strip().lower() in ("1", "true", "yes")
LOCAL_CSRF_TOKEN = os.environ.get("LOCAL_CSRF_TOKEN", "").strip() or None
# The privacy posture shown in the desktop UI. Plain and non-overclaiming: file
# CONTENT still transits to the model via the cloud proxy (same as the web product).
LOCAL_PRIVACY_NOTICE = (
    "Tangent Agent 在你的电脑上运行，本地读取你选择的文件。为了分析，所选文件的内容会"
    "（经加密传输）发送到我们的 AI 服务与模型供应商——与网页版完全相同。文件不会被上传或"
    "保存到我们的服务器；只有一份运行摘要（不含文件内容）会同步到你的账户。如需完全离线、"
    "数据不出本机的分析，请启用「本地模型」模式（质量较低、无联网检索）。")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# On-disk state; each folder can be moved with the env var of the same name.
UPLOAD_DIR = config.data_path("UPLOAD_DIR", "uploads")
MEMORY_DIR = config.data_path("MEMORY_DIR", "memory_store")
OUTPUT_DIR = config.data_path("OUTPUT_DIR", "outputs")  # real files the team generates
os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(MEMORY_DIR, exist_ok=True)
os.makedirs(OUTPUT_DIR, exist_ok=True)

app = Flask(__name__, static_folder="frontend", static_url_path="")
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024  # 50 MB upload cap


def _install_proxy_fix(flask_app):
    """Trust X-Forwarded-* from exactly `TRUST_PROXY` reverse-proxy hops, so behind
    nginx the real CLIENT ip drives request.remote_addr — and therefore the per-IP
    rate-limit key and the audit log — instead of the proxy's ip. Returns True if it
    wrapped. Default 0 (direct exposure) leaves XFF UNtrusted, so a client can't spoof
    its ip to dodge per-IP limits; the compose stack sets it to 1 (one nginx hop)."""
    hops = config.trust_proxy_hops()
    if hops > 0:
        flask_app.wsgi_app = ProxyFix(
            flask_app.wsgi_app, x_for=hops, x_proto=hops, x_host=hops, x_port=hops)
        return True
    return False


# Wrap BEFORE the limiter's key_func / _client_ip run (ProxyFix rewrites the WSGI
# environ at the outermost layer, so remote_addr is already corrected per request).
_install_proxy_fix(app)


# Website logins are stored in a signed session cookie, which needs a secret key.
# Prefer an explicit SECRET_KEY / FLASK_SECRET_KEY from the environment; otherwise
# (dev only) generate one once and persist it to a git-ignored file so existing
# logins survive a restart without ever hard-coding a secret into the source.
#
# PRODUCTION (APP_ENV=production) REFUSES to boot without an env secret: a generated
# or on-disk dev secret must never silently protect real user sessions.
def _flask_secret():
    env = config.secret_key()
    if env:
        return env
    if config.is_production():
        raise RuntimeError(
            "SECRET_KEY is required in production. Set SECRET_KEY (a long random "
            "string, e.g. `python -c \"import secrets;print(secrets.token_hex(32))\"`) "
            "in the environment / .env before starting. Refusing to boot with a "
            "generated dev secret.")
    path = os.path.join(MEMORY_DIR, ".flask_secret")
    try:
        with open(path) as f:
            saved = f.read().strip()
        if saved:
            return saved
    except OSError:
        pass
    secret = secrets.token_hex(32)
    try:
        with open(path, "w") as f:
            f.write(secret)
        os.chmod(path, 0o600)
    except OSError:
        pass
    return secret


app.secret_key = _flask_secret()

# Phase 8 — session cookie hardening. HttpOnly (JS can't read the cookie) + SameSite
# Lax (not sent on cross-site POSTs → CSRF defense) are always on. Secure (cookie
# only over HTTPS) is on ONLY in production: forcing it in local http dev would make
# the login cookie silently never come back, so dev/tests keep working unchanged.
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=config.is_production(),
)


# ---------------------------------------------------------------------------
# Phase 8 — rate limiting (flask-limiter). Storage is in-process memory by default
# (fine for one process / dev / tests); point RATELIMIT_STORAGE_URI at redis:// for
# multi-worker gunicorn. Limits are applied per-route below; there is no global
# default. The limit STRINGS are passed as callables so they're read fresh per
# request — a test (or an env edit) can retune them without re-importing the app.
# ---------------------------------------------------------------------------
def _run_rate_key():
    """Rate-limit run-starts PER ACCOUNT (falling back to client IP when somehow
    unauthenticated), so one customer's burst can't starve everyone on a shared NAT."""
    return session.get("customer_id") or get_remote_address()


def _fusion_account_key():
    """Rate-limit signed-in Fusion turns PER ACCOUNT (the free-tier throttle). The
    route requires login, so the IP fallback only guards the unauthenticated 401 path."""
    return session.get("customer_id") or get_remote_address()


limiter = Limiter(
    key_func=get_remote_address,
    app=app,
    storage_uri=config.ratelimit_storage_uri(),
    enabled=config.ratelimit_enabled(),
    headers_enabled=True,
    # If the shared store (redis) hiccups, ALLOW the request rather than 500 it — a
    # rate-limit backend blip must never take auth/run endpoints down (availability
    # over strict limiting; same fail-open stance as the gateway RPM below).
    swallow_errors=True,
)

# VERBATIM Chinese refusal reused for the 429 (matches the platform-breaker copy).
_RATE_LIMITED_MESSAGE = "请求过于频繁，请稍后再试"


@app.errorhandler(429)
def _too_many_requests(e):
    """Every rate-limit rejection (auth + run-start) answers with a Chinese message
    and HTTP 429, in the same OpenAI-ish JSON envelope the rest of the API uses."""
    return jsonify({"error": _RATE_LIMITED_MESSAGE}), 429


# ---------------------------------------------------------------------------
# Phase 8 — per-key gateway requests-per-minute cap. flask-limiter (above) covers
# auth + run-starts; the gateway needs a PER-KEY rate that honours each account's
# accounts.rpm_limit (default config.DEFAULT_KEY_RPM). It rides the SAME storage as
# flask-limiter (config.ratelimit_storage_uri()) via the `limits` lib: a moving 60s
# window that is in-process for dev (memory://) but GLOBAL across gunicorn workers
# when pointed at redis — so a 4-worker deploy enforces the per-key RPM once, not 4×.
# ---------------------------------------------------------------------------
_RPM_STORAGE = storage_from_string(config.ratelimit_storage_uri())
_RPM_STRATEGY = MovingWindowRateLimiter(_RPM_STORAGE)




# ---------------------------------------------------------------------------
# Observability (Phase 7): error tracking (Sentry) + structured request logging
# ---------------------------------------------------------------------------
# Sentry is OPT-IN — it only initialises when SENTRY_DSN is set, so local dev and
# the whole test suite stay fully offline, and a missing sentry-sdk never breaks
# boot. send_default_pii stays False so request bodies, cookies, and headers
# (which can carry API keys / passwords) are never shipped off-box.
def _init_sentry():
    dsn = config.sentry_dsn()
    if not dsn:
        return False
    try:
        import sentry_sdk
        from sentry_sdk.integrations.flask import FlaskIntegration
    except ImportError:
        print("  [i]  SENTRY_DSN is set but sentry-sdk is not installed — error "
              "tracking is OFF (pip install 'sentry-sdk[flask]').")
        return False
    sentry_sdk.init(
        dsn=dsn,
        environment=config.app_env(),
        integrations=[FlaskIntegration()],
        send_default_pii=False,
    )
    return True


_SENTRY_ON = _init_sentry()

# One structured JSON line per request → stdout (captured by gunicorn / Docker).
# We log only request METADATA — request id, account id, route, status, latency.
# NEVER the body, query string, headers, passwords, API keys, or file contents.
_ACCESS_LOG = logging.getLogger("company_agent.access")
if not _ACCESS_LOG.handlers:
    _access_handler = logging.StreamHandler()
    _access_handler.setFormatter(logging.Formatter("%(message)s"))  # message IS the JSON
    _ACCESS_LOG.addHandler(_access_handler)
    _ACCESS_LOG.setLevel(logging.INFO)
    _ACCESS_LOG.propagate = False


@app.before_request
def _request_start():
    g.request_id = uuid.uuid4().hex[:12]
    g.request_started = time.perf_counter()
    # First-party anonymous id: read the cookie, or mint one (written in the
    # analytics after_request). Lets pre-signup activity stitch to an account later.
    g.anon_id = request.cookies.get("anon_id")
    g.anon_id_fresh = not g.anon_id
    if g.anon_id_fresh:
        g.anon_id = uuid.uuid4().hex


# Server-only product surfaces hidden on the desktop build (they should look ABSENT,
# not forbidden — so 404, not 403). Matched by path prefix.
_LOCAL_MODE_BLOCKED_PREFIXES = (
    "/api/pay", "/pay/", "/api/orders", "/api/plans",
    "/api/subscription", "/api/fapiao", "/api/scheduled-jobs",
    # 对账 + 应收账款 are cloud-only for the MVP (they ingest sensitive financial files
    # through the cloud run path); revisit when the local-agents path takes them on.
    "/api/recon",
    "/api/ar",
    "/api/crossborder",
    "/api/cross-border",   # the hyphenated 贸易方式 settings route — same cloud-only surface
    "/api/market-intel",   # 跨境市场情报日报 — cloud-only (server-side web search + per-account scope)
    # Sign-in-required Fusion (multi-turn memory) is a cloud SaaS surface — accounts +
    # encrypted conversation storage don't apply to the single-user desktop daemon.
    # (The public model list /api/fusion/models stays reachable; it's just names.)
    "/api/fusion/chat",
    "/api/fusion/conversations",
)
_LOCAL_MUTATING_METHODS = ("POST", "PUT", "PATCH", "DELETE")


@app.before_request
def _local_mode_guard():
    """Loopback hardening for the desktop daemon (LOCAL_MODE). A localhost HTTP
    server is reachable by any local process or browser tab, so:
      1. hide the payment/scheduler surfaces (404);
      2. require a per-session CSRF token on every mutating /api/* call — a
         cross-origin page can't read the token injected into our loopback HTML
         (CORS), so it can't forge a valid mutating call to spend the account;
      3. reject any present cross-origin Origin/Referer (DNS-rebinding defense).
    Entirely inert when LOCAL_MODE is off — the production server is unaffected."""
    if not LOCAL_MODE:
        return None
    path = request.path or ""
    if any(path.startswith(pfx) for pfx in _LOCAL_MODE_BLOCKED_PREFIXES):
        return jsonify({"error": "not found"}), 404
    if request.method in _LOCAL_MUTATING_METHODS and path.startswith("/api/"):
        origin = request.headers.get("Origin") or request.headers.get("Referer") or ""
        if origin:
            try:
                netloc = urlparse(origin).netloc
            except Exception:
                netloc = ""
            if netloc and netloc != request.host:
                return jsonify({"error": "forbidden"}), 403
        if LOCAL_CSRF_TOKEN:
            token = request.headers.get("X-Tangent-Local-Token", "")
            if not secrets.compare_digest(token, LOCAL_CSRF_TOKEN):
                return jsonify({"error": "forbidden"}), 403
    return None


@app.after_request
def _request_log(response):
    # /healthz is polled every few seconds by nginx / the load balancer — skip it
    # so the access log stays signal, not heartbeat noise. Every other request is
    # logged as one JSON line; the request id is also echoed back for correlation.
    if request.path != "/healthz":
        started = getattr(g, "request_started", None)
        latency_ms = round((time.perf_counter() - started) * 1000, 1) if started else None
        _ACCESS_LOG.info(json.dumps({
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": "info",
            "request_id": getattr(g, "request_id", None),
            "account_id": session.get("customer_id"),
            "method": request.method,
            "route": request.path,
            "status": response.status_code,
            "latency_ms": latency_ms,
        }, ensure_ascii=False))
    response.headers["X-Request-Id"] = getattr(g, "request_id", "") or ""
    return response


# First-party analytics (founder-only). Static assets serve at root
# (static_url_path=""), so exclude them by file-extension, not request.endpoint.




# Keep running jobs in memory so /api/status is instant. We also persist every
# job to memory_store/ so nothing is lost if the server restarts mid-run.
JOBS = {}

# Historical-import jobs (Company Brain → 导入历史数据): job_id -> progress dict.
# These are short-lived back-fills (no full report pipeline), so they live only in
# memory and are polled via /api/company-brain/import/<job_id>.
IMPORT_JOBS = {}
IMPORT_MAX_FILES = 12           # how many past spreadsheets you can import at once
IMPORT_EST_OUTPUT_TOKENS = 700  # rough JSON-array size per file, for the ¥ estimate
IMPORT_EST_SECONDS_PER_FILE = 15  # rough wall-clock per file — the customer-facing
                                  # estimate (customers never see the ¥ figures)

# The team's "CFO" — one shared, persistent ¥ spend tracker for the whole app.
TOKENS = TokenManager(
    store_path=os.path.join(MEMORY_DIR, "tokens.json"),
    total_budget=config.TOTAL_COST_BUDGET_CNY,
    warn_at=config.WARN_AT_REMAINING,
    task_budgets=config.COST_BUDGETS_CNY,
)

# The unified-API "storefront" ledger — issues customer gateway keys, tracks each
# account's chosen models + balance + usage. Persists to memory_store/customers.json.
CUSTOMERS = CustomerStore(store_path=os.path.join(MEMORY_DIR, "customers.json"))

# Phase 11 — per-device tokens for the desktop "Tangent Agent" daemon. DB-backed
# (the devices table), same secret discipline as CUSTOMERS (mint once / store sha256
# / verify by hash). A device token resolves to its OWNING account at /v1 call time.

# The persistent "company brain" — a SQLite DB (data/company_brain.db) that
# remembers what every PAST run learned (metrics, profile, glossary, report
# preferences), keyed on the account email. Initialise it, then back-fill a
# company row for each existing account (idempotent) so memory works for them too.
db.init_db()
_migrated_companies = metrics_store.migrate_accounts_to_companies(
    os.path.join(MEMORY_DIR, "customers.json"))
if _migrated_companies:
    print(f"  [i]  Company brain: created {_migrated_companies} company record(s) "
          f"from existing accounts.")

# Phase 7: accounts now live in the DB (the `accounts` table). If a legacy
# memory_store/customers.json survives from before the migration, absorb it ONCE
# (idempotent — accounts that already exist by id/email are skipped). Best-effort:
# a missing or unreadable file must never stop the site from booting.
try:
    _imported_accounts = CUSTOMERS.import_legacy_json()
except Exception as _imp_err:  # noqa: BLE001 — boot must survive any import failure
    _imported_accounts = 0
    print(f"  [i]  Legacy account import skipped "
          f"({type(_imp_err).__name__}: {_imp_err}).")
if _imported_accounts:
    print(f"  [i]  Accounts: imported {_imported_accounts} legacy account(s) "
          f"from customers.json into the database.")


# Vertical template packs (Phase 4) — fail LOUDLY at app start if any pack on disk
# is malformed, so a broken pack can never silently degrade a run. Pack CONTENT is
# otherwise re-read fresh on every run, so it stays hot-editable without a restart.
def _validate_industry_packs_or_exit():
    """Validate every industry pack on disk at boot. Converts a PackError into a
    clean SystemExit naming the offending file + key (no traceback), so the app
    refuses to start on a broken pack."""
    try:
        industry_packs.validate_all_packs()
    except industry_packs.PackError as e:
        raise SystemExit(f"  [!!]  Industry pack error — the app cannot start: {e}")
    # Same loud gate for the 对账 platform packs (settlement reconciliation).
    try:
        settlement_templates.validate_all_packs()
    except settlement_templates.PlatformPackError as e:
        raise SystemExit(f"  [!!]  Platform pack error — the app cannot start: {e}")


_validate_industry_packs_or_exit()


# Phase 8 — make sure no real secret has leaked into a browser-served file. The
# frontend/ directory is served verbatim to every visitor, so if a SECRET_KEY,
# upstream API key, SMTP password, FERNET key, DB URL, etc. ever ends up pasted
# into index.html / app.js / a bundled asset, that's a disclosure. We compare the
# ACTUAL values from the environment against the bytes of each served file.
_SECRET_NAME_HINTS = ("KEY", "SECRET", "PASS", "TOKEN", "WEBHOOK", "DSN", "CREDENTIAL")


def _known_secret_values():
    """{env-var-name: value} for env vars whose NAME looks secret-bearing. The short
    ones are dropped by security.scan_files_for_secrets, so benign vars never match."""
    return {name: val for name, val in os.environ.items()
            if any(hint in name.upper() for hint in _SECRET_NAME_HINTS)}


def _scan_static_for_secrets_or_exit():
    """Boot guard: refuse to serve if a known secret VALUE appears in any static
    file. In production a hit is fatal (SystemExit); in dev we warn loudly. Only the
    file path + the env-var NAME are reported — never the secret value itself."""
    secrets_map = _known_secret_values()
    if not secrets_map:
        return
    static_dir = app.static_folder
    paths = [os.path.join(root, fn)
             for root, _dirs, files in os.walk(static_dir) for fn in files]
    hits = security.scan_files_for_secrets(paths, secrets_map)
    if not hits:
        return
    where = ", ".join(sorted({"%s←$%s" % (os.path.relpath(h["path"]), h["label"])
                              for h in hits}))
    if config.is_production():
        raise SystemExit("  [!!]  Secret leak — a known secret value appears in a "
                         "served static file; refusing to start: " + where)
    print("  [!!]  WARNING: a known secret value appears in a served static file: "
          + where)


_scan_static_for_secrets_or_exit()

# Per-agent model picks (from the UI dropdowns) are persisted here so they
# survive a server restart. Loaded once at startup; saved on every change.
MODEL_OVERRIDES_PATH = os.path.join(MEMORY_DIR, "model_overrides.json")


def _load_model_overrides():
    try:
        with open(MODEL_OVERRIDES_PATH) as f:
            saved = json.load(f) or {}
    except (FileNotFoundError, ValueError, OSError):
        return
    for agent_id, model in saved.items():
        try:
            config.set_model_override(agent_id, model)
        except ValueError:
            pass  # skip entries for agents/models that no longer exist


def _save_model_overrides():
    try:
        with open(MODEL_OVERRIDES_PATH, "w") as f:
            json.dump(config.MODEL_OVERRIDES, f, indent=2)
    except OSError:
        pass


def _agents_payload(admin=False):
    """The org chart for the UI. `name_cn` is the customer-facing Chinese role
    name (redesign B1) — the restyled live feed shows it instead of the English
    title. `model` (the EFFECTIVE model — UI pick wins) is machinery: the raw
    "claude-..." ids ride along only for a founder session (Phase 8 A2
    follow-up); the customer feed needs the rest of the row, never the model."""
    rows = []
    for a in config.AGENTS:
        row = {"id": a["id"], "name": a["name"], "title": a["title"],
               "name_cn": a.get("name_cn", ""), "reports_to": a["reports_to"]}
        if admin:
            row["model"] = config.effective_model(a["id"])
        rows.append(row)
    return rows


_load_model_overrides()


# ---------------------------------------------------------------------------
# Health & monitoring (Phase 7)
# ---------------------------------------------------------------------------
@app.route("/healthz")
def healthz():
    """Liveness/readiness probe for nginx, the load balancer, and `docker compose`.

      - "db": "ok"/"error" — a trivial SELECT 1 round-trip.
      - "scheduler": ISO timestamp of the dedicated scheduler process's last
        heartbeat, or null if it has never beaten.
      - "scheduler_stale": true once that beat is older than HEARTBEAT_STALE_SECS,
        so a killed scheduler container becomes observable within ~2 minutes.

    Returns 200 while the database is reachable (the website can serve) and 503
    when it is not. A stale scheduler is reported as "degraded" but does NOT fail
    the probe — a scheduler outage must not take the website down with it."""
    db_ok = True
    try:
        with db.session_scope() as s:
            s.execute(text("SELECT 1"))
    except Exception:
        db_ok = False

    last_beat = metrics_store.last_scheduler_heartbeat()
    stale = None
    if last_beat:
        try:
            beat = datetime.fromisoformat(last_beat)
            if beat.tzinfo is None:
                beat = beat.replace(tzinfo=timezone.utc)  # heartbeat is stored in UTC
            age = (datetime.now(timezone.utc) - beat).total_seconds()
            stale = age > config.HEARTBEAT_STALE_SECS
        except ValueError:
            stale = None

    payload = {
        "status": "ok" if db_ok else "degraded",
        "db": "ok" if db_ok else "error",
        "scheduler": last_beat,
        "scheduler_stale": stale,
    }
    return jsonify(payload), (200 if db_ok else 503)


# ---------------------------------------------------------------------------
# Pages & static files
# ---------------------------------------------------------------------------
def _spa_shell():
    """The SPA shell with the brand substituted server-side (Phase 10 B5).

    index.html carries __PRODUCT_NAME__/__PRODUCT_TAGLINE__/__BASE_URL__
    placeholders for the <title> and the OG/Twitter link-preview tags — the
    scraper a 企业微信 forward triggers never runs JS, so the brand and an
    ABSOLUTE og:image URL must already be in the HTML. Brand comes from
    config (env-overridable) and the file is re-read per request, so .env
    edits apply without a restart (same policy as /api/meta)."""
    path = os.path.join(app.static_folder, "index.html")
    with open(path, encoding="utf-8") as f:
        html = f.read()
    # LOCAL_MODE (desktop daemon): inject the per-session CSRF token the SPA echoes
    # on mutating /api/* calls, and the plain privacy banner. Both collapse to inert
    # values on the cloud server (token "", banner "", mode false), so the shared
    # index.html serves identically there.
    banner = ("" if not LOCAL_MODE else
              '<div class="local-privacy-banner" role="note" style="background:#eef3ff;'
              'border-bottom:1px solid #c9d8ff;color:#1f3a6e;font-size:13px;line-height:1.5;'
              'padding:8px 16px;text-align:center;">' + _h(LOCAL_PRIVACY_NOTICE) + '</div>')
    # The VALUE placeholders are distinct from the JS property names
    # (window.__LOCAL_MODE__ / window.__LOCAL_TOKEN__) so the replace can't clobber
    # the identifiers themselves.
    # Desktop build: the cloud base (auth + /v1) the local daemon points at — from
    # TANGENT_CLOUD_URL in LOCAL_MODE, else "" (the cloud server uses relative URLs).
    cloud_base = (os.environ.get("TANGENT_CLOUD_URL") or "").strip() if LOCAL_MODE else ""
    html = (html.replace("__PRODUCT_NAME__", config.product_name())
                .replace("__PRODUCT_TAGLINE__", config.product_tagline())
                .replace("__BASE_URL__", request.url_root)
                .replace("__LOCAL_BANNER__", banner)
                .replace("__TANGENT_LOCAL_TOKEN__", LOCAL_CSRF_TOKEN or "")
                .replace("__TANGENT_LOCAL_MODE__", "true" if LOCAL_MODE else "false")
                .replace("__TANGENT_CLOUD_BASE__", cloud_base))
    return Response(html, mimetype="text/html")


@app.route("/")
def home():
    return _spa_shell()


@app.route("/login")
def login_page():
    """SPA entry that pops the login modal — the target of the /company-brain guard."""
    return _spa_shell()


@app.route("/agents")
def agents_page():
    """The Agents (report-product) section landing. Served to EVERYONE — the SPA
    shows a concise sign-in intro to logged-out visitors and the 工作台 to members
    (the report DATA endpoints stay login-gated server-side, so the shell is safe)."""
    return _spa_shell()


@app.route("/fusion")
def fusion_page():
    """The public Fusion chat (the multi-model front door). Anonymous, no login —
    `/` now serves the marketing landing, which funnels here. The Fusion API enforces
    its own per-IP rate limits + platform spend caps, so the shell is safe to serve
    to everyone."""
    return _spa_shell()


@app.route("/company-brain")
def company_brain_page():
    """The "企业大脑" page. Logged-out visitors are redirected to /login (302); the
    SPA then opens the Company Brain workspace once a session exists (the new
    router normalizes this legacy path to /brain)."""
    if not _current_customer():
        return redirect("/login")
    return _spa_shell()


# UI redesign Phase 2 — the SPA path router (plan §5). Every customer page is a
# real path served by the same shell; logged-out visitors bounce to /login first
# (the same pattern as /company-brain above). /reports/<run_id> additionally
# gets per-report ownership checks with B7 (Phase 4) — here a session is enough
# to load the shell, and the report data API enforces ownership already.


@app.route("/workflow")
@app.route("/new")
@app.route("/reports")
@app.route("/reports/<int:run_id>")
@app.route("/markets")
@app.route("/markets/settings")
@app.route("/markets/<int:run_id>")
@app.route("/recon")
@app.route("/recon/<int:run_id>")
@app.route("/ar")
@app.route("/ar/<int:run_id>")
@app.route("/cross-border")
@app.route("/cross-border/<tab>")
@app.route("/cross-border/<tab>/<int:run_id>")
@app.route("/schedule")
@app.route("/brain")
@app.route("/account")
def spa_page(run_id=None, tab=None):
    """Serve the SPA shell for the redesigned customer pages.

    /cross-border[/<tab>[/<run_id>]] is the 跨境财务 hub; the legacy /recon + /ar are
    kept here so a hard load / refresh / shared deep link still serves the shell (the
    client router then rewrites them into the hub). `tab` is not validated — the SPA
    decides which sub-tab to render — mirroring how /recon/<run_id> is shell-only."""
    if not _current_customer():
        return redirect("/login")
    return _spa_shell()


@app.route("/api/agents")
def agents():
    """The org chart, used by the UI to draw the team. Reachable by every
    session — the customer report feed needs id/name/title/name_cn/reports_to
    to label the live feed — but the per-agent model ids are machinery and are
    stripped for everyone but the founder (Phase 8 A2 follow-up)."""
    return jsonify(_agents_payload(admin=_is_admin(_current_customer())))


# ---------------------------------------------------------------------------
# Phase 11 — the agent CATALOG (the desktop "agent supermarket"). A founder
# publishes a config.AGENTS dict as a RUNNER-VISIBLE manifest; an account installs
# agents; a paired device pulls the manifests of what its account installed. The
# manifest carries BEHAVIOR only — model id, provider routing and per-token ¥ COGS
# resolve server-side and are NEVER serialized to a device (so this works on a
# fully-domestic China cloud with no Anthropic key).
# ---------------------------------------------------------------------------
# The ONLY config.AGENTS keys ever serialized into a device manifest (the device is
# a non-admin caller, like _agents_payload's non-admin branch). Built from a WHITELIST
# — never a dict dump, which would leak `model` and any ¥ rates riding on the dict.














@app.route("/api/meta")
def meta():
    """Product identity + the copy knobs every customer surface needs.

    Phase 10 (DoD sweep) — the model-function catalog metadata (kinds with
    their "per 1M tokens" unit labels, kind_order), the US$→¥ conversion rate
    and the trial's internal cost cap (START_BALANCE_CNY — the brief says
    "never displayed") are machinery: only the founder 模型与定价 page reads
    them (state.js kindMeta/kindLabel + founder/models.js), so they ride along
    for founder sessions only and never reach a customer's devtools."""
    payload = {
        # Redesign B1 — product identity + the zero-prompt report templates, so
        # every customer-facing surface brands and composes goals from config.
        "product_name": config.product_name(),
        "product_tagline": config.product_tagline(),
        "product_byline": config.product_byline(),
        "report_goal_templates": config.REPORT_GOAL_TEMPLATES,
        # Landing/pricing copy (purchasable from Phase 7 / B4 on).
        "single_report_price_yuan": config.SINGLE_REPORT_PRICE_YUAN,
        "currency": config.CURRENCY,
        "currency_symbol": config.CURRENCY_SYMBOL,
        # So the sign-up/reset UI knows whether to ask for a phone + SMS code.
        "phone_verification": config.phone_verification_required(),
        # Phase 10 — the 联系支持 popup's contact targets (both may be "").
        "support_email": config.support_email(),
        "support_qr_url": config.support_wechat_qr_url(),
    }
    if _is_admin(_current_customer()):
        payload.update({
            "usd_to_cny": config.USD_TO_CNY,
            "start_balance_cny": config.START_BALANCE_CNY,
            "kinds": config.KINDS,
            "kind_order": config.KIND_ORDER,
        })
    return jsonify(payload)




@app.route("/api/industries")
def industries():
    """The industry template packs on disk (key + Chinese display name), for the
    per-run override dropdown on the task form. Read fresh so a newly-added pack
    shows up without a restart."""
    return jsonify(industry_packs.available_industries())




# ---------------------------------------------------------------------------
# Start a run
# ---------------------------------------------------------------------------
def _plan_gate(customer):
    """B8 (redesign Phase 7) — THE billing decision for starting a billable run.
    Returns (allowed, message, code); code ∈ {None, "locked", "no_balance",
    "quota"} so the scheduled path can map skips to distinct last_status values.

    The contract (brief: flat pricing, never per-token; plan §6 B8):
      - a past_due subscription → LOCKED for everyone (data export stays open —
        those are separate routes this gate never touches);
      - FREE accounts (no active plan) stay BALANCE-gated on top of their
        2-lifetime quota: START_BALANCE_CNY is the trial's invisible internal
        cost cap, never displayed — so the refusal copy sells the upgrade and
        never mentions ¥;
      - SUBSCRIBERS (basic/pro) are gated by plan quota ONLY. The ¥ balance is
        ignored — a ¥199/月 customer must never hit a 402 because the invisible
        demo credit ran out. Cost is still metered per run (spent_yuan +
        runs.total_cost_yuan) for COGS; per-run budgets and the platform
        breaker keep protecting margin.
    Quota metering is best-effort: if the brain DB hiccups we allow the run —
    a metering outage must not take the product down.

    NOTE (2026-06-15): report-delivery pricing is DISCARDED for now — the gate below is
    DORMANT by default (config.report_quota_enabled() is False), so any signed-in account
    can generate reports. The body is kept intact for later re-enabling via
    REPORT_QUOTA_ENABLED=1. Auth + the ¥ wallet + platform_guard are orthogonal and still
    enforced on /api/run. (Device runs never reach this gate — they use create_device_run.)"""
    if not config.report_quota_enabled():
        return True, "", None
    plan_code, _sub, locked = metrics_store.effective_plan(customer["id"])
    if locked:
        return False, ("订阅已逾期，功能已锁定（仅可导出已有数据）。"
                       "请续费后继续使用。"), "locked"
    p = config.plan(plan_code)
    # Phase 8 A1 — gate order matters: a FREE account holding purchased 单次
    # 报告 credits is about to run on the customer's own money, not the demo
    # cap, so the invisible-balance gate must not fire first (it used to refuse
    # the run as "升级套餐" while the customer held a paid, unredeemable
    # credit). Credit holders fall through to the quota check, where credits
    # raise the effective ceiling.
    if (plan_code == "free" and int(customer.get("report_credits") or 0) <= 0
            and not CUSTOMERS.has_balance(customer)):
        # The refusal copy offers BOTH paid paths: with A1 a purchased 单次
        # credit is redeemable even on a spent trial cap, so it belongs here.
        return False, ("免费体验额度已用完，升级套餐后可继续生成报告，"
                       "或单次购买一份。"), "no_balance"
    quota = int(p.get("monthly_report_quota") or 0)
    if quota:
        # B4 — purchased 单次报告 credits RAISE the effective ceiling; the run
        # that lands beyond the base quota consumes one (metrics_store.
        # consume_report_credit_if_over_quota, hooked into finish_run).
        effective = quota + int(customer.get("report_credits") or 0)
        try:
            company_id = metrics_store.get_or_create_company(
                customer.get("email"),
                company_name=customer.get("company") or customer.get("name"))
            if p.get("lifetime_quota"):
                used = metrics_store.count_runs_total(company_id)
            else:
                used = metrics_store.count_runs_this_month(company_id)
        except Exception:
            return True, None, None
        if used >= effective:
            if p.get("lifetime_quota"):
                return False, ("免费体验额度已用完（%d/%d 份报告）。"
                               "升级套餐后可继续生成报告，或单次购买一份。"
                               % (used, effective)), "quota"
            return False, ("本月报告额度已用完（%d/%d · %s）。"
                           "升级套餐可提高额度，或单次购买一份。"
                           % (used, effective, p["label"])), "quota"
    return True, None, None


@app.route("/api/run", methods=["POST"])
@limiter.limit(config.run_rate_limit, key_func=_run_rate_key)
def run():
    # Re-read .env on every run so editing your key + clicking "Start the team"
    # picks it up immediately — no server restart needed. override=True means the
    # .env value always wins over any stale ANTHROPIC_API_KEY left in your shell.
    config.load_env()

    # Runs require a signed-in customer; what gates them is the PLAN (B8).
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再生成报告。"}), 401

    # Phase 8 — platform spend circuit breaker (+ this account's daily ¥ cap). When
    # the platform is over its rolling upstream-spend cap, refuse new runs with the
    # standard "系统繁忙" message until an admin resets the breaker.
    allowed, reason = platform_guard.check(customer["id"], customer.get("daily_cap_yuan"))
    if not allowed:
        return jsonify({"error": reason}), 503

    # B8 — the plan-aware gate replaces the old blanket balance check:
    # past_due → locked; free → invisible cost cap + lifetime quota;
    # subscribers → plan quota only (never the ¥ balance).
    plan_ok, plan_msg, _gate_code = _plan_gate(customer)
    if not plan_ok:
        return jsonify({"error": plan_msg}), 402

    goal = (request.form.get("goal") or "").strip()
    if not goal:
        return jsonify({"error": "Please describe what you want the team to do."}), 400

    # Per-run industry override from the task form. "" / "auto" means "use the
    # company profile's industry"; it's resolved to a concrete pack just below.
    industry_override = request.form.get("industry")

    # Phase 8 — validate uploads BEFORE creating the job (so a rejected file leaves
    # no half-built job behind): cap the file count, cap each file's size, and refuse
    # anything whose leading bytes look like an executable (filenames lie, magic bytes
    # don't). Size comes from seek/tell on the stream, which is rewound so the later
    # save still reads the whole file.
    upload_files = [f for f in request.files.getlist("files") if f and f.filename]
    if len(upload_files) > config.MAX_UPLOAD_FILES_PER_RUN:
        return jsonify({"error": f"一次最多上传 {config.MAX_UPLOAD_FILES_PER_RUN} 个文件"
                                 f"（你选择了 {len(upload_files)} 个）。"}), 400
    max_mb = config.MAX_UPLOAD_BYTES_PER_FILE // (1024 * 1024)
    for f in upload_files:
        head = f.stream.read(16)
        f.stream.seek(0, os.SEEK_END)
        size = f.stream.tell()
        f.stream.seek(0)
        if security.looks_executable(head):
            return jsonify({"error": f"文件 “{f.filename}” 看起来是可执行程序，已拒绝上传。"}), 400
        if size > config.MAX_UPLOAD_BYTES_PER_FILE:
            return jsonify({"error": f"文件 “{f.filename}” 超过单个文件 {max_mb} MB 的上限。"}), 400

    job_id = uuid.uuid4().hex[:12]
    memory = SharedMemory(job_id, store_dir=MEMORY_DIR, goal=goal,
                          output_dir=os.path.join(OUTPUT_DIR, job_id))
    JOBS[job_id] = memory

    # Save & parse every uploaded file into shared memory (already validated above).
    job_upload_dir = os.path.join(UPLOAD_DIR, job_id)
    os.makedirs(job_upload_dir, exist_ok=True)
    saved = 0
    saved_paths = []
    for f in upload_files:
        # CJK-safe sanitizer — secure_filename strips every non-ASCII char, so
        # 六月销售明细.csv landed (and displayed in the feed) as "csv".
        safe_name = _inbox_safe_filename(f.filename)
        path = os.path.join(job_upload_dir, safe_name)
        f.save(path)
        saved_paths.append(path)
        doc = parse_file(path)
        # Phase 8 — encrypt the raw upload at rest AFTER parsing it in memory (no-op
        # when FERNET is unset). A leaked disk/backup then never exposes the original.
        crypto.encrypt_file_in_place(path)
        memory.add_document(doc)
        memory.log("system", f"Received file: {doc['name']} ({doc['chars']:,} chars).",
                   type="info")
        saved += 1

    memory.log("system", f"Job created. Goal logged. {saved} file(s) attached.", type="info")

    # Tie this job to the account's persistent "company brain": get-or-create the
    # company row (keyed on email) and open a run row. Best-effort — if the brain
    # is unavailable we still run the team, just without long-term memory.
    company_id = run_id = None
    try:
        company_id = metrics_store.get_or_create_company(
            customer.get("email"),
            company_name=customer.get("company") or customer.get("name"),
        )
        run_id = metrics_store.create_run(company_id, goal)
    except Exception as e:
        memory.log("system", f"Company memory unavailable ({e}); running without it.",
                   type="info")

    # Persist this batch of uploads under the company so a later scheduled
    # "latest_upload" job can reuse the most recent files the account sent.
    if company_id and saved_paths:
        try:
            batch_dir = metrics_store.new_upload_batch_dir(company_id)
            for sp in saved_paths:
                dest = os.path.join(batch_dir, os.path.basename(sp))
                shutil.copy2(sp, dest)  # sp is already encrypted; copy keeps it so
                crypto.encrypt_file_in_place(dest)  # idempotent — guarantees at-rest
        except Exception as e:
            memory.log("system", f"Upload not persisted for scheduling ({e}).", type="info")

    # Decide which industry pack this run uses: the form override wins, else the
    # company profile's industry (Phase 3), else generic. Resolved here (against
    # this request's company_id) so the choice is fixed before the thread starts.
    industry_key = _resolve_industry(industry_override, company_id)

    # Run the team in the background so the web request returns immediately. The
    # customer id (not the request session, which won't exist in the thread) is
    # captured here so every call the team makes is billed to this account. The
    # company_id / run_id let the team read & write the persistent company brain.
    thread = threading.Thread(
        target=_run_team,
        args=(memory, customer["id"], company_id, run_id, industry_key), daemon=True)
    thread.start()

    return jsonify({"job_id": job_id})




def _local_remote_router():
    """In LOCAL_MODE, build a RemoteRouter so the local run's inference is proxied
    through the cloud /v1 gateway with THIS device's token — no provider keys on the
    customer machine, and the cloud resolves the model + China routing + cost-control
    server-side. Returns None (→ the Orchestrator's normal ModelRouter, i.e. the
    Phase-0 local-key dev path) when the device isn't paired yet (TANGENT_CLOUD_URL /
    TANGENT_DEVICE_TOKEN unset). The agent's deliverable/file tools run on-device
    either way (RemoteRouter's local tool loop); only the model turns go to the cloud.

    Pairing: the user signs in to the cloud web app, mints a code (POST
    /api/devices/pair-code), the daemon redeems it (POST /api/devices/exchange) for a
    tng-dev-… token, and sets TANGENT_CLOUD_URL + TANGENT_DEVICE_TOKEN. (Keychain
    storage + the tray pairing UX are a later workstream; env is the v1/demo path.)"""
    if not LOCAL_MODE:
        return None
    cloud = (os.environ.get("TANGENT_CLOUD_URL") or "").strip()
    token = (os.environ.get("TANGENT_DEVICE_TOKEN") or "").strip()
    if not cloud or not token:
        return None
    return providers.RemoteRouter(cloud, token, token_manager=TOKENS)


def _free_run_rides_credit(customer_id):
    """Phase 8 A1 — True when the FREE account's report run now starting is
    funded by a purchased 单次报告 credit rather than the demo balance: the
    account holds a credit AND either the invisible trial balance is already
    spent (the credit is the only funding source) or the run lands beyond the
    base quota (finish_run will consume a credit for it). The run row is opened
    BEFORE the biller is built on every run path, so `used` includes this run —
    "beyond the base quota" is used > quota, mirroring
    consume_report_credit_if_over_quota. Best-effort: any lookup failure
    answers False (keep charging — the conservative choice)."""
    try:
        customer = CUSTOMERS.get_by_id(customer_id)
        if not customer or int(customer.get("report_credits") or 0) <= 0:
            return False
        if not CUSTOMERS.has_balance(customer):
            return True
        p = config.plan("free")
        quota = int(p.get("monthly_report_quota") or 0)
        if not quota:
            return False
        company_id = metrics_store.get_or_create_company(
            customer.get("email"),
            company_name=customer.get("company") or customer.get("name"))
        used = (metrics_store.count_runs_total(company_id)
                if p.get("lifetime_quota")
                else metrics_store.count_runs_this_month(company_id))
        return used > quota
    except Exception:
        return False


def _make_biller(customer_id, run_kind=RUN_KIND_REPORT):
    """A cost_listener that meters each model call to the account. Returns None
    if there's no account to bill.

    B8: the plan is resolved ONCE per run. FREE accounts keep today's behavior —
    the balance is decremented and the run is cut off (BudgetExceededError) the
    moment it's spent, so the invisible trial cost cap can never go negative.
    SUBSCRIBERS (basic/pro) are flat-plan: their balance is never decremented
    and never cuts a run off, while cost still lands in spent_yuan /
    platform_spend / the usage log for COGS tracking. On a DB hiccup we default
    to charging — the conservative choice (cost protection must not silently
    un-gate).

    Phase 8 A1: a credit-funded FREE report run (see _free_run_rides_credit) is
    billed like a subscriber run — fully metered, balance untouched — so the
    ¥ demo cap only ever meters genuine free-trial runs and can never cut off
    a run the customer paid ¥29 for. Only quota-metered REPORT runs can ride a
    credit: an import back-fill (run_kind="import") keeps the free trial's
    balance cap, which is what bounds an import's spend."""
    if not customer_id:
        return None
    try:
        plan_code, _sub, _locked = metrics_store.effective_plan(customer_id)
    except Exception:
        plan_code = "free"
    charge_balance = (plan_code == "free")
    # 对账 (RUN_KIND_RECON) folds into the report quota/credits, so a credit-funded
    # free recon run is metered like a subscriber run too — QUOTA_RUN_KINDS covers both.
    if (charge_balance and run_kind in QUOTA_RUN_KINDS
            and _free_run_rides_credit(customer_id)):
        charge_balance = False

    def bill(model, input_tokens, output_tokens):
        billed = CUSTOMERS.record_usage(customer_id, model, input_tokens, output_tokens,
                                        should_charge_balance=charge_balance)
        bal = billed.get("balance")
        if charge_balance and bal is not None and bal <= 0:
            raise BudgetExceededError(
                "account", f"Account balance is spent (¥{bal:.2f}).")

    return bill


def _resolve_industry(override, company_id):
    """Pick this run's industry value. A concrete per-run override from the task
    form wins ("" / "auto" mean "no override"); otherwise fall back to the company
    profile's industry (Phase 3); otherwise "" (→ the generic pack). The profile
    read is best-effort — it must never block a run from starting."""
    override = (override or "").strip()
    if override and override.lower() != "auto":
        return override
    if company_id:
        try:
            return (metrics_store.get_profile(company_id) or {}).get("industry") or ""
        except Exception:
            return ""
    return ""


def _run_team(memory, customer_id=None, company_id=None, run_id=None, industry_key=None,
              llm=None):
    try:
        # `llm` is injected by the desktop daemon (a RemoteRouter that proxies every
        # turn through the cloud /v1 gateway with this device's token). None → the
        # Orchestrator builds the normal ModelRouter (cloud server / local-key dev).
        Orchestrator(memory, llm=llm, token_manager=TOKENS,
                     cost_listener=_make_biller(customer_id),
                     company_id=company_id, run_id=run_id,
                     industry_key=industry_key).run()
    except Exception as e:
        # Make sure any failure (even while building the team) is visible to the UI.
        if memory.snapshot().get("status") != "error":
            memory.set_error(f"{type(e).__name__}: {e}")


def _run_recon(memory, files_by_role, platform_key=None, period_label=None,
               customer_id=None, company_id=None, run_id=None, account_id=None):
    """Background target for a 对账 run — the settlement-reconciliation sibling of
    _run_team. Bills through the SAME per-account path (run_kind=RUN_KIND_RECON folds
    into the report quota/credits)."""
    try:
        SettlementOrchestrator(
            memory, files_by_role, platform_key=platform_key, period_label=period_label,
            token_manager=TOKENS,
            cost_listener=_make_biller(customer_id, run_kind=RUN_KIND_RECON),
            company_id=company_id, run_id=run_id, account_id=account_id).run()
    except Exception as e:
        if memory.snapshot().get("status") != "error":
            memory.set_error(f"{type(e).__name__}: {e}")


def _run_ar(memory, files_by_role, format_key=None, period_label=None,
            customer_id=None, company_id=None, run_id=None, account_id=None):
    """Background target for an 应收账款 run — the AR sibling of _run_recon. Bills
    through the SAME per-account path (run_kind=RUN_KIND_AR folds into the report
    quota/credits). Produces the aging report (auto-deliverable) + 催收 drafts that are
    NEVER auto-sent (human approve-then-send only)."""
    try:
        AROrchestrator(
            memory, files_by_role, format_key=format_key, period_label=period_label,
            token_manager=TOKENS,
            cost_listener=_make_biller(customer_id, run_kind=RUN_KIND_AR),
            company_id=company_id, run_id=run_id, account_id=account_id).run()
    except Exception as e:
        if memory.snapshot().get("status") != "error":
            memory.set_error(f"{type(e).__name__}: {e}")


def _run_market_intel_for_company(memory, pool, watchlist, *, company_name=None,
                                  period_label=None, customer_id=None, company_id=None,
                                  run_id=None, account_id=None):
    """Background target for ONE 跨境市场情报日报 run (PHASE B). The expensive web search
    already happened ONCE in the shared collection; this only slices `pool` to this
    customer + words the prose. Bills through the SAME per-account path
    (run_kind=RUN_KIND_MARKET_INTEL folds into the report quota/credits)."""
    try:
        MarketIntelOrchestrator(
            memory, pool, watchlist, company_name=company_name, period_label=period_label,
            token_manager=TOKENS,
            cost_listener=_make_biller(customer_id, run_kind=RUN_KIND_MARKET_INTEL),
            company_id=company_id, run_id=run_id, account_id=account_id).run()
    except Exception as e:
        if memory.snapshot().get("status") != "error":
            memory.set_error(f"{type(e).__name__}: {e}")


def _collect_market_intel_pool():
    """PHASE A: run the SHARED weekly web-search collection across the deduped union of all
    active watchlists ONCE, gate by publish date in Python, and store the pool. Returns the
    pool dict (or None if there are no active watchlists). This runs NO LLM (it is purely
    deterministic) — its only cost is the external search API, which is not token-metered —
    so it records no per-customer quota Run (the per-customer reports below are the metered,
    RUN_KIND_MARKET_INTEL runs; RUN_KIND_MI_COLLECT stays reserved for future audit use)."""
    watchlists = metrics_store.list_active_mi_watchlists()
    if not watchlists:
        return None
    pool = market_intel_engine.collect_daily_intel(watchlists)
    try:
        metrics_store.upsert_mi_pool(pool.get("period_label"), pool)
    except Exception:
        pass
    return pool


def _run_market_intel_daily():
    """The daily 08:00 system job: collect ONCE, then fan out a per-customer report +
    delivery for every active watchlist on a 企业版 plan (market_intel feature). One
    expensive collection + N cheap personalizations."""
    if not config.mi_enabled():
        return
    pool = _collect_market_intel_pool()
    if not pool:
        return
    period_label = pool.get("period_label")
    for wl in metrics_store.list_active_mi_watchlists():
        company_id = wl.get("company_id")
        if not company_id:
            continue
        email = metrics_store.get_company_account_email(company_id)
        customer = CUSTOMERS.find_by_email(email) if email else None
        customer_id = (customer or {}).get("id")
        # 企业版-only: skip a watchlist whose account doesn't have the daily-report feature.
        if not customer_id:
            continue
        plan_code, _sub, _locked = metrics_store.effective_plan(customer_id)
        if not config.plan_has(plan_code, "market_intel"):
            continue
        company_name = (metrics_store.get_profile(company_id) or {}).get("company_name") or ""
        job_id = uuid.uuid4().hex[:12]
        goal = f"跨境市场情报日报：{period_label}"
        memory = SharedMemory(job_id, store_dir=MEMORY_DIR, goal=goal,
                              output_dir=os.path.join(OUTPUT_DIR, job_id))
        JOBS[job_id] = memory
        try:
            run_id = metrics_store.create_run(company_id, goal, kind=RUN_KIND_MARKET_INTEL)
        except Exception:
            run_id = None
        memory.set_company_id(company_id)
        memory.set_run_id(run_id)
        _run_market_intel_for_company(
            memory, pool, wl, company_name=company_name, period_label=period_label,
            customer_id=customer_id, company_id=company_id, run_id=run_id,
            account_id=customer_id)
        # Deliver the finished report on the customer's channels (best-effort).
        try:
            _deliver_market_intel(company_id, run_id, company_name, memory)
        except Exception as e:
            memory.log("ceo", f"日报送达跳过（{e}）。", type="info")


def _deliver_market_intel(company_id, run_id, company_name, memory):
    """Email / 企业微信 delivery of a finished 跨境市场情报日报, reusing delivery.deliver_report.
    Channels come from the customer's 送达设置 (profile 'mi_delivery_channels', default email);
    企业微信 is dropped if no group webhook is configured (it would silently fail otherwise)."""
    if not (company_id and run_id):
        return
    profile = metrics_store.get_profile(company_id) or {}
    branding = metrics_store.get_branding(company_id) or {}
    channels = list(profile.get("mi_delivery_channels") or ["email"])
    if "wechat" in channels and not branding.get("wechat_webhook"):
        channels = [c for c in channels if c != "wechat"]
    channels = channels or ["email"]
    email = metrics_store.get_company_account_email(company_id)
    snap = memory.snapshot()
    pdf_path = metrics_store.report_pdf_path(company_id, run_id)
    delivery.deliver_report(
        company_id=company_id, run_id=run_id, channels=channels,
        pdf_path=(pdf_path if os.path.isfile(pdf_path) else None),
        report_markdown=snap.get("final_report") or "",
        company_name=company_name or "本公司",
        recipient_email=email, job_id=memory.job_id)


def _run_crossborder(memory, kind, files_by_role, period_label=None,
                     company_id=None, run_id=None, account_id=None):
    """Background target for a 跨境财务 evidence-engine run (三流合一 / 退税 / 发票审核 /
    无票免税). These engines have NO LLM (every number is deterministic), so there is no
    cost_listener — the run folds into the report quota via RUN_KIND_CROSSBORDER at 0 cost."""
    try:
        crossborder_orchestrator.CrossBorderRunner(
            memory, kind, files_by_role, period_label=period_label,
            company_id=company_id, run_id=run_id, account_id=account_id).run()
    except Exception as e:
        if memory.snapshot().get("status") != "error":
            memory.set_error(f"{type(e).__name__}: {e}")


def _run_cash_position(memory, *, period_label=None, customer_id=None, company_id=None,
                       run_id=None, account_id=None):
    """Background target for a 现金位置/资金跑道 run — the cash-capstone sibling of _run_recon.
    The capstone CONSUMES the 跨境财务 hub READ-ONLY (it reads persisted 对账/退税 results, never
    re-reconciling). RUN_KIND_CASH_POSITION is a basic+pro subscription feature (NOT
    report-quota-metered), like market-intel; COGS still meters per account."""
    try:
        CashPositionOrchestrator(
            memory, period_label=period_label, token_manager=TOKENS,
            cost_listener=_make_biller(customer_id, run_kind=RUN_KIND_CASH_POSITION),
            company_id=company_id, run_id=run_id, account_id=account_id).run()
    except Exception as e:
        if memory.snapshot().get("status") != "error":
            memory.set_error(f"{type(e).__name__}: {e}")


def _deliver_cash_position(company_id, run_id, company_name, memory):
    """Email / 企业微信 delivery of a finished 现金位置/资金跑道 report, reusing delivery.deliver_report.
    Channels come from the cash settings' prefs (default email); 企业微信 is dropped if no group
    webhook is configured (it would silently fail otherwise). Mirrors _deliver_market_intel."""
    if not (company_id and run_id):
        return
    settings = metrics_store.get_cash_settings(company_id) or {}
    prefs = settings.get("prefs") or {}
    branding = metrics_store.get_branding(company_id) or {}
    channels = list(prefs.get("delivery_channels") or ["email"])
    if "wechat" in channels and not branding.get("wechat_webhook"):
        channels = [c for c in channels if c != "wechat"]
    channels = channels or ["email"]
    email = metrics_store.get_company_account_email(company_id)
    snap = memory.snapshot()
    pdf_path = metrics_store.report_pdf_path(company_id, run_id)
    delivery.deliver_report(
        company_id=company_id, run_id=run_id, channels=channels,
        pdf_path=(pdf_path if os.path.isfile(pdf_path) else None),
        report_markdown=snap.get("final_report") or "",
        company_name=company_name or "本公司",
        recipient_email=email, job_id=memory.job_id)


def _run_cash_position_cadence():
    """Scheduled system job: for every account opted into 现金位置 auto-delivery (an active
    cash_position_settings row) on a basic/pro plan with the cash_position feature, recompute the
    forward position from the hub READ-ONLY and deliver it. cadence ('weekly'|'daily') is
    per-account — a 'weekly' account fires only on Mondays. One headless run each, billed COGS."""
    if not config.cash_position_enabled():
        return
    # Weekday in Asia/Shanghai (the scheduler's tz) — a naive datetime.now() on a non-Shanghai
    # server would gate weekly delivery on the wrong day.
    from zoneinfo import ZoneInfo
    is_monday = datetime.now(ZoneInfo("Asia/Shanghai")).weekday() == 0
    for st in metrics_store.list_active_cash_settings():
        company_id = st.get("company_id")
        if not company_id:
            continue
        cadence = ((st.get("prefs") or {}).get("cadence") or "weekly").lower()
        if cadence == "weekly" and not is_monday:
            continue
        email = metrics_store.get_company_account_email(company_id)
        customer = CUSTOMERS.find_by_email(email) if email else None
        customer_id = (customer or {}).get("id")
        if not customer_id:
            continue
        plan_code, _sub, _locked = metrics_store.effective_plan(customer_id)
        if not config.plan_has(plan_code, "cash_position"):
            continue
        company_name = (metrics_store.get_profile(company_id) or {}).get("company_name") or ""
        job_id = uuid.uuid4().hex[:12]
        goal = "现金位置与资金跑道"
        memory = SharedMemory(job_id, store_dir=MEMORY_DIR, goal=goal,
                              output_dir=os.path.join(OUTPUT_DIR, job_id))
        JOBS[job_id] = memory
        try:
            run_id = metrics_store.create_run(company_id, goal, kind=RUN_KIND_CASH_POSITION)
        except Exception:
            run_id = None
        memory.set_company_id(company_id)
        memory.set_run_id(run_id)
        _run_cash_position(memory, customer_id=customer_id, company_id=company_id,
                           run_id=run_id, account_id=customer_id)
        try:
            _deliver_cash_position(company_id, run_id, company_name, memory)
        except Exception as e:
            memory.log("ceo", f"现金位置送达跳过（{e}）。", type="info")


# ---------------------------------------------------------------------------
# Scheduled runs ("定时任务") — the product shows up on its own cadence.
# A fire reuses the EXACT interactive billing/run path: the same plan gate
# (B8: subscribers quota-gated, free accounts balance-capped) and the same
# per-call cost metering as an interactive run.
# ---------------------------------------------------------------------------
def _budget_capped_biller(customer_id, budget_cny):
    """Bill each model call to the account (the normal path) AND, if the job set a
    per-task 预算上限, cut the run off with BudgetExceededError once THIS fire's own
    spend reaches that cap — without mutating the shared TokenManager state."""
    base = _make_biller(customer_id)
    try:
        cap = float(budget_cny) if budget_cny is not None else 0.0
    except (TypeError, ValueError):
        cap = 0.0
    if cap <= 0:
        return base  # no per-job cap → just the account-balance biller

    spent = {"cny": 0.0}

    def bill(model, input_tokens, output_tokens):
        if base:
            base(model, input_tokens, output_tokens)  # may raise (account empty)
        try:
            spent["cny"] += config.cost_cny(model, input_tokens, output_tokens)
        except Exception:
            pass
        if spent["cny"] >= cap:
            raise BudgetExceededError("job", "本次定时任务预算上限 ¥%.2f 已用尽。" % cap)

    return bill


def _scheduled_job_source_files(job, company_id):
    """The input file paths for one fire. 'fixed_files' → the pinned list (relative
    paths resolved against BASE_DIR); 'latest_upload' → every file in the account's
    most recent persisted upload batch (data/uploads/<company_id>/<batch>/)."""
    mode = job.get("source_mode") or SOURCE_LATEST_UPLOAD
    if mode == SOURCE_FIXED_FILES:
        out = []
        for p in (job.get("fixed_file_paths") or []):
            p = (p or "").strip()
            if not p:
                continue
            full = p if os.path.isabs(p) else os.path.join(BASE_DIR, p)
            if os.path.isfile(full):
                out.append(full)
        return out
    latest = metrics_store.latest_upload_dir(company_id)
    return metrics_store.list_files(latest) if latest else []


def _execute_scheduled_job(job, llm=None):
    """Run one 定时任务 through the SAME billing/run path as an interactive run,
    then deliver the finished report. Called by ReportScheduler on each cron fire
    in production, or directly by a test with an injected `llm` (so no real API
    call is made). `job` is a dict from metrics_store.

    Flow: resolve the account → PLAN GATE (B8: locked/quota/cap skips recorded
    with their own last_status, nothing delivered — Phase 10 A6 retired the old
    "余额不足" customer notice) → gather source files → open a run + build
    shared memory → run the team headlessly (the branded PDF is rendered inside
    the orchestrator's _finish_run) → deliver over the job's channels → stamp
    last_status. Returns a small dict for tests."""
    job_id = job.get("id")
    company_id = job.get("company_id")
    email = (job.get("account_email") or "").strip()
    company_name = (job.get("company_name") or "").strip() or "本公司"
    channels = job.get("delivery_channels") or []
    goal = (job.get("goal_template") or "").strip() or "生成上周经营周报"

    result = {"job_id": job_id, "ran": False, "status": None, "run_id": None}

    customer = CUSTOMERS.find_by_email(email) if email else None
    if not customer:
        metrics_store.mark_job_run(job_id, "skipped_no_account")
        result["status"] = "skipped_no_account"
        return result
    recipient_email = customer.get("email")

    # D3 PLAN-FEATURE GATE (redesign B5) — scheduled auto-delivery is 企业版
    # only. A still-active job whose account dropped the feature (pro→basic
    # downgrade, lapsed subscription) is skipped and RECORDED, never silent.
    # Resolved directly from the subscription — _plan_gate answers quota, not
    # which plan the account is on.
    plan_code, _sub, _locked = metrics_store.effective_plan(customer["id"])
    if not config.plan_has(plan_code, "scheduled_delivery"):
        metrics_store.mark_job_run(job_id, "skipped_plan_feature")
        result["status"] = "skipped_plan_feature"
        return result

    # B8 BILLING GATE — one decision: locked / free-balance / quota. A
    # subscriber with a spent demo balance RUNS (flat plan — the old blanket
    # balance gate skipped exactly those customers' Monday reports); a locked,
    # cap-spent or quota-exhausted plan skips with its own last_status
    # (recorded, never silent).
    #
    # Phase 10 A6 — the old no_balance branch DELIVERED "余额不足，本次周报未
    # 生成" to the customer's 企业微信/邮箱: machinery copy (customers have no
    # visible ¥ balance to top up). Post-B8/D3 the branch is unreachable —
    # free accounts (the only no_balance source) never pass the
    # scheduled_delivery feature gate above — but gate order has changed once
    # already, so the skip is kept distinct and auditable while the customer
    # notification is retired outright.
    plan_ok, _plan_msg, gate_code = _plan_gate(customer)
    if not plan_ok:
        status = ("skipped_no_balance" if gate_code == "no_balance"
                  else "skipped_plan_limit")
        metrics_store.mark_job_run(job_id, status)
        result["status"] = status
        return result

    # 跨境财务 auto-delivery: a job targeting an evidence engine (threeflow/rebate/invoice/
    # vatexempt) runs THAT engine on its role-keyed source files and delivers the read-only
    # report on the same rails. (AR 催收 is NOT a cross-border kind and never auto-sends.)
    engine_kind = (job.get("engine_kind") or "").strip()
    if crossborder_orchestrator.is_kind(engine_kind):
        files_by_role = {}
        for item in (job.get("fixed_file_paths") or []):
            if isinstance(item, dict) and item.get("role") and item.get("path"):
                files_by_role[item["role"]] = (item["path"], os.path.basename(item["path"]))
        headless_job_id = "sched-%s-%s" % (job_id, uuid.uuid4().hex[:8])
        memory = SharedMemory(headless_job_id, store_dir=MEMORY_DIR, goal=goal,
                              output_dir=os.path.join(OUTPUT_DIR, headless_job_id))
        try:
            run_id = metrics_store.create_run(company_id, goal, kind=RUN_KIND_CROSSBORDER)
        except Exception:
            run_id = None
        result["run_id"] = run_id
        try:
            crossborder_orchestrator.CrossBorderRunner(
                memory, engine_kind, files_by_role, period_label=None,
                company_id=company_id, run_id=run_id, account_id=customer["id"]).run()
        except Exception as e:
            if memory.snapshot().get("status") != "error":
                memory.set_error("%s: %s" % (type(e).__name__, e))
        result["ran"] = True
        status = RUN_SUCCEEDED
        if run_id:
            try:
                status = (metrics_store.get_run(run_id) or {}).get("status") or RUN_SUCCEEDED
            except Exception:
                status = RUN_FAILED
        try:
            report_md = memory.snapshot().get("final_report") or ""
            pdf_path = (metrics_store.report_pdf_path(company_id, run_id)
                        if (company_id and run_id) else None)
            if pdf_path and not os.path.isfile(pdf_path):
                pdf_path = None
            delivery.deliver_report(
                company_id=company_id, run_id=run_id, channels=channels,
                pdf_path=pdf_path, report_markdown=report_md,
                company_name=company_name, recipient_email=recipient_email,
                job_id=job_id)
        except Exception:
            pass
        metrics_store.mark_job_run(job_id, status)
        result["status"] = status
        return result

    # Gather this fire's input files (latest upload batch, or the pinned list).
    files = _scheduled_job_source_files(job, company_id)

    # Build shared memory headlessly — a synthetic job id keeps outputs/<id>/ tidy
    # and never collides with an interactive browser job.
    headless_job_id = "sched-%s-%s" % (job_id, uuid.uuid4().hex[:8])
    memory = SharedMemory(headless_job_id, store_dir=MEMORY_DIR, goal=goal,
                          output_dir=os.path.join(OUTPUT_DIR, headless_job_id))
    for path in files:
        try:
            # Persisted upload batches are encrypted at rest (Phase 8) — decrypt to a
            # private temp file just for the parse (a no-op passthrough when FERNET is
            # unset), then restore the real filename the temp copy can't carry.
            with crypto.materialize_plaintext(path) as plain:
                doc = parse_file(plain)
            doc["name"] = os.path.basename(path)
            memory.add_document(doc)
        except Exception:
            pass  # one unreadable file must not abort the whole scheduled run

    # Open a run row so this fire bills + persists identically to an interactive run.
    try:
        run_id = metrics_store.create_run(company_id, goal)
    except Exception:
        run_id = None
    result["run_id"] = run_id

    industry_key = _resolve_industry(job.get("industry_override"), company_id)
    biller = _budget_capped_biller(customer["id"], job.get("budget_cny"))

    try:
        Orchestrator(memory, llm=llm, token_manager=TOKENS, cost_listener=biller,
                     company_id=company_id, run_id=run_id,
                     industry_key=industry_key).run()
    except BudgetExceededError:
        pass  # orchestrator already finished the run row as stopped_budget
    except Exception as e:
        if memory.snapshot().get("status") != "error":
            memory.set_error("%s: %s" % (type(e).__name__, e))
    result["ran"] = True

    # The orchestrator recorded the authoritative status on the run row; read it back.
    status = RUN_SUCCEEDED
    if run_id:
        try:
            status = (metrics_store.get_run(run_id) or {}).get("status") or RUN_SUCCEEDED
        except Exception:
            status = RUN_FAILED

    # Deliver the finished report (best-effort; each channel logs its own row).
    try:
        report_md = memory.snapshot().get("final_report") or ""
        pdf_path = (metrics_store.report_pdf_path(company_id, run_id)
                    if (company_id and run_id) else None)
        if pdf_path and not os.path.isfile(pdf_path):
            pdf_path = None
        delivery.deliver_report(
            company_id=company_id, run_id=run_id, channels=channels,
            pdf_path=pdf_path, report_markdown=report_md,
            company_name=company_name, recipient_email=recipient_email,
            job_id=job_id)
    except Exception:
        pass

    metrics_store.mark_job_run(job_id, status)
    result["status"] = status
    return result


# The 定时任务 scheduler (APScheduler). Created at import, but only STARTED at boot
# (in __main__ via _start_scheduler) so importing app.py for tests never spins up a
# background thread. Routes that change jobs call SCHEDULER.reload() to re-sync.
SCHEDULER = ReportScheduler(_execute_scheduled_job)
# 跨境市场情报日报 — collect ONCE then fan out a per-customer report every morning at 08:00
# (Asia/Shanghai). Inert until MI_ENABLED (the job itself checks config.mi_enabled()).
SCHEDULER.add_system_job("market-intel-daily",
                         _run_market_intel_daily, config.mi_collection_cron())

# 现金位置/资金跑道 — recompute + deliver the forward cash position on each opted-in account's
# cadence (weekly→Mondays, daily→every day). The job itself applies per-account cadence + the
# cash_position feature gate; ON by default (reads the brain, no external backend).
SCHEDULER.add_system_job("cash-position-cadence",
                         _run_cash_position_cadence, config.cash_position_cron())


def _start_scheduler():
    """Start the background scheduler and load the active jobs (idempotent)."""
    try:
        SCHEDULER.start()
        n = len(SCHEDULER.job_ids())
        print(f"  [OK]  定时任务 scheduler started ({n} active job(s) loaded).")
    except Exception as e:
        print(f"  [!!]  Scheduler failed to start ({type(e).__name__}: {e}); "
              f"定时任务 will not fire until the server is restarted.")


# ---------------------------------------------------------------------------
# Poll a run
# ---------------------------------------------------------------------------
def _load_job_memory(job_id):
    """The job's SharedMemory (live or persisted), or None when it doesn't exist
    OR its on-disk snapshot is unreadable (corrupt JSON / IO error). Routes treat
    both the same way — a friendly 404 — instead of a 500 (redesign Phase 5 A5)."""
    live = JOBS.get(job_id)
    if live is not None:
        return live
    try:
        return SharedMemory.load(job_id, store_dir=MEMORY_DIR)
    except (ValueError, OSError):
        return None


# Redesign Phase 5 (A1) — the SERVER-side twin of run_feed.js's customer filter.
# Customers get the theater, never the machinery (plan §2 rules 1 + 8): the
# token_manager's lines, the orchestrator's context-block debug confirmations
# (which echo prompt content), and the raw budget/length warnings never leave
# the server for a non-admin session. What gets LOGGED is unchanged — tests and
# founder debugging keep the full feed; the filter lives at the route.
_MACHINERY_INFO_PREFIXES = (
    "Received COMPANY MEMORY",
    "Received KPI MAPPING",
    "Received INDUSTRY PACK",
    # Phase 8 — the metric-extraction bookkeeping family ("… reply hit the
    # output-token limit", "… LLM call failed on attempt N", "… stored N
    # metric(s)"). The history-import step makes long extraction replies (and
    # so these lines) routine; caught live by the Phase 8 machinery sweep.
    "metric extraction ",
)
_BUDGET_REACHED_PREFIX = "Token budget reached"
_FRIENDLY_BUDGET_LINE = "已达本次生成上限，本次报告到此为止。"


# Phase 10 (DoD sweep) — a failed run's raw error is machinery end to end
# ("LLMError: Claude API error … overloaded_error … request_id"): provider
# names and upstream plumbing must never reach a customer surface. Customers
# get one friendly, actionable line; the founder keeps the raw error.
_FRIENDLY_RUN_ERROR = "生成过程中遇到临时问题，本次未扣减额度 — 请稍后点击重试。"


def _customer_safe_activity(activity):
    """The activity feed with machinery entries removed (and the token-budget
    warning / raw error lines replaced by friendly Chinese lines a customer
    can understand)."""
    out = []
    for a in activity or []:
        if not isinstance(a, dict):
            continue
        if a.get("agent") == "token_manager":
            continue
        msg = str(a.get("message") or "")
        if a.get("type") == "info" and msg.startswith(_MACHINERY_INFO_PREFIXES):
            continue
        if msg.startswith("Output hit its length ceiling"):
            continue
        if msg.startswith(_BUDGET_REACHED_PREFIX):
            friendly = dict(a)
            friendly["agent"] = "system"
            friendly["message"] = _FRIENDLY_BUDGET_LINE
            out.append(friendly)
            continue
        if a.get("type") == "error":
            friendly = dict(a)
            friendly["agent"] = "system"
            friendly["message"] = _FRIENDLY_RUN_ERROR
            out.append(friendly)
            continue
        out.append(a)
    return out


def _job_owner_check(job_id):
    """Redesign Phase 4 ownership gate for the job capability URLs. When the
    job's snapshot is tied to a company brain (company_id set), the requester
    must be a logged-in session whose company OWNS the job — the snapshot holds
    the customer's uploaded raw text, so an unguessable URL alone is no longer
    enough once an owner exists. Jobs without a company_id (pre-login flows,
    plain demo jobs, files with no snapshot) keep the original open behavior.

    Returns (error_response, status_code) to refuse the request, or (None, None)
    to let it through."""
    memory = _load_job_memory(job_id)
    owner_company = memory.snapshot().get("company_id") if memory is not None else None
    if not owner_company:
        return None, None
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if company_id != owner_company:
        return jsonify({"error": "无权访问该任务。"}), 403
    return None, None


@app.route("/api/status/<job_id>")
def status(job_id):
    customer = _current_customer()
    memory = _load_job_memory(job_id)
    if memory is None:
        # Phase 5 (A4) — login comes BEFORE existence disclosure, mirroring the
        # /api/files gate: an anonymous probe gets the same 401 whether the job
        # id exists or not, so unguessable ids can't be confirmed from outside.
        if not customer:
            return jsonify({"error": "请先登录。"}), 401
        return jsonify({"error": "Unknown job id."}), 404
    snap = memory.snapshot()
    # Phase 4 — a job owned by a company is only pollable by that company.
    if snap.get("company_id"):
        refusal, code = _job_owner_check(job_id)
        if refusal is not None:
            return refusal, code
    # Phase 5 (A1) — non-admin sessions get the customer-filtered feed; what is
    # LOGGED is unchanged (founder/is_admin keeps the raw machinery lines).
    # Phase 10 — the snapshot's top-level error gets the same treatment: the
    # raw string names the provider and upstream error types.
    if not _is_admin(customer):
        snap["activity"] = _customer_safe_activity(snap.get("activity"))
        if snap.get("error"):
            snap["error"] = _FRIENDLY_RUN_ERROR
    return jsonify(snap)


@app.route("/api/files/<job_id>/<path:filename>")
def download_file(job_id, filename):
    """Serve a real file the team generated (deck, PDF, etc.) as a download.

    Safe by construction: job_id is restricted to hex/word chars and safe_join
    refuses any path-traversal in the filename. Files are encrypted at rest
    (Phase 8), so we decrypt into memory and stream that (a no-op passthrough when
    FERNET is unset); sent as an attachment so a downloaded .svg can't execute in
    our origin."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", job_id or ""):
        return jsonify({"error": "Bad job id."}), 400
    # Phase 4 — files of a company-owned job require that company's session.
    refusal, code = _job_owner_check(job_id)
    if refusal is not None:
        return refusal, code
    path = safe_join(os.path.join(OUTPUT_DIR, job_id), filename)
    if not path or not os.path.isfile(path):
        return jsonify({"error": "File not found."}), 404
    _cust = _current_customer()
    metrics_store.write_audit((_cust or {}).get("id"), AUDIT_DOWNLOAD, _client_ip(),
                              detail="file %s/%s" % (job_id, os.path.basename(path)))
    return send_file(io.BytesIO(crypto.read_plaintext(path)),
                     as_attachment=True, download_name=os.path.basename(path))


# ---------------------------------------------------------------------------
# Token Manager (the "CFO") — the founder cost console reads and configures
# these. All five are founder-gated server-side (Phase 8 A2 follow-up): the
# status read is raw platform COGS (¥ budget/used/remaining) and the POSTs
# MUTATE the shared platform spend cap — yet none of them had any auth; only
# the client's isAdmin() kept them out of the customer UI.
# ---------------------------------------------------------------------------










# ---------------------------------------------------------------------------
# UNIFIED API — the "get your own API key" storefront + OpenAI-compatible gateway
# ---------------------------------------------------------------------------
# A customer picks models in the store and gets ONE key. They then call any of
# those models through /v1/chat/completions (drop-in OpenAI-compatible), and we
# route to the real provider, charge their balance, and log usage — the three
# layers in customers.py (auth -> billing -> access control).




def _account_view(customer):
    """public_view enriched with a per-model `available` flag (live vs. waiting on a key)
    and the founder-mode flag (redesign B2): is_admin marks the account's email as
    being on the $ADMIN_EMAILS allow-list. UI gating only — every /admin* route
    keeps its own server-side authorization check.

    Phase 8 A2 — the machinery fields are founder-only in the PAYLOAD, not just
    unrendered: ¥ balance, gateway-key fragments, spend/request metering, the
    per-call usage log and per-model ¥ pricing never leave the server for a
    customer session (devtools is a customer-visible surface). The founder
    storefront keeps the full view."""
    view = CUSTOMERS.public_view(customer)
    for m in view["models"]:
        m["available"] = providers.model_available(m["id"])
    is_admin = (customer.get("email") or "").strip().lower() in _admin_emails()
    view["is_admin"] = is_admin
    if not is_admin:
        for field in ("balance", "spent", "requests", "usage",
                      "key_prefix", "key_last4"):
            view.pop(field, None)
        # Phase 10 A5 — the per-model rows are machinery end to end: besides
        # the per-MTok pricing, the raw model id / label / provider / tier /
        # context size must not ride along either. Inert today (customers keep
        # models == []), but one future set_models call away from a devtools
        # leak — so keep only the harmless display-kind fields.
        view["models"] = [
            {k: v for k, v in m.items()
             if k in ("kind", "kind_label", "approx", "available")}
            for m in view["models"]
        ]
    return view


def _current_customer():
    """The logged-in customer for this browser session, or None.

    Phase 8: besides the account id, the cookie carries a server-side session token
    ("sid"). If the account has a token on file and the cookie's sid doesn't match
    it, the session has been invalidated (password reset / "log out everywhere") —
    we treat the request as logged out. A NULL token (legacy rows) skips the check
    so the upgrade never force-logs-out an existing session."""
    customer = CUSTOMERS.get_by_id(session.get("customer_id"))
    if not customer:
        return None
    server_token = customer.get("session_token")
    if server_token and session.get("sid") != server_token:
        return None
    return customer












def _login_session(customer):
    """Establish a logged-in session for `customer` with session-fixation defense:
    clear any pre-login session contents, then stamp the account id AND its current
    server-side session token. Returns the customer dict (unchanged) for chaining."""
    token = CUSTOMERS.current_session_token(customer["id"])
    session.clear()                       # rotate: discard anything from before login
    session["customer_id"] = customer["id"]
    if token:
        session["sid"] = token
    session.permanent = False
    return customer


def _admin_emails():
    """The founder allow-list from $ADMIN_EMAILS (comma/space/semicolon separated),
    lower-cased. Read fresh each call so .env edits apply without a restart. Empty
    when unset — which means NOBODY is an admin (the dashboard stays locked)."""
    raw = os.environ.get("ADMIN_EMAILS", "") or ""
    return {e.strip().lower() for e in re.split(r"[,;\s]+", raw) if e.strip()}


def _is_admin(customer):
    """True only for a logged-in account whose email is in $ADMIN_EMAILS.

    LOCAL_MODE (the desktop daemon) is the single chokepoint that locks ALL founder
    machinery on the customer's machine: every founder route already inlines
    `if not _is_admin(...): return 403`, so forcing False here keeps the model
    catalog / ¥ pricing / token manager / fusion / model picker behind a 403 with
    no per-route edits — the device is "just another non-admin caller"."""
    if LOCAL_MODE:
        return False
    if not customer:
        return False
    email = (customer.get("email") or "").strip().lower()
    return bool(email) and email in _admin_emails()


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _valid_email(email):
    return bool(_EMAIL_RE.match((email or "").strip()))


# Lenient phone match (provider-abstracted): an optional + and 6–15 digits, after
# stripping spaces/dashes. China mobiles are 11 digits, but staying permissive keeps
# the SMS provider swappable without re-validating here.
_PHONE_RE = re.compile(r"^\+?\d{6,15}$")


def _normalize_phone(phone):
    """Trim a phone to digits (+ a leading +), or '' if it doesn't look like one."""
    raw = re.sub(r"[\s\-()]", "", (phone or "").strip())
    return raw if _PHONE_RE.match(raw) else ""


def _generate_sms_code():
    """A fresh 6-digit numeric verification code (cryptographically random)."""
    return "%06d" % secrets.randbelow(1_000_000)


def _send_phone_code(phone, purpose):
    """Issue + dispatch one SMS code for `phone`/`purpose`. Returns (ok, error_cn).

    Stores ONLY the hashed code (issue_phone_code), enforces the per-phone hourly
    send cap, then hands the plaintext to the configured SmsProvider. The plaintext
    code is never logged or returned."""
    code = _generate_sms_code()
    issued = metrics_store.issue_phone_code(
        phone, purpose, code,
        ttl_secs=config.SMS_CODE_TTL_SECS,
        max_per_hour=config.SMS_MAX_SENDS_PER_HOUR,
    )
    if not issued.get("ok"):
        return False, issued.get("reason") or "发送过于频繁，请稍后再试"
    ok, _err = sms.get_provider().send(phone, code)
    if not ok:
        return False, "验证码发送失败，请稍后再试"
    return True, None


def _client_ip():
    """Best-effort client IP for the audit log. Honors the first X-Forwarded-For hop
    (the app runs behind nginx), else the socket peer. Trimmed to the column width;
    never raises."""
    fwd = request.headers.get("X-Forwarded-For", "")
    ip = fwd.split(",")[0].strip() if fwd else (request.remote_addr or "")
    return ip[:64]




# ---------------------------------------------------------------------------
# PAYMENTS (Phase 9) — real Alipay / WeChat Pay replace the demo top-up.
#
# The money path: POST /api/pay/create opens an order (status=created) + the
# provider-side trade and hands back a pay_url / QR. The PROVIDER later calls
# /pay/notify/<provider>; the handler verifies the signature FIRST, then runs the
# idempotent created→paid transition (metrics_store.mark_order_paid — one
# transaction that also credits the wallet or activates the subscription). A
# replayed notify is a successful no-op; a tampered one changes nothing. Amounts
# are only ever read from the VERIFIED payload, compared against the stored order.
# ---------------------------------------------------------------------------




























# 统一社会信用代码 is 18 chars, legacy 税号 15/20 — accept 6–25 alphanumerics.




# ---------------------------------------------------------------------------
# Phase 11 — paired-device management (the desktop "Tangent Agent" daemon).
# The web app mints a one-time pairing code; the daemon redeems it for a per-device
# token. Three routes are session-gated; /exchange is intentionally unauthenticated
# (possession of the one-time code IS the proof — the daemon holds no token yet).
# ---------------------------------------------------------------------------








# ---------------------------------------------------------------------------
# Phase 11 — device run telemetry. A paired desktop daemon reports a run SUMMARY
# (no file bytes) so local + cloud runs share ONE runs table / ONE 历史 list, badged
# origin='device'. A device run NEVER consumes a ¥29 credit, never counts against the
# plan quota, and never renders a cloud PDF (report_path stays NULL) — the existing
# kind=='report' guards already exclude kind='device_run'. cost_yuan is a SUMMARY of
# the user's OWN already-metered /v1 spend: it is NOT routed through the breaker/wallet.
# ---------------------------------------------------------------------------








# ---------------------------------------------------------------------------
# ACCOUNTS — website login (email + password). Separate from the gateway key:
# this signs a human into the dashboard; the tng-sk-… key authenticates machine
# calls to /v1/chat/completions. Passwords are only ever stored as a salted hash.
#
# Phase 8 (China launch): sign-up and password reset are gated by an SMS code —
# /api/send-code issues a 6-digit code (stored only as a hash, 5-min expiry, max 3
# sends/phone/hour), and signup/reset verify it (max 5 attempts, then the code is
# burned). The auth endpoints are rate-limited 5/min/IP.
# ---------------------------------------------------------------------------
@app.route("/api/send-code", methods=["POST"])
@limiter.limit(config.auth_rate_limit)
def send_code():
    """Send an SMS verification code for sign-up or password reset.

    Body: {"phone": "...", "purpose": "signup"|"reset"}. For a reset you may send
    {"email": "..."} instead and we route the code to the phone on that account.
    Always answers 200 {"ok": true} on success; we never reveal whether a phone or
    email is registered. The per-phone hourly cap returns 429 with a Chinese
    message."""
    data = request.get_json(silent=True) or {}
    purpose = (data.get("purpose") or CODE_SIGNUP).strip().lower()
    if purpose not in (CODE_SIGNUP, CODE_RESET):
        return jsonify({"error": "Unknown code purpose."}), 400

    phone = _normalize_phone(data.get("phone"))
    # Reset by verified email: look up the account's phone to text the code to.
    if not phone and purpose == CODE_RESET:
        acc = CUSTOMERS.find_by_email((data.get("email") or "").strip())
        phone = _normalize_phone((acc or {}).get("phone"))
        if not phone:
            # Don't disclose whether the email/phone exists — pretend success.
            return jsonify({"ok": True})
    if not phone:
        return jsonify({"error": "请输入有效的手机号"}), 400

    ok, err = _send_phone_code(phone, purpose)
    if not ok:
        # The hourly per-phone cap is a throttle → 429 (explicit body, so the
        # global 429 handler's generic copy is not used here).
        return jsonify({"error": err}), 429
    return jsonify({"ok": True})


@app.route("/api/signup", methods=["POST"])
@limiter.limit(config.auth_rate_limit)
def signup():
    """Create a full account (name + email + password + SMS-verified phone, company
    optional), log them in, and return the key ONCE.

    Model selection is deliberately NOT part of sign-up — a new account starts
    with no models and the customer picks them afterwards on their dashboard
    (POST /api/account/models). The key is minted now and unlocks whatever models
    they later choose."""
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    email = (data.get("email") or "").strip()
    password = data.get("password") or ""
    company = (data.get("company") or "").strip()
    phone = _normalize_phone(data.get("phone"))
    code = (data.get("code") or "").strip()
    if not name:
        return jsonify({"error": "Please enter your name."}), 400
    if not _valid_email(email):
        return jsonify({"error": "Please enter a valid email address."}), 400
    if len(password) < 8:
        return jsonify({"error": "Password must be at least 8 characters."}), 400

    # Phone + SMS code are required by default (the China norm). PHONE_VERIFICATION=0
    # turns this off for environments that genuinely don't need it.
    if config.phone_verification_required():
        if not phone:
            return jsonify({"error": "请输入有效的手机号"}), 400
        verdict = metrics_store.verify_phone_code(
            phone, CODE_SIGNUP, code, config.SMS_MAX_VERIFY_ATTEMPTS)
        if not verdict.get("ok"):
            return jsonify({"error": verdict.get("reason") or "验证码错误"}), 400
    try:
        # Accounts start with no models; the dashboard's picker adds them.
        out = CUSTOMERS.create_customer([], name=name, email=email,
                                        password=password, company=company,
                                        phone=phone or None)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    customer = CUSTOMERS.get_by_id(out["customer"]["id"])
    _login_session(customer)                  # log them straight in (rotated session)
    # Phase 10 — the welcome email (3-step quickstart). Deduped + best-effort
    # inside lifecycle; the extra guard keeps signup alive through ANY hiccup.
    try:
        lifecycle.send_welcome_email(customer["id"], customer.get("email"),
                                     customer.get("name"))
    except Exception:
        pass
    return jsonify({"api_key": out["api_key"], "customer": _account_view(customer)})


@app.route("/api/login", methods=["POST"])
@limiter.limit(config.auth_rate_limit)
def login():
    """Sign a customer into the dashboard with their email + password."""
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip()
    password = data.get("password") or ""
    customer = CUSTOMERS.verify_login(email, password)
    if not customer:
        return jsonify({"error": "Email or password is incorrect."}), 401
    _login_session(customer)
    metrics_store.write_audit(customer["id"], AUDIT_LOGIN, _client_ip())
    return jsonify({"customer": _account_view(customer)})


@app.route("/api/logout", methods=["POST"])
def logout():
    """Sign the current customer out of THIS browser (clears the session cookie)."""
    session.clear()
    return jsonify({"ok": True})


@app.route("/api/logout-all", methods=["POST"])
def logout_all():
    """"Log out everywhere" — rotate the account's server-side session token so every
    other signed cookie (other browsers/devices) is invalidated on its next request,
    then clear THIS session too. Must be logged in."""
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "Please log in first."}), 401
    CUSTOMERS.rotate_session_token(customer["id"])
    session.clear()
    return jsonify({"ok": True})


@app.route("/api/reset-password", methods=["POST"])
@limiter.limit(config.auth_rate_limit)
def reset_password():
    """Reset a password using an SMS code (the same code flow as sign-up).

    Body: {"phone"|"email": "...", "code": "...", "new_password": "..."}. The code
    must have been requested with purpose="reset". On success the password is
    re-hashed (bcrypt) and the account's session token is rotated, so every existing
    session is logged out. Returns a generic message either way — we never reveal
    whether an account exists for the given phone/email."""
    data = request.get_json(silent=True) or {}
    code = (data.get("code") or "").strip()
    new_password = data.get("new_password") or data.get("password") or ""
    if len(new_password) < 8:
        return jsonify({"error": "Password must be at least 8 characters."}), 400

    # Resolve which account + which phone the code was sent to.
    phone = _normalize_phone(data.get("phone"))
    if phone:
        account = CUSTOMERS.find_by_phone(phone)
    else:
        account = CUSTOMERS.find_by_email((data.get("email") or "").strip())
        phone = _normalize_phone((account or {}).get("phone"))
    if not phone:
        return jsonify({"error": "请输入有效的手机号"}), 400

    verdict = metrics_store.verify_phone_code(
        phone, CODE_RESET, code, config.SMS_MAX_VERIFY_ATTEMPTS)
    if not verdict.get("ok"):
        return jsonify({"error": verdict.get("reason") or "验证码错误"}), 400

    # Code was valid. If no account is attached to it, stop here (don't disclose).
    if not account:
        return jsonify({"error": "无法重置该账户，请确认信息后重试"}), 404

    CUSTOMERS.set_password(account["id"], new_password)
    CUSTOMERS.rotate_session_token(account["id"])   # invalidate all existing sessions
    metrics_store.write_audit(account["id"], AUDIT_PASSWORD_CHANGE, _client_ip(),
                              detail="password reset via SMS code")
    return jsonify({"ok": True})


@app.route("/api/me")
def me():
    """The logged-in account for this browser session, or {"customer": null}."""
    config.load_env()  # so `available` reflects keys you may have just added
    customer = _current_customer()
    if not customer:
        return jsonify({"customer": None})
    return jsonify({"customer": _account_view(customer)})


# ---------------------------------------------------------------------------
# COMPANY BRAIN (企业大脑) — the persistent profile / KPI map / glossary / prefs
# ---------------------------------------------------------------------------
# Every section is keyed on the logged-in account's company row (SQLite), which is
# get-or-created from the account email. The JSON account store stays the source of
# truth for auth + billing; the brain just hangs long-term memory off the email.
def _brain_company():
    """The logged-in customer and their persistent company-brain id, or (None, None)
    when not logged in. Best-effort get-or-create of the company row (keyed on email)."""
    customer = _current_customer()
    if not customer:
        return None, None
    try:
        company_id = metrics_store.get_or_create_company(
            customer.get("email"),
            company_name=customer.get("company") or customer.get("name"),
        )
    except Exception:
        company_id = None
    return customer, company_id


def _clean_kpi_mappings(raw):
    """Sanitize the KPI-mapping rows the page sends into a tidy list of
    {kpi_name_cn, aliases, unit} dicts, dropping rows with no name and no aliases."""
    if not isinstance(raw, list):
        return []
    out = []
    for m in raw:
        if not isinstance(m, dict):
            continue
        name = (m.get("kpi_name_cn") or m.get("kpi_name") or "").strip()
        aliases = (m.get("aliases") or "").strip()
        unit = (m.get("unit") or "").strip()
        if not name and not aliases:
            continue
        out.append({"kpi_name_cn": name, "aliases": aliases, "unit": unit})
    return out


# How many KPI trend tiles the 企业大脑 page shows, and how many sparkline
# points each carries (redesign B6 — "last 12 points").
BRAIN_KPI_TILE_CAP = 8
BRAIN_KPI_SERIES_POINTS = 12


@app.route("/api/company-brain/summary")
def brain_summary():
    """企业大脑 hero stats + KPI trend tiles (redesign B6, plan §3.7) — the
    page that makes Moat 1 visible. Read-only composition over metrics_store
    (counts + ONE series GROUP BY) and trends.py (deterministic deltas /
    streaks / series); zero LLM calls, so it's always fast and free.

    KPI tile selection is data-driven: company-total series (dimension IS
    NULL) ranked by distinct-period coverage then recency, capped at 8; if no
    NULL-dimension totals exist (some analyses only break out dimensions),
    per-dimension series fill in the same way. An empty brain answers clean
    zeros + [] — the page renders its 等待第一份报告 state from that."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        # get_or_create_company THREW (the brain DB is down) — a 200 of zeros
        # here is indistinguishable from a brand-new account, so the page would
        # show 等待第一份报告 to a company with months of data. 503 like the
        # sibling brain routes (Phase 7 A3).
        return jsonify({"error": "企业大脑暂时无法加载，请稍后重试。"}), 503

    out = metrics_store.brain_stats(company_id)
    out["kpis"] = []

    index = metrics_store.metric_series_index(company_id)
    totals = [e for e in index if e["dimension"] is None]
    pool = sorted(totals or index, key=lambda e: (-e["periods"], -e["last_id"]))
    chosen = pool[:BRAIN_KPI_TILE_CAP]

    briefs = metrics_store.metric_briefs([e["last_id"] for e in chosen])
    for e in chosen:
        brief = briefs.get(e["last_id"], {})
        deltas = trends.compute_deltas(company_id, e["metric_name"], e["dimension"])
        streak = trends.detect_streaks(company_id, e["metric_name"], e["dimension"])
        series = trends.metric_series(company_id, e["metric_name"], e["dimension"],
                                      last_n=BRAIN_KPI_SERIES_POINTS)
        name = (brief.get("metric_name_cn") or "").strip() or e["metric_name"]
        if e["dimension"]:  # per-dimension fallback tiles carry the dimension
            name = f"{name}（{e['dimension'].split('=', 1)[-1]}）"
        out["kpis"].append({
            "name": name,
            "latest": deltas["latest"],
            "unit": (brief.get("unit") or "").strip(),
            "delta_pct": deltas["wow_pct"],   # 环比 vs previous period
            "streak": streak,                 # {"direction","length"} | null
            "series": series,                 # [{label, value}] — sparkline
        })
    return jsonify(out)


@app.route("/api/company-brain/profile", methods=["GET", "POST"])
def brain_profile():
    """a. 公司档案 + b. 指标定义 (KPI mapping) — both live in profile_json."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "公司档案暂不可用。"}), 503
    if request.method == "GET":
        return jsonify({"profile": metrics_store.get_profile(company_id)})
    data = request.get_json(silent=True) or {}
    profile = metrics_store.get_profile(company_id)  # preserve any unknown keys
    if "company_name" in data:
        profile["company_name"] = (data.get("company_name") or "").strip()
    if "industry" in data:
        profile["industry"] = (data.get("industry") or "").strip()
    if "business_desc" in data:
        profile["business_desc"] = (data.get("business_desc") or "").strip()
    if "fiscal_week_start" in data:
        fw = (data.get("fiscal_week_start") or "Mon").strip()
        profile["fiscal_week_start"] = fw if fw in ("Mon", "Sun") else "Mon"
    if "kpi_mappings" in data:
        profile["kpi_mappings"] = _clean_kpi_mappings(data.get("kpi_mappings"))
    saved = metrics_store.save_profile(company_id, profile)
    return jsonify({"profile": saved, "ok": True})


@app.route("/api/cross-border/settings", methods=["GET", "POST"])
def cross_border_settings():
    """The 跨境财务 hub's durable seller identity — the selected 贸易方式 (trade mode)
    + platforms + 收款工具 — which gates the mode-specific sub-tabs. Customer-safe and
    stored in profile_json["cross_border"] (no machinery, no schema change). Mirrors
    brain_profile: login-gated, ownership via _brain_company, round-trips unknown keys."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "跨境财务设置暂不可用。"}), 503
    if request.method == "GET":
        return jsonify({"settings": metrics_store.get_cross_border_settings(company_id)})
    data = request.get_json(silent=True) or {}
    plats = data.get("platforms")
    tools = data.get("payment_tools")
    saved = metrics_store.save_cross_border_settings(
        company_id,
        mode=data.get("mode"),
        platforms=plats if isinstance(plats, list) else None,
        payment_tools=tools if isinstance(tools, list) else None,
    )
    return jsonify({"settings": saved, "ok": True})


@app.route("/api/company-brain/glossary", methods=["GET", "POST"])
def brain_glossary():
    """c. 术语表 — list (GET) or add/update one term (POST)."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "术语表暂不可用。"}), 503
    if request.method == "GET":
        return jsonify({"glossary": metrics_store.list_glossary(company_id)})
    data = request.get_json(silent=True) or {}
    term = (data.get("term") or "").strip()
    if not term:
        return jsonify({"error": "请填写术语。"}), 400
    metrics_store.add_glossary_term(company_id, term, data.get("definition") or "")
    return jsonify({"glossary": metrics_store.list_glossary(company_id), "ok": True})


@app.route("/api/company-brain/glossary/update", methods=["POST"])
def brain_glossary_update():
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    data = request.get_json(silent=True) or {}
    metrics_store.update_glossary_term(
        company_id, data.get("id"),
        term=data.get("term"), definition=data.get("definition"))
    return jsonify({"glossary": metrics_store.list_glossary(company_id), "ok": True})


@app.route("/api/company-brain/glossary/delete", methods=["POST"])
def brain_glossary_delete():
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    data = request.get_json(silent=True) or {}
    metrics_store.delete_glossary_term(company_id, data.get("id"))
    return jsonify({"glossary": metrics_store.list_glossary(company_id), "ok": True})


@app.route("/api/company-brain/preferences", methods=["GET", "POST"])
def brain_preferences():
    """d. 报告偏好 — list (GET) or add one standing instruction (POST)."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "报告偏好暂不可用。"}), 503
    if request.method == "GET":
        return jsonify({"preferences": metrics_store.list_report_preferences(company_id)})
    data = request.get_json(silent=True) or {}
    instruction = (data.get("instruction") or "").strip()
    if not instruction:
        return jsonify({"error": "请填写偏好说明。"}), 400
    metrics_store.add_report_preference(company_id, instruction)
    return jsonify({"preferences": metrics_store.list_report_preferences(company_id), "ok": True})


@app.route("/api/company-brain/preferences/toggle", methods=["POST"])
def brain_preferences_toggle():
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    data = request.get_json(silent=True) or {}
    metrics_store.set_report_preference_active(
        company_id, data.get("id"), bool(data.get("active")))
    return jsonify({"preferences": metrics_store.list_report_preferences(company_id), "ok": True})


@app.route("/api/company-brain/preferences/delete", methods=["POST"])
def brain_preferences_delete():
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    data = request.get_json(silent=True) or {}
    metrics_store.delete_report_preference(company_id, data.get("id"))
    return jsonify({"preferences": metrics_store.list_report_preferences(company_id), "ok": True})


@app.route("/api/glossary/confirm", methods=["POST"])
def glossary_confirm():
    """The UNKNOWN_TERMS confirm form on the result page. Body: {answers: {term: def}}.
    Writes each answered term to the company glossary so EVERY future run knows it
    (load_memory_context already injects the glossary). Derives the company from the
    session — never trusts a job_id — so one account can't write another's brain."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "术语表暂不可用。"}), 503
    data = request.get_json(silent=True) or {}
    answers = data.get("answers")
    if not isinstance(answers, dict):
        return jsonify({"error": "格式错误。"}), 400
    written = metrics_store.add_glossary_terms(company_id, answers)
    return jsonify({"written": written, "ok": True})


# ---------------------------------------------------------------------------
# BRANDING (品牌) — logo + brand colour + 企业微信 webhook, all in profile_json.
# The webhook URL is config the user pastes here; it is stored in the brain but
# NEVER written to logs or the deliveries table (see delivery.py).
# ---------------------------------------------------------------------------
_LOGO_EXTS = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
_MAX_LOGO_BYTES = 1024 * 1024  # 1 MB, per the spec


def _branding_view(company_id):
    b = metrics_store.get_branding(company_id)
    return {
        "brand_color": b.get("brand_color") or metrics_store.DEFAULT_BRAND_COLOR,
        "wechat_webhook": b.get("wechat_webhook") or "",
        "has_logo": bool(b.get("logo_path")),
    }


def _save_company_logo(company_id, ext, data):
    """Persist an uploaded logo under data/branding/<company_id>/ and return the
    PROJECT_ROOT-relative path stored in the profile (resolved at PDF-render time).
    One canonical filename per company, so a re-upload replaces the previous logo."""
    dir_ = os.path.join(metrics_store.DATA_DIR, "branding", str(company_id))
    os.makedirs(dir_, exist_ok=True)
    for e in _LOGO_EXTS:  # drop any prior logo with a different extension
        if e != ext:
            old = os.path.join(dir_, "logo%s" % e)
            if os.path.isfile(old):
                try:
                    os.remove(old)
                except OSError:
                    pass
    abs_path = os.path.join(dir_, "logo%s" % ext)
    with open(abs_path, "wb") as fh:
        fh.write(data)
    return os.path.relpath(abs_path, metrics_store.PROJECT_ROOT)


def _valid_wechat_webhook(url):
    """True only for a genuine 企业微信群机器人 endpoint (E3). The check itself
    lives in delivery.valid_wechat_webhook so the senders re-validate the SAME
    rule at send time (Phase 7 A5) — this is the save-time entrance."""
    return delivery.valid_wechat_webhook(url)


@app.route("/api/company-brain/branding", methods=["GET", "POST"])
def brain_branding():
    """GET the current branding, or POST (multipart) a logo file + brand_color +
    wechat_webhook. Logo: PNG/JPG, ≤ 1 MB. brand_color: #RRGGBB."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "公司大脑暂不可用。"}), 503
    if request.method == "GET":
        return jsonify({"branding": _branding_view(company_id)})

    updates = {}
    color = (request.form.get("brand_color") or "").strip()
    if color:
        if not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
            return jsonify({"error": "品牌色需为 #RRGGBB 十六进制格式。"}), 400
        updates["brand_color"] = color
    if "wechat_webhook" in request.form:
        webhook = (request.form.get("wechat_webhook") or "").strip()
        # Only the real 企业微信 robot endpoint is accepted ("" clears it). The
        # delivery-test button POSTs to whatever is stored, so an arbitrary URL
        # here was a server-side request forgery surface (Phase 6 E3).
        if webhook and not _valid_wechat_webhook(webhook):
            return jsonify({"error": "仅支持企业微信群机器人地址"
                                     "（https://qyapi.weixin.qq.com/…）。"}), 400
        updates["wechat_webhook"] = webhook

    f = request.files.get("logo")
    if f and f.filename:
        ext = os.path.splitext(f.filename)[1].lower()
        if ext not in _LOGO_EXTS:
            return jsonify({"error": "Logo 仅支持 PNG 或 JPG 格式。"}), 400
        data = f.read()
        if len(data) > _MAX_LOGO_BYTES:
            return jsonify({"error": "Logo 文件不能超过 1MB。"}), 400
        updates["logo_path"] = _save_company_logo(company_id, ext, data)

    if updates:
        metrics_store.merge_profile(company_id, updates)
    return jsonify({"branding": _branding_view(company_id), "ok": True})


@app.route("/api/company-brain/logo")
def brain_logo():
    """Serve the current account's logo (for the brain-page preview). Ownership is
    the session's company — never a path/id param — so no account can read another's."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    rel = (metrics_store.get_branding(company_id).get("logo_path") or "").strip()
    if not rel:
        return jsonify({"error": "未设置 Logo。"}), 404
    abs_path = rel if os.path.isabs(rel) else os.path.join(metrics_store.PROJECT_ROOT, rel)
    if not os.path.isfile(abs_path):
        return jsonify({"error": "Logo 文件不存在。"}), 404
    return send_from_directory(os.path.dirname(abs_path), os.path.basename(abs_path))


# ---------------------------------------------------------------------------
# SCHEDULED JOBS (定时任务) — CRUD; every mutation re-syncs the live scheduler.
# ---------------------------------------------------------------------------
_ALLOWED_CHANNELS = ("email", "wechat", "service_account")


def _valid_cron(expr):
    """True if `expr` is a parseable 5-field cron string."""
    expr = (expr or "").strip()
    if not expr:
        return False
    try:
        from apscheduler.triggers.cron import CronTrigger
        CronTrigger.from_crontab(expr)
        return True
    except Exception:
        return False


def _clean_channels(raw):
    """A de-duplicated list of known delivery channels from whatever the UI sent."""
    if not isinstance(raw, list):
        return []
    out = []
    for c in raw:
        c = (c or "").strip().lower()
        if c in _ALLOWED_CHANNELS and c not in out:
            out.append(c)
    return out


# The scheduler runs Asia/Shanghai (agent_team.scheduler.DEFAULT_TIMEZONE) — the
# wall clock the customer typed their 每周一 08:00 in.
_SCHEDULE_TZ = "Asia/Shanghai"


def _job_next_run_at(job):
    """The job's next fire time as an ISO string (Asia/Shanghai), or None for an
    inactive job / malformed cron. Computed STATELESSLY from the cron expression —
    never from live APScheduler state: in production the web process runs with
    RUN_SCHEDULER=0 (a dedicated scheduler container owns the cron loop), so the
    web process has no live Job to ask (redesign B5)."""
    if not job.get("active"):
        return None
    try:
        from apscheduler.triggers.cron import CronTrigger
        trigger = CronTrigger.from_crontab((job.get("cron_expr") or "").strip(),
                                           timezone=_SCHEDULE_TZ)
        nxt = trigger.get_next_fire_time(None, datetime.now(timezone.utc))
        return nxt.isoformat() if nxt else None
    except Exception:
        return None


def _jobs_payload(company_id, customer=None):
    """The account's jobs, each enriched with next_run_at (every jobs response
    carries it so the UI can re-render from any CRUD reply). budget_cny is the
    per-run internal cost cap — machinery, so it ships to founder sessions
    only (the customer UI already hid it; the API leaked it, Phase 6 E2)."""
    jobs = metrics_store.list_scheduled_jobs(company_id)
    admin = _is_admin(customer)
    for j in jobs:
        j["next_run_at"] = _job_next_run_at(j)
        if not admin:
            j.pop("budget_cny", None)
    return jobs


def _scheduling_plan_gate(customer):
    """D3 (redesign B5) — scheduled auto-delivery is 企业版 (pro) only. Returns
    (allowed, refusal_response): the refusal is a structured, friendly 402 the
    schedule page and the wizard both render as the upgrade explainer."""
    plan_code, _sub, _locked = metrics_store.effective_plan(customer["id"])
    if config.plan_has(plan_code, "scheduled_delivery"):
        return True, None
    pro = config.plan("pro")
    return False, (jsonify({
        "error": ("定时自动送达是%s专属功能。升级后，每周一早上 8 点经营报告自动"
                  "生成并送达企业微信和邮箱 — 你什么都不用做。" % pro["label"]),
        "code": "upgrade_required",
        "feature": "scheduled_delivery",
        "required_plan": pro["code"],
        "required_plan_label": pro["label"],
    }), 402)


def _cleanup_sched_pinned_files(job):
    """GC the per-schedule pinned-file dir we created for a 跨境财务 定时任务 (under
    UPLOAD_DIR/cbsched/<uuid>/). ONLY removes dirs WE created for that job — it never
    touches user-pinned report files (those live elsewhere). Best-effort + path-guarded."""
    import shutil
    base = os.path.abspath(os.path.join(UPLOAD_DIR, "cbsched"))
    dirs = set()
    for item in (job.get("fixed_file_paths") or []):
        path = item.get("path") if isinstance(item, dict) else None
        if not path:
            continue
        ap = os.path.abspath(path)
        if ap.startswith(base + os.sep):
            dirs.add(os.path.dirname(ap))
    for d in dirs:
        if os.path.abspath(d).startswith(base + os.sep) and os.path.isdir(d):
            try:
                shutil.rmtree(d)
            except OSError:
                pass


@app.route("/api/scheduled-jobs", methods=["GET", "POST"])
def scheduled_jobs():
    """List (GET) or create (POST) the logged-in account's 定时任务. Creation is
    plan-gated per D3 — only plans with the scheduled_delivery feature."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "公司大脑暂不可用。"}), 503
    if request.method == "GET":
        return jsonify({"jobs": _jobs_payload(company_id, customer)})

    allowed, refusal = _scheduling_plan_gate(customer)
    if not allowed:
        return refusal

    data = request.get_json(silent=True) or {}
    name_cn = (data.get("name_cn") or "").strip()
    cron_expr = (data.get("cron_expr") or "").strip()
    if not name_cn:
        return jsonify({"error": "请填写任务名称。"}), 400
    if not _valid_cron(cron_expr):
        return jsonify({"error": "频率无效（cron 表达式无法解析）。"}), 400
    source_mode = data.get("source_mode") or SOURCE_LATEST_UPLOAD
    # budget_cny is the internal per-run cost cap — machinery. It has been
    # read-redacted for customers since Phase 6 (E2); the WRITE is founder-only
    # too, or any logged-in account could set its own cap (Phase 7 A5).
    # engine_kind targets a 跨境财务 evidence engine (else "" = the report team). Only
    # the report-style kinds auto-deliver; an unknown kind is dropped to the default.
    engine_kind = (data.get("engine_kind") or "").strip()
    if engine_kind and not crossborder_orchestrator.is_kind(engine_kind):
        engine_kind = ""
    job_id = metrics_store.create_scheduled_job(
        company_id, name_cn, cron_expr,
        goal_template=(data.get("goal_template") or "").strip(),
        source_mode=source_mode,
        industry_override=data.get("industry_override"),
        fixed_file_paths=data.get("fixed_file_paths") or [],
        delivery_channels=_clean_channels(data.get("delivery_channels")),
        budget_cny=(data.get("budget_cny") if _is_admin(customer) else None),
        active=bool(data.get("active", True)),
        engine_kind=engine_kind,
    )
    SCHEDULER.reload()
    return jsonify({"jobs": _jobs_payload(company_id, customer),
                    "job_id": job_id, "ok": True})


@app.route("/api/scheduled-jobs/update", methods=["POST"])
def scheduled_jobs_update():
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "公司大脑暂不可用。"}), 503
    data = request.get_json(silent=True) or {}
    fields = {k: data[k] for k in (
        "name_cn", "cron_expr", "industry_override", "goal_template",
        "source_mode", "fixed_file_paths", "delivery_channels",
        "budget_cny", "active", "engine_kind") if k in data}
    if "engine_kind" in fields:
        ek = (fields["engine_kind"] or "").strip()
        fields["engine_kind"] = ek if crossborder_orchestrator.is_kind(ek) else None
    # budget_cny stays founder-only on write, same as the create route (A5).
    if not _is_admin(customer):
        fields.pop("budget_cny", None)
    # D3 — RE-ACTIVATING a job is gated like creating one (deactivating, editing
    # fields, or deleting stays open so a downgraded account can manage its rows).
    if fields.get("active"):
        allowed, refusal = _scheduling_plan_gate(customer)
        if not allowed:
            return refusal
    if "cron_expr" in fields and not _valid_cron((fields.get("cron_expr") or "").strip()):
        return jsonify({"error": "频率无效（cron 表达式无法解析）。"}), 400
    if "delivery_channels" in fields:
        fields["delivery_channels"] = _clean_channels(fields["delivery_channels"])
    ok = metrics_store.update_scheduled_job(company_id, data.get("id"), **fields)
    SCHEDULER.reload()
    if not ok:
        return jsonify({"error": "任务不存在或无权修改。"}), 404
    return jsonify({"jobs": _jobs_payload(company_id, customer), "ok": True})


@app.route("/api/scheduled-jobs/delete", methods=["POST"])
def scheduled_jobs_delete():
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "公司大脑暂不可用。"}), 503
    data = request.get_json(silent=True) or {}
    job_id = data.get("id")
    job = metrics_store.get_scheduled_job(job_id)     # read paths BEFORE the row is gone
    ok = metrics_store.delete_scheduled_job(company_id, job_id)
    SCHEDULER.reload()
    if not ok:
        return jsonify({"error": "任务不存在或无权删除。"}), 404
    # GC the cross-border 定时任务's pinned files — only after an ownership-checked delete.
    if job and job.get("company_id") == company_id:
        _cleanup_sched_pinned_files(job)
    return jsonify({"jobs": _jobs_payload(company_id, customer), "ok": True})


# ---------------------------------------------------------------------------
# DELIVERY TEST (redesign B5) — the 送达渠道 card's 发送测试消息 button. Errors
# are credential-free by construction (delivery.py's senders guarantee it) and
# the webhook URL is NEVER echoed back in the response.
# ---------------------------------------------------------------------------
@app.route("/api/delivery/test", methods=["POST"])
@limiter.limit(config.run_rate_limit, key_func=_run_rate_key)
def delivery_test():
    """Send one test message over a configured channel. Body: {"channel":
    "email"|"wechat"}. Returns {ok: true} or {ok: false, error: <friendly>}."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    data = request.get_json(silent=True) or {}
    channel = (data.get("channel") or "").strip().lower()
    product = config.product_name()
    if channel == "email":
        ok, err = delivery.send_email(
            customer.get("email"), "%s · 测试消息" % product,
            "您好：\n\n这是一条来自 %s 的测试消息。收到它，说明邮箱送达渠道配置"
            "正常，之后的定时经营报告会发送到这个邮箱。\n\n— %s" % (product, product))
    elif channel == "wechat":
        webhook = (metrics_store.get_branding(company_id).get("wechat_webhook")
                   if company_id else "")
        ok, err = delivery.send_wechat_webhook(
            webhook,
            "### %s · 测试消息\n\n收到这条消息，说明企业微信群机器人配置正常。\n"
            "之后的定时经营报告会自动推送到这个群。" % product)
    else:
        return jsonify({"error": "channel 必须是 email 或 wechat。"}), 400
    # One audit row per attempt — channel + outcome only, never the webhook/creds.
    try:
        metrics_store.record_delivery(channel,
                                      DELIVERY_SENT if ok else DELIVERY_FAILED,
                                      error=(None if ok else err))
    except Exception:
        pass
    if ok:
        return jsonify({"ok": True})
    return jsonify({"ok": False, "error": err})


# ---------------------------------------------------------------------------
# DATA INBOX (数据收件箱, redesign B5) — view and edit the staged upload batch
# the next "latest_upload" scheduled fire will read. No run is started here.
# ---------------------------------------------------------------------------
def _upload_inbox_payload(company_id):
    """{batch, batch_time, files: [{name, size}]} for the newest upload batch.
    size is the on-disk (ciphertext when FERNET is set) size — the name and the
    count are the load-bearing information for the UI."""
    latest = metrics_store.latest_upload_dir(company_id) if company_id else None
    files = metrics_store.list_files(latest) if latest else []
    batch = os.path.basename(latest) if latest else None
    batch_time = None
    if batch:
        try:  # batch dirs are named UTC "%Y%m%d-%H%M%S-%f" (new_upload_batch_dir)
            batch_time = (datetime.strptime(batch, "%Y%m%d-%H%M%S-%f")
                          .replace(tzinfo=timezone.utc).isoformat())
        except ValueError:
            batch_time = None
    return {
        "batch": batch,
        "batch_time": batch_time,
        "files": [{"name": os.path.basename(p), "size": os.path.getsize(p)}
                  for p in files],
    }


@app.route("/api/uploads/latest")
def uploads_latest():
    """The files the next scheduled "latest_upload" fire will use."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    return jsonify(_upload_inbox_payload(company_id))


# 数据收件箱 file names are customer-facing, load-bearing info — werkzeug's
# secure_filename strips every non-ASCII char, so 六月销售明细.csv would land
# (and display) as "csv", and any two Chinese-named files would collide. This
# keeps CJK while preserving the same safety: basename only (no traversal),
# no separators/控制字符, never empty or dot-only.
_UNSAFE_FILENAME_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def _inbox_safe_filename(filename, fallback="file"):
    base = os.path.basename((filename or "").replace("\\", "/")).strip()
    base = _UNSAFE_FILENAME_CHARS.sub("_", base).strip(" .")
    if not base:
        return fallback
    return base[:120]


# The inbox batch swap is read-prev → create-new → copy-forward → save; two
# concurrent /api/uploads for the SAME company both read the same "prev", each
# builds its own new batch, and whichever finishes second silently drops the
# other's file (reproduced race, Phase 6 E1). One lock per company serializes
# the swap; different companies never contend.
_UPLOAD_LOCKS = {}
_UPLOAD_LOCKS_GUARD = threading.Lock()


def _company_upload_lock(company_id):
    with _UPLOAD_LOCKS_GUARD:
        lock = _UPLOAD_LOCKS.get(company_id)
        if lock is None:
            lock = _UPLOAD_LOCKS[company_id] = threading.Lock()
        return lock


@app.route("/api/uploads", methods=["POST"])
@limiter.limit(config.upload_rate_limit, key_func=_run_rate_key)
def uploads_modify():
    """Add files to / remove files from the data inbox WITHOUT starting a run.

    Multipart: repeated "files" parts to add, plus an optional "remove" form
    field (a JSON array of file names, or repeated plain values). A pure-removal
    call may instead POST JSON {"remove": ["name.csv", ...]}.

    CRITICAL batch semantics: latest_upload_dir returns only the single newest
    batch, so the current batch's files are COPIED FORWARD into the new batch
    (minus removals / same-name replacements) before the new files are saved —
    otherwise adding one file would silently drop everything previously staged.
    Upload guards are identical to /api/run and run BEFORE anything is written."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "公司档案暂不可用。"}), 503

    upload_files = [f for f in request.files.getlist("files") if f and f.filename]
    remove = set()
    if request.form.getlist("remove"):
        for raw in request.form.getlist("remove"):
            raw = (raw or "").strip()
            if raw.startswith("["):
                try:
                    remove.update(str(x) for x in json.loads(raw))
                except ValueError:
                    pass
            elif raw:
                remove.add(raw)
    else:
        body = request.get_json(silent=True) or {}
        if isinstance(body.get("remove"), list):
            remove.update(str(x) for x in body["remove"])
    if not upload_files and not remove:
        return jsonify({"error": "请添加要上传的文件，或指定要移除的文件。"}), 400

    # Phase 8 upload guards, verbatim from /api/run — count, size, magic bytes.
    if len(upload_files) > config.MAX_UPLOAD_FILES_PER_RUN:
        return jsonify({"error": f"一次最多上传 {config.MAX_UPLOAD_FILES_PER_RUN} 个文件"
                                 f"（你选择了 {len(upload_files)} 个）。"}), 400
    max_mb = config.MAX_UPLOAD_BYTES_PER_FILE // (1024 * 1024)
    for f in upload_files:
        head = f.stream.read(16)
        f.stream.seek(0, os.SEEK_END)
        size = f.stream.tell()
        f.stream.seek(0)
        if security.looks_executable(head):
            return jsonify({"error": f"文件 “{f.filename}” 看起来是可执行程序，已拒绝上传。"}), 400
        if size > config.MAX_UPLOAD_BYTES_PER_FILE:
            return jsonify({"error": f"文件 “{f.filename}” 超过单个文件 {max_mb} MB 的上限。"}), 400

    new_names = {_inbox_safe_filename(f.filename) for f in upload_files}
    # The whole read-prev → new-batch → write sequence runs under the company's
    # upload lock: concurrent calls would otherwise both copy forward from the
    # same prev batch and silently lose one call's files (E1).
    with _company_upload_lock(company_id):
        # Resolve the CURRENT batch before creating the new one — new_upload_batch_dir
        # creates its (newer) directory immediately, which would become the "latest".
        prev = metrics_store.latest_upload_dir(company_id)
        carry = [p for p in metrics_store.list_files(prev)
                 if os.path.basename(p) not in remove
                 and os.path.basename(p) not in new_names] if prev else []
        if len(carry) + len(upload_files) > config.MAX_UPLOAD_FILES_PER_RUN:
            return jsonify({"error": f"数据收件箱最多保留 {config.MAX_UPLOAD_FILES_PER_RUN} 个文件，"
                                     f"请先移除一些旧文件。"}), 400

        batch_dir = metrics_store.new_upload_batch_dir(company_id)
        for sp in carry:
            dest = os.path.join(batch_dir, os.path.basename(sp))
            shutil.copy2(sp, dest)  # sp is already encrypted; copy keeps it so
            crypto.encrypt_file_in_place(dest)  # idempotent — guarantees at-rest
        for f in upload_files:
            path = os.path.join(batch_dir, _inbox_safe_filename(f.filename))
            f.save(path)
            crypto.encrypt_file_in_place(path)

    return jsonify(_upload_inbox_payload(company_id))


# ---------------------------------------------------------------------------
# REPORTS (历史报告) — list an account's runs + a login+ownership-checked PDF
# download. The download route is the security boundary: a logged-in account can
# ONLY fetch its own company's reports (cross-account → 403).
# ---------------------------------------------------------------------------
@app.route("/api/reports")
def list_reports():
    """The 历史报告 rows — CUSTOMER-SAFE fields only (redesign Phase 5 A3):
    total_cost_yuan is internal COGS and report_path is a raw job id, so neither
    leaves the server; has_content says whether /reports/<id> can render."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"reports": []})
    out = []
    # Show cloud reports AND device (desktop) runs; both carry `origin` so the UI can
    # badge a device run and never offer a (nonexistent) PDF. Import back-fill rows stay
    # hidden, and device runs still never count toward the plan quota (count_runs_*).
    for r in metrics_store.list_runs(company_id, limit=100,
                                     kind=(RUN_KIND_REPORT, RUN_KIND_DEVICE,
                                           RUN_KIND_FUSION_SEED)):
        rid = r.get("id")
        has_pdf = os.path.isfile(metrics_store.report_pdf_path(company_id, rid))
        job_id = (r.pop("report_path", "") or "").strip()
        r.pop("total_cost_yuan", None)
        r["has_content"] = bool(
            job_id and re.fullmatch(r"[A-Za-z0-9_-]+", job_id)
            and (job_id in JOBS
                 or os.path.isfile(os.path.join(MEMORY_DIR, "%s.json" % job_id))))
        r["has_pdf"] = has_pdf
        r["download_url"] = ("/api/reports/%s/download" % rid) if has_pdf else None
        out.append(r)
    return jsonify({"reports": out})


@app.route("/api/reports/<int:run_id>")
def report_detail(run_id):
    """The web report view's data source (redesign §3.4 / B7): one finished run
    as a CUSTOMER-SAFE document. Login required and the run must belong to the
    requesting account's company (the same auth ladder as the PDF download).

    runs.report_path stores the run's JOB ID (orchestrator._finish_run), which
    keys the memory_store snapshot. Only report-facing fields are returned —
    NEVER documents (the uploaded raw text), artifacts, or activity (machinery)."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    run = metrics_store.get_run(run_id)
    if not run:
        return jsonify({"error": "报告不存在。"}), 404
    if not company_id or run.get("company_id") != company_id:
        return jsonify({"error": "无权访问该报告。"}), 403

    has_pdf = os.path.isfile(metrics_store.report_pdf_path(company_id, run_id))
    out = {
        "id": run_id,
        "goal_text": run.get("goal_text") or "",
        "status": run.get("status"),
        "started_at": run.get("started_at"),
        "finished_at": run.get("finished_at"),
        "has_pdf": has_pdf,
        "download_url": ("/api/reports/%s/download" % run_id) if has_pdf else None,
    }

    # History-import and crashed runs never stamped a job id — no web content,
    # though the PDF (when present, included above) may still be downloadable.
    # A corrupt-but-present snapshot degrades the same way (A5), never a 500.
    job_id = (run.get("report_path") or "").strip()
    memory = None
    if job_id and re.fullmatch(r"[A-Za-z0-9_-]+", job_id):
        memory = _load_job_memory(job_id)
    if memory is None:
        out["error"] = "报告内容不可用（该报告可能来自历史导入，或当时未正常完成）。"
        return jsonify(out), 404

    snap = memory.snapshot()
    out.update({
        "final_report": snap.get("final_report") or "",
        "sources": snap.get("sources") or [],
        "sources_status": snap.get("sources_status"),
        "unknown_terms": snap.get("unknown_terms") or [],
    })
    return jsonify(out)


@app.route("/api/reports/<int:run_id>/download")
def download_report_pdf(run_id):
    """Serve a run's branded PDF — login required, and the run MUST belong to the
    requesting account's company. A cross-account request gets 403, never the file."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    run = metrics_store.get_run(run_id)
    if not run:
        return jsonify({"error": "报告不存在。"}), 404
    if not company_id or run.get("company_id") != company_id:
        return jsonify({"error": "无权访问该报告。"}), 403
    pdf_path = metrics_store.report_pdf_path(company_id, run_id)
    if not os.path.isfile(pdf_path):
        return jsonify({"error": "报告 PDF 尚未生成。"}), 404
    metrics_store.write_audit(customer["id"], AUDIT_DOWNLOAD, _client_ip(),
                              detail="report pdf run %s" % run_id)
    # The PDF is encrypted at rest (Phase 8); decrypt into memory and stream that
    # (a no-op passthrough when FERNET is unset).
    return send_file(io.BytesIO(crypto.read_plaintext(pdf_path)),
                     as_attachment=True, download_name="经营周报-%s.pdf" % run_id,
                     mimetype="application/pdf")


# ---------------------------------------------------------------------------
# 对账 / 平台结算核对 — the customer settlement-reconciliation workflow.
# Mirrors the report run's /api/run → /api/status → report_detail → feedback
# quartet: a multipart run trigger, the REUSED /api/status feed, a customer-safe
# result, the non-blocking exception worklist + one-tap classify, and the
# audit-ready Excel ledger. NOT founder-gated (it's a customer product); ¥ COGS is
# metered internally and never surfaced here.
# ---------------------------------------------------------------------------
_RECON_ROLE_FIELDS = (("platform", "platform_file", True),
                      ("bank", "bank_file", True),
                      ("ledger", "ledger_file", False))
_RECON_ROLE_CN = {"platform": "平台结算单", "bank": "银行流水", "ledger": "账本"}


@app.route("/api/recon/platforms")
def recon_platforms():
    """The 对账 platform dropdown (customer-safe: key + Chinese label only)."""
    if not _current_customer():
        return jsonify({"error": "请先登录。"}), 401
    return jsonify({"platforms": settlement_templates.available_platforms()})


@app.route("/api/recon/run", methods=["POST"])
@limiter.limit(config.run_rate_limit, key_func=_run_rate_key)
def recon_run():
    """Start a 对账 run on uploaded platform/bank/ledger files. Clones /api/run's
    auth + breaker + plan gate + upload screening, then dispatches _run_recon."""
    config.load_env()
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再对账。"}), 401
    allowed, reason = platform_guard.check(customer["id"], customer.get("daily_cap_yuan"))
    if not allowed:
        return jsonify({"error": reason}), 503
    plan_ok, plan_msg, _code = _plan_gate(customer)
    if not plan_ok:
        return jsonify({"error": plan_msg}), 402

    platform_key = (request.form.get("platform_key") or "").strip()
    period_label = (request.form.get("period") or "").strip()

    # Collect the role-tagged uploads (platform + bank required, ledger optional).
    role_files = []
    for role, field, required in _RECON_ROLE_FIELDS:
        f = request.files.get(field)
        if f and f.filename:
            role_files.append((role, _RECON_ROLE_CN[role], f))
        elif required:
            return jsonify({"error": f"请上传{_RECON_ROLE_CN[role]}文件。"}), 400

    # Validate BEFORE creating the job (exe magic-byte sniff + per-file size cap).
    try:
        workflow_chassis.screen_uploads(role_files, config.MAX_UPLOAD_BYTES_PER_FILE)
    except workflow_chassis.UploadError as e:
        return jsonify({"error": e.message}), e.status

    job_id = uuid.uuid4().hex[:12]
    goal = (f"对账：{platform_key or '平台结算'} {period_label}").strip()
    memory = SharedMemory(job_id, store_dir=MEMORY_DIR, goal=goal,
                          output_dir=os.path.join(OUTPUT_DIR, job_id))
    JOBS[job_id] = memory

    files_by_role = workflow_chassis.save_role_uploads(
        role_files, os.path.join(UPLOAD_DIR, job_id), _inbox_safe_filename,
        memory=memory, role_labels=_RECON_ROLE_CN)

    company_id = run_id = None
    try:
        company_id = metrics_store.get_or_create_company(
            customer.get("email"),
            company_name=customer.get("company") or customer.get("name"))
        run_id = metrics_store.create_run(company_id, goal, kind=RUN_KIND_RECON)
    except Exception as e:
        memory.log("system", f"企业大脑暂不可用（{e}）；继续运行。", type="info")

    # Set the brain ids immediately so /api/status's owner-check is correct before
    # the background orchestrator (which also sets them) starts.
    memory.set_company_id(company_id)
    memory.set_run_id(run_id)

    thread = threading.Thread(
        target=_run_recon,
        kwargs=dict(memory=memory, files_by_role=files_by_role, platform_key=platform_key,
                    period_label=period_label, customer_id=customer["id"],
                    company_id=company_id, run_id=run_id, account_id=customer["id"]),
        daemon=True)
    thread.start()
    return jsonify({"job_id": job_id, "run_id": run_id})


@app.route("/api/recon/result/<int:run_id>")
def recon_result(run_id):
    """One 对账 run as a CUSTOMER-SAFE document (the same auth ladder as report_detail).
    NEVER returns ¥ COGS, model names, or raw activity."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    run = metrics_store.get_run(run_id)
    if not run:
        return jsonify({"error": "对账记录不存在。"}), 404
    if not company_id or run.get("company_id") != company_id:
        return jsonify({"error": "无权访问该对账。"}), 403

    has_pdf = os.path.isfile(metrics_store.report_pdf_path(company_id, run_id))
    report = metrics_store.get_settlement_report(company_id, run_id) or {}
    out = {
        "id": run_id,
        "status": run.get("status"),
        "started_at": run.get("started_at"),
        "finished_at": run.get("finished_at"),
        "platform": report.get("platform", ""),
        "period_label": report.get("period_label", ""),
        "summary": report.get("summary", {}),
        "buckets": report.get("buckets", {}),
        "attributions": report.get("attributions", []),
        "bridge": report.get("bridge", {}),
        "bridge_ok": report.get("bridge_ok", True),
        "unexplained_count": report.get("unexplained_count", 0),
        "has_pdf": has_pdf,
        "download_url": ("/api/reports/%s/download" % run_id) if has_pdf else None,
        "ledger_url": ("/api/recon/ledger/%s" % run_id) if report else None,
    }
    # The prose report + provenance live in the job snapshot (keyed by report_path).
    job_id = (run.get("report_path") or "").strip()
    if job_id and re.fullmatch(r"[A-Za-z0-9_-]+", job_id):
        memory = _load_job_memory(job_id)
        if memory is not None:
            snap = memory.snapshot()
            out["final_report"] = snap.get("final_report") or ""
            out["sources"] = snap.get("sources") or []
            out["sources_status"] = snap.get("sources_status")
    return jsonify(out)


@app.route("/api/recon/reports")
def recon_reports_list():
    """This account's 对账 history (newest first)."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"reports": []})
    return jsonify({"reports": metrics_store.list_settlement_reports(company_id)})


# ---------------------------------------------------------------------------
# 跨境市场情报日报 — watchlist config + on-demand generate + result + history.
# Cloud-only (see _LOCAL_MODE_BLOCKED_PREFIXES). The watchlist is the paid INPUT;
# the EXPENSIVE web search runs ONCE in the weekly system job (or the founder collect
# trigger), and an on-demand run only personalizes the latest pool (COGS-safe).
# Customer surfaces NEVER expose models / tokens / ¥.
# ---------------------------------------------------------------------------
@app.route("/api/market-intel/watchlist", methods=["GET"])
def market_intel_watchlist_get():
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    wl = (metrics_store.get_mi_watchlist(company_id) if company_id else None) or {}
    return jsonify({"watchlist": wl, "sections": [t for _k, t in config.MI_SECTIONS]})


@app.route("/api/market-intel/watchlist", methods=["POST"])
def market_intel_watchlist_save():
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    company_id = metrics_store.get_or_create_company(
        customer.get("email"),
        company_name=customer.get("company") or customer.get("name"))
    body = request.get_json(silent=True) or {}
    wl = metrics_store.save_mi_watchlist(company_id, {
        "platforms": body.get("platforms"), "markets": body.get("markets"),
        "category": body.get("category"), "competitors": body.get("competitors"),
        "keywords": body.get("keywords"),
        "active": body.get("active", True)})
    return jsonify({"watchlist": wl})


def _mi_delivery_view(customer, company_id):
    """Customer-safe 送达设置 state: which channels, the (shared) 企业微信 webhook, and whether
    the daily push is paused (the watchlist being inactive). NEVER exposes ¥/models."""
    profile = (metrics_store.get_profile(company_id) if company_id else None) or {}
    branding = (metrics_store.get_branding(company_id) if company_id else None) or {}
    wl = (metrics_store.get_mi_watchlist(company_id) if company_id else None) or {}
    return {
        "channels": profile.get("mi_delivery_channels") or ["email"],
        "wechat_webhook": branding.get("wechat_webhook") or "",
        "email": (customer or {}).get("email") or "",
        "paused": (wl.get("active") is False),
        "has_watchlist": bool(wl),
    }


@app.route("/api/market-intel/delivery", methods=["GET"])
def market_intel_delivery_get():
    """The 跨境市场情报日报 送达设置 (its OWN delivery surface — NOT the report product's 定时与送达).
    Cadence is fixed daily 08:00; only channels + the 企业微信 webhook + a pause toggle are settable."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    return jsonify({"delivery": _mi_delivery_view(customer, company_id)})


@app.route("/api/market-intel/delivery", methods=["POST"])
def market_intel_delivery_save():
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    plan_code, _sub, _locked = metrics_store.effective_plan(customer["id"])
    if not config.plan_has(plan_code, "market_intel"):
        return jsonify({"error": "跨境市场情报日报是企业版功能。"}), 402
    company_id = metrics_store.get_or_create_company(
        customer.get("email"), company_name=customer.get("company") or customer.get("name"))
    body = request.get_json(silent=True) or {}

    updates = {}
    if "channels" in body:
        updates["mi_delivery_channels"] = _clean_channels(body.get("channels")) or ["email"]
    if "wechat_webhook" in body:
        webhook = (body.get("wechat_webhook") or "").strip()
        if webhook and not _valid_wechat_webhook(webhook):
            return jsonify({"error": "仅支持企业微信群机器人地址"
                                     "（https://qyapi.weixin.qq.com/…）。"}), 400
        updates["wechat_webhook"] = webhook   # company-wide webhook (shared with branding)
    if updates:
        metrics_store.merge_profile(company_id, updates)

    # Pause/resume = the watchlist's active flag (the daily fan-out skips inactive ones).
    # Re-save the FULL current watchlist so flipping active never wipes the list fields.
    if "paused" in body:
        cur = metrics_store.get_mi_watchlist(company_id)
        if cur:
            cur["active"] = not bool(body.get("paused"))
            metrics_store.save_mi_watchlist(company_id, cur)

    return jsonify({"delivery": _mi_delivery_view(customer, company_id)})


@app.route("/api/market-intel/run", methods=["POST"])
@limiter.limit(config.run_rate_limit, key_func=_run_rate_key)
def market_intel_run():
    """On-demand '立即生成': personalize the LATEST shared pool for this account (no new
    web search). 跨境市场情报日报 is a 企业版 SUBSCRIPTION feature (plan_has 'market_intel'),
    NOT per-report-quota-metered — so this gates on the plan feature, not _plan_gate."""
    config.load_env()
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再生成跨境市场情报日报。"}), 401
    allowed, reason = platform_guard.check(customer["id"], customer.get("daily_cap_yuan"))
    if not allowed:
        return jsonify({"error": reason}), 503
    plan_code, _sub, _locked = metrics_store.effective_plan(customer["id"])
    if not config.plan_has(plan_code, "market_intel"):
        return jsonify({"error": "跨境市场情报日报是企业版功能，升级后每天早 8 点自动送达。"}), 402

    company_id = metrics_store.get_or_create_company(
        customer.get("email"),
        company_name=customer.get("company") or customer.get("name"))
    watchlist = metrics_store.get_mi_watchlist(company_id)
    if not watchlist:
        return jsonify({"error": "请先在「关注列表」中设置平台、市场与类目。"}), 400
    pool = metrics_store.get_latest_mi_pool()
    if not pool:
        return jsonify({"error": "今日情报尚未采集，系统每天早 8 点自动采集并送达。"}), 409

    period_label = pool.get("period_label")
    job_id = uuid.uuid4().hex[:12]
    goal = f"跨境市场情报日报：{period_label}"
    memory = SharedMemory(job_id, store_dir=MEMORY_DIR, goal=goal,
                          output_dir=os.path.join(OUTPUT_DIR, job_id))
    JOBS[job_id] = memory
    company_name = (customer.get("company") or customer.get("name") or "").strip()
    run_id = None
    try:
        run_id = metrics_store.create_run(company_id, goal, kind=RUN_KIND_MARKET_INTEL)
    except Exception as e:
        memory.log("system", f"企业大脑暂不可用（{e}）；继续运行。", type="info")
    memory.set_company_id(company_id)
    memory.set_run_id(run_id)

    thread = threading.Thread(
        target=_run_market_intel_for_company,
        kwargs=dict(memory=memory, pool=pool, watchlist=watchlist,
                    company_name=company_name, period_label=period_label,
                    customer_id=customer["id"], company_id=company_id, run_id=run_id,
                    account_id=customer["id"]),
        daemon=True)
    thread.start()
    return jsonify({"job_id": job_id, "run_id": run_id})


@app.route("/api/market-intel/result/<int:run_id>")
def market_intel_result(run_id):
    """One 跨境市场情报日报 run as a CUSTOMER-SAFE document (no ¥ COGS / model names)."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    run = metrics_store.get_run(run_id)
    if not run:
        return jsonify({"error": "市场情报记录不存在。"}), 404
    if not company_id or run.get("company_id") != company_id:
        return jsonify({"error": "无权访问该报告。"}), 403
    report = metrics_store.get_mi_report(company_id, run_id) or {}
    has_pdf = os.path.isfile(metrics_store.report_pdf_path(company_id, run_id))
    out = {
        "id": run_id, "status": run.get("status"),
        "started_at": run.get("started_at"), "finished_at": run.get("finished_at"),
        "period_label": report.get("period_label", ""),
        "highlight_count": report.get("highlight_count", 0),
        "deadline_count": report.get("deadline_count", 0),
        "kept_count": report.get("kept_count", 0),
        "final_report": report.get("report_markdown", ""),
        "sources": report.get("source_rows", []),
        "has_pdf": has_pdf,
        "download_url": ("/api/reports/%s/download" % run_id) if has_pdf else None,
    }
    # Live runs not yet persisted: fall back to the in-memory job snapshot.
    if not out["final_report"]:
        job_id = (run.get("report_path") or "").strip()
        if job_id and re.fullmatch(r"[A-Za-z0-9_-]+", job_id):
            memory = _load_job_memory(job_id)
            if memory is not None:
                out["final_report"] = memory.snapshot().get("final_report") or ""
    return jsonify(out)


@app.route("/api/market-intel/reports")
def market_intel_reports_list():
    """This account's 跨境市场情报日报 history (newest first)."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"reports": []})
    return jsonify({"reports": metrics_store.list_mi_reports(company_id)})


@app.route("/api/market-intel/collect", methods=["POST"])
def market_intel_collect():
    """FOUNDER-ONLY manual trigger of the shared weekly collection (for testing /
    backfilling a week's pool). Customers never reach this."""
    customer = _current_customer()
    if not _is_admin(customer):
        return jsonify({"error": "无权访问。"}), 403
    pool = _collect_market_intel_pool()
    if not pool:
        return jsonify({"error": "没有任何启用的关注列表，无法采集。"}), 409
    return jsonify({"period_label": pool.get("period_label"),
                    "kept": pool.get("kept_count", 0),
                    "dropped": pool.get("dropped_count", 0),
                    "queries": pool.get("query_count", 0)})


# ---------------------------------------------------------------------------
# 现金位置 / 资金跑道 — the 跨境财务 capstone. A READ-ONLY consumer of the hub; gated to
# basic+pro (plan_has "cash_position"), NOT report-quota-metered. Customer-safe throughout
# (no models / tokens / ¥ COGS). The interactive affordability solver + scenarios are Phase 2.
# ---------------------------------------------------------------------------
def _cash_feature_ok(customer):
    """(allowed, plan_code) — True only on a plan that includes the cash_position feature."""
    plan_code, _sub, _locked = metrics_store.effective_plan(customer["id"])
    return config.plan_has(plan_code, "cash_position"), plan_code


@app.route("/api/cash/settings", methods=["GET"])
def cash_settings_get():
    """The seller's editable 现金位置 assumptions + manual inputs + prefs, merged over the
    PROVISIONAL cash_templates defaults so the UI always has values to render. trade_mode falls
    back to the hub's saved 贸易方式 so the seller need not set it twice."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    saved = (metrics_store.get_cash_settings(company_id) if company_id else None) or {}
    hub_mode = (metrics_store.get_cross_border_settings(company_id) or {}).get("mode") \
        if company_id else None
    prefs = dict(cash_templates.default_prefs(hub_mode))
    prefs.update(saved.get("prefs") or {})
    mode = prefs.get("trade_mode") or hub_mode
    return jsonify({
        "assumptions": cash_templates.merged_assumptions(mode, saved.get("assumptions")),
        "manual_inputs": {**cash_templates.default_manual_inputs(),
                          **(saved.get("manual_inputs") or {})},
        "prefs": prefs,
        "active": bool(saved.get("active", False)),
        "defaults": {"assumptions": cash_templates.default_assumptions(mode)},
    })


@app.route("/api/cash/settings", methods=["POST"])
def cash_settings_save():
    """Save the editable assumptions / manual inputs / prefs (partial update). 企业版+基础版 only."""
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    ok, _plan = _cash_feature_ok(customer)
    if not ok:
        return jsonify({"error": "现金位置 / 资金跑道是基础版及以上版本的功能。"}), 402
    company_id = metrics_store.get_or_create_company(
        customer.get("email"), company_name=customer.get("company") or customer.get("name"))
    body = request.get_json(silent=True) or {}
    patch = {k: body[k] for k in ("assumptions", "manual_inputs", "prefs", "active")
             if k in body}
    saved = metrics_store.save_cash_settings(company_id, patch)
    return jsonify({"settings": saved})


@app.route("/api/cash/run", methods=["POST"])
@limiter.limit(config.run_rate_limit, key_func=_run_rate_key)
def cash_run():
    """On-demand '立即计算': recompute the forward position/runway from the hub READ-ONLY +
    current settings. 现金位置 is a basic+pro SUBSCRIPTION feature (NOT per-report-quota-metered),
    so this gates on the plan feature, not _plan_gate."""
    config.load_env()
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再生成现金位置报告。"}), 401
    allowed, reason = platform_guard.check(customer["id"], customer.get("daily_cap_yuan"))
    if not allowed:
        return jsonify({"error": reason}), 503
    ok, _plan = _cash_feature_ok(customer)
    if not ok:
        return jsonify({"error": "现金位置 / 资金跑道是基础版及以上版本的功能。"}), 402

    company_id = metrics_store.get_or_create_company(
        customer.get("email"),
        company_name=customer.get("company") or customer.get("name"))
    body = request.get_json(silent=True) or {}
    period_label = (body.get("period") or "").strip() or None

    job_id = uuid.uuid4().hex[:12]
    goal = "现金位置与资金跑道"
    memory = SharedMemory(job_id, store_dir=MEMORY_DIR, goal=goal,
                          output_dir=os.path.join(OUTPUT_DIR, job_id))
    JOBS[job_id] = memory
    run_id = None
    try:
        run_id = metrics_store.create_run(company_id, goal, kind=RUN_KIND_CASH_POSITION)
    except Exception as e:
        memory.log("system", f"企业大脑暂不可用（{e}）；继续运行。", type="info")
    memory.set_company_id(company_id)
    memory.set_run_id(run_id)

    thread = threading.Thread(
        target=_run_cash_position,
        kwargs=dict(memory=memory, period_label=period_label, customer_id=customer["id"],
                    company_id=company_id, run_id=run_id, account_id=customer["id"]),
        daemon=True)
    thread.start()
    return jsonify({"job_id": job_id, "run_id": run_id})


@app.route("/api/cash/result/<int:run_id>")
def cash_result(run_id):
    """One 现金位置/资金跑道 run as a CUSTOMER-SAFE document (no ¥ COGS / model names)."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    run = metrics_store.get_run(run_id)
    if not run:
        return jsonify({"error": "现金位置记录不存在。"}), 404
    if not company_id or run.get("company_id") != company_id:
        return jsonify({"error": "无权访问该报告。"}), 403
    report = metrics_store.get_cash_report(company_id, run_id) or {}
    has_pdf = os.path.isfile(metrics_store.report_pdf_path(company_id, run_id))
    out = {
        "id": run_id, "status": run.get("status"),
        "started_at": run.get("started_at"), "finished_at": run.get("finished_at"),
        "period_label": report.get("period_label", ""),
        "summary": report.get("summary", {}),
        "position": report.get("position", {}),
        "runway": report.get("runway", {}),
        "crunch": report.get("crunch"),
        "data_completeness": report.get("data_completeness", {}),
        "assumptions": report.get("assumptions", {}),
        "sources": report.get("source_rows", []),
        "final_report": "",
        "has_pdf": has_pdf,
        "download_url": ("/api/reports/%s/download" % run_id) if has_pdf else None,
    }
    job_id = (run.get("report_path") or "").strip()
    if job_id and re.fullmatch(r"[A-Za-z0-9_-]+", job_id):
        memory = _load_job_memory(job_id)
        if memory is not None:
            out["final_report"] = memory.snapshot().get("final_report") or ""
    return jsonify(out)


@app.route("/api/cash/reports")
def cash_reports_list():
    """This account's 现金位置/资金跑道 history (newest first)."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"reports": []})
    return jsonify({"reports": metrics_store.list_cash_reports(company_id)})


@app.route("/api/cash/solve", methods=["POST"])
def cash_solve():
    """The interactive AFFORDABILITY solver — SYNCHRONOUS, deterministic, NO LLM, NO Run row.
    Computes the max safe 备货 from the committed runway and (optionally) whether a specific PO
    is affordable. Compute-on-request: recomputes from the saved settings + hub READ-ONLY."""
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    ok, _plan = _cash_feature_ok(customer)
    if not ok:
        return jsonify({"error": "现金位置 / 资金跑道是基础版及以上版本的功能。"}), 402
    company_id = metrics_store.get_or_create_company(
        customer.get("email"), company_name=customer.get("company") or customer.get("name"))
    body = request.get_json(silent=True) or {}
    assumptions, hub, manual = assemble_cash_inputs(company_id)
    as_of = datetime.now().date()
    base = cash_position_engine.project_cash(as_of=as_of, assumptions=assumptions,
                                             hub=hub, manual=manual)
    try:
        from_week = int(body.get("from_week") or 0)
    except (TypeError, ValueError):
        from_week = 0
    out = {"max_safe": cash_position_engine.max_safe_restock(base, from_week=from_week)}
    po = body.get("po") or {}
    if po and po.get("amount"):
        out["affordability"] = cash_position_engine.affordability(
            as_of=as_of, assumptions=assumptions, hub=hub, manual=manual, po=po)
    return jsonify(out)


@app.route("/api/cash/scenario", methods=["POST"])
def cash_scenario():
    """What-if SCENARIOS — SYNCHRONOUS, deterministic, NO LLM, NO Run row. Re-rolls under levers
    (sales_delta_pct / rebate_delay_days / po_delay_weeks) vs the baseline, from the saved
    settings + hub READ-ONLY."""
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    ok, _plan = _cash_feature_ok(customer)
    if not ok:
        return jsonify({"error": "现金位置 / 资金跑道是基础版及以上版本的功能。"}), 402
    company_id = metrics_store.get_or_create_company(
        customer.get("email"), company_name=customer.get("company") or customer.get("name"))
    body = request.get_json(silent=True) or {}
    levers = body.get("levers") or body
    assumptions, hub, manual = assemble_cash_inputs(company_id)
    out = cash_position_engine.scenario(
        as_of=datetime.now().date(), assumptions=assumptions, hub=hub, manual=manual,
        levers=levers)
    return jsonify(out)


@app.route("/api/recon/exceptions")
def recon_exceptions():
    """The non-blocking exception worklist (optionally one run / one status)."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"exceptions": []})
    run_id = request.args.get("run_id", type=int)
    status_filter = (request.args.get("status") or "").strip() or None
    return jsonify({"exceptions": metrics_store.list_settlement_exceptions(
        company_id, run_id=run_id, status=status_filter)})


@app.route("/api/recon/exceptions/<int:exc_id>/classify", methods=["POST"])
def recon_classify(exc_id):
    """One-tap classify a worklist exception (这是退款 / 已核对 / 挂账). Ownership is
    enforced in the store (company_id filter); a cross-account id gets 404. Writes a
    learned rule so the NEXT run auto-classifies the same kind of line."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "功能暂不可用。"}), 503
    data = request.get_json(silent=True) or {}
    label = (data.get("label") or "").strip()
    if not label:
        return jsonify({"error": "请选择分类。"}), 400
    updated = metrics_store.classify_settlement_exception(company_id, exc_id, label)
    if not updated:
        return jsonify({"error": "无权操作该异常，或异常不存在。"}), 404
    return jsonify({"ok": True, "exception": updated})


@app.route("/api/recon/ledger/<int:run_id>")
def recon_ledger(run_id):
    """Serve the audit-ready 对账 Excel ledger — login required, ownership-checked.
    Built deterministically from the engine result + the live worklist status."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    run = metrics_store.get_run(run_id)
    if not run:
        return jsonify({"error": "对账记录不存在。"}), 404
    if not company_id or run.get("company_id") != company_id:
        return jsonify({"error": "无权访问该对账。"}), 403
    result = metrics_store.get_settlement_result(company_id, run_id)
    if not result:
        return jsonify({"error": "对账结果尚未生成。"}), 404
    # The live worklist (with the customer's classifications) supersedes the snapshot.
    result["exceptions"] = metrics_store.list_settlement_exceptions(company_id, run_id)
    metrics_store.write_audit(customer["id"], AUDIT_DOWNLOAD, _client_ip(),
                              detail="recon ledger run %s" % run_id)
    import tempfile
    tmp = os.path.join(tempfile.gettempdir(),
                       f"duizhang-{run_id}-{uuid.uuid4().hex[:8]}.xlsx")
    deliverables.build_settlement_ledger(result, tmp)
    try:
        with open(tmp, "rb") as fh:
            blob = fh.read()
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    return send_file(
        io.BytesIO(blob), as_attachment=True, download_name="对账明细-%s.xlsx" % run_id,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# ===========================================================================
# 应收账款管理 + 催收 (AR aging + dunning) — a NEW, additive route group that
# PARALLELS /api/recon/* (对账 is untouched). Same auth/breaker/plan-gate/upload
# screening + customer-safe payloads. The aging report can auto-deliver; 催收 messages
# NEVER auto-send — only the human-gated /api/ar/dunning/<id>/send route reaches 'sent'.
# ===========================================================================
_AR_ROLE_FIELDS = (("invoices", "invoices_file", True),
                   ("payments", "payments_file", True),
                   ("customers", "customers_file", False))
_AR_ROLE_CN = {"invoices": "应收发票台账", "payments": "回款记录", "customers": "客户主数据"}


@app.route("/api/ar/packs")
def ar_packs():
    """The AR format dropdown (customer-safe: key + Chinese label only)."""
    if not _current_customer():
        return jsonify({"error": "请先登录。"}), 401
    return jsonify({"formats": ar_templates.available_formats()})


@app.route("/api/ar/run", methods=["POST"])
@limiter.limit(config.run_rate_limit, key_func=_run_rate_key)
def ar_run():
    """Start an 应收账款 run on uploaded invoice/payment/customer files. Clones
    /api/recon/run's auth + breaker + plan gate + upload screening, then dispatches
    _run_ar."""
    config.load_env()
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再核算应收。"}), 401
    allowed, reason = platform_guard.check(customer["id"], customer.get("daily_cap_yuan"))
    if not allowed:
        return jsonify({"error": reason}), 503
    plan_ok, plan_msg, _code = _plan_gate(customer)
    if not plan_ok:
        return jsonify({"error": plan_msg}), 402

    format_key = (request.form.get("format_key") or "").strip()
    period_label = (request.form.get("period") or "").strip()

    role_files = []
    for role, field, required in _AR_ROLE_FIELDS:
        f = request.files.get(field)
        if f and f.filename:
            role_files.append((role, _AR_ROLE_CN[role], f))
        elif required:
            return jsonify({"error": f"请上传{_AR_ROLE_CN[role]}文件。"}), 400

    try:
        workflow_chassis.screen_uploads(role_files, config.MAX_UPLOAD_BYTES_PER_FILE)
    except workflow_chassis.UploadError as e:
        return jsonify({"error": e.message}), e.status

    job_id = uuid.uuid4().hex[:12]
    goal = (f"应收账款核算 {period_label}").strip()
    memory = SharedMemory(job_id, store_dir=MEMORY_DIR, goal=goal,
                          output_dir=os.path.join(OUTPUT_DIR, job_id))
    JOBS[job_id] = memory

    files_by_role = workflow_chassis.save_role_uploads(
        role_files, os.path.join(UPLOAD_DIR, job_id), _inbox_safe_filename,
        memory=memory, role_labels=_AR_ROLE_CN)

    company_id = run_id = None
    try:
        company_id = metrics_store.get_or_create_company(
            customer.get("email"),
            company_name=customer.get("company") or customer.get("name"))
        run_id = metrics_store.create_run(company_id, goal, kind=RUN_KIND_AR)
    except Exception as e:
        memory.log("system", f"企业大脑暂不可用（{e}）；继续运行。", type="info")

    memory.set_company_id(company_id)
    memory.set_run_id(run_id)

    thread = threading.Thread(
        target=_run_ar,
        kwargs=dict(memory=memory, files_by_role=files_by_role, format_key=format_key,
                    period_label=period_label, customer_id=customer["id"],
                    company_id=company_id, run_id=run_id, account_id=customer["id"]),
        daemon=True)
    thread.start()
    return jsonify({"job_id": job_id, "run_id": run_id})


@app.route("/api/ar/result/<int:run_id>")
def ar_result(run_id):
    """One 应收账款 run as a CUSTOMER-SAFE document. NEVER returns ¥ COGS, model names,
    or raw activity."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    run = metrics_store.get_run(run_id)
    if not run:
        return jsonify({"error": "应收记录不存在。"}), 404
    if not company_id or run.get("company_id") != company_id:
        return jsonify({"error": "无权访问该应收核算。"}), 403

    has_pdf = os.path.isfile(metrics_store.report_pdf_path(company_id, run_id))
    report = metrics_store.get_ar_report(company_id, run_id) or {}
    out = {
        "id": run_id,
        "status": run.get("status"),
        "started_at": run.get("started_at"),
        "finished_at": run.get("finished_at"),
        "format_key": report.get("format_key", ""),
        "period_label": report.get("period_label", ""),
        "summary": report.get("summary", {}),
        "buckets": report.get("buckets", {}),
        "customers": report.get("customers", []),
        "attributions": report.get("attributions", []),
        "bridge": report.get("bridge", {}),
        "bridge_ok": report.get("bridge_ok", True),
        "suspect_count": report.get("suspect_count", 0),
        "has_pdf": has_pdf,
        "download_url": ("/api/reports/%s/download" % run_id) if has_pdf else None,
        "ledger_url": ("/api/ar/ledger/%s" % run_id) if report else None,
    }
    job_id = (run.get("report_path") or "").strip()
    if job_id and re.fullmatch(r"[A-Za-z0-9_-]+", job_id):
        memory = _load_job_memory(job_id)
        if memory is not None:
            snap = memory.snapshot()
            out["final_report"] = snap.get("final_report") or ""
            out["sources"] = snap.get("sources") or []
            out["sources_status"] = snap.get("sources_status")
    return jsonify(out)


@app.route("/api/ar/reports")
def ar_reports_list():
    """This account's 应收账款 history (newest first)."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"reports": []})
    return jsonify({"reports": metrics_store.list_ar_reports(company_id)})


@app.route("/api/ar/flags")
def ar_flags():
    """The AR 逾期/异常 worklist (optionally one run / status / grade)."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"flags": []})
    run_id = request.args.get("run_id", type=int)
    status_filter = (request.args.get("status") or "").strip() or None
    grade_filter = (request.args.get("grade") or "").strip() or None
    return jsonify({"flags": metrics_store.list_ar_flags(
        company_id, run_id=run_id, status=status_filter, grade=grade_filter)})


@app.route("/api/ar/flags/<int:flag_id>/classify", methods=["POST"])
def ar_flag_classify(flag_id):
    """One-tap classify a worklist flag (已确认 / 已收款 / 争议 / 挂账). Ownership is
    enforced in the store; a cross-account id gets 404. Writes a learned rule so the
    NEXT run auto-classifies the same line."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "功能暂不可用。"}), 503
    label = ((request.get_json(silent=True) or {}).get("label") or "").strip()
    if not label:
        return jsonify({"error": "请选择分类。"}), 400
    updated = metrics_store.classify_ar_flag(company_id, flag_id, label)
    if not updated:
        return jsonify({"error": "无权操作该条目，或条目不存在。"}), 404
    return jsonify({"ok": True, "flag": updated})


@app.route("/api/ar/ledger/<int:run_id>")
def ar_ledger(run_id):
    """Serve the audit-ready 应收账款 Excel ledger — login required, ownership-checked.
    Built deterministically from the engine result + the live flag worklist status."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    run = metrics_store.get_run(run_id)
    if not run:
        return jsonify({"error": "应收记录不存在。"}), 404
    if not company_id or run.get("company_id") != company_id:
        return jsonify({"error": "无权访问该应收核算。"}), 403
    result = metrics_store.get_ar_result(company_id, run_id)
    if not result:
        return jsonify({"error": "应收结果尚未生成。"}), 404
    result["exceptions"] = metrics_store.list_ar_flags(company_id, run_id)
    metrics_store.write_audit(customer["id"], AUDIT_DOWNLOAD, _client_ip(),
                              detail="ar ledger run %s" % run_id)
    import tempfile
    tmp = os.path.join(tempfile.gettempdir(),
                       f"yingshou-{run_id}-{uuid.uuid4().hex[:8]}.xlsx")
    deliverables.build_ar_aging_ledger(result, tmp)
    try:
        with open(tmp, "rb") as fh:
            blob = fh.read()
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    return send_file(
        io.BytesIO(blob), as_attachment=True, download_name="应收账款明细-%s.xlsx" % run_id,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@app.route("/api/ar/dunning")
def ar_dunning_list():
    """The 催收 draft worklist (optionally one run / one state). Each item carries the
    editable draft, the tier, the grade, and the reviewer-only audit warning."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"messages": []})
    run_id = request.args.get("run_id", type=int)
    state = (request.args.get("state") or "").strip() or None
    return jsonify({"messages": metrics_store.list_dunning_messages(
        company_id, run_id=run_id, state=state)})


@app.route("/api/ar/dunning/<int:msg_id>/edit", methods=["POST"])
def ar_dunning_edit(msg_id):
    """Human edits a 催收 draft's wording (-> EDITED). Never sends."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "功能暂不可用。"}), 503
    body = ((request.get_json(silent=True) or {}).get("body") or "").strip()
    updated = metrics_store.save_dunning_edit(company_id, msg_id, body)
    if not updated:
        return jsonify({"error": "无权操作或草稿不存在/已发送。"}), 404
    return jsonify({"ok": True, "message": updated})


@app.route("/api/ar/dunning/<int:msg_id>/approve", methods=["POST"])
def ar_dunning_approve(msg_id):
    """Human approves a 催收 draft (-> APPROVED). Still does NOT send."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "功能暂不可用。"}), 503
    updated = metrics_store.set_dunning_state(company_id, msg_id, DUNNING_STATE_APPROVED)
    if not updated:
        return jsonify({"error": "无权操作或草稿不存在。"}), 404
    return jsonify({"ok": True, "message": updated})


@app.route("/api/ar/dunning/<int:msg_id>/dismiss", methods=["POST"])
def ar_dunning_dismiss(msg_id):
    """Human dismisses a 催收 draft (-> DISMISSED). It will not be sent."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "功能暂不可用。"}), 503
    updated = metrics_store.set_dunning_state(company_id, msg_id, DUNNING_STATE_DISMISSED)
    if not updated:
        return jsonify({"error": "无权操作或草稿不存在。"}), 404
    return jsonify({"ok": True, "message": updated})


@app.route("/api/ar/dunning/<int:msg_id>/send", methods=["POST"])
def ar_dunning_send(msg_id):
    """THE BLOCKING human approve-then-send action — the ONLY path that marks a 催收
    message 'sent'. The orchestrator + scheduler NEVER reach this. Sends the (edited or
    drafted) body over email (to a confirmed recipient) or the 企业微信 group relay,
    logs a deliveries row, then stamps sent_at (the cadence anchor for no-double-dun)."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "功能暂不可用。"}), 503
    msg = metrics_store.get_dunning_message(company_id, msg_id)
    if not msg:
        return jsonify({"error": "无权操作该草稿，或草稿不存在。"}), 404
    if msg.get("tier") == DUNNING_TIER_HANDOFF or not (msg.get("body") or "").strip():
        return jsonify({"error": "该条目为转人工/法务，无可发送的催收消息。"}), 400
    if msg.get("state") == DUNNING_STATE_SENT:
        return jsonify({"error": "该催收消息已发送，请勿重复发送。"}), 409

    # Validate the send target BEFORE claiming, so a bad request never burns the claim.
    data = request.get_json(silent=True) or {}
    channel = (data.get("channel") or "email").strip()
    body = msg.get("body") or ""
    if channel == "email":
        to = (data.get("to") or "").strip()
        if not to:
            return jsonify({"error": "请填写收件人邮箱。"}), 400
    elif channel == "wechat":
        webhook = metrics_store.get_branding(company_id).get("wechat_webhook")
    else:
        return jsonify({"error": "不支持的发送渠道。"}), 400

    # Atomically claim the row BEFORE the network send: a concurrent double-click /
    # retried request / second tab loses the race here and cannot double-dun.
    claim = metrics_store.claim_dunning_for_send(company_id, msg_id)
    if claim is None:
        return jsonify({"error": "无权操作该草稿，或草稿不存在。"}), 404
    if claim.get("already_sent"):
        return jsonify({"error": "该催收消息已发送，请勿重复发送。"}), 409
    prior_state = claim.get("prior_state")

    if channel == "email":
        ok, err = delivery.send_email(to, "应收账款付款提醒", body)
    else:  # wechat (validated above)
        ok, err = delivery.send_wechat_webhook(webhook, body)

    did = metrics_store.record_delivery(
        channel, DELIVERY_SENT if ok else DELIVERY_FAILED,
        run_id=msg.get("run_id"), error=(None if ok else err))
    if not ok:
        # Delivery failed — release the claim so the human can retry.
        metrics_store.release_dunning_claim(company_id, msg_id, prior_state)
        return jsonify({"ok": False, "error": err or "发送失败"}), 502
    updated = metrics_store.finalize_dunning_sent(
        company_id, msg_id, channel=channel, delivery_id=did)
    return jsonify({"ok": True, "message": updated})


# ---------------------------------------------------------------------------
# 跨境财务 engines (三流合一 / 退税 / 发票审核 / 无票免税) — ONE shared, kind-parameterized
# surface. Mirrors /api/ar/* (auth + breaker + plan gate + upload screening +
# customer-safe payloads); the engines have NO LLM, so every number is the engine's.
# ---------------------------------------------------------------------------
def _cb_kind_or_404(kind):
    if not crossborder_orchestrator.is_kind(kind):
        return None
    return kind


@app.route("/api/crossborder/<kind>/config")
def crossborder_config(kind):
    """Customer-safe form/render config for a sub-tab (upload roles + summary cards)."""
    if not _current_customer():
        return jsonify({"error": "请先登录。"}), 401
    if not _cb_kind_or_404(kind):
        return jsonify({"error": "未知的核验类型。"}), 404
    return jsonify(crossborder_orchestrator.public_config(kind))


@app.route("/api/crossborder/<kind>/run", methods=["POST"])
@limiter.limit(config.run_rate_limit, key_func=_run_rate_key)
def crossborder_run(kind):
    """Start a 跨境财务 engine run on the uploaded documents. Clones /api/ar/run's
    auth + breaker + plan gate + upload screening, then dispatches _run_crossborder."""
    config.load_env()
    if not _cb_kind_or_404(kind):
        return jsonify({"error": "未知的核验类型。"}), 404
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再使用核验。"}), 401
    allowed, reason = platform_guard.check(customer["id"], customer.get("daily_cap_yuan"))
    if not allowed:
        return jsonify({"error": reason}), 503
    plan_ok, plan_msg, _code = _plan_gate(customer)
    if not plan_ok:
        return jsonify({"error": plan_msg}), 402

    cfg = crossborder_orchestrator.REGISTRY[kind]
    period_label = (request.form.get("period") or "").strip()

    role_files = []
    for role, field, required, cn in cfg["roles"]:
        f = request.files.get(field)
        if f and f.filename:
            role_files.append((role, cn, f))
        elif required:
            return jsonify({"error": f"请上传{cn}文件。"}), 400

    try:
        workflow_chassis.screen_uploads(role_files, config.MAX_UPLOAD_BYTES_PER_FILE)
    except workflow_chassis.UploadError as e:
        return jsonify({"error": e.message}), e.status

    job_id = uuid.uuid4().hex[:12]
    goal = (f"{cfg['label']} {period_label}").strip()
    memory = SharedMemory(job_id, store_dir=MEMORY_DIR, goal=goal,
                          output_dir=os.path.join(OUTPUT_DIR, job_id))
    JOBS[job_id] = memory

    # role_prefix so two same-named uploads can't collide (a 跨境财务 run takes several).
    files_by_role = workflow_chassis.save_role_uploads(
        role_files, os.path.join(UPLOAD_DIR, job_id), _inbox_safe_filename,
        role_prefix=True, memory=memory)

    company_id = run_id = None
    try:
        company_id = metrics_store.get_or_create_company(
            customer.get("email"),
            company_name=customer.get("company") or customer.get("name"))
        run_id = metrics_store.create_run(company_id, goal, kind=RUN_KIND_CROSSBORDER)
    except Exception as e:
        memory.log("system", f"企业大脑暂不可用（{e}）；继续运行。", type="info")

    memory.set_company_id(company_id)
    memory.set_run_id(run_id)

    thread = threading.Thread(
        target=_run_crossborder,
        kwargs=dict(memory=memory, kind=kind, files_by_role=files_by_role,
                    period_label=period_label, company_id=company_id, run_id=run_id,
                    account_id=customer["id"]),
        daemon=True)
    thread.start()
    return jsonify({"job_id": job_id, "run_id": run_id})


@app.route("/api/crossborder/<kind>/result/<int:run_id>")
def crossborder_result(kind, run_id):
    """One 跨境财务 run as a CUSTOMER-SAFE document (never ¥ COGS / models / raw activity)."""
    if not _cb_kind_or_404(kind):
        return jsonify({"error": "未知的核验类型。"}), 404
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    run = metrics_store.get_run(run_id)
    if not run:
        return jsonify({"error": "核验记录不存在。"}), 404
    if not company_id or run.get("company_id") != company_id:
        return jsonify({"error": "无权访问该核验。"}), 403

    has_pdf = os.path.isfile(metrics_store.report_pdf_path(company_id, run_id))
    report = metrics_store.get_crossborder_report(company_id, run_id) or {}
    out = {
        "id": run_id, "kind": kind, "status": run.get("status"),
        "started_at": run.get("started_at"), "finished_at": run.get("finished_at"),
        "label": crossborder_orchestrator.REGISTRY[kind]["label"],
        "summary_cards": crossborder_orchestrator.public_config(kind)["summary_cards"],
        "period_label": report.get("period_label", ""),
        "summary": report.get("summary", {}),
        "bridge": report.get("bridge", {}),
        "bridge_ok": report.get("bridge_ok", True),
        "exception_count": report.get("exception_count", 0),
        "has_pdf": has_pdf,
        "download_url": ("/api/reports/%s/download" % run_id) if has_pdf else None,
    }
    job_id = (run.get("report_path") or "").strip()
    if job_id and re.fullmatch(r"[A-Za-z0-9_-]+", job_id):
        memory = _load_job_memory(job_id)
        if memory is not None:
            snap = memory.snapshot()
            out["final_report"] = snap.get("final_report") or ""
            out["sources"] = snap.get("sources") or []
            out["sources_status"] = snap.get("sources_status")
    return jsonify(out)


@app.route("/api/crossborder/<kind>/reports")
def crossborder_reports_list(kind):
    """This account's 跨境财务 history for one engine kind (newest first)."""
    if not _cb_kind_or_404(kind):
        return jsonify({"error": "未知的核验类型。"}), 404
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"reports": []})
    return jsonify({"reports": metrics_store.list_crossborder_reports(company_id, kind)})


@app.route("/api/crossborder/<kind>/flags")
def crossborder_flags(kind):
    """One 跨境财务 engine's 不一致/异常 worklist (optionally one run / status)."""
    if not _cb_kind_or_404(kind):
        return jsonify({"error": "未知的核验类型。"}), 404
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"flags": []})
    run_id = request.args.get("run_id", type=int)
    status_filter = (request.args.get("status") or "").strip() or None
    return jsonify({"flags": metrics_store.list_crossborder_flags(
        company_id, engine_kind=kind, run_id=run_id, status=status_filter)})


@app.route("/api/crossborder/flags/<int:flag_id>/classify", methods=["POST"])
def crossborder_flag_classify(flag_id):
    """One-tap classify a 跨境财务 worklist flag (已核实 / 无需处理 / 待处理 / 转人工).
    Ownership enforced in the store; a cross-account id gets 404."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "功能暂不可用。"}), 503
    label = ((request.get_json(silent=True) or {}).get("label") or "").strip()
    if not label:
        return jsonify({"error": "请选择分类。"}), 400
    updated = metrics_store.classify_crossborder_flag(company_id, flag_id, label)
    if not updated:
        return jsonify({"error": "无权操作该条目，或条目不存在。"}), 404
    return jsonify({"ok": True, "flag": updated})


@app.route("/api/crossborder/<kind>/schedule", methods=["POST"])
@limiter.limit(config.run_rate_limit, key_func=_run_rate_key)
def crossborder_schedule(kind):
    """Create a 定时任务 that auto-runs this 跨境财务 engine on the uploaded role files and
    delivers the read-only report on cadence. 企业版-only (scheduled_delivery). The files are
    persisted (encrypted) and pinned to the job (fixed_file_paths = [{role,path}])."""
    config.load_env()
    if not _cb_kind_or_404(kind):
        return jsonify({"error": "未知的核验类型。"}), 404
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "公司大脑暂不可用。"}), 503
    allowed, refusal = _scheduling_plan_gate(customer)   # 企业版-only
    if not allowed:
        return refusal

    cfg = crossborder_orchestrator.REGISTRY[kind]
    name_cn = (request.form.get("name") or cfg["label"]).strip() or cfg["label"]
    cron_expr = (request.form.get("cron") or "").strip()
    if not _valid_cron(cron_expr):
        return jsonify({"error": "频率无效（cron 表达式无法解析）。"}), 400
    channels = _clean_channels((request.form.get("channels") or "").split(","))
    if not channels:
        return jsonify({"error": "请至少选择一个送达渠道。"}), 400

    role_files = []
    for role, field, required, cn in cfg["roles"]:
        f = request.files.get(field)
        if f and f.filename:
            role_files.append((role, cn, f))
        elif required:
            return jsonify({"error": f"请上传{cn}文件（定时任务需要固定的数据文件）。"}), 400

    try:
        workflow_chassis.screen_uploads(role_files, config.MAX_UPLOAD_BYTES_PER_FILE)
    except workflow_chassis.UploadError as e:
        return jsonify({"error": e.message}), e.status

    # Persist the role files to a STABLE per-schedule dir (not an ephemeral run dir) so
    # every fire re-reads the same pinned, encrypted files. role_prefix avoids collisions.
    sched_dir = os.path.join(UPLOAD_DIR, "cbsched", uuid.uuid4().hex[:16])
    files_by_role = workflow_chassis.save_role_uploads(
        role_files, sched_dir, _inbox_safe_filename, role_prefix=True)
    fixed = [{"role": role, "path": path} for role, (path, _n) in files_by_role.items()]

    job_id = metrics_store.create_scheduled_job(
        company_id, name_cn, cron_expr,
        source_mode=SOURCE_FIXED_FILES, fixed_file_paths=fixed,
        delivery_channels=channels, engine_kind=kind, active=True)
    if not job_id:
        import shutil
        try:
            shutil.rmtree(sched_dir)        # don't orphan the files we just wrote
        except OSError:
            pass
        return jsonify({"error": "定时任务创建失败。"}), 400
    SCHEDULER.reload()
    return jsonify({"ok": True, "job_id": job_id,
                    "jobs": _jobs_payload(company_id, customer)})


# ---- Report feedback (Phase 6 feedback loop) ------------------------------
@app.route("/api/feedback", methods=["POST"])
def submit_feedback():
    """Record one 👍/👎 (+ optional comment) on a single report section. Login is
    required, and a run id (when supplied) MUST belong to the requesting account's
    company — a cross-account run id is rejected, never written."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录后再反馈。"}), 401
    if not company_id:
        return jsonify({"error": "反馈功能暂不可用。"}), 503
    data = request.get_json(silent=True) or {}
    vote = (data.get("vote") or "").strip()
    if vote not in VOTE_VALUES:
        return jsonify({"error": "无效的反馈类型。"}), 400
    section_title = (data.get("section_title") or "").strip()
    comment = (data.get("comment") or "").strip()
    run_id = data.get("run_id")
    try:
        run_id = int(run_id) if run_id not in (None, "", 0, "0") else None
    except (TypeError, ValueError):
        run_id = None
    if run_id is not None:
        run = metrics_store.get_run(run_id)
        if not run or run.get("company_id") != company_id:
            return jsonify({"error": "无权对该报告反馈。"}), 403
    fid = metrics_store.record_feedback(company_id, run_id, section_title, vote, comment)
    if not fid:
        return jsonify({"error": "反馈未能保存。"}), 400
    # A 👎 whose comment starts with "以后…" is a candidate for a STANDING preference;
    # the UI surfaces a one-click "存为长期偏好" button for it.
    preference_candidate = (vote == VOTE_DOWN and comment.startswith("以后"))
    return jsonify({"ok": True, "id": fid, "preference_candidate": preference_candidate})


@app.route("/api/feedback/save-preference", methods=["POST"])
def feedback_save_preference():
    """Promote a 👎 comment (e.g. "以后把退款放第一节") into a standing report
    preference, so the NEXT run's memory context picks it up automatically. Login
    required; the feedback row must belong to the requesting account's company."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "暂不可用。"}), 503
    data = request.get_json(silent=True) or {}
    fb = metrics_store.get_feedback(data.get("id"))
    if not fb or fb.get("company_id") != company_id:
        return jsonify({"error": "未找到该反馈。"}), 404
    instruction = (fb.get("comment") or "").strip()
    if not instruction:
        return jsonify({"error": "该反馈没有可保存的说明。"}), 400
    pref_id = metrics_store.add_report_preference(company_id, instruction)
    return jsonify({"ok": True, "preference_id": pref_id,
                    "preferences": metrics_store.list_report_preferences(company_id)})


# ---- Founder feedback dashboard (Phase 6) — gated by $ADMIN_EMAILS --------






# ---- Platform spend circuit breaker (Phase 8) — gated by $ADMIN_EMAILS -----




# ---- Phase 9 admin: orders & refunds, fapiao worklist, reconciliation ------
# All three share the breaker page's plain server-rendered style and the same
# $ADMIN_EMAILS gate; every dynamic value is escaped.
















# ---------------------------------------------------------------------------
# ONBOARDING WIZARD (Phase 10) — first login → first finished report in 5 steps.
#
# Every step has its own endpoint; completing/skipping a step writes ONE
# onboarding_events row (the funnel + the wizard's resumable state both derive
# from that log). Step 4 reuses the EXACT interactive run pipeline (billed,
# breaker- and plan-gated, live feed via /api/status); step 5 creates the
# standing Monday-08:00 weekly job.
# ---------------------------------------------------------------------------
ONBOARDING_FIRST_GOAL = ("生成第一份经营周报：总结各渠道核心指标、环比变化与异常，"
                         "并给出下周建议。")
ONBOARDING_WEEKLY_JOB_NAME = "每周经营周报"
# Monday 08:00 (the scheduler runs Asia/Shanghai). The weekday is NAMED, not
# numeric, on purpose: APScheduler's from_crontab numbers day_of_week 0=Monday
# (NOT the crontab standard 0=Sunday), so the old "0 8 * * 1" silently fired
# TUESDAY mornings — found by the stateless next_run_at (redesign Phase 5/B1).
# "mon" means Monday under both conventions.
ONBOARDING_WEEKLY_CRON = "0 8 * * mon"


def _onboarding_ctx():
    """(customer, company_id) for wizard routes, or (None, None) when logged out."""
    return _brain_company()


def _onboarding_state_payload(customer, company_id):
    """The wizard's resumable state + step-1 prefills + step-2/3 data context."""
    state = metrics_store.onboarding_state(customer["id"])
    profile = metrics_store.get_profile(company_id) if company_id else {}
    state["company_name"] = (profile.get("company_name")
                             or customer.get("company") or "").strip()
    state["industry"] = (profile.get("industry") or "").strip()
    state["kpi_mappings"] = (profile.get("kpi_mappings")
                             if isinstance(profile.get("kpi_mappings"), list) else [])
    latest = metrics_store.latest_upload_dir(company_id) if company_id else None
    state["data_files"] = [os.path.basename(p)
                           for p in metrics_store.list_files(latest)] if latest else []
    state["demo_file_name"] = onboarding.DEMO_FILE_NAME
    return state


@app.route("/api/onboarding/state")
def onboarding_state_route():
    """Where the wizard should resume (or whether to auto-open it at all)."""
    customer, company_id = _onboarding_ctx()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    return jsonify(_onboarding_state_payload(customer, company_id))


@app.route("/api/onboarding/start", methods=["POST"])
def onboarding_start():
    """The wizard opened — record the funnel's denominator event (once)."""
    customer, company_id = _onboarding_ctx()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    state = metrics_store.onboarding_state(customer["id"])
    if not state["started"]:
        metrics_store.record_onboarding_event(customer["id"], 0, ONBOARDING_STARTED)
    return jsonify(_onboarding_state_payload(customer, company_id))


@app.route("/api/onboarding/skip", methods=["POST"])
def onboarding_skip():
    """Skip one step (every step is skippable; skipping step 6 ends the wizard)."""
    customer, company_id = _onboarding_ctx()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    data = request.get_json(silent=True) or {}
    try:
        step = int(data.get("step"))
    except (TypeError, ValueError):
        return jsonify({"error": "无效的步骤。"}), 400
    if not 1 <= step <= ONBOARDING_LAST_STEP:
        return jsonify({"error": "无效的步骤。"}), 400
    metrics_store.record_onboarding_event(customer["id"], step, ONBOARDING_SKIPPED)
    return jsonify(_onboarding_state_payload(customer, company_id))


@app.route("/api/onboarding/company", methods=["POST"])
def onboarding_company():
    """Step 1 公司信息 — name + industry (the industry selects the template pack
    used by every later run, via the company profile)."""
    customer, company_id = _onboarding_ctx()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "公司档案暂不可用。"}), 503
    data = request.get_json(silent=True) or {}
    company_name = (data.get("company_name") or "").strip()
    industry = (data.get("industry") or "").strip()
    if not company_name:
        return jsonify({"error": "请填写公司名称。"}), 400
    metrics_store.merge_profile(company_id, {"company_name": company_name,
                                             "industry": industry})
    metrics_store.record_onboarding_event(customer["id"], 1, ONBOARDING_COMPLETED)
    return jsonify(_onboarding_state_payload(customer, company_id))


def _onboarding_data_response(customer, company_id, file_name, headers):
    out = _onboarding_state_payload(customer, company_id)
    out["file_name"] = file_name
    out["headers"] = headers
    out["kpi_guesses"] = onboarding.guess_kpi_mappings(headers)
    return jsonify(out)


@app.route("/api/onboarding/upload", methods=["POST"])
def onboarding_upload():
    """Step 2 上传数据 — one spreadsheet into a persisted upload batch (the same
    place /api/run + scheduled jobs read), with the Phase 8 upload guards."""
    customer, company_id = _onboarding_ctx()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "公司档案暂不可用。"}), 503
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"error": "请选择一个数据文件（Excel/CSV）。"}), 400
    head = f.stream.read(16)
    f.stream.seek(0, os.SEEK_END)
    size = f.stream.tell()
    f.stream.seek(0)
    if security.looks_executable(head):
        return jsonify({"error": "文件 “%s” 看起来是可执行程序，已拒绝上传。" % f.filename}), 400
    if size > config.MAX_UPLOAD_BYTES_PER_FILE:
        max_mb = config.MAX_UPLOAD_BYTES_PER_FILE // (1024 * 1024)
        return jsonify({"error": "文件超过单个文件 %d MB 的上限。" % max_mb}), 400
    ext = os.path.splitext(f.filename)[1].lower()
    # CJK-safe (the name echoes through the wizard + KPI step + 数据收件箱).
    safe_name = _inbox_safe_filename(f.filename, fallback="数据文件" + (ext or ".csv"))
    batch_dir = metrics_store.new_upload_batch_dir(company_id)
    path = os.path.join(batch_dir, safe_name)
    f.save(path)
    headers = onboarding.read_table_headers(path)
    crypto.encrypt_file_in_place(path)           # at-rest, like every upload
    metrics_store.record_onboarding_event(customer["id"], 2, ONBOARDING_COMPLETED)
    return _onboarding_data_response(customer, company_id, safe_name, headers)


@app.route("/api/onboarding/demo-data", methods=["POST"])
def onboarding_demo_data():
    """Step 2 用示例数据体验 — stage the bundled demo CSV as if it were uploaded."""
    customer, company_id = _onboarding_ctx()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "公司档案暂不可用。"}), 503
    try:
        staged = onboarding.stage_demo_data(company_id)
    except FileNotFoundError:
        return jsonify({"error": "示例数据暂不可用。"}), 503
    metrics_store.record_onboarding_event(customer["id"], 2, ONBOARDING_COMPLETED)
    return _onboarding_data_response(customer, company_id,
                                     staged["file_name"], staged["headers"])


@app.route("/api/onboarding/kpi-confirm", methods=["POST"])
def onboarding_kpi_confirm():
    """Step 3 KPI 列名确认 — save the (possibly edited) guesses as the standing
    KPI mappings in the company brain; every later run maps columns through them."""
    customer, company_id = _onboarding_ctx()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "公司档案暂不可用。"}), 503
    data = request.get_json(silent=True) or {}
    mappings = _clean_kpi_mappings(data.get("kpi_mappings"))
    metrics_store.merge_profile(company_id, {"kpi_mappings": mappings})
    metrics_store.record_onboarding_event(customer["id"], 3, ONBOARDING_COMPLETED)
    state = _onboarding_state_payload(customer, company_id)
    state["saved_mappings"] = len(mappings)
    return jsonify(state)


def _run_wizard_team(memory, customer_id, company_id, run_id, industry_key):
    """The step-5 background runner: the normal team run, then — only on a
    SUCCEEDED run — the step-5 funnel event (the wow moment actually happened)."""
    _run_team(memory, customer_id, company_id, run_id, industry_key)
    try:
        run = metrics_store.get_run(run_id) if run_id else None
        if run and run.get("status") == RUN_SUCCEEDED:
            metrics_store.record_onboarding_event(customer_id, 5,
                                                  ONBOARDING_COMPLETED)
    except Exception:
        pass


@app.route("/api/onboarding/generate", methods=["POST"])
@limiter.limit(config.run_rate_limit, key_func=_run_rate_key)
def onboarding_generate():
    """Step 5 自动生成第一份报告 — run the team over the latest staged data batch
    through the SAME gates + billing as any interactive run. Returns {job_id};
    the wizard polls /api/status/<job_id> for the live agent feed."""
    config.load_env()
    customer, company_id = _onboarding_ctx()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "公司档案暂不可用。"}), 503
    allowed, reason = platform_guard.check(customer["id"],
                                           customer.get("daily_cap_yuan"))
    if not allowed:
        return jsonify({"error": reason}), 503
    # B8 — the plan-aware gate (locked / free cost-cap / quota) replaces the
    # old "余额不足，请先充值" check: a subscriber's first report must never be
    # blocked by the invisible demo credit, and customers are never told to 充值.
    plan_ok, plan_msg, _gate_code = _plan_gate(customer)
    if not plan_ok:
        return jsonify({"error": plan_msg}), 402

    latest = metrics_store.latest_upload_dir(company_id)
    files = metrics_store.list_files(latest) if latest else []
    if not files:
        return jsonify({"error": "还没有数据：请先上传文件或选择「用示例数据体验」。"}), 400

    job_id = "onboard-" + uuid.uuid4().hex[:10]
    memory = SharedMemory(job_id, store_dir=MEMORY_DIR, goal=ONBOARDING_FIRST_GOAL,
                          output_dir=os.path.join(OUTPUT_DIR, job_id))
    JOBS[job_id] = memory
    for path in files:
        try:
            # Staged batches are encrypted at rest — parse a plaintext temp copy.
            with crypto.materialize_plaintext(path) as plain:
                doc = parse_file(plain)
            doc["name"] = os.path.basename(path)
            memory.add_document(doc)
            memory.log("system", "Received file: %s (%s chars)."
                       % (doc["name"], format(doc["chars"], ",")), type="info")
        except Exception:
            pass  # one unreadable file must not abort the first-report run
    memory.log("system", "新手引导：开始生成第一份报告。", type="info")

    try:
        run_id = metrics_store.create_run(company_id, ONBOARDING_FIRST_GOAL)
    except Exception:
        run_id = None
    industry_key = _resolve_industry(None, company_id)

    thread = threading.Thread(
        target=_run_wizard_team,
        args=(memory, customer["id"], company_id, run_id, industry_key), daemon=True)
    thread.start()
    return jsonify({"job_id": job_id})


@app.route("/api/onboarding/schedule", methods=["POST"])
def onboarding_schedule():
    """Step 6 开启每周自动送达 — ONE click creates (or re-points) the standing
    Monday-08:00 weekly job with the chosen delivery channels. Plan-gated per
    D3: a non-企业版 account gets the structured 402 the wizard renders as the
    upgrade explainer (it used to silently create the job)."""
    customer, company_id = _onboarding_ctx()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "公司档案暂不可用。"}), 503
    allowed, refusal = _scheduling_plan_gate(customer)
    if not allowed:
        return refusal
    data = request.get_json(silent=True) or {}
    channels = _clean_channels(data.get("channels")) or ["email"]

    # Idempotent: a second click updates the existing wizard job, never
    # duplicates. Matched by NAME ONLY — matching on cron too meant a legacy
    # row (pre Monday-cron fix, "0 8 * * 1") slipped past the dedupe and one
    # wizard click created a SECOND weekly job (double weekly billing). The
    # update also re-points the cron, so any legacy Tuesday row is healed here
    # as well as by migration 0005.
    existing = [j for j in metrics_store.list_scheduled_jobs(company_id)
                if j["name_cn"] == ONBOARDING_WEEKLY_JOB_NAME]
    if existing:
        job_id = existing[0]["id"]
        metrics_store.update_scheduled_job(company_id, job_id,
                                           cron_expr=ONBOARDING_WEEKLY_CRON,
                                           delivery_channels=channels, active=True)
    else:
        job_id = metrics_store.create_scheduled_job(
            company_id, ONBOARDING_WEEKLY_JOB_NAME, ONBOARDING_WEEKLY_CRON,
            goal_template="生成上周经营周报",
            source_mode=SOURCE_LATEST_UPLOAD,
            delivery_channels=channels,
            active=True,
        )
    SCHEDULER.reload()
    metrics_store.record_onboarding_event(customer["id"], 6, ONBOARDING_COMPLETED)
    state = _onboarding_state_payload(customer, company_id)
    state["job_id"] = job_id
    state["channels"] = channels
    return jsonify(state)


# ---------------------------------------------------------------------------
# HELP CENTER, CHANGELOG & SUPPORT (Phase 10)
# ---------------------------------------------------------------------------
_PUBLIC_CSS = (
    # Explicit light theme: these pages must look the same regardless of the
    # browser's prefers-color-scheme (no UA dark-mode surprises).
    "html{background:#fff;color-scheme:light}"
    "body{font-family:system-ui,'PingFang SC','Microsoft YaHei',Arial,sans-serif;"
    "background:#fff;"
    "max-width:780px;margin:0 auto;padding:28px 18px 90px;color:#1f2937;line-height:1.75}"
    "h1{font-size:24px;margin:8px 0 4px}h2{font-size:18px;margin:26px 0 8px}"
    "h3{font-size:15px;margin:18px 0 6px}"
    "p{margin:8px 0}ul,ol{margin:8px 0;padding-left:22px}li{margin:4px 0}"
    "code{background:#f3f4f6;border-radius:5px;padding:1px 6px;font-size:13px}"
    "a{color:#1d6f5c}hr{border:0;border-top:1px solid #e5e7eb;margin:22px 0}"
    "blockquote{border-left:3px solid #1D9E75;margin:10px 0;padding:2px 12px;color:#4b5563}"
    ".topnav{display:flex;gap:10px;flex-wrap:wrap;align-items:center;"
    "border-bottom:1px solid #e5e7eb;padding-bottom:12px;margin-bottom:10px;font-size:14px}"
    ".topnav a{text-decoration:none;padding:5px 10px;border-radius:8px;border:1px solid #e5e7eb}"
    ".topnav a.active{background:#1D9E75;border-color:#1D9E75;color:#fff}"
    ".topnav .home{margin-left:auto}"
    ".support-fab{position:fixed;right:22px;bottom:22px;background:#1D9E75;color:#fff;"
    "border:0;border-radius:999px;padding:12px 18px;font-size:14px;cursor:pointer;"
    "box-shadow:0 6px 18px rgba(0,0,0,.18)}"
    ".support-pop{position:fixed;right:22px;bottom:74px;width:300px;background:#fff;"
    "border:1px solid #e5e7eb;border-radius:14px;padding:16px;"
    "box-shadow:0 12px 32px rgba(0,0,0,.16);display:none}"
    ".support-pop.open{display:block}"
    ".support-pop h3{margin:0 0 8px;font-size:15px}"
    ".support-pop textarea{width:100%;box-sizing:border-box;height:74px;border:1px solid #d1d5db;"
    "border-radius:8px;padding:7px;font-size:13px;resize:vertical}"
    ".support-pop input{width:100%;box-sizing:border-box;border:1px solid #d1d5db;"
    "border-radius:8px;padding:7px;font-size:13px;margin-top:6px}"
    ".support-pop button{margin-top:8px;background:#1f2937;color:#fff;border:0;"
    "padding:8px 12px;border-radius:8px;font-size:13px;cursor:pointer}"
    ".support-qr{width:128px;height:128px;border:1px dashed #d1d5db;border-radius:10px;"
    "display:flex;align-items:center;justify-content:center;color:#9ca3af;"
    "font-size:12px;text-align:center;margin:6px 0}"
    ".support-ok{color:#047857;font-size:13px;margin-top:6px}"
)


def _support_widget_html():
    """The floating 联系支持 button + popup (企业微信 QR + mailto + a message form
    that logs to /api/support). Self-contained; embedded on every public page."""
    qr_url = config.support_wechat_qr_url()
    qr = ('<img class="support-qr" src="%s" alt="企业微信群二维码" '
          'style="object-fit:contain">' % _h(qr_url)) if qr_url else \
         '<div class="support-qr">企业微信群二维码<br>(待配置 SUPPORT_WECHAT_QR_URL)</div>'
    email = config.support_email()
    mailto = ('<p style="font-size:13px;margin:6px 0">邮件：<a href="mailto:%s">%s</a></p>'
              % (_h(email), _h(email))) if email else ""
    return (
        '<button class="support-fab" id="supportFab" type="button">💬 联系支持</button>'
        '<div class="support-pop" id="supportPop">'
        '<h3>联系支持</h3>'
        '<p style="font-size:13px;margin:4px 0">扫码加入企业微信支持群：</p>'
        + qr + mailto +
        '<form id="supportForm">'
        '<textarea id="supportMsg" placeholder="或者在这里留言，我们会尽快回复…"></textarea>'
        '<input id="supportEmail" type="email" placeholder="你的邮箱（选填，便于回复）">'
        '<button type="submit">发送留言</button>'
        '<div class="support-ok" id="supportOk" hidden>已收到，我们会尽快联系你。</div>'
        '</form></div>'
        "<script>(function(){"
        "var fab=document.getElementById('supportFab'),pop=document.getElementById('supportPop');"
        "fab.addEventListener('click',function(){pop.classList.toggle('open');});"
        "document.getElementById('supportForm').addEventListener('submit',function(e){"
        "e.preventDefault();"
        "var msg=document.getElementById('supportMsg').value.trim();if(!msg)return;"
        "fetch('/api/support',{method:'POST',headers:{'Content-Type':'application/json'},"
        "body:JSON.stringify({message:msg,email:document.getElementById('supportEmail').value,"
        "page:location.pathname})}).then(function(){"
        "document.getElementById('supportOk').hidden=false;"
        "document.getElementById('supportMsg').value='';});});"
        "})();</script>"
    )


def _public_page(title, body_html, active=None, extra_nav=""):
    """A standalone server-rendered page (help docs, changelog) with the shared
    top nav + the floating 联系支持 widget."""
    nav_links = "".join(
        '<a href="/help/%s"%s>%s</a>'
        % (d["slug"], ' class="active"' if d["slug"] == active else "", _h(d["title"]))
        for d in helpdocs.list_help_docs())
    nav = ('<nav class="topnav">' + nav_links
           + '<a href="/changelog"%s>更新日志</a>'
             % (' class="active"' if active == "changelog" else "")
           + extra_nav
           + '<a class="home" href="/">← 返回控制台</a></nav>')
    return Response(
        "<!doctype html><html lang=zh><head><meta charset=utf-8>"
        "<meta name=viewport content='width=device-width, initial-scale=1'>"
        "<title>" + _h(title) + " · " + _h(config.product_name()) + "</title>"
        "<style>" + _PUBLIC_CSS + "</style></head><body>"
        + nav + body_html + _support_widget_html() + "</body></html>",
        mimetype="text/html; charset=utf-8")


@app.route("/help")
def help_index():
    """The help center's landing page → the 快速上手 doc."""
    return redirect("/help/quickstart")


@app.route("/help/<slug>")
def help_doc(slug):
    """One markdown help doc, rendered server-side. Unknown slug → 404."""
    md = helpdocs.load_help_doc(slug)
    if md is None:
        return Response("404 — 没有这篇帮助文档。", status=404,
                        mimetype="text/plain; charset=utf-8")
    title = helpdocs.help_doc_title(slug) or "帮助"
    return _public_page(title, helpdocs.render_markdown(md), active=slug)


@app.route("/changelog")
def changelog_page():
    """CHANGELOG.md rendered for users. Viewing it CLEARS the 新功能 badge for
    the logged-in account (that is the acceptance behaviour)."""
    md = helpdocs.load_changelog()
    customer = _current_customer()
    if customer:
        latest = helpdocs.latest_changelog_id(md)
        if latest:
            metrics_store.set_changelog_seen(customer["id"], latest)
    return _public_page("更新日志", helpdocs.render_markdown(md), active="changelog")


@app.route("/api/changelog/state")
def changelog_state():
    """{latest, seen, has_new} — drives the 新功能 badge in the SPA menu."""
    latest = helpdocs.latest_changelog_id()
    customer = _current_customer()
    seen = metrics_store.get_changelog_seen(customer["id"]) if customer else None
    has_new = bool(customer and latest and seen != latest)
    return jsonify({"latest": latest, "seen": seen, "has_new": has_new})


@app.route("/api/support", methods=["POST"])
@limiter.limit(config.auth_rate_limit)
def support_request():
    """Log one 联系支持 message (works logged-in or out) + best-effort admin
    alert. The message is stored verbatim and ALWAYS escaped on render."""
    data = request.get_json(silent=True) or {}
    message = (data.get("message") or "").strip()
    if not message:
        return jsonify({"error": "请填写留言内容。"}), 400
    email = (data.get("email") or "").strip()
    if email and not _valid_email(email):
        return jsonify({"error": "请填写有效的邮箱。"}), 400
    customer = _current_customer()
    rid = metrics_store.record_support_request(
        (customer or {}).get("id"), email or (customer or {}).get("email"),
        message, page=(data.get("page") or "").strip() or None)
    if not rid:
        return jsonify({"error": "留言未能保存，请稍后再试。"}), 400
    try:
        who = (customer or {}).get("email") or email or "匿名访客"
        alerts.send_admin_alert(
            "新的支持请求 #%s" % rid,
            "来自：%s\n页面：%s\n\n%s" % (who, data.get("page") or "-", message[:500]))
    except Exception:
        pass  # the DB row is the system of record; the alert is best-effort
    return jsonify({"ok": True, "id": rid})


# ---------------------------------------------------------------------------
# ADMIN OPS DASHBOARD (Phase 10) — the business in one screen.
# ---------------------------------------------------------------------------










# ---- Onboarding import (导入历史数据) -------------------------------------
class _ImportUploadRejected(ValueError):
    """A friendly, customer-facing refusal raised by _parse_import_files."""


def _parse_import_files(files):
    """Save & parse up to IMPORT_MAX_FILES uploaded spreadsheets into [(name, text)].
    Skips empties; truncates the list at the cap. Reused by estimate + start.

    Same upload guards as /api/run (the import path used to have NEITHER): each
    file is size-capped and magic-byte-checked BEFORE anything is written, and
    names go through the CJK-safe sanitizer — they echo back in the estimate
    and progress UI, so 六月销售明细.csv must not degrade to "csv". A rejected
    file raises _ImportUploadRejected with the friendly message."""
    checked = []
    max_mb = config.MAX_UPLOAD_BYTES_PER_FILE // (1024 * 1024)
    for f in files[:IMPORT_MAX_FILES]:
        if not f or not f.filename:
            continue
        head = f.stream.read(16)
        f.stream.seek(0, os.SEEK_END)
        size = f.stream.tell()
        f.stream.seek(0)
        if security.looks_executable(head):
            raise _ImportUploadRejected(f"文件 “{f.filename}” 看起来是可执行程序，已拒绝上传。")
        if size > config.MAX_UPLOAD_BYTES_PER_FILE:
            raise _ImportUploadRejected(f"文件 “{f.filename}” 超过单个文件 {max_mb} MB 的上限。")
        checked.append(f)

    # The on-disk copies exist only so parse_file can read them — the returned
    # (name, text) pairs carry everything estimate/import use afterwards. Always
    # delete the temp dir before returning: estimate calls used to leave up to
    # 12×25MB behind PER CALL (a logged-in disk-DoS, Phase 7 A2).
    import_dir = os.path.join(UPLOAD_DIR, "import_" + uuid.uuid4().hex[:8])
    os.makedirs(import_dir, exist_ok=True)
    out = []
    try:
        for f in checked:
            safe_name = _inbox_safe_filename(f.filename)
            path = os.path.join(import_dir, safe_name)
            f.save(path)
            doc = parse_file(path)
            out.append((doc.get("name") or safe_name, doc.get("text") or ""))
    finally:
        shutil.rmtree(import_dir, ignore_errors=True)
    return out


@app.route("/api/company-brain/import/estimate", methods=["POST"])
@limiter.limit(config.upload_rate_limit, key_func=_run_rate_key)
def brain_import_estimate():
    """Size up an import BEFORE running it. Customers see file count + a rough
    duration — the ¥ figures (internal COGS) are founder-only: raw model cost
    is machinery and never reaches a customer screen (plan §2.1/.5)."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    try:
        parsed = _parse_import_files(request.files.getlist("files"))
    except _ImportUploadRejected as e:
        return jsonify({"error": str(e)}), 400
    if not parsed:
        return jsonify({"error": "请上传至少一个文件。"}), 400
    total, items = 0.0, []
    for name, text in parsed:
        in_tok = max(1, len(text) // 4)
        c = config.cost_cny(config.extraction_model(), in_tok, IMPORT_EST_OUTPUT_TOKENS)
        total += c
        items.append({"name": name, "chars": len(text), "cost": round(c, 4)})
    out = {"file_count": len(parsed),
           "estimated_seconds": IMPORT_EST_SECONDS_PER_FILE * len(parsed),
           "estimated_cost": round(total, 4), "files": items}
    if not _is_admin(customer):
        out.pop("estimated_cost")
        for item in out["files"]:
            item.pop("cost")
    return jsonify(out)


@app.route("/api/company-brain/import", methods=["POST"])
@limiter.limit(config.upload_rate_limit, key_func=_run_rate_key)
def brain_import_start():
    """Kick off the back-fill in a background thread; returns a job_id to poll."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "公司大脑暂不可用。"}), 503
    # B8 — plan-aware gate: a subscriber's history import is never blocked by
    # the invisible balance (cost still metered; the free trial keeps its
    # balance cost cap, which is what actually bounds an import's spend).
    plan_ok, plan_msg, _gate_code = _plan_gate(customer)
    if not plan_ok:
        return jsonify({"error": plan_msg}), 402
    try:
        parsed = _parse_import_files(request.files.getlist("files"))
    except _ImportUploadRejected as e:
        return jsonify({"error": str(e)}), 400
    if not parsed:
        return jsonify({"error": "请上传至少一个文件。"}), 400
    # Phase 8 — the wizard's step ④ 导入历史数据 reuses this endpoint and marks
    # itself with onboarding=1, so ONLY wizard-context imports write the step-4
    # funnel event (mirroring _run_wizard_team vs _run_team: a later import
    # from the 企业大脑 page must not create funnel rows — that would put
    # never-onboarded accounts into the funnel's denominator).
    onboarding_step = bool((request.form.get("onboarding") or "").strip())
    job_id = uuid.uuid4().hex[:12]
    job = {
        "job_id": job_id,
        "company_id": company_id,    # ownership gate for the progress poll
        "status": "running",          # running | done | stopped_budget
        "total": len(parsed),
        "done": 0,
        "cost": 0.0,
        "files": [{"name": name, "status": "pending", "metrics": 0}
                  for name, _ in parsed],
    }
    IMPORT_JOBS[job_id] = job
    thread = threading.Thread(
        target=_run_import_job,
        args=(job, customer["id"], company_id, parsed),
        kwargs={"onboarding_step": onboarding_step}, daemon=True)
    thread.start()
    return jsonify({"job_id": job_id})


@app.route("/api/company-brain/import/<job_id>")
def brain_import_status(job_id):
    """Progress poll. Login + ownership gated (jobs are per-company), and the
    running ¥ tally is founder-only — customers see counts, never model cost.
    IMPORT_JOBS is in-memory, so after a server restart polls get a plain 404
    (the frontend treats that as "job gone", not an error loop)."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    job = IMPORT_JOBS.get(job_id)
    if job is None or job.get("company_id") != company_id:
        # Same 404 for "never existed" and "not yours" — no existence oracle.
        return jsonify({"error": "未知的导入任务。"}), 404
    out = dict(job)
    out.pop("company_id", None)  # internal bookkeeping, not payload
    if not _is_admin(customer):
        out.pop("cost", None)
    return jsonify(out)


def _run_import_job(job, customer_id, company_id, files, llm=None,
                    onboarding_step=False):
    """Back-fill worker: for each parsed (name, text), run ONLY the cheap
    metric-extraction path (Haiku + extract_metrics_to_db) and store the numbers in
    the company brain — NOT the full report pipeline. Every model call is billed to
    the account through the SAME path as a normal run, and the job stops cleanly the
    moment the balance is spent (BudgetExceededError). `llm` is an injection seam for
    tests; production builds the real wired router.

    `onboarding_step` marks a wizard-context import (step ④ 导入历史数据,
    Phase 8): when the job actually finishes SUCCEEDED, the step-4 funnel event
    is recorded — succeeded-only, like the generate step, for funnel honesty
    (the skip path is the wizard's existing /api/onboarding/skip)."""
    # run_kind="import": a back-fill never rides a 单次报告 credit (Phase 8 A1),
    # so the free trial's balance cap keeps bounding what an import may spend.
    base_bill = _make_biller(customer_id, run_kind=RUN_KIND_IMPORT)

    def biller(model, input_tokens, output_tokens):
        # Tally ¥ for the live per-job progress display, then bill for real.
        try:
            job["cost"] += config.cost_cny(model, input_tokens, output_tokens)
        except Exception:
            pass
        if base_bill:
            base_bill(model, input_tokens, output_tokens)  # may raise BudgetExceededError

    router = llm or ModelRouter(token_manager=TOKENS, cost_listener=biller)

    try:
        # kind="import": back-fills never eat the plan's report quota and never
        # appear in 历史报告 (Phase 6 B1).
        run_id = metrics_store.create_run(company_id, "历史数据导入 (historical import)",
                                          kind=RUN_KIND_IMPORT)
    except Exception:
        run_id = None

    final_status = RUN_SUCCEEDED
    for i, (name, text) in enumerate(files):
        fj = job["files"][i] if i < len(job["files"]) else None
        if fj:
            fj["status"] = "working"
        try:
            n = metrics_store.extract_metrics_to_db(text, company_id, run_id, llm=router)
            if fj:
                fj["status"] = "done"
                fj["metrics"] = n
        except BudgetExceededError:
            if fj:
                fj["status"] = "stopped_budget"
            job["status"] = "stopped_budget"
            final_status = RUN_STOPPED_BUDGET
            break
        except Exception as e:
            if fj:
                fj["status"] = "error"
                fj["error"] = str(e)
        job["done"] += 1

    try:
        if run_id:
            metrics_store.finish_run(run_id, final_status,
                                     total_cost_yuan=round(job["cost"], 4))
    except Exception:
        pass

    if onboarding_step and final_status == RUN_SUCCEEDED:
        try:
            metrics_store.record_onboarding_event(customer_id, 4,
                                                  ONBOARDING_COMPLETED)
        except Exception:
            pass

    if job["status"] == "running":
        job["status"] = "done"






# ---------------------------------------------------------------------------
# MODEL FUSION — run one prompt across several models, then fuse to the best answer
# ---------------------------------------------------------------------------
# A "council" of models each answer the same prompt; a fuser model then cross-
# checks them against one another (catching where one is wrong and another right)
# and returns one clean, reconciled answer. This is a showcase feature like the
# Chat bot — it uses the server's own provider keys, not a customer gateway key.


def _fuse_answers(prompt, answers, fuser, history=None):
    """Reconcile several model answers into one best result. Returns
    {"text", "by", "by_label", "note"} or None if every model failed. `history` is the
    prior conversation the candidates saw (the turns BEFORE `prompt`); pass it on a
    follow-up so the fuser judges with the same context, not a bare last message."""
    ok = [a for a in answers if a.get("ok")]
    if not ok:
        return None
    if len(ok) == 1:
        a = ok[0]
        return {"text": a["text"], "by": a["model"], "by_label": a["label"],
                "note": "Only one model returned an answer, so it's shown as-is."}

    # Choose the fuser. An explicit, live choice wins; "auto" prefers the configured
    # fuser fallback (Opus, or the domestic model under TEAM_MODEL_PRESET) when its
    # key is present, and falls back to the first model that answered.
    fallback = config.fuser_fallback_model()
    if fuser and fuser != "auto" and config.get_model(fuser) and providers.model_available(fuser):
        fuser_model = fuser
    elif providers.model_available(fallback):
        fuser_model = fallback
    else:
        fuser_model = ok[0]["model"]
    fuser_label = (config.get_model(fuser_model) or {}).get("label", fuser_model)

    transcript = "\n\n".join(
        f"### Candidate {i + 1} — from {a['label']}\n{a['text']}"
        for i, a in enumerate(ok))
    system = (
        "You are the Fusion judge. Several AI models were each given the SAME prompt. "
        "Return the single BEST answer by cross-checking the candidates against one "
        "another: where they agree, treat it as more reliable; where they disagree, "
        "reason out which is correct and discard the false claims; incorporate any "
        "good point one model caught that the others missed. Output one clean, "
        "self-contained answer for the user. Do NOT mention the candidates, the other "
        "models, or that any fusion happened — just give the best possible response."
    )
    # Give the fuser the SAME conversation context the candidates saw, so it can reconcile
    # a history-dependent follow-up (a pronoun, "再详细点", "那第二个方案呢") correctly instead
    # of judging a context-free last message.
    ctx = ""
    convo = "\n".join(f"{'用户' if h.get('role') == 'user' else '助手'}：{h.get('content', '')}"
                      for h in (history or []) if h.get("content"))
    if convo:
        ctx = f"Earlier turns in this conversation, for context:\n\n{convo}\n\n"
    user = (f"{ctx}The user's latest prompt was:\n\n{prompt}\n\n"
            f"Here are the candidate answers:\n\n{transcript}\n\n"
            "Now write the single best, fact-checked answer to the user's latest prompt.")
    fuse_messages = [{"role": "system", "content": system},
                     {"role": "user", "content": user}]
    try:
        r = providers.gateway_chat(fuser_model, fuse_messages, max_tokens=1600)
        # input/output tokens are returned so the caller can bill this fuser call.
        return {"text": r["text"], "by": fuser_model, "by_label": fuser_label,
                "note": f"Fused from {len(ok)} model answers.",
                "input_tokens": r["input_tokens"], "output_tokens": r["output_tokens"]}
    except (providers.ProviderKeyMissing, providers.LLMError):
        a = ok[0]  # fusion failed — fall back to the first successful answer
        return {"text": a["text"], "by": a["model"], "by_label": a["label"],
                "note": "The fuser was unavailable, so the first model's answer is shown."}


# ---------------------------------------------------------------------------
# Customer Fusion chat — sign-in-required, multi-turn, per-conversation memory.
# ---------------------------------------------------------------------------
# Unlike /api/fusion above (founder-only, single-shot, returns ¥), this is the
# customer-facing chatbot: it requires login, persists each conversation (encrypted
# at rest), and is FREE — COGS is billed to the account but never the balance. Cost is
# bounded by a PER-ACCOUNT rate limit, a free-vs-paid model split, the per-account ¥
# cap, and the platform spend breaker. Model NAMES are shown by design (the picker +
# the per-model voices), but per-¥ cost / tokens are never returned to a customer.
# The model list below stays public (no login) — it's only names, no pricing.
@app.route("/api/fusion/models", methods=["GET"])
def fusion_models():
    """Public model list for the Fusion picker — names only, NO ¥ pricing (that stays
    founder-gated on /api/models). Text models only (the only kind that can be fused).
    Also returns the per-session council-size cap so the picker matches what the server
    will actually fan out: a PAID account gets the full cap, free/anonymous the free cap
    (this is what stops paid users being silently capped at the free council size)."""
    customer = _current_customer()
    full = bool(customer) and _fusion_full_tier(customer)
    cap = config.fusion_full_model_cap() if full else config.fusion_free_model_cap()
    out = [{"id": m["id"], "label": m["label"], "provider": m["provider"],
            "provider_label": config.PROVIDERS.get(m["provider"], {}).get("label", m["provider"]),
            "tier": m.get("tier", ""),
            # Whether this model can actually run now (its provider key is set). Lets
            # the picker default to working models + mark the rest — operational, not
            # pricing, so it stays out of the founder-only ¥ machinery.
            "available": providers.model_available(m["id"]),
            # Whether the model accepts image input — the picker badges these so a user with
            # an attached image knows which models can read it.
            "vision": config.model_has_vision(m["id"]),
            # Whether the "live web search" toggle reaches a real search for this model.
            "search": config.model_supports_web_search(m["id"])}
           for m in config.MODEL_CHOICES if m.get("kind", "text") == "text"]
    return jsonify({"models": out, "model_cap": cap,
                    "account_tier": "full" if full else "free"})


def _clamp_messages_chars(messages, max_chars):
    """Drop oldest turns until total content is under max_chars (cost guard for long
    anonymous chats). Always keeps the final (latest user) turn."""
    total = sum(len(m["content"]) for m in messages)
    i = 0
    while total > max_chars and i < len(messages) - 1:
        total -= len(messages[i]["content"])
        i += 1
    return messages[i:]


def _fusion_full_tier(customer):
    """True when the account gets the full Fusion fan-out: a PAID plan (basic/pro), or a
    founder/admin. Founders are never tier-clamped — they fan out across every model they
    configured, not just the cheap free allowlist (otherwise a selected model is silently
    dropped before the run). FREE customers get the cheaper model split. Best-effort: any
    lookup hiccup → free."""
    try:
        if _is_admin(customer):
            return True
        plan_code, _sub, _locked = metrics_store.effective_plan(customer["id"])
        return plan_code in ("basic", "pro")
    except Exception:  # noqa: BLE001 — a plan-lookup blip must never block a free chat
        return False


def _fusion_history_messages(prior):
    """Build the {role,content} model context from a conversation's stored turns:
    user turns + SUCCESSFUL assistant turns (the fused reply is the canonical assistant
    text). 'failed' assistant markers + empty turns are skipped so they never re-enter
    context."""
    out = []
    for m in prior:
        role = m.get("role")
        content = (m.get("content") or "").strip()
        if not content or role not in ("user", "assistant"):
            continue
        if role == "assistant" and m.get("status") != "ok":
            continue
        out.append({"role": role, "content": content})
    return out


def _fusion_normalize_alternation(messages):
    """Coerce an assembled chat context into the shape every provider's chat API
    requires: it must BEGIN with a user turn and STRICTLY ALTERNATE user/assistant. The
    assembled history can otherwise (a) hold a 'dangling' user turn — one whose models
    all failed, so its assistant turn was dropped by _fusion_history_messages — leaving
    two user turns in a row, or (b) begin on an assistant turn once the oldest turns are
    char-/count-clamped away. Anthropic-family models reject either with a 400, and
    because the bad shape is rebuilt every turn it can permanently wedge a conversation.
    Keep the most recent turns: walk newest→oldest, keeping a turn only when its role is
    the one strict alternation expects (the final turn must be the new user message),
    then restore chronological order and drop any leading assistant."""
    kept, expected = [], "user"
    for m in reversed(messages):
        if m.get("role") != expected:
            continue  # skip a turn that breaks alternation (a dangling user / stray asst)
        kept.append(m)
        expected = "assistant" if expected == "user" else "user"
    kept.reverse()
    if kept and kept[0].get("role") != "user":
        kept.pop(0)  # never begin the context on an assistant turn
    return kept


def _fusion_pick_models(models, tier):
    """Resolve a requested model list into the actual fan-out for `tier` ('free'|'full'):
    keep text models + dedup, then apply the FREE model-split (clamp to the cheap
    allowlist; fall back to the default free set if the client sent only premium models)
    or the FULL cap. Returns (picked, fuser_override) — fuser_override forces a cheap
    reconciler on the free tier, else None."""
    picked, seen = [], set()
    for mid in (models or []):
        if mid in seen:
            continue
        if config.get_model(mid) and config.is_text_model(mid):
            seen.add(mid)
            picked.append(mid)
    if tier == "full":
        return picked[:config.fusion_full_model_cap()], None
    allowed = [m for m in config.fusion_free_models()
               if config.get_model(m) and config.is_text_model(m)]
    allowed_set = set(allowed)
    free = [m for m in picked if m in allowed_set] or allowed
    return free[:config.fusion_free_model_cap()], config.fusion_free_fuser()


def _fusion_owned_convo_or_404(conversation_id, customer):
    """Load a conversation and enforce ACCOUNT ownership. Returns (convo, None) on
    success or (None, (resp, 404)). 404 (not 403) on a foreign/missing/soft-deleted id
    so we never disclose that another account's conversation exists."""
    convo = metrics_store.get_fusion_conversation(conversation_id)
    if (not convo or convo.get("account_id") != customer["id"]
            or convo.get("status") != "active"):
        return None, (jsonify({"error": "对话不存在。"}), 404)
    return convo, None


def _fusion_public_message(m):
    """Customer-safe rendering of one stored turn — model NAMES stay (Fusion shows the
    per-model voices) but ¥ cost / token counts NEVER do."""
    pub = {"role": m["role"], "content": m["content"], "status": m.get("status"),
           "created_at": m.get("created_at")}
    if m["role"] == "assistant":
        ans = m.get("answers") or []
        pub["answers"] = [{k: a.get(k) for k in ("model", "label", "ok", "text", "error")}
                          for a in ans]
        pub["fused"] = m.get("fused")
    return pub


def _record_anonymous_fusion_spend(answers, fused):
    """Feed the platform spend breaker for a server-paid (anonymous teaser) fusion run.
    Billed to NO account — just metered in ¥ so the global hourly/daily caps can trip.
    Best-effort: a metering hiccup must never fail the response."""
    try:
        for a in answers:
            if a.get("ok"):
                cost = config.cost_cny(a["model"], a.get("input_tokens", 0), a.get("output_tokens", 0))
                platform_guard.record_spend(a.get("provider") or config.provider_for(a["model"]),
                                            cost, account_id=None)
        if fused and fused.get("input_tokens") is not None:
            cost = config.cost_cny(fused["by"], fused.get("input_tokens", 0), fused.get("output_tokens", 0))
            platform_guard.record_spend(config.provider_for(fused["by"]), cost, account_id=None)
    except Exception:  # noqa: BLE001
        pass


def _fusion_anon_free_remaining(anon_id=None):
    """Free anonymous teaser turns left for this visitor — read from the SERVER-SIDE
    counter (keyed on the long-lived anon_id cookie), not the editable session cookie."""
    if anon_id is None:
        anon_id = getattr(g, "anon_id", None)
    return metrics_store.anon_fusion_remaining(anon_id, config.fusion_free_anon_turns())




@app.route("/api/fusion/chat", methods=["POST"])
@limiter.limit(config.fusion_account_rate_limit, key_func=_fusion_account_key)
def fusion_chat():
    """Fusion chat. ANONYMOUS visitors get a few free turns (the teaser, server-paid,
    not persisted) then must log in; SIGNED-IN users get the full multi-turn flow with
    per-conversation memory (persisted + encrypted), free. Model NAMES are returned, ¥
    never is."""
    config.load_env()  # pick up any provider keys added since startup
    customer = _current_customer()
    if customer:
        return _fusion_chat_member(customer)
    return _fusion_chat_anonymous()


def _fusion_chat_anonymous():
    """The freemium teaser: up to config.fusion_free_anon_turns() free turns per visitor,
    counted SERVER-SIDE (keyed on the anon_id cookie and RESERVED before the run, so
    concurrent requests can't all pass the gate and a cleared session cookie can't reset
    it), server-paid, NOT persisted. The next turn over the cap returns 401 with
    login_required so the UI can gate. Body: {"messages":[...], "models":[...], "fuser":...}."""
    anon_id = getattr(g, "anon_id", None)
    limit = config.fusion_free_anon_turns()

    # Validate the body BEFORE reserving a turn — a malformed request never spends quota.
    data = request.get_json(silent=True) or {}
    raw_messages = data.get("messages")
    models = data.get("models")
    if not isinstance(raw_messages, list) or not raw_messages:
        return jsonify({"error": "Type a question to start."}), 400
    messages = []
    for m in raw_messages:
        if not isinstance(m, dict):
            continue
        role, content = m.get("role"), m.get("content")
        if role in ("user", "assistant") and isinstance(content, str) and content.strip():
            messages.append({"role": role, "content": content.strip()})
    if not messages or messages[-1]["role"] != "user":
        return jsonify({"error": "Type a question to start."}), 400

    # Reserve one free turn up front — the ATOMIC, server-side gate (replaces the editable
    # session-cookie counter). Refunded below on any path that doesn't deliver an answer.
    allowed, _rem = metrics_store.reserve_anon_fusion_turn(anon_id, limit)
    if not allowed:
        return jsonify({"error": "免费体验已用完，登录后可免费继续对话。",
                        "login_required": True}), 401

    # Global spend breaker (anonymous → the server pays on its own keys).
    ok, reason = platform_guard.check()
    if not ok:
        metrics_store.refund_anon_fusion_turn(anon_id)
        return jsonify({"error": reason}), 503

    messages = messages[-config.fusion_anon_max_history_msgs():]
    messages = _clamp_messages_chars(messages, config.fusion_anon_max_chars())
    # Same provider-valid-context guarantee as the signed-in path (the client-supplied
    # history can begin on an assistant turn or hold a dangling user after clamping).
    messages = _fusion_normalize_alternation(messages)

    # Anonymous runs use the cheap FREE model split too (the server pays).
    picked, fuser_override = _fusion_pick_models(models, "free")
    if not picked:
        metrics_store.refund_anon_fusion_turn(anon_id)
        return jsonify({"error": "Pick at least one text model."}), 400
    fuser = fuser_override or (data.get("fuser") or "auto").strip()

    max_tokens = config.fusion_anon_max_tokens()

    def run_one(mid):
        label = (config.get_model(mid) or {}).get("label", mid)
        try:
            r = providers.gateway_chat(mid, messages, max_tokens=max_tokens)
            return {"model": mid, "label": label, "ok": True, "text": r["text"],
                    "provider": r["provider"], "input_tokens": r["input_tokens"],
                    "output_tokens": r["output_tokens"]}
        except (providers.ProviderKeyMissing, providers.LLMError) as e:
            return {"model": mid, "label": label, "ok": False, "error": str(e)}

    with ThreadPoolExecutor(max_workers=min(len(picked), 5)) as pool:
        answers = list(pool.map(run_one, picked))
    fused = _fuse_answers(messages[-1]["content"], answers, fuser, history=messages[:-1])
    _record_anonymous_fusion_spend(answers, fused)

    # A turn where every model failed produced no answer → give the reserved turn back, so
    # the visitor isn't gated to login having answered nothing.
    if not fused:
        metrics_store.refund_anon_fusion_turn(anon_id)

    public_answers = [{k: a[k] for k in ("model", "label", "ok", "text", "error") if k in a}
                      for a in answers]
    public_fused = ({k: fused[k] for k in ("text", "by", "by_label", "note") if k in fused}
                    if fused else None)
    return jsonify({"answers": public_answers, "fused": public_fused, "anonymous": True,
                    "free_remaining": _fusion_anon_free_remaining(anon_id)})


def _fusion_chat_member(customer):
    """The signed-in flow: load prior turns from the (encrypted) conversation, append the
    new user turn, fan out + fuse, persist both turns, bill COGS to the account (never the
    balance — Fusion is free). Body: {"conversation_id"?, "text", "models", "fuser"}."""
    # Per-account spend gate: the platform breaker + this account's daily ¥ cap (the
    # same backstop the founder /api/fusion uses). The free tier's primary throttle is
    # the per-account rate limit above; this caps runaway COGS.
    allowed, reason = platform_guard.check(customer["id"], customer.get("daily_cap_yuan"))
    if not allowed:
        return jsonify({"error": reason}), 503

    data = request.get_json(silent=True) or {}
    # The new user turn: explicit `text`, or the last user message of a `messages[]` body.
    text = (data.get("text") or "").strip()
    if not text:
        raw = data.get("messages")
        if (isinstance(raw, list) and raw and isinstance(raw[-1], dict)
                and raw[-1].get("role") == "user"):
            text = (raw[-1].get("content") or "").strip()
    if not text:
        return jsonify({"error": "Type a question to start."}), 400

    models = data.get("models")
    if not isinstance(models, list) or not models:
        return jsonify({"error": "Pick at least one model."}), 400

    tier = "full" if _fusion_full_tier(customer) else "free"

    # Free-vs-paid model split (server-enforced — the client can't widen the free tier).
    # Resolve + validate the council BEFORE touching a conversation, so a bad request never
    # leaves an orphan empty conversation behind in the rail.
    picked, fuser_override = _fusion_pick_models(models, tier)
    if not picked:
        return jsonify({"error": "Pick at least one text model."}), 400
    fuser = fuser_override or (data.get("fuser") or "auto").strip()
    # Live web search is a PAID/founder capability (added latency + COGS). Models that
    # support it (Claude / Qwen) search; the rest answer normally. Free tier ignores it.
    web_search = bool(data.get("web_search")) and tier == "full"
    # Agent mode (R5): instead of the council fan-out, ONE model runs a tool loop and can
    # GENERATE files (the deliverables builders). Single answer, no fusion. Paid/founder only.
    agent_mode = bool(data.get("agent")) and tier == "full"

    # Resolve / create the conversation (account-owned; 404 on a foreign/missing id).
    conversation_id = data.get("conversation_id")
    if conversation_id:
        convo, err = _fusion_owned_convo_or_404(conversation_id, customer)
        if err:
            return err
        persona = convo.get("system_prompt")   # per-conversation persona (R6), if set
        prior = metrics_store.get_fusion_messages(conversation_id)
    else:
        conversation_id = metrics_store.create_fusion_conversation(
            customer["id"], model_tier=tier)
        prior, persona = [], None
    user_index = len(prior)   # the message_index the new user turn will get

    # Attachments (signed-in only): DOCUMENTS are parsed to text and prepended to the user
    # message every model sees; IMAGES ride the vision path and go ONLY to vision-capable
    # council members. The persisted turn + the fuser keep the plain question; files render
    # as chips, linked by message_index.
    attachment_ids = data.get("attachment_ids")
    atts = (metrics_store.get_fusion_attachments(conversation_id, customer["id"],
                                                 attachment_ids, want_text=True, want_files=True)
            if isinstance(attachment_ids, list) and attachment_ids else [])
    docs = [a for a in atts if a.get("kind") != "image"]
    image_parts = [p for p in (fusion_attachments.image_part(a)
                               for a in atts if a.get("kind") == "image") if p]
    if image_parts and not any(config.model_has_vision(m) for m in picked):
        return jsonify({"error": "已附加图片，但所选模型都不支持图片。请在自定义中选择支持"
                                 "视觉的模型（如 Qwen VL Max）。"}), 400
    actx = fusion_attachments.build_attachment_context(docs)
    user_for_models = f"{actx}\n\n{text}" if actx else text

    # Build the (clamped) TEXT context: stored turns + the new user turn. Older turns drop
    # from the window but stay in the DB.
    messages = _fusion_history_messages(prior)
    messages.append({"role": "user", "content": user_for_models})
    messages = messages[-config.fusion_loggedin_max_history_msgs():]
    messages = _clamp_messages_chars(messages, config.fusion_loggedin_max_chars())
    # Guarantee a provider-valid context (starts with user, strictly alternates) so a
    # prior failed turn's dangling user message can't poison the conversation.
    messages = _fusion_normalize_alternation(messages)
    # The vision variant of the final user turn (text + image parts) — fed only to a
    # vision-capable model; everyone else gets the plain text turn.
    vision_final = ({"role": "user", "content":
                     [{"type": "text", "text": messages[-1]["content"]}] + image_parts}
                    if image_parts else None)
    # The fuser reconciles the candidate ANSWERS, so it gets the clean history (no persona /
    # no system turn). The persona, if set, is prepended as a system message the models see.
    fuser_history = messages[:-1]
    if persona:
        messages = [{"role": "system", "content": persona}] + messages

    # Persist the user turn FIRST so the question is always recorded (even if the fan-out
    # then fails) — never a half-saved conversation. The plain question is stored; the
    # attachment text lives in fusion_attachments, linked to this turn by message_index.
    metrics_store.append_fusion_message(conversation_id, "user", text)
    if atts:
        metrics_store.link_fusion_attachments(conversation_id, customer["id"],
                                              [a["id"] for a in atts], user_index)

    collected_files = []
    if agent_mode:
        # Single tool-capable model runs the deliverables tool loop — no council, no fusion.
        amodel = picked[0]
        alabel = (config.get_model(amodel) or {}).get("label", amodel)
        out_dir = fusion_attachments.generated_files_dir(customer["id"], conversation_id)
        executor = fusion_attachments.make_tool_executor(
            customer["id"], conversation_id, out_dir, collected_files)
        specs = deliverables.specs_for(fusion_attachments.AGENT_TOOL_NAMES)
        amsgs = (messages[:-1] + [vision_final]
                 if vision_final and config.model_has_vision(amodel) else messages)
        try:
            r = providers.gateway_chat_with_tools(amodel, amsgs, specs, executor, max_tokens=2048)
            note = (f"Agent 模式（{alabel}）· 生成 {len(collected_files)} 个文件"
                    if collected_files else f"Agent 模式（{alabel}）")
            answers = [{"model": amodel, "label": alabel, "ok": True, "text": r["text"],
                        "provider": r["provider"], "input_tokens": r["input_tokens"],
                        "output_tokens": r["output_tokens"]}]
            fused = {"text": r["text"], "by": amodel, "by_label": alabel, "note": note}
        except (providers.ProviderKeyMissing, providers.LLMError) as e:
            answers = [{"model": amodel, "label": alabel, "ok": False, "error": str(e)}]
            fused = None
    else:
        def run_one(mid):
            label = (config.get_model(mid) or {}).get("label", mid)
            msgs = (messages[:-1] + [vision_final]
                    if vision_final and config.model_has_vision(mid) else messages)
            try:
                r = providers.gateway_chat(mid, msgs, max_tokens=1024, web_search=web_search)
                return {"model": mid, "label": label, "ok": True, "text": r["text"],
                        "provider": r["provider"], "input_tokens": r["input_tokens"],
                        "output_tokens": r["output_tokens"]}
            except (providers.ProviderKeyMissing, providers.LLMError) as e:
                return {"model": mid, "label": label, "ok": False, "error": str(e)}

        with ThreadPoolExecutor(max_workers=min(len(picked), 5)) as pool:
            answers = list(pool.map(run_one, picked))
        fused = _fuse_answers(text, answers, fuser, history=fuser_history)

    # BILLING — meter every real upstream call to the account as COGS, but DON'T charge
    # the balance (Fusion is free; subscribers are quota-gated, not balance-gated). This
    # records platform_spend WITH account_id, so the per-account ¥ cap + breaker see it.
    total_cost = 0.0
    in_tok = out_tok = 0
    for a in answers:
        if a.get("ok"):
            billed = CUSTOMERS.record_usage(customer["id"], a["model"],
                                            a.get("input_tokens", 0), a.get("output_tokens", 0),
                                            should_charge_balance=False)
            total_cost += billed["cost"]
            in_tok += a.get("input_tokens", 0)
            out_tok += a.get("output_tokens", 0)
    if fused and fused.get("input_tokens") is not None:
        billed = CUSTOMERS.record_usage(customer["id"], fused["by"],
                                        fused.get("input_tokens", 0), fused.get("output_tokens", 0),
                                        should_charge_balance=False)
        total_cost += billed["cost"]
        in_tok += fused.get("input_tokens", 0)
        out_tok += fused.get("output_tokens", 0)

    # Persist the assistant turn. The per-model voices + the fused reply are stored
    # encrypted. A turn where EVERY model failed is a 'failed' marker (no fused text
    # re-enters context) — never a half-saved success.
    breakdown = [{k: a.get(k) for k in ("model", "label", "ok", "text", "error") if k in a}
                 for a in answers]
    if fused:
        metrics_store.append_fusion_message(
            conversation_id, "assistant", fused["text"], answers=breakdown,
            fused_meta={"by": fused.get("by"), "by_label": fused.get("by_label"),
                        "note": fused.get("note")},
            models_used=picked, input_tokens=in_tok, output_tokens=out_tok,
            cost_yuan=total_cost, status="ok")
    else:
        metrics_store.append_fusion_message(
            conversation_id, "assistant", "", answers=breakdown, models_used=picked,
            input_tokens=in_tok, output_tokens=out_tok, cost_yuan=total_cost,
            status="failed")
    # Agent-generated files belong to the ASSISTANT turn (user_index + 1) so they render +
    # download from that bubble.
    if collected_files:
        metrics_store.link_fusion_attachments(conversation_id, customer["id"],
                                              [f["id"] for f in collected_files], user_index + 1)

    # Public shape — model NAMES stay (the voices are shown by design), NEVER ¥ / tokens.
    public_answers = [{k: a[k] for k in ("model", "label", "ok", "text", "error") if k in a}
                      for a in answers]
    public_fused = ({k: fused[k] for k in ("text", "by", "by_label", "note") if k in fused}
                    if fused else None)
    return jsonify({"conversation_id": conversation_id, "answers": public_answers,
                    "fused": public_fused, "files": collected_files})


# ---------------------------------------------------------------------------
# Fusion conversation memory — list / read / rename / soft-delete. All sign-in
# required + ACCOUNT-ownership checked (404 on a foreign/missing id). Customer-safe
# payloads: model names may appear, ¥ / tokens never do.
# ---------------------------------------------------------------------------
@app.route("/api/fusion/conversations", methods=["GET"])
def fusion_conversations_list():
    """List the signed-in account's active Fusion conversations (newest activity first)."""
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再使用 Fusion。"}), 401
    items = metrics_store.list_fusion_conversations(customer["id"])
    out = [{"id": c["id"], "title": c["title"] or "新对话",
            "message_count": c["message_count"], "is_pinned": c["is_pinned"],
            "last_message_at": c["last_message_at"], "created_at": c["created_at"]}
           for c in items]
    return jsonify({"conversations": out})


@app.route("/api/fusion/conversations", methods=["POST"])
def fusion_conversation_create():
    """Create a new empty conversation (the '新对话' button); returns its id."""
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再使用 Fusion。"}), 401
    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "").strip()[:255] or None
    tier = "full" if _fusion_full_tier(customer) else "free"
    cid = metrics_store.create_fusion_conversation(customer["id"], title=title,
                                                   model_tier=tier)
    return jsonify({"conversation_id": cid, "title": title})


@app.route("/api/fusion/conversations/import", methods=["POST"])
def fusion_conversation_import():
    """Carry an anonymous teaser conversation into the signed-in account's memory — called
    once, right after the visitor logs in at the gate — so the chat becomes a persisted,
    per-account conversation and continues with full memory. Bounded (anti-abuse): a capped
    number of turns, each truncated; and it only ever writes to the caller's OWN account."""
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再使用 Fusion。"}), 401
    data = request.get_json(silent=True) or {}
    raw = data.get("messages")
    if not isinstance(raw, list) or not raw:
        return jsonify({"error": "没有可导入的对话。"}), 400
    max_msgs = 2 * config.fusion_free_anon_turns() + 2
    cid = metrics_store.create_fusion_conversation(customer["id"], model_tier="free")
    kept = 0
    # Keep the MOST RECENT turns (the latest question is what the user wants continued),
    # matching the [-N:] windowing used everywhere else — not the oldest.
    for m in raw[-max_msgs:]:
        if not isinstance(m, dict):
            continue
        role = m.get("role")
        content = (m.get("content") or "").strip()[:8000]
        if role not in ("user", "assistant") or not content:
            continue
        if role == "user":
            metrics_store.append_fusion_message(cid, "user", content)
        else:
            ans = m.get("answers")
            answers = None
            if isinstance(ans, list):
                answers = [{k: (str(a.get(k))[:8000] if k == "text" else a.get(k))
                            for k in ("model", "label", "ok", "text", "error") if k in a}
                           for a in ans[:8] if isinstance(a, dict)]
            # A teaser turn where every model failed (the client placeholder) must be
            # imported as 'failed' so it never re-enters context as a real prior answer.
            failed = bool(m.get("failed")) or (
                isinstance(answers, list) and answers
                and not any(a.get("ok") for a in answers))
            metrics_store.append_fusion_message(
                cid, "assistant", content, answers=answers,
                fused_meta={"by_label": m.get("by_label"), "note": m.get("note")},
                status="failed" if failed else "ok")
        kept += 1
    if not kept:
        metrics_store.soft_delete_fusion_conversation(customer["id"], cid)
        return jsonify({"error": "没有可导入的对话。"}), 400
    return jsonify({"conversation_id": cid})


@app.route("/api/fusion/conversations/<int:conversation_id>/attach", methods=["POST"])
def fusion_conversation_attach(conversation_id):
    """Attach a document (PDF / Excel / CSV / Word / text) to one of the signed-in account's
    Fusion conversations. The raw file is stored encrypted; its parsed text is injected into
    the next chat turn so every council member reads it. Sign-in required — attachments are
    NOT offered to the anonymous teaser (cost + abuse bound). Returns the attachment's
    customer-safe metadata (filename / size / char_count; never ¥ or the stored path)."""
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再使用 Fusion。"}), 401
    _convo, err = _fusion_owned_convo_or_404(conversation_id, customer)
    if err:
        return err
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"error": "没有选择文件。"}), 400
    pending = metrics_store.count_pending_fusion_attachments(conversation_id, customer["id"])
    if pending >= config.fusion_attachments_per_message():
        return jsonify({"error": f"一条消息最多附带 {config.fusion_attachments_per_message()} "
                                 f"个文件，请先发送或移除已添加的文件。"}), 400
    try:
        att = fusion_attachments.accept_attachment(
            customer["id"], conversation_id, f.filename, f)
    except fusion_attachments.AttachmentError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"attachment": att})


@app.route("/api/fusion/conversations/<int:conversation_id>", methods=["GET"])
def fusion_conversation_get(conversation_id):
    """Full message history of one owned conversation (decrypted; NO ¥)."""
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再使用 Fusion。"}), 401
    convo, err = _fusion_owned_convo_or_404(conversation_id, customer)
    if err:
        return err
    msgs = metrics_store.get_fusion_messages(conversation_id)
    atts_by_idx = metrics_store.fusion_attachments_by_message(conversation_id)
    out_msgs = []
    for m in msgs:
        pm = _fusion_public_message(m)
        chips = atts_by_idx.get(m.get("message_index"))
        if chips:
            pm["attachments"] = chips
        out_msgs.append(pm)
    return jsonify({"conversation_id": conversation_id,
                    "title": convo["title"] or "新对话",
                    "system_prompt": convo.get("system_prompt") or "",
                    "messages": out_msgs})


@app.route("/api/fusion/conversations/<int:conversation_id>", methods=["PATCH"])
def fusion_conversation_update(conversation_id):
    """Update one owned conversation: rename (title) and/or pin (is_pinned)."""
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再使用 Fusion。"}), 401
    data = request.get_json(silent=True) or {}
    did = False
    if "is_pinned" in data:
        if not metrics_store.set_fusion_conversation_pinned(
                customer["id"], conversation_id, bool(data.get("is_pinned"))):
            return jsonify({"error": "对话不存在。"}), 404
        did = True
    if "title" in data:
        title = (data.get("title") or "").strip()
        if not title:
            return jsonify({"error": "标题不能为空。"}), 400
        if not metrics_store.rename_fusion_conversation(customer["id"], conversation_id, title):
            return jsonify({"error": "对话不存在。"}), 404
        did = True
    if "system_prompt" in data:
        if not metrics_store.set_fusion_conversation_persona(
                customer["id"], conversation_id, data.get("system_prompt"),
                max_chars=config.FUSION_PERSONA_MAX_CHARS):
            return jsonify({"error": "对话不存在。"}), 404
        did = True
    if not did:
        return jsonify({"error": "没有要更新的内容。"}), 400
    return jsonify({"ok": True})


@app.route("/api/fusion/personas", methods=["GET"])
def fusion_personas():
    """The preset personas a user can pin to a conversation (a system instruction the whole
    council follows). Public — names + prompts only, no ¥."""
    return jsonify({"personas": config.FUSION_PERSONAS,
                    "max_chars": config.FUSION_PERSONA_MAX_CHARS})


def _fusion_export_markdown(convo, msgs):
    """Render one conversation to Markdown for export (the fused answer + each model's
    full reply behind a collapsible)."""
    lines = [f"# {convo.get('title') or 'Fusion 对话'}", ""]
    for m in msgs:
        if m.get("role") == "user":
            lines.append(f"## 🧑 你\n\n{m.get('content', '')}\n")
            continue
        if m.get("status") == "failed":
            lines.append("## 🤖 Fusion\n\n_（本轮所有模型未作答）_\n")
            continue
        by = (m.get("fused") or {}).get("by_label")
        lines.append(f"## 🤖 Fusion 答案{f'（{by}）' if by else ''}\n\n{m.get('content', '')}\n")
        answers = m.get("answers") or []
        if answers:
            lines.append("<details><summary>各模型完整回答</summary>\n")
            for a in answers:
                if a.get("ok"):
                    lines.append(f"**{a.get('label', '')}**\n\n{a.get('text', '')}\n")
                else:
                    lines.append(f"**{a.get('label', '')}** — 未作答\n")
            lines.append("</details>\n")
    return "\n".join(lines)


@app.route("/api/fusion/conversations/<int:conversation_id>/export", methods=["GET"])
def fusion_conversation_export(conversation_id):
    """Download one owned conversation as a Markdown file (decrypted on the fly)."""
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再使用 Fusion。"}), 401
    convo, err = _fusion_owned_convo_or_404(conversation_id, customer)
    if err:
        return err
    md = _fusion_export_markdown(convo, metrics_store.get_fusion_messages(conversation_id))
    fname = _inbox_safe_filename(convo.get("title") or "fusion", fallback="fusion") + ".md"
    return send_file(io.BytesIO(md.encode("utf-8")), mimetype="text/markdown; charset=utf-8",
                     as_attachment=True, download_name=fname)


def _fusion_seed_transcript(convo, msgs):
    """Render an owned Fusion conversation into a clean transcript document for the report
    team — the user's questions + each turn's reconciled FUSED answer. The per-model voices
    are intentionally dropped: the report writer wants the conclusion, not the council spread."""
    lines = []
    title = (convo.get("title") or "").strip()
    if title and title != "新对话":
        lines.append(f"对话主题：{title}")
    for m in msgs:
        role = m.get("role")
        content = (m.get("content") or "").strip()
        if role == "user" and content:
            lines.append(f"【提问】{content}")
        elif role == "assistant" and m.get("status") != "failed" and content:
            lines.append(f"【Fusion 答复】{content}")
    return "\n\n".join(lines)


def _fusion_seed_documents(conversation_id, customer):
    """Collect an owned conversation's DOCUMENT attachments as report-team seed docs
    (decrypted parsed text, shaped like file_tools.parse_file). Images + agent-generated
    files are skipped — the report team is data/text-driven. Returns [{name,ext,chars,text,meta}]."""
    by_msg = metrics_store.fusion_attachments_by_message(conversation_id)
    doc_ids = [a["id"] for chips in by_msg.values() for a in chips
               if a.get("kind") == metrics_store.FUSION_ATTACH_DOCUMENT]
    if not doc_ids:
        return []
    rows = metrics_store.get_fusion_attachments(conversation_id, customer["id"],
                                                doc_ids, want_text=True)
    docs = []
    for r in rows:
        text = (r.get("text") or "").strip()
        if not text:
            continue
        name = r.get("filename") or "附件"
        ext = os.path.splitext(name)[1].lower().lstrip(".")
        docs.append({"name": name, "ext": ext, "chars": len(text), "text": text,
                     "meta": {"source": "fusion_attachment"}})
    return docs


@app.route("/api/fusion/conversations/<int:conversation_id>/handoff", methods=["POST"])
@limiter.limit(config.run_rate_limit, key_func=_run_rate_key)
def fusion_conversation_handoff(conversation_id):
    """R6 hand-off — turn an owned Fusion conversation into a full, branded, source-verified
    报告 produced by the report team (the moat). The conversation transcript + its document
    attachments seed a real Run(kind="fusion_seed"); the orchestrator runs headlessly in the
    background and renders the encrypted PDF exactly like /api/run. Returns {job_id, run_id}
    so the SPA polls /api/status/<job_id> then downloads /api/reports/<run_id>/download.

    Gated by the REPORT PRODUCT's economics (platform breaker + plan quota), NOT the Fusion
    free-vs-paid council split — a generated report consumes the same quota/credit a /api/run
    report does (RUN_KIND_FUSION_SEED ∈ QUOTA_RUN_KINDS)."""
    config.load_env()
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再生成报告。"}), 401
    convo, err = _fusion_owned_convo_or_404(conversation_id, customer)
    if err:
        return err

    # Same gates as /api/run: the platform spend breaker, then this account's plan quota.
    allowed, reason = platform_guard.check(customer["id"], customer.get("daily_cap_yuan"))
    if not allowed:
        return jsonify({"error": reason}), 503
    plan_ok, plan_msg, _gate_code = _plan_gate(customer)
    if not plan_ok:
        return jsonify({"error": plan_msg}), 402

    msgs = metrics_store.get_fusion_messages(conversation_id)
    if not any(m.get("role") == "user" and (m.get("content") or "").strip() for m in msgs):
        return jsonify({"error": "这条对话还没有内容，无法生成报告。"}), 400

    transcript = _fusion_seed_transcript(convo, msgs)
    seed_docs = _fusion_seed_documents(conversation_id, customer)
    title = (convo.get("title") or "").strip() or "Fusion 对话"
    goal = (f"基于以下 Fusion 对话整理一份正式的经营分析报告（主题：{title}）。"
            "请综合对话中讨论的要点与随附的数据文件，输出结论先行、每个数字都可溯源的一页式报告。")

    job_id = uuid.uuid4().hex[:12]
    memory = SharedMemory(job_id, store_dir=MEMORY_DIR, goal=goal,
                          output_dir=os.path.join(OUTPUT_DIR, job_id))
    JOBS[job_id] = memory
    # The conversation transcript is itself a document the team reads (the user's intent +
    # the reconciled prior analysis), followed by every uploaded data file from the chat.
    memory.add_document({"name": "对话记录.md", "ext": "md", "chars": len(transcript),
                         "text": transcript,
                         "meta": {"source": "fusion_conversation",
                                  "conversation_id": conversation_id}})
    for doc in seed_docs:
        memory.add_document(doc)
    memory.log("system",
               f"由 Fusion 对话生成报告：已载入对话记录与 {len(seed_docs)} 个数据文件。",
               type="info")

    company_id = run_id = None
    try:
        company_id = metrics_store.get_or_create_company(
            customer.get("email"),
            company_name=customer.get("company") or customer.get("name"))
        run_id = metrics_store.create_run(company_id, goal, kind=RUN_KIND_FUSION_SEED)
    except Exception as e:
        memory.log("system", f"Company memory unavailable ({e}); running without it.",
                   type="info")

    industry_key = _resolve_industry(None, company_id)
    thread = threading.Thread(
        target=_run_team,
        args=(memory, customer["id"], company_id, run_id, industry_key), daemon=True)
    thread.start()
    return jsonify({"job_id": job_id, "run_id": run_id})


@app.route("/api/fusion/conversations/<int:conversation_id>/attachments/<int:attachment_id>/download",
           methods=["GET"])
def fusion_attachment_download(conversation_id, attachment_id):
    """Download one of an owned conversation's attachments — an upload OR an agent-generated
    file — decrypted on the fly. Ownership-gated."""
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再使用 Fusion。"}), 401
    _convo, err = _fusion_owned_convo_or_404(conversation_id, customer)
    if err:
        return err
    rows = metrics_store.get_fusion_attachments(conversation_id, customer["id"],
                                                [attachment_id], want_files=True)
    path = rows[0]["stored_path"] if rows else None
    if not path or not os.path.isfile(path):
        return jsonify({"error": "文件不存在。"}), 404
    return send_file(io.BytesIO(crypto.read_plaintext(path)), as_attachment=True,
                     download_name=rows[0]["filename"],
                     mimetype=rows[0].get("media_type") or "application/octet-stream")


@app.route("/api/fusion/conversations/<int:conversation_id>", methods=["DELETE"])
def fusion_conversation_delete(conversation_id):
    """Soft-delete one owned conversation (encrypted history retained, hidden)."""
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再使用 Fusion。"}), 401
    if not metrics_store.soft_delete_fusion_conversation(customer["id"], conversation_id):
        return jsonify({"error": "对话不存在。"}), 404
    metrics_store.soft_delete_fusion_attachments(conversation_id)   # files go with the thread
    return jsonify({"ok": True})


def _check_api_key():
    """Validate the key at startup so problems show up immediately (not after a run).

    Uses the FREE models.list endpoint, so this costs no tokens. Returns (ok, message)
    and never prints the key itself — only its last 4 characters."""
    import anthropic
    key = os.environ.get("ANTHROPIC_API_KEY")
    if key:
        key = key.strip().strip('"').strip("'").strip()
    if not key:
        return False, ("No ANTHROPIC_API_KEY found. Copy .env.example to .env and paste your "
                       "key from https://console.anthropic.com/settings/keys.")
    try:
        anthropic.Anthropic(api_key=key).models.list(limit=1)
        return True, f"API key verified OK (ends in …{key[-4:]})."
    except anthropic.APIStatusError as e:
        if e.status_code == 401:
            return False, ("API key was REJECTED (401 - invalid key). Open .env, paste your current "
                           "key from https://console.anthropic.com/settings/keys, save, and restart.")
        return False, f"Could not verify the API key (HTTP {e.status_code}): {e}"
    except Exception as e:
        return False, f"Couldn't reach Claude to verify the key ({type(e).__name__}). Check your internet."


# ---------------------------------------------------------------------------
if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    print("\n" + "=" * 60)
    print("  AI Agent Team is running!")
    print(f"  Open this in your browser:  http://localhost:{port}")
    print("  Press CONTROL-C here to stop it.")
    print("=" * 60)
    # Quick, free auth check so a bad key is caught NOW, not mid-run. Skipped when
    # the team runs on a domestic model (TEAM_MODEL_PRESET=domestic) — Anthropic
    # isn't used then, so a missing/unreachable key is expected, not an error.
    if config.team_model_preset() == "domestic":
        print(f"  [i]  Team runs on the domestic preset ({config.DOMESTIC_MODEL}) — "
              "ANTHROPIC_API_KEY not required. Set DEEPSEEK_API_KEY for the team to run.")
    else:
        ok, msg = _check_api_key()
        print(("  [OK]  " if ok else "  [!!]  ") + msg)
        if not ok:
            print("  The server will still start, but runs will fail until the key is fixed.")
    # Bring the 定时任务 scheduler up so saved weekly/monthly jobs fire on cadence —
    # UNLESS it runs as its own process/container (RUN_SCHEDULER=0 in production,
    # where scheduler.py owns the cron loop and the Postgres advisory lock).
    if config.run_scheduler_in_process():
        _start_scheduler()
    else:
        print("  [i]  In-process scheduler disabled (RUN_SCHEDULER=0) — the "
              "dedicated scheduler process owns 定时任务.")
    print("=" * 60 + "\n")
    # threaded=True so background jobs and status polls run at the same time.
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
