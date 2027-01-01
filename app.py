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
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from html import escape as _h

from flask import (Flask, Response, g, got_request_exception, jsonify, redirect, request,
                   send_file, send_from_directory, session)
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from limits import RateLimitItemPerMinute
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
    access,
    account_data,
    account_mail,
    acq_actions,
    acq_costs,
    acq_creators,
    acq_drafts,
    acq_imports,
    acq_listing,
    acq_outreach,
    acq_pictures,
    acq_videos,
    agent,
    agent_store,
    ar_templates,
    cash_position_engine,
    cash_templates,
    chat,
    chat_facts,
    chat_files,
    chat_work,
    commerce_workflows,
    config,
    crossborder_orchestrator,
    crypto,
    db,
    deliverables,
    delivery,
    disc_candidates,
    disc_ideas,
    disc_market,
    disc_test,
    disc_rules,
    disc_trends,
    file_lock,
    file_pickup,
    first_steps,
    fusion_attachments,
    fusion_runtime,
    helpdocs,
    industry_packs,
    market_intel_engine,
    metrics_store,
    model_keys,
    onboarding,
    operator_digest,
    operator_items,
    operator_today,
    owner_watch,
    providers,
    sales_totals,
    security,
    settlement_templates,
    site_owner,
    sms,
    storage,
    studio,
    support,
    terms,
    trends,
    usage,
    usage_report,
    work_queue,
    workflow_chassis,
    workspace,
)
from agent_team.customers import CustomerStore, SignupClosed
from agent_team.file_tools import parse_file
from agent_team.memory import SharedMemory
from agent_team.models import (
    ACCOUNT_SUSPENDED,
    AUDIT_ADMIN,
    AUDIT_DOWNLOAD,
    AUDIT_LOGIN,
    AUDIT_PASSWORD_CHANGE,
    CODE_RESET,
    CODE_SIGNUP,
    DELIVERY_FAILED,
    DELIVERY_SENT,
    DUNNING_STATE_APPROVED,
    DUNNING_STATE_DISMISSED,
    DUNNING_STATE_SENT,
    DUNNING_STATE_SENDING,
    DUNNING_STATE_UNKNOWN,
    DUNNING_TIER_HANDOFF,
    ONBOARDING_COMPLETED,
    ONBOARDING_LAST_STEP,
    ONBOARDING_SKIPPED,
    ONBOARDING_STARTED,
    RUN_FAILED,
    RUN_KIND_CASH_POSITION,
    RUN_KIND_IMPORT,
    RUN_KIND_AR,
    RUN_KIND_CROSSBORDER,
    RUN_KIND_FUSION_SEED,
    RUN_KIND_MARKET_INTEL,
    RUN_KIND_MI_COLLECT,
    RUN_KIND_RECON,
    RUN_KIND_REPORT,
    RUN_SUCCEEDED,
    SOURCE_FIXED_FILES,
    SOURCE_LATEST_UPLOAD,
    LINK_INVITE,
    LINK_RESET,
    VOTE_DOWN,
    VOTE_VALUES,
)
from agent_team.ar_orchestrator import AROrchestrator
from agent_team.cash_position_orchestrator import (CashPositionOrchestrator,
                                                   assemble_cash_inputs)
from agent_team.market_intel_orchestrator import MarketIntelOrchestrator
from agent_team.orchestrator import Orchestrator
from agent_team.providers import ModelRouter
from agent_team.workflow_fusion import workflow_enabled
from agent_team.settlement_orchestrator import SettlementOrchestrator
from agent_team.scheduler import ReportScheduler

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
    """Rate-limit Fusion turns PER ACCOUNT. The route requires login, so the IP
    fallback only guards the unauthenticated 401 path."""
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

# VERBATIM Chinese refusal for every 429.
_RATE_LIMITED_MESSAGE = "请求过于频繁，请稍后再试"


@app.errorhandler(429)
def _too_many_requests(e):
    """Every rate-limit rejection (auth + run-start) answers with a Chinese message
    and HTTP 429, in the same OpenAI-ish JSON envelope the rest of the API uses."""
    return jsonify({"error": _RATE_LIMITED_MESSAGE}), 429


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
        include_local_variables=False,      # a call's local variables can hold a model key
        max_request_body_size="never",      # a body can hold a password or a one-time link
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


# Where every seller's own key pays (config.sellers_pay), the chat with several models at once is
# for the owner of the site alone: one question there asks up to five providers on the server's keys.
_COUNCIL_PATHS = ("/fusion", "/api/fusion/")


@app.before_request
def _council_for_the_owner():
    """Refuse a seller the page and all its routes, and let the server's keys pay for the owner's
    questions, which are answered inside the request."""
    rule = request.url_rule.rule if request.url_rule else ""
    if not rule.startswith(_COUNCIL_PATHS) or not config.sellers_pay():
        return None
    customer = _current_customer()
    if _is_owner(customer):
        g.paid_by = model_keys.account(_brain_company()[1])
        g.paid_by.__enter__()
        return None
    if not rule.startswith("/api/"):
        return _public_page("Fusion 只对站点所有者开放", "<h1>Fusion 只对站点所有者开放</h1>"
                            "<p>Fusion 一次会问好几家服务商的模型，用的是站点自己的密钥。"
                            "店铺的问题可以在「聊天」里问。</p>"
                            '<p><a class="run-btn" href="/chat">去聊天</a></p>', status=403)
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    return jsonify({"error": "Fusion 只对站点所有者开放。", "code": "owner_only"}), 403


@app.teardown_request
def _council_done(_error):
    """The thread goes on to the next request, of somebody else."""
    opened = g.pop("paid_by", None)
    if opened:
        opened.__exit__(None, None, None)


# 使用条款 (terms.py). An account that has not accepted the version in force can look at everything,
# download it, delete, write to the owner, switch timed work off and leave: whoever does not agree has
# to be able to go. Everything else waits for the answer. Reading is every GET; a new request that is
# none waits too, unless it is named here.
_WITHOUT_TERMS = {
    "terms_accept", "signup", "login", "invite_accept", "link_check", "reset_by_link", "forgot_password",
    "send_code", "reset_password", "logout", "logout_all", "account_password", "account_delete",
    "message_write", "messages_read", "usage_choose", "usage_page", "storage_tidy",
    "scheduled_jobs_delete", "agent_stop", "agent_pause"}
_SWITCHES = {"scheduled_jobs_update": ("active", False), "today_digest": ("enabled", False),
             "today_pickup": ("enabled", False), "market_intel_delivery_save": ("paused", True)}


@app.before_request
def _terms_first():
    if (request.method in ("GET", "HEAD", "OPTIONS", "DELETE") or not request.path.startswith("/api/")
            or request.endpoint in _WITHOUT_TERMS or not terms.in_force()):
        return None
    field, off = _SWITCHES.get(request.endpoint, ("", None))
    if field and _json_dict().get(field) is off:
        return None
    customer = _current_customer()
    if not customer or not terms.needed(customer["id"]):
        return None
    return jsonify({"error": "请先看过并同意使用条款，再继续。说明在页面上方。查看和下载数据、删除账户不用先同意。",
                    "code": "terms_needed"}), 403


# How much room an account may take (storage.py). The rule stands here and nowhere else, so that a
# page which takes files cannot forget it: every request with a file in it is asked for its size
# before the page sees it. The only other thing asked for is a product video, which the app makes.
_MAKES_LARGE_FILES = ("studio_video_make",)


@app.before_request
def _room_for_files():
    sent = request.mimetype == "multipart/form-data"
    if not (sent or request.endpoint in _MAKES_LARGE_FILES) or request.method == "GET" or (
            config.storage_limit_bytes() is None):
        return None
    customer, company_id = _brain_company()
    if not company_id:                          # the page says that somebody has to sign in
        return None
    if sent and not any(f.filename for _name, f in request.files.items(multi=True)):
        return None                             # a form without a file, such as one that deletes
    try:
        key = storage.admit(customer["id"], company_id, request.content_length or 0)
    except storage.Full as e:
        return jsonify({"error": str(e), "code": "storage_full"}), e.status
    except acq_costs.ProductError as e:
        return _product_error(e)
    if key:
        g.room = company_id, key
    return None


@app.teardown_request
def _files_arrived(_error):
    room = g.pop("room", None)
    if room:
        try:
            storage.arrived(*room)
        except Exception:  # noqa: BLE001 — the files are there; the next look at them is right again
            app.logger.exception("the room taken by company %s was not noted", room[0])


# The requests that begin a larger piece of work (work_queue.py). Two of an account run at a time and
# the next ones wait; when enough wait already, nothing more is begun.
_STARTS_WORK = {"run", "recon_run", "ar_run", "crossborder_run", "cash_run", "market_intel_run",
                "onboarding_generate", "fusion_conversation_handoff", "brain_import_start",
                "brain_import_retry", "studio_video_make"}


@app.before_request
def _room_for_work():
    if request.endpoint not in _STARTS_WORK or config.work_at_once() is None:
        return None
    try:
        work_queue.ask(_brain_company()[1])
    except work_queue.TooMany as e:
        return jsonify({"error": str(e), "code": "work_full"}), e.status
    return None


# 使用记录 — what a request was, when it is on the list in usage.yaml (docs/usage-records.md).
@got_request_exception.connect_via(app)
def _note_exception(_sender, exception, **_extra):
    g.exception_class = type(exception).__name__      # the class only: its text may quote a file


@app.after_request
def _usage_after(response):
    # Not signed in, or too many requests: those would only fill the table.
    if request.path.startswith("/api/") and response.status_code not in (401, 429):
        _record_request(response)
    return response


@usage.quietly
def _record_request(response):
    """Write down an action, or a request of another kind that failed inside the app."""
    status, files = response.status_code, request.__dict__.get("files")     # only if it was read
    name = usage.action_of(request.method, request.endpoint, (request.view_args or {}).get("kind"))
    if name is None and status < 500:
        return
    answer = response.get_json(silent=True) if response.is_json else None
    answer = answer if isinstance(answer, dict) else {}
    if name == "chat_files" and "ask" in answer:    # nothing was stored: the files come again
        return
    customer, company_id = _brain_company()
    if not customer or not company_id:
        return
    what = {"status": status, "reason": answer.get("code") or g.get("exception_class"),
            "took_ms": round((time.perf_counter() - g.request_started) * 1000)}
    if name is None:
        usage.error(company_id, request.endpoint, **what)
        return
    sent = [f.filename for _, f in (files.items(multi=True) if files else ()) if f.filename]
    usage.action(company_id, name, files=len(sent), file_bytes=request.content_length,
                 file_kinds=(_chat_file_kinds(answer) if name == "chat_files" and status < 400 else
                             {os.path.splitext(n)[1].lstrip(".").lower() for n in sent}), **what)
    if status >= 400:
        return
    if name in usage.pack()["sales_actions"]:
        sales_totals.refresh(company_id)
    if name == "fusion_question" and answer.get("conversation_id"):
        usage.joint_answer(company_id, customer["id"], answer["conversation_id"])


def _chat_file_kinds(chat_view):
    """What the files of the newest turn of a chat were, from the labels in its answer. A label
    that no kind has is the name of a finance check."""
    kinds = {label: kind for kind, label in {**chat_files.LABELS, **chat_work.LABELS}.items()}
    read = ((chat_view.get("turns") or [{}])[-1].get("answer") or {}).get("read") or []
    return {kinds.get(line["label"], chat_work.FINANCE) for line in read}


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

# Website accounts (the `accounts` table): the owner plus anyone they invite.
CUSTOMERS = CustomerStore()

# The persistent "company brain": the database (SQLite at data/company_brain.db by
# default, Postgres via DATABASE_URL) that remembers what every PAST run learned
# (metrics, profile, glossary, report preferences), keyed on the account email.
db.init_db()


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
    try:                                    # and for the AI 获客 platform files
        acq_costs.validate_all_packs()
        acq_actions.validate_packs()
        acq_listing.validate_pack()
        acq_outreach.validate_pack()
        acq_pictures.validate_pack()
        acq_videos.validate_pack()
        disc_candidates.validate_pack()
        disc_trends.validate_pack()
        disc_ideas.validate_pack()
        disc_rules.validate_pack()
        disc_market.validate_pack()
        disc_test.validate_pack()
        model_keys.validate_pack()
        chat_facts.validate_pack()
        agent.validate_pack()
        usage.validate_pack()
        terms.validate_pack()
    except acq_costs.PackError as e:
        raise SystemExit(f"  [!!]  Acquisition pack error — the app cannot start: {e}")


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


def _agents_payload():
    """The org chart for the UI. `name_cn` is the Chinese role name the live feed
    shows; `model` is the EFFECTIVE model (a per-agent override wins over the
    default and the domestic preset)."""
    return [{"id": a["id"], "name": a["name"], "title": a["title"],
             "name_cn": a.get("name_cn", ""), "reports_to": a["reports_to"],
             "model": config.effective_model(a["id"])}
            for a in config.AGENTS]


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

    if db_ok and not config.run_scheduler_in_process():
        owner_watch.look_soon()         # the worker of the timed jobs cannot say that it died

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
    html = (html.replace("__PRODUCT_NAME__", config.product_name())
                .replace("__PRODUCT_TAGLINE__", config.product_tagline())
                .replace("__BASE_URL__", request.url_root))
    return Response(html, mimetype="text/html")


@app.route("/")
def home():
    return _spa_shell()


@app.route("/login")
def login_page():
    """SPA entry that pops the login modal — the target of the /company-brain guard. The
    one-time links of the owner lead here too (/login#invite=…, access.py): the page reads what
    stands after the "#", which browsers never send, and posts it to /api/link."""
    return _spa_shell()


@app.route("/agents")
def agents_page():
    """The Agents (report-product) section landing. Served to EVERYONE — the SPA
    shows a concise sign-in intro to logged-out visitors and the 工作台 to members
    (the report DATA endpoints stay login-gated server-side, so the shell is safe)."""
    return _spa_shell()


@app.route("/fusion")
def fusion_page():
    """The Fusion chat shell. Served to everyone: logged-out visitors get the SPA's
    sign-in card, and every /api/fusion/* data route requires a login."""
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
@app.route("/today")
@app.route("/settings")
@app.route("/owner")
@app.route("/model-keys")
@app.route("/acquisition")
@app.route("/acquisition/<tab>")
@app.route("/studio")
@app.route("/studio/<tab>")
@app.route("/chat")
@app.route("/chat/<int:run_id>")
@app.route("/agent")
@app.route("/agent/<int:run_id>")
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
    """The org chart, used by the UI to draw the team and label the live feed."""
    return jsonify(_agents_payload())


def _visitors_help():
    """How somebody without an account reaches the owner of this site: an address the owner chose,
    or a contact. The project's own page would be public, and nobody there runs this site."""
    return {"url": config.chosen_issues_url(), "contact": config.site_contact()}


@app.route("/api/meta")
def meta():
    """Product identity + the copy knobs every surface needs."""
    return jsonify({
        "product_name": config.product_name(),
        "product_tagline": config.product_tagline(),
        "product_byline": config.product_byline(),
        "report_goal_templates": config.REPORT_GOAL_TEMPLATES,
        # Who may sign up right now (first_owner / invite_only / closed) — never
        # the invite list itself.
        "signup": {"mode": _signup_mode()},
        # Whether sign-up and password reset use an SMS code (PHONE_VERIFICATION=1).
        "phone_verification": config.phone_verification_required(),
        # Whether 忘记密码 sends a link by email; without it the owner makes one (/owner).
        "password_by_email": account_mail.resets(),
        # Whether every account may open /fusion, or the owner alone.
        "fusion": not config.sellers_pay(),
        # On a server the browser keeps a sign-in only over https. On http it is gone at once,
        # and the pages say so instead of asking for the password again and again.
        "https_only": bool(app.config["SESSION_COOKIE_SECURE"]),
        # The project's GitHub Issues, or ISSUES_URL: where 问题反馈 leads the owner of the site.
        "issues_url": config.issues_url(),
        # Where it leads somebody without an account. A seller writes in the app (/api/messages).
        "visitors_help": _visitors_help(),
        # 使用记录: which notice the sign-up form has to show, None when nothing is recorded.
        "usage": {"notice": usage.pack()["notice"] if config.usage_records() else None,
                  "keep_days": config.usage_keep_days(), "contact": config.site_contact()},
        # 使用条款: the version a sign-up form has to show, None while nobody is asked.
        "terms": terms.version() if terms.in_force() else None,
    })


@app.route("/api/industries")
def industries():
    """The industry template packs on disk (key + Chinese display name), for the
    per-run override dropdown on the task form. Read fresh so a newly-added pack
    shows up without a restart."""
    return jsonify(industry_packs.available_industries())


# ---------------------------------------------------------------------------
# Start a run
# ---------------------------------------------------------------------------
@app.route("/api/run", methods=["POST"])
@limiter.limit(config.run_rate_limit, key_func=_run_rate_key)
def run():
    # Re-read .env on every run so editing your key + clicking "Start the team"
    # picks it up immediately — no server restart needed. override=True means the
    # .env value always wins over any stale ANTHROPIC_API_KEY left in your shell.
    config.load_env()

    # Runs require a signed-in account.
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再生成报告。"}), 401
    refused = _needs_key(_brain_company()[1])
    if refused:
        return refused

    goal = (request.form.get("goal") or "").strip()
    if not goal:
        return jsonify({"error": "请写明想让团队做什么。"}), 400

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
    memory = SharedMemory(job_id, owner_account_id=customer["id"], store_dir=MEMORY_DIR, goal=goal,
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
        stem, extension = os.path.splitext(safe_name)
        suffix = 2
        while os.path.exists(path):
            path = os.path.join(job_upload_dir, f"{stem}-{suffix}{extension}")
            suffix += 1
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
                storage.second_name(sp, dest)       # already encrypted
                crypto.encrypt_file_in_place(dest)  # idempotent — guarantees at-rest
        except Exception as e:
            memory.log("system", f"Upload not persisted for scheduling ({e}).", type="info")

    # Decide which industry pack this run uses: the form override wins, else the
    # company profile's industry (Phase 3), else generic. Resolved here (against
    # this request's company_id) so the choice is fixed before the thread starts.
    industry_key = _resolve_industry(industry_override, company_id)

    # Run the team in the background so the web request returns immediately. The
    # company_id / run_id let the team read & write the persistent company brain.
    thread = threading.Thread(
        target=_run_team,
        args=(memory, company_id, run_id, industry_key), daemon=True)
    thread.start()

    return jsonify({"job_id": job_id})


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


def _run_for(company_id, memory, build, kind="report"):
    """Run one piece of work in the background for an account, whose key pays for its model calls
    (model_keys.payer), when it is its turn (work_queue.py, where `kind` is explained). Whatever
    fails, even while the team is built, is shown on the page. Returns the payer, which knows
    whether the key worked."""
    who = None

    def waits(text):
        memory.log("ceo", text)
        memory.set_status("waiting")
    try:
        with work_queue.turn(company_id, kind, job=memory.job_id, waits=waits,
                             alive=memory.touch) as waited:
            if waited:
                memory.set_status("starting")
                memory.log("ceo", "轮到这一项了，现在开始。")
            with model_keys.account(company_id) as who:
                build().run()
    except Exception as e:
        _broke_early(memory, memory.snapshot().get("run_id"), e)
    return who


def _broke_early(memory, run_id, e):
    """End a run that failed before its team was ready; a team that is ready ends its own."""
    if memory.snapshot().get("status") != "error":
        try:
            metrics_store.finish_run(run_id, RUN_FAILED, report_path=memory.job_id)
        finally:
            memory.set_error(str(e) if isinstance(e, work_queue.Stopped) else f"{type(e).__name__}: {e}")


def _run_team(memory, company_id=None, run_id=None, industry_key=None):
    """Background target for the report team."""
    return _run_for(company_id, memory, lambda: Orchestrator(
        memory, company_id=company_id, run_id=run_id, industry_key=industry_key))


def _run_recon(memory, files_by_role, platform_key=None, period_label=None,
               company_id=None, run_id=None, account_id=None):
    """Background target for a 对账 run — the settlement-reconciliation sibling of
    _run_team."""
    return _run_for(company_id, memory, lambda: SettlementOrchestrator(
        memory, files_by_role, platform_key=platform_key, period_label=period_label,
        company_id=company_id, run_id=run_id, account_id=account_id), "recon")


def _run_ar(memory, files_by_role, format_key=None, period_label=None,
            company_id=None, run_id=None, account_id=None, saved_on=None):
    """Background target for an 应收账款 run — the AR sibling of _run_recon. Produces
    the aging report (auto-deliverable) + 催收 drafts that are NEVER auto-sent (human
    approve-then-send only)."""
    return _run_for(company_id, memory, lambda: AROrchestrator(
        memory, files_by_role, format_key=format_key, period_label=period_label,
        company_id=company_id, run_id=run_id, account_id=account_id, saved_on=saved_on), "ar")


def _run_market_intel_for_company(memory, pool, watchlist, *, company_name=None,
                                  period_label=None, company_id=None, run_id=None,
                                  account_id=None):
    """Background target for ONE 跨境市场情报日报 run (PHASE B). The expensive web search
    already happened ONCE in the shared collection; this only slices `pool` to this
    account + words the prose."""
    return _run_for(company_id, memory, lambda: MarketIntelOrchestrator(
        memory, pool, watchlist, company_name=company_name, period_label=period_label,
        company_id=company_id, run_id=run_id, account_id=account_id), "market")


def _collect_market_intel_pool():
    """PHASE A: run the SHARED weekly web-search collection across the deduped union of all
    active watchlists ONCE, gate by publish date in Python, and store the pool. Returns the
    pool dict (or None if there are no active watchlists). This runs NO LLM (it is purely
    deterministic) — its only cost is the external search API, not a model —
    so it records no per-customer Run (the per-customer reports below are the
    RUN_KIND_MARKET_INTEL runs, which record their model cost; RUN_KIND_MI_COLLECT stays reserved for future audit use)."""
    watchlists = [wl for wl in metrics_store.list_active_mi_watchlists()
                  if not metrics_store.company_is_blocked(wl.get("company_id"))]
    if not watchlists:
        return None
    pool = market_intel_engine.collect_daily_intel(watchlists)
    try:
        metrics_store.upsert_mi_pool(pool.get("period_label"), pool)
    except Exception:
        pass
    return pool


def _timed_customer(company_id):
    """The account timed work is done for, or None when it is gone or blocked. Nothing is
    switched off for a blocked account, so its work goes on once it is unblocked."""
    email = metrics_store.get_company_account_email(company_id)
    customer = CUSTOMERS.find_by_email(email) if email else None
    return None if _is_blocked(customer) else customer


def _tell_key(company_id, name, who, channels, *, job_id=None, done=True):
    """After timed work: when the seller's own key paid for none of it, or not for all, the seller
    hears of it once, until a key works again; 聊天 and 设置 say so for as long. `done` is whether
    there is a report at all."""
    why = who and (who.missing or who.refused)
    if not why:
        return
    what = f"「{name}」这次{'缺少 AI 写的部分' if done else '没有生成'}。"
    try:
        new = model_keys.start_notice(company_id, what, why)
        if new:
            delivery.deliver_key_notice(
                company_id=company_id, notice_id=new, channels=channels, what=what, why=why,
                recipient_email=metrics_store.get_company_account_email(company_id), job_id=job_id)
    except Exception:  # noqa: BLE001 — the work itself is done
        app.logger.exception("the notice about the key of company %s failed", company_id)


def _run_market_intel_daily():
    """The daily 08:00 system job: collect ONCE, then fan out a per-customer report +
    delivery for every active watchlist. One expensive collection + N cheap
    personalizations."""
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
        customer = _timed_customer(company_id)
        if not customer:
            continue
        customer_id = customer["id"]
        company_name = (metrics_store.get_profile(company_id) or {}).get("company_name") or ""
        job_id = uuid.uuid4().hex[:12]
        goal = f"跨境市场情报日报：{period_label}"
        memory = SharedMemory(job_id, owner_account_id=customer["id"], store_dir=MEMORY_DIR, goal=goal,
                              output_dir=os.path.join(OUTPUT_DIR, job_id))
        JOBS[job_id] = memory
        try:
            run_id = metrics_store.create_run(company_id, goal, kind=RUN_KIND_MARKET_INTEL)
        except Exception:
            run_id = None
        memory.set_company_id(company_id)
        memory.set_run_id(run_id)
        with work_queue.timed():
            who = _run_market_intel_for_company(
                memory, pool, wl, company_name=company_name, period_label=period_label,
                company_id=company_id, run_id=run_id, account_id=customer_id)
        # Deliver the finished report on the customer's channels (best-effort).
        try:
            _deliver_market_intel(company_id, run_id, company_name, memory,
                                  occurrence=f"market_intel:{period_label}")
        except Exception as e:
            memory.log("ceo", f"日报送达跳过（{e}）。", type="info")
        _tell_key(company_id, "跨境市场情报日报", who, _market_intel_channels(company_id))


def _market_intel_channels(company_id):
    """The customer's 送达设置 (profile 'mi_delivery_channels', default email); 企业微信 is dropped
    if no group webhook is configured (it would silently fail otherwise)."""
    chosen = (metrics_store.get_profile(company_id) or {}).get("mi_delivery_channels")
    return _working_channels(company_id, chosen)


def _working_channels(company_id, chosen):
    webhook = (metrics_store.get_branding(company_id) or {}).get("wechat_webhook")
    return [c for c in (chosen or ["email"]) if c != "wechat" or webhook] or ["email"]


def _deliver_market_intel(company_id, run_id, company_name, memory, *, occurrence=None):
    """Email / 企业微信 delivery of a finished 跨境市场情报日报, reusing delivery.deliver_report.
    Channels: _market_intel_channels."""
    if not (company_id and run_id):
        return
    channels = _market_intel_channels(company_id)
    email = metrics_store.get_company_account_email(company_id)
    snap = memory.snapshot()
    if snap.get("status", "done") != "done" or not snap.get("final_report"):
        return
    pdf_path = metrics_store.report_pdf_path(company_id, run_id)
    delivery.deliver_report(
        company_id=company_id, run_id=run_id, channels=channels,
        pdf_path=(pdf_path if os.path.isfile(pdf_path) else None),
        report_markdown=snap.get("final_report") or "",
        company_name=company_name or "本公司",
        # No scheduled_jobs row behind this delivery: memory.job_id is the run's
        # in-memory key, not deliveries.job_id (an integer FK to scheduled_jobs).
        recipient_email=email, job_id=None, occurrence=occurrence,
        title="跨境市场情报日报")


def _run_crossborder(memory, kind, files_by_role, period_label=None,
                     company_id=None, run_id=None, account_id=None):
    """Background target for a 跨境财务 evidence-engine run (三流合一 / 退税 / 发票审核 /
    无票免税). The engine computes each number. Optional Fusion review ranks exceptions."""
    return _run_for(company_id, memory, lambda: crossborder_orchestrator.CrossBorderRunner(
        memory, kind, files_by_role, period_label=period_label,
        company_id=company_id, run_id=run_id, account_id=account_id), "crossborder")


def _run_cash_position(memory, *, period_label=None, company_id=None, run_id=None,
                       account_id=None):
    """Background target for a 现金位置/资金跑道 run — the cash-capstone sibling of _run_recon.
    The capstone CONSUMES the 跨境财务 hub READ-ONLY (it reads persisted 对账/退税 results, never
    re-reconciling)."""
    return _run_for(company_id, memory, lambda: CashPositionOrchestrator(
        memory, period_label=period_label,
        company_id=company_id, run_id=run_id, account_id=account_id), "cash")


def _cash_channels(company_id):
    """The channels of the cash settings' prefs (default email), like _market_intel_channels."""
    prefs = (metrics_store.get_cash_settings(company_id) or {}).get("prefs") or {}
    return _working_channels(company_id, prefs.get("delivery_channels"))


def _deliver_cash_position(company_id, run_id, company_name, memory, *, occurrence=None):
    """Email / 企业微信 delivery of a finished 现金位置/资金跑道 report, reusing delivery.deliver_report.
    Channels: _cash_channels. Mirrors _deliver_market_intel."""
    if not (company_id and run_id):
        return
    channels = _cash_channels(company_id)
    email = metrics_store.get_company_account_email(company_id)
    snap = memory.snapshot()
    if snap.get("status", "done") != "done" or not snap.get("final_report"):
        return
    pdf_path = metrics_store.report_pdf_path(company_id, run_id)
    delivery.deliver_report(
        company_id=company_id, run_id=run_id, channels=channels,
        pdf_path=(pdf_path if os.path.isfile(pdf_path) else None),
        report_markdown=snap.get("final_report") or "",
        company_name=company_name or "本公司",
        # No scheduled_jobs row behind this delivery: memory.job_id is the run's
        # in-memory key, not deliveries.job_id (an integer FK to scheduled_jobs).
        recipient_email=email, job_id=None, occurrence=occurrence,
        title="现金位置报告")


def _run_cash_position_cadence():
    """Scheduled system job: for every account opted into 现金位置 auto-delivery (an active
    cash_position_settings row), recompute the forward position from the hub READ-ONLY and
    deliver it. cadence ('weekly'|'daily') is
    per-account — a 'weekly' account fires only on Mondays. One headless run each, billed COGS."""
    if not config.cash_position_enabled():
        return
    # Weekday in Asia/Shanghai (the scheduler's tz) — a naive datetime.now() on a non-Shanghai
    # server would gate weekly delivery on the wrong day.
    today = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    is_monday = today.weekday() == 0
    for st in metrics_store.list_active_cash_settings():
        company_id = st.get("company_id")
        if not company_id:
            continue
        cadence = ((st.get("prefs") or {}).get("cadence") or "weekly").lower()
        if cadence == "weekly" and not is_monday:
            continue
        customer = _timed_customer(company_id)
        if not customer:
            continue
        customer_id = customer["id"]
        company_name = (metrics_store.get_profile(company_id) or {}).get("company_name") or ""
        job_id = uuid.uuid4().hex[:12]
        goal = "现金位置与资金跑道"
        memory = SharedMemory(job_id, owner_account_id=customer["id"], store_dir=MEMORY_DIR, goal=goal,
                              output_dir=os.path.join(OUTPUT_DIR, job_id))
        JOBS[job_id] = memory
        try:
            run_id = metrics_store.create_run(company_id, goal, kind=RUN_KIND_CASH_POSITION)
        except Exception:
            run_id = None
        memory.set_company_id(company_id)
        memory.set_run_id(run_id)
        with work_queue.timed():
            who = _run_cash_position(memory, company_id=company_id, run_id=run_id,
                                     account_id=customer_id)
        try:
            _deliver_cash_position(company_id, run_id, company_name, memory,
                                   occurrence=f"cash:{today.isoformat()}")
        except Exception as e:
            memory.log("ceo", f"现金位置送达跳过（{e}）。", type="info")
        _tell_key(company_id, "现金位置与资金跑道", who, _cash_channels(company_id))


# ---------------------------------------------------------------------------
# Scheduled runs ("定时任务") — the product shows up on its own cadence.
# A fire reuses the EXACT interactive run path and per-call cost metering.
# ---------------------------------------------------------------------------
def _fixed_file_roots(company_id):
    """Where a 定时任务 may pin files from: the account's own uploads, the server-made
    跨境 pin folders (UPLOAD_DIR/cbsched/<company>/<random>/), and any folder the owner lists in
    TANGENT_WORKSPACE_ROOTS. Nothing else on the server — a pinned file is sent to the
    model providers and quoted in an emailed report."""
    roots = []
    if company_id:
        roots.extend([metrics_store.company_uploads_dir(company_id),
                      os.path.join(UPLOAD_DIR, "cbsched", str(company_id))])
    return roots + workspace.roots_from_env()


def _fixed_file_path(path, company_id, *, stored_job=None):
    """The real path of one pinned file if it is allowed (see _fixed_file_roots), else
    None. Relative paths resolve against BASE_DIR; symlinks are followed before the
    check, so a link inside an upload folder cannot point outside it."""
    if isinstance(path, dict):
        path = path.get("path")
    p = (path or "").strip() if isinstance(path, str) else ""
    if not p:
        return None
    full = p if os.path.isabs(p) else os.path.join(BASE_DIR, p)
    pins = os.path.realpath(os.path.join(UPLOAD_DIR, "cbsched"))
    actual = os.path.realpath(full)
    if workspace.is_in_workspace(actual, [pins]):
        if not company_id:
            return None
        if workspace.is_in_workspace(actual, [os.path.join(pins, str(company_id))]):
            return actual
        # Older releases pinned under cbsched/<random>/. Only the original
        # persisted, role-tagged workflow job may read one of these legacy files.
        relative = os.path.relpath(actual, pins).split(os.sep)
        legacy = (len(relative) == 2 and re.fullmatch(r"[0-9a-f]{16}", relative[0]))
        if legacy and stored_job and stored_job.get("company_id") == company_id:
            allowed = stored_job.get("fixed_file_paths") or []
            if (crossborder_orchestrator.is_kind(stored_job.get("engine_kind"))
                    and any(isinstance(i, dict) and i.get("role")
                            and os.path.abspath(i.get("path") or "") == actual for i in allowed)):
                return actual
        return None
    if not workspace.is_in_workspace(full, _fixed_file_roots(company_id)):
        return None
    return os.path.realpath(full)


def _fixed_paths_rejected(paths, company_id):
    """The entries of a client-sent fixed_file_paths list that are not allowed."""
    if not isinstance(paths, list):
        return ["(not a list)"]
    return [p for p in paths if _fixed_file_path(p, company_id) is None]


def _fixed_path_error(customer):
    return jsonify({"error": (
        "固定文件只能来自你上传过的文件，或站点所有者在 TANGENT_WORKSPACE_ROOTS 中允许的文件夹。"
        if _runs_site(customer) else "固定文件只能来自你自己上传过的文件。")}), 400


def _scheduled_job_source_files(job, company_id):
    """The input file paths for one fire. 'fixed_files' → the pinned list, each one
    re-checked against _fixed_file_roots (relative paths resolved against BASE_DIR);
    'latest_upload' → every file in the account's most recent persisted upload batch
    (data/uploads/<company_id>/<batch>/)."""
    mode = job.get("source_mode") or SOURCE_LATEST_UPLOAD
    if mode == SOURCE_FIXED_FILES:
        out = []
        for p in (job.get("fixed_file_paths") or []):
            full = _fixed_file_path(p, company_id)
            if full and os.path.isfile(full):
                out.append(full)
        return out
    latest = metrics_store.latest_upload_dir(company_id)
    return metrics_store.list_files(latest) if latest else []


def _snapshot_schedule_files(job, destination):
    """Freeze each role once for the engine, preserving encrypted file contents."""
    roles = crossborder_orchestrator.REGISTRY[job["engine_kind"]]["roles"]
    allowed = {role for role, _, _, _ in roles}
    files = {}
    for item in job.get("fixed_file_paths") or []:
        role = item.get("role") if isinstance(item, dict) else None
        if role not in allowed or role in files:
            raise ValueError("定时任务的文件角色无效或重复。")
        source = _fixed_file_path(item, job["company_id"], stored_job=job)
        if not source or not os.path.isfile(source):
            raise ValueError("定时任务的文件缺失或无法使用。")
        name = os.path.basename(source)
        target = os.path.join(destination, role + os.path.splitext(name)[1])
        shutil.copyfile(source, target)
        files[role] = (target, name)
    if any(required and role not in files for role, _, required, _ in roles):
        raise ValueError("定时任务缺少必要的核验文件。")
    return files


def _execute_scheduled_job(job, llm=None):
    """Run one 定时任务 through the SAME run path as an interactive run, then
    deliver the finished report. Called by ReportScheduler on each cron fire in
    production, or directly by a test with an injected `llm` (so no real API call
    is made). `job` is a dict from metrics_store.

    Flow: resolve the account → gather source files → open a run + build shared
    memory → run the team headlessly (the branded PDF is rendered inside the
    orchestrator's _finish_run) → deliver over the job's channels → stamp
    last_status. Returns a small dict for tests."""
    job_id = job.get("id")
    company_id = job.get("company_id")
    email = (job.get("account_email") or "").strip()
    company_name = (job.get("company_name") or "").strip() or "本公司"
    channels = job.get("delivery_channels") or []
    goal = (job.get("goal_template") or "").strip() or "生成上周经营周报"

    result = {"job_id": job_id, "ran": False, "status": None, "run_id": None}

    customer = CUSTOMERS.find_by_email(email) if email else None
    if not customer or metrics_store.get_company_account_email(company_id) != customer["email"]:
        metrics_store.mark_job_run(job_id, "skipped_no_account")
        result["status"] = "skipped_no_account"
        return result
    if _is_blocked(customer):       # the job is left as it is: it goes on once unblocked
        result["status"] = "skipped_blocked"
        return result
    recipient_email = customer.get("email")

    engine_kind = (job.get("engine_kind") or "").strip()
    # 今日晨报: no run and no model call, only the morning page's facts sent to the seller.
    if engine_kind == operator_digest.JOB_KIND:
        try:
            status = operator_digest.send(job, recipient_email=recipient_email)
        except Exception:
            app.logger.exception("morning digest failed for job %s", job_id)
            status = RUN_FAILED
        metrics_store.mark_job_run(job_id, status)
        result.update(ran=status != operator_digest.STATUS_NOTHING, status=status)
        return result

    # 自动收取文件: look in the seller's folder. Its runs are figures only, with no model call.
    if engine_kind == file_pickup.JOB_KIND:
        try:
            status = file_pickup.check(company_id, customer["id"])      # stamps the job row
        except Exception:
            app.logger.exception("file pickup failed for job %s", job_id)
            status = RUN_FAILED
        result.update(ran=status in (RUN_SUCCEEDED, RUN_FAILED), status=status)
        return result

    # 跨境财务 auto-delivery: a job targeting an evidence engine (threeflow/rebate/invoice/
    # vatexempt) runs THAT engine on its role-keyed source files and delivers the read-only
    # report on the same rails. (AR 催收 is NOT a cross-border kind and never auto-sends.)
    if crossborder_orchestrator.is_kind(engine_kind):
        headless_job_id = "sched-%s-%s" % (job_id, uuid.uuid4().hex[:8])
        memory = SharedMemory(headless_job_id, owner_account_id=customer["id"], store_dir=MEMORY_DIR, goal=goal,
                              output_dir=os.path.join(OUTPUT_DIR, headless_job_id))
        try:
            run_id = metrics_store.create_run(company_id, goal, kind=RUN_KIND_CROSSBORDER)
        except Exception:
            run_id = None
        result["run_id"] = run_id
        try:
            with tempfile.TemporaryDirectory(prefix="commerce-fire-") as staging:
                files_by_role = _snapshot_schedule_files(job, staging)
                with model_keys.account(company_id):
                    crossborder_orchestrator.CrossBorderRunner(
                        memory, engine_kind, files_by_role, period_label=None,
                        company_id=company_id, run_id=run_id, account_id=customer["id"]).run()
        except Exception as e:
            _broke_early(memory, run_id, e)
        result["ran"] = True
        status = RUN_SUCCEEDED
        if run_id:
            try:
                status = (metrics_store.get_run(run_id) or {}).get("status") or RUN_SUCCEEDED
            except Exception:
                status = RUN_FAILED
        if not run_id or status != RUN_SUCCEEDED or memory.snapshot().get("status") != "done":
            metrics_store.mark_job_run(job_id, RUN_FAILED)
            result["status"] = RUN_FAILED
            return result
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
                job_id=job_id, occurrence=job.get("occurrence"),
                title=crossborder_orchestrator.REGISTRY[engine_kind]["report_title"])
        except Exception:
            pass
        metrics_store.mark_job_run(job_id, status)
        result["status"] = status
        return result

    # A weekly report is written by models. Without a key of the seller's own there is none this
    # time; the job stays switched on, and the seller is told once.
    who, named = model_keys.payer(company_id), (job.get("name_cn") or "经营周报")[:60]
    if who.missing and llm is None:
        _tell_key(company_id, named, who, channels, job_id=job_id, done=False)
        metrics_store.mark_job_run(job_id, "skipped_no_key")
        result["status"] = "skipped_no_key"
        return result

    # Gather this fire's input files (latest upload batch, or the pinned list).
    files = _scheduled_job_source_files(job, company_id)

    # Build shared memory headlessly — a synthetic job id keeps outputs/<id>/ tidy
    # and never collides with an interactive browser job.
    headless_job_id = "sched-%s-%s" % (job_id, uuid.uuid4().hex[:8])
    memory = SharedMemory(headless_job_id, owner_account_id=customer["id"], store_dir=MEMORY_DIR, goal=goal,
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

    # Open a run row so this fire persists identically to an interactive run.
    try:
        run_id = metrics_store.create_run(company_id, goal)
    except Exception:
        run_id = None
    result["run_id"] = run_id

    industry_key = _resolve_industry(job.get("industry_override"), company_id)

    try:
        with model_keys.account(company_id, who):
            Orchestrator(memory, llm=llm, company_id=company_id, run_id=run_id,
                         industry_key=industry_key).run()
    except Exception as e:
        _broke_early(memory, run_id, e)
    result["ran"] = True

    # The orchestrator recorded the authoritative status on the run row; read it back.
    status = RUN_SUCCEEDED
    if run_id:
        try:
            status = (metrics_store.get_run(run_id) or {}).get("status") or RUN_SUCCEEDED
        except Exception:
            status = RUN_FAILED

    done = bool(run_id) and status == RUN_SUCCEEDED and memory.snapshot().get("status") == "done"
    _tell_key(company_id, named, who, channels, job_id=job_id, done=done)
    if not done:
        metrics_store.mark_job_run(job_id, RUN_FAILED)
        result["status"] = RUN_FAILED
        return result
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
            job_id=job_id, occurrence=job.get("occurrence"))
    except Exception:
        pass

    metrics_store.mark_job_run(job_id, status)
    result["status"] = status
    return result


# The 定时任务 scheduler (APScheduler). Created at import, but only STARTED at boot
# (in __main__ via _start_scheduler) so importing app.py for tests never spins up a
# background thread. Routes that change jobs call SCHEDULER.reload() to re-sync.
SCHEDULER = ReportScheduler(_execute_scheduled_job)


def _run_usage_nightly():
    """Every night: delete 使用记录 and links that are too old, and work out the monthly sales
    again."""
    access.prune()
    usage.prune()
    for company_id in usage.asked():
        sales_totals.refresh(company_id)


def _watch():
    owner_watch.patrol(here=True)


def register_system_jobs(scheduler, wrap=None):
    """Add the built-in jobs that are not 定时任务 rows. The in-process scheduler below and
    the Docker worker (root scheduler.py) both call this, so a job added here runs in both.
    `wrap(name, func)` lets the worker put its cross-process lock around each one."""
    wrap = wrap or (lambda name, func: func)
    jobs = (
        # 跨境市场情报日报 — collect ONCE then fan out a per-customer report every morning at
        # 08:00 (Asia/Shanghai). Inert until MI_ENABLED (the job checks config.mi_enabled()).
        ("market-intel-daily", _run_market_intel_daily, config.mi_collection_cron()),
        # 现金位置/资金跑道 — recompute + deliver the forward cash position on each opted-in
        # account's cadence (weekly→Mondays, daily→every day); the job applies the cadence and
        # the cash_position feature gate. ON by default (reads the brain, no external backend).
        ("cash-position-cadence", _run_cash_position_cadence, config.cash_position_cron()),
        # 使用记录 — delete what is too old, work out the sales totals again. Figures only.
        ("usage-nightly", _run_usage_nightly, "20 4 * * *"),
        # End work that was cut off, and tell the owner of the site what went wrong.
        ("owner-watch", _watch, "*/5 * * * *"),
    )
    for name, func, cron in jobs:
        scheduler.add_system_job(name, wrap(name, func), cron)


register_system_jobs(SCHEDULER)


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


# The SERVER-side twin of run_feed.js's filter: the orchestrator's context-block
# debug confirmations (which echo prompt content), metric-extraction bookkeeping
# and length warnings stay out of the live feed. What gets LOGGED is unchanged —
# tests and debugging keep the full feed; the filter lives at the route.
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
# Runs saved before budgets were removed still carry these lines.
_LEGACY_BUDGET_PREFIX = "Token budget reached"


# A failed run shows its real error (a wrong key, an empty provider balance or an
# unreachable endpoint is something the person running this install can fix), but
# anything key-shaped is redacted and the text is capped. The UI escapes it.
_RUN_ERROR_PREFIX = "生成失败："
_RUN_ERROR_MAX_CHARS = 400
_SECRETISH_RE = re.compile(
    r"(?:sk|tng)-[A-Za-z0-9_\-]{6,}"                # sk-…, tng-sk-… style keys
    r"|Bearer\s+\S+"                                 # auth headers echoed in errors
    r"|[A-Za-z0-9_\-]{32,}",                          # long opaque tokens
    re.IGNORECASE)


# These errors are already written for the seller (providers.KeyRefused).
_SELLERS_WORDS_RE = re.compile(r"^(?:Hit an error: )?(?:KeyRefused: )?(?=[\u4e00-\u9fff])")


# An error that names a setting of the server says nothing to a seller: only the owner reads it.
_SETTING_RE = re.compile(r"\.env\b|_API_KEY\b")


def _public_run_error(text):
    """A run error safe to show: key-shaped substrings redacted, length capped."""
    msg = _SECRETISH_RE.sub("[redacted]", str(text or "").strip()) or "未知错误"
    if _SETTING_RE.search(msg) and not _runs_site(_current_customer()):
        return f"这个站点的模型没有设置好，{site_owner.OWNERS_TURN}"
    msg = _SELLERS_WORDS_RE.sub("", msg)
    if len(msg) > _RUN_ERROR_MAX_CHARS:
        msg = msg[:_RUN_ERROR_MAX_CHARS].rstrip() + "…"
    return msg


def _customer_safe_activity(activity):
    """The activity feed with internal bookkeeping entries removed and error lines
    redacted + capped."""
    out = []
    for a in activity or []:
        if not isinstance(a, dict):
            continue
        msg = str(a.get("message") or "")
        if a.get("agent") == "token_manager" or msg.startswith(_LEGACY_BUDGET_PREFIX):
            continue
        if a.get("type") == "info" and msg.startswith(_MACHINERY_INFO_PREFIXES):
            continue
        if msg.startswith("Output hit its length ceiling"):
            continue
        if a.get("type") == "error":
            shown = dict(a)
            shown["agent"] = "system"
            shown["message"] = _RUN_ERROR_PREFIX + _public_run_error(msg)
            out.append(shown)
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
    snapshot = memory.snapshot() if memory is not None else {}
    owner = snapshot.get("owner_account_id")
    if owner:
        customer = _current_customer()
        if not customer:
            return jsonify({"error": "请先登录。"}), 401
        if owner != customer["id"]:
            return jsonify({"error": "无权访问该任务。"}), 403
        return None, None
    owner_company = snapshot.get("company_id")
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
        return jsonify({"error": "找不到这个任务。"}), 404
    snap = memory.snapshot()
    # Phase 4 — a job owned by a company is only pollable by that company.
    if snap.get("company_id") or snap.get("owner_account_id"):
        refusal, code = _job_owner_check(job_id)
        if refusal is not None:
            return refusal, code
    # The feed drops internal bookkeeping lines (prompt-echo debug, token
    # accounting); errors are shown redacted + capped. What is LOGGED is unchanged.
    snap.pop("owner_account_id", None)
    if "fusion" in snap:
        for step in snap["fusion"].get("steps", []):
            step.pop("usage", None)
    snap["activity"] = _customer_safe_activity(snap.get("activity"))
    if snap.get("error"):
        snap["error"] = _public_run_error(snap["error"])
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
        return jsonify({"error": "任务编号不对。"}), 400
    # Phase 4 — files of a company-owned job require that company's session.
    refusal, code = _job_owner_check(job_id)
    if refusal is not None:
        return refusal, code
    path = safe_join(os.path.join(OUTPUT_DIR, job_id), filename)
    if not path or not os.path.isfile(path):
        return jsonify({"error": "找不到这个文件。"}), 404
    _cust = _current_customer()
    metrics_store.write_audit((_cust or {}).get("id"), AUDIT_DOWNLOAD, _client_ip(),
                              detail="file %s/%s" % (job_id, os.path.basename(path)))
    return send_file(io.BytesIO(crypto.read_plaintext(path)),
                     as_attachment=True, download_name=os.path.basename(path))


# ---------------------------------------------------------------------------
# SESSIONS
# ---------------------------------------------------------------------------
def _is_blocked(customer):
    """Whether the owner of the site keeps this account out (CustomerStore.set_blocked)."""
    return bool(customer) and customer["status"] == ACCOUNT_SUSPENDED


def _current_customer():
    """The logged-in customer for this browser session, or None. Every request asks here, so
    a blocked account is out of every page and route at once.

    Phase 8: besides the account id, the cookie carries a server-side session token
    ("sid"). If the account has a token on file and the cookie's sid doesn't match
    it, the session has been invalidated (password reset / "log out everywhere") —
    we treat the request as logged out. A NULL token (legacy rows) skips the check
    so the upgrade never force-logs-out an existing session."""
    customer = CUSTOMERS.get_by_id(session.get("customer_id"))
    if not customer or _is_blocked(customer):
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
# ACCOUNTS — website login (email + password; only a bcrypt hash is stored).
#
# Who may sign up: on a fresh install the first account is the owner; after that only
# whoever the owner invites with a one-time link (access.py), and emails in
# SIGNUP_ALLOWED_EMAILS. A forgotten password: a link by email when the install can send
# mail (account_mail.py), else the owner makes one on /owner (their own is reset on the
# server: python scripts/reset_password.py <email>). Every new password is told to the
# account by email.
# SMS verification is OFF unless PHONE_VERIFICATION=1: then /api/send-code issues a
# 6-digit code (stored only as a hash, 5-min expiry, max 3 sends/phone/hour) that
# sign-up and reset verify (max 5 attempts, then the code is burned).
# The auth endpoints are rate-limited per IP.
# ---------------------------------------------------------------------------
def _signup_mode():
    """How sign-up works right now: "first_owner" (no accounts yet, so the first
    sign-up becomes the owner), "invite_only" (only emails in SIGNUP_ALLOWED_EMAILS)
    or "closed"."""
    if CUSTOMERS.count_accounts() == 0:
        return "first_owner"
    return "invite_only" if config.signup_allowed_emails() else "closed"


def _signup_closed():
    return jsonify({
        "error": "这个站点已关闭注册。请向站点所有者要一个邀请链接。",
        "code": "signup_closed",
    }), 403


def _sms_disabled():
    return jsonify({
        "error": "短信验证未开启。忘记密码请向站点所有者要一个重置链接。",
        "code": "sms_disabled",
    }), 404


@app.route("/api/send-code", methods=["POST"])
@limiter.limit(config.auth_rate_limit)
def send_code():
    """Send an SMS verification code for sign-up or password reset.

    Body: {"phone": "...", "purpose": "signup"|"reset"}. For a reset you may send
    {"email": "..."} instead and we route the code to the phone on that account.
    Always answers 200 {"ok": true} on success; we never reveal whether a phone or
    email is registered. The per-phone hourly cap returns 429 with a Chinese
    message. 404 sms_disabled unless PHONE_VERIFICATION=1."""
    if not config.phone_verification_required():
        return _sms_disabled()
    data = request.get_json(silent=True) or {}
    purpose = (data.get("purpose") or CODE_SIGNUP).strip().lower()
    if purpose not in (CODE_SIGNUP, CODE_RESET):
        return jsonify({"error": "验证码的用途不对。"}), 400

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
    """Create an account and log it in.

    On a fresh install the first person to sign up becomes the owner; after that
    only emails listed in SIGNUP_ALLOWED_EMAILS may sign up, and everyone else gets
    403 {"code": "signup_closed"}. With PHONE_VERIFICATION=1 a verified SMS code is
    also required."""
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    email = (data.get("email") or "").strip()
    password = data.get("password") or ""
    company = (data.get("company") or "").strip()
    phone = _normalize_phone(data.get("phone"))
    code = (data.get("code") or "").strip()
    if not name:
        return jsonify({"error": "请填写姓名。"}), 400
    if not _valid_email(email):
        return jsonify({"error": "请输入有效的邮箱地址。"}), 400
    if len(password) < 8:
        return jsonify({"error": "密码至少 8 位。"}), 400

    # Policy before the SMS check, so a closed site never spends an SMS code.
    invited = email.lower() in config.signup_allowed_emails()
    if not invited and CUSTOMERS.count_accounts() > 0:
        return _signup_closed()

    if config.phone_verification_required():
        if not phone:
            return jsonify({"error": "请输入有效的手机号"}), 400
        verdict = metrics_store.verify_phone_code(
            phone, CODE_SIGNUP, code, config.SMS_MAX_VERIFY_ATTEMPTS)
        if not verdict.get("ok"):
            return jsonify({"error": verdict.get("reason") or "验证码错误"}), 400
    try:
        # Not invited → allowed only as the first account, re-checked atomically.
        customer = CUSTOMERS.create_account(name, email, password, company=company,
                                            phone=phone or None,
                                            only_if_first=not invited)
    except SignupClosed:
        return _signup_closed()
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return _welcome(customer, data)


def _welcome(customer, data):
    """Sign a new account in. `data["notice"]` says which notice of 使用记录 the form showed, and
    `data["terms"]` which version of the terms was accepted in it. Without that the account is asked
    before it can do anything (_terms_first)."""
    _login_session(customer)                  # log them straight in (rotated session)
    terms.accept(customer["id"], data.get("terms"))
    if data.get("notice") == usage.pack()["notice"]:
        company_id = _brain_company()[1]
        if company_id:
            usage.choose(company_id, True, usage.AT_SIGN_UP)
    return jsonify({"customer": CUSTOMERS.public_view(customer)})


def _link_gone(_error=None):
    """The one answer for a link that does not work, whatever the reason."""
    return jsonify({"error": "这个链接不能用了：可能已经用过、过期，或者换了新的。"
                             "请向站点所有者要一个新链接。", "code": "link_gone"}), 410


def _password_changed(customer):
    """Tell the account by email, after the answer, that its password is a new one."""
    if account_mail.on():
        account_mail.later(account_mail.password_changed, customer)


@app.route("/api/forgot", methods=["POST"])
@limiter.limit(config.auth_rate_limit)
def forgot_password():
    """{email}: send a link for a new password to the account of this address. The answer is the
    same whether or not there is one, and nothing is looked up before it has left. 404 email_off
    when this install sends no mail."""
    if not account_mail.resets():
        return jsonify({"error": "这个站点没有设置邮件。忘记密码请向站点所有者要一个重置链接。",
                        "code": "email_off"}), 404
    email = _json_dict().get("email")
    if not isinstance(email, str) or len(email) > 320 or not _valid_email(email):
        return jsonify({"error": "请输入有效的邮箱地址。"}), 400
    answer = jsonify({"ok": True})
    answer.call_on_close(lambda: account_mail.later(account_mail.forgotten, CUSTOMERS, email))
    return answer


@app.route("/api/link", methods=["POST"])
@limiter.limit(config.auth_rate_limit)
def link_check():
    """{kind: "invite"|"reset", token}: whose link it is. It is not used up by this."""
    data = _json_dict()
    try:
        return jsonify({"email": access.look(data.get("kind"), data.get("token"))["email"]})
    except access.LinkGone:
        return _link_gone()


@app.route("/api/invite", methods=["POST"])
@limiter.limit(config.auth_rate_limit)
def invite_accept():
    """{token, name, company, password, notice}: create the account an invitation is for and
    sign it in. The email is that of the invitation; no SMS code is asked for."""
    data = _json_dict()
    name, company, password = (data.get(k) if isinstance(data.get(k), str) else ""
                               for k in ("name", "company", "password"))
    if not name.strip():
        return jsonify({"error": "请填写姓名。"}), 400
    if len(password) < 8:
        return jsonify({"error": "密码至少 8 位。"}), 400
    try:
        customer = access.join(CUSTOMERS, data.get("token"), name, password, company=company)
    except access.LinkGone:
        return _link_gone()
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return _welcome(customer, data)


@app.route("/api/reset-link", methods=["POST"])
@limiter.limit(config.auth_rate_limit)
def reset_by_link():
    """{token, password}: set a new password with a link of the owner or from an email. Every
    session ends, and the seller signs in as usual, which is also where a blocked account is
    told so."""
    data = _json_dict()
    password = data.get("password")
    if not isinstance(password, str) or len(password) < 8:
        return jsonify({"error": "密码至少 8 位。"}), 400
    try:
        account = access.new_password(CUSTOMERS, data.get("token"), password)
    except access.LinkGone:
        return _link_gone()
    metrics_store.write_audit(account["id"], AUDIT_PASSWORD_CHANGE, _client_ip(),
                              detail=access.BY_LINK)
    _password_changed(account)
    return jsonify({"ok": True})


@app.route("/api/login", methods=["POST"])
@limiter.limit(config.auth_rate_limit)
def login():
    """Sign a customer into the dashboard with their email + password."""
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip()
    password = data.get("password") or ""
    customer = CUSTOMERS.verify_login(email, password)
    if not customer:
        return jsonify({"error": "邮箱或密码不正确。"}), 401
    if _is_blocked(customer):       # said only to someone who knows the password
        contact = config.site_contact()
        return jsonify({"error": "这个账户已被站点所有者停用，现在不能登录。你的数据还在，请联系"
                                 f"站点所有者{f'（{contact}）' if contact else ''}。",
                        "code": "account_blocked"}), 403
    _login_session(customer)
    metrics_store.write_audit(customer["id"], AUDIT_LOGIN, _client_ip())
    return jsonify({"customer": CUSTOMERS.public_view(customer)})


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
        return jsonify({"error": "请先登录。"}), 401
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
    whether an account exists for the given phone/email. 404 sms_disabled unless
    PHONE_VERIFICATION=1 (then use scripts/reset_password.py on the server)."""
    if not config.phone_verification_required():
        return _sms_disabled()
    data = request.get_json(silent=True) or {}
    code = (data.get("code") or "").strip()
    new_password = data.get("new_password") or data.get("password") or ""
    if len(new_password) < 8:
        return jsonify({"error": "密码至少 8 位。"}), 400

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

    CUSTOMERS.set_password(account["id"], new_password, within=access.end_password_links)
    CUSTOMERS.rotate_session_token(account["id"])   # invalidate all existing sessions
    metrics_store.write_audit(account["id"], AUDIT_PASSWORD_CHANGE, _client_ip(),
                              detail="password reset via SMS code")
    _password_changed(account)
    return jsonify({"ok": True})


@app.route("/api/me")
def me():
    """The logged-in account for this browser session, or {"customer": null}."""
    customer = _current_customer()
    if not customer:
        return jsonify({"customer": None})
    return jsonify({"customer": CUSTOMERS.public_view(customer)})


# ---------------------------------------------------------------------------
# COMPANY BRAIN (企业大脑) — the persistent profile / KPI map / glossary / prefs
# ---------------------------------------------------------------------------
# Every section is keyed on the logged-in account's company row (SQLite), which is
# get-or-created from the account email: accounts handle sign-in, and the brain
# hangs long-term memory off the email.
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


@app.route("/api/company-brain/experience", methods=["GET", "POST", "DELETE"])
def brain_experience():
    """Controls always operate on the company resolved from the current session."""
    from agent_team import experience
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "企业资料暂不可用。"}), 503
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "无效的操作。"}), 400
    try:
        if request.method == "GET":
            return jsonify(experience.controls(company_id))
        if request.method == "DELETE":
            if data.get("all") is True:
                return jsonify(experience.controls(company_id, forget=True))
            if type(data.get("principle_id")) is int:
                return jsonify(experience.controls(company_id, pid=data["principle_id"], forget=True))
        if request.method == "POST":
            action = data.get("action")
            if action == "consent":
                experience.set_consent(company_id, data.get("enabled"))
            elif action == "correct" and type(data.get("feedback_id")) is int and isinstance(data.get("step"), str):
                experience.submit_correction(company_id, data["feedback_id"], data["step"])
            elif action == "rate" and data.get("applied") is True and type(data.get("run_id")) is int and type(data.get("principle_id")) is int and isinstance(data.get("step"), str):
                experience.rate_application(company_id, data["run_id"], data["step"],
                                            data["principle_id"], data.get("helpful"))
            elif action == "principle" and type(data.get("principle_id")) is int and type(data.get("enabled")) is bool:
                return jsonify(experience.controls(company_id, pid=data["principle_id"], enabled=data["enabled"]))
            else:
                raise ValueError("无效的经验操作。")
            return jsonify(experience.controls(company_id))
        raise ValueError("请指定要删除的经验。")
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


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
        c = c.strip().lower() if isinstance(c, str) else ""
        if c in _ALLOWED_CHANNELS and c not in out:
            out.append(c)
    return out


def _clean_engine_kind(raw):
    """What a 定时任务 runs: a 跨境财务 evidence engine, the 今日晨报 or 自动收取文件. Anything
    else is None, the report team."""
    kind = (raw or "").strip()
    known = (crossborder_orchestrator.is_kind(kind)
             or kind in (operator_digest.JOB_KIND, file_pickup.JOB_KIND))
    return kind if known else None


def _no_folder(company_id):
    """The refusal for an account without 自动收取文件 here (file_pickup.offered), else None."""
    if file_pickup.offered(company_id):
        return None
    return jsonify({"error": "自动收取文件用的是这台服务器上的文件夹，只有站点所有者能用。"
                             "请把文件拖进「聊天」。", "code": "owner_only"}), 403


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


# These timed jobs only read what is there and take seconds.
_SHORT_JOBS = (operator_digest.JOB_KIND, file_pickup.JOB_KIND)


def _schedules_full(company_id, but=None):
    """The refusal when the account has as many timed reports switched on as it may, else None.
    `but`: a job that is about to be switched on, and does not count when it is on already."""
    most = config.schedules_per_account()
    jobs = metrics_store.list_scheduled_jobs(company_id) if most else []
    on = [j for j in jobs if j.get("active") and j.get("engine_kind") not in _SHORT_JOBS]
    changed = next((j for j in jobs if but is not None and str(j["id"]) == str(but)), None)
    if not most or len(on) < most or changed and (
            changed.get("active") or changed.get("engine_kind") in _SHORT_JOBS):
        return None
    return jsonify({"error": f"定时报告最多同时开启 {most} 个，现在已经开着 {len(on)} 个。"
                             "请先关掉或删除一个不用的，再开新的。", "code": "schedules_full"}), 409


def _jobs_payload(company_id, customer=None):
    """The account's jobs, each enriched with next_run_at (every jobs response
    carries it so the UI can re-render from any CRUD reply)."""
    runs_site, folder = _runs_site(customer), file_pickup.offered(company_id)
    jobs = [j for j in metrics_store.list_scheduled_jobs(company_id)
            if folder or j["engine_kind"] != file_pickup.JOB_KIND]
    for j in jobs:
        j["next_run_at"] = _job_next_run_at(j)
        if not runs_site:           # where files lie on the server is not a seller's business
            j["fixed_file_paths"] = [
                {**p, "path": os.path.basename(p.get("path") or "")} if isinstance(p, dict)
                else os.path.basename(str(p)) for p in j["fixed_file_paths"]]
    return jobs


def _mail_error(customer, error):
    """Why a message was not sent, for whoever reads it."""
    return error if _runs_site(customer) else delivery.for_seller(error)


def _cleanup_sched_pinned_files(job):
    """GC the per-schedule pinned-file dir we created for a 跨境财务 定时任务 (under
    UPLOAD_DIR/cbsched/<company>/<uuid>/). ONLY removes dirs WE created for that job — it never
    touches user-pinned report files (those live elsewhere). Best-effort + path-guarded."""
    import shutil
    if not job.get("company_id") or not crossborder_orchestrator.is_kind(job.get("engine_kind")):
        return
    base = os.path.realpath(os.path.join(UPLOAD_DIR, "cbsched"))
    dirs = set()
    for item in (job.get("fixed_file_paths") or []):
        path = item.get("path") if isinstance(item, dict) else None
        if not path:
            continue
        ap = _fixed_file_path(path, job["company_id"], stored_job=job)
        if ap and ap.startswith(base + os.sep):
            folder = os.path.dirname(ap)
            parent, leaf = os.path.split(folder)
            if (parent in (base, os.path.join(base, str(job["company_id"])))
                    and re.fullmatch(r"[0-9a-f]{16}", leaf)):
                dirs.add(folder)
    for d in dirs:
        if os.path.abspath(d).startswith(base + os.sep) and os.path.isdir(d):
            try:
                shutil.rmtree(d)
            except OSError:
                pass


@app.route("/api/scheduled-jobs", methods=["GET", "POST"])
def scheduled_jobs():
    """List (GET) or create (POST) the logged-in account's 定时任务."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "公司大脑暂不可用。"}), 503
    if request.method == "GET":
        return jsonify({"jobs": _jobs_payload(company_id, customer)})


    data = request.get_json(silent=True) or {}
    name_cn = (data.get("name_cn") or "").strip()
    cron_expr = (data.get("cron_expr") or "").strip()
    if not name_cn:
        return jsonify({"error": "请填写任务名称。"}), 400
    if not _valid_cron(cron_expr):
        return jsonify({"error": "频率无效（cron 表达式无法解析）。"}), 400
    source_mode = data.get("source_mode") or SOURCE_LATEST_UPLOAD
    if _fixed_paths_rejected(data.get("fixed_file_paths") or [], company_id):
        return _fixed_path_error(customer)
    engine_kind = _clean_engine_kind(data.get("engine_kind"))
    if engine_kind == file_pickup.JOB_KIND and (refused := _no_folder(company_id)):
        return refused
    if data.get("active", True) and engine_kind not in _SHORT_JOBS and (
            refused := _schedules_full(company_id)):
        return refused
    job_id = metrics_store.create_scheduled_job(
        company_id, name_cn, cron_expr,
        goal_template=(data.get("goal_template") or "").strip(),
        source_mode=source_mode,
        industry_override=data.get("industry_override"),
        fixed_file_paths=data.get("fixed_file_paths") or [],
        delivery_channels=_clean_channels(data.get("delivery_channels")),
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
        "active", "engine_kind") if k in data}
    if "engine_kind" in fields:
        fields["engine_kind"] = _clean_engine_kind(fields["engine_kind"])
        if fields["engine_kind"] == file_pickup.JOB_KIND and (refused := _no_folder(company_id)):
            return refused
    if "cron_expr" in fields and not _valid_cron((fields.get("cron_expr") or "").strip()):
        return jsonify({"error": "频率无效（cron 表达式无法解析）。"}), 400
    if "fixed_file_paths" in fields and _fixed_paths_rejected(
            fields["fixed_file_paths"] or [], company_id):
        return _fixed_path_error(customer)
    if "delivery_channels" in fields:
        fields["delivery_channels"] = _clean_channels(fields["delivery_channels"])
    if fields.get("active") and (refused := _schedules_full(company_id, but=data.get("id"))):
        return refused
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
    return jsonify({"ok": False, "error": _mail_error(customer, err)})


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
# the swap, over all web processes; different companies never contend.
def _company_upload_lock(company_id):
    return file_lock.take(os.path.join(config.data_path("DATA_DIR", "data"), "locks",
                                       f"upload-{int(company_id)}.lock"), wait=60)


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
    held = _company_upload_lock(company_id)
    if held is None:
        return jsonify({"error": "另一次上传还没有完成，请稍后再试。"}), 409
    with held:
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
            storage.second_name(sp, dest)       # already encrypted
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
    out, waiting = [], _waiting_runs(company_id)
    # Report runs and Fusion hand-offs; import back-fill rows stay hidden.
    for r in metrics_store.list_runs(company_id, limit=100,
                                     kind=(RUN_KIND_REPORT, RUN_KIND_FUSION_SEED)):
        rid = r.get("id")
        has_pdf = os.path.isfile(metrics_store.report_pdf_path(company_id, rid))
        job_id = (r.pop("report_path", "") or "").strip()
        r.pop("total_cost_yuan", None)
        if rid in waiting:
            r["status"] = "waiting"
        r["has_content"] = bool(
            job_id and re.fullmatch(r"[A-Za-z0-9_-]+", job_id)
            and (job_id in JOBS
                 or os.path.isfile(os.path.join(MEMORY_DIR, "%s.json" % job_id))))
        r["has_pdf"] = has_pdf
        r["download_url"] = ("/api/reports/%s/download" % rid) if has_pdf else None
        out.append(r)
    return jsonify({"reports": out})


def _waiting_runs(company_id):
    """The numbers of the runs that wait for their turn. Their rows say "running", because the
    table knows no other word for it."""
    out = set()
    for work in work_queue.standing(company_id)["work"]:
        memory = _load_job_memory(work["job"]) if work["state"] == work_queue.WAITING and (
            work["kind"] not in ("import", "video")) else None
        if memory:
            out.add(memory.snapshot().get("run_id"))
    return out


@app.route("/api/work")
def work_standing():
    """What larger work of the account runs and what waits, for the line on top of every page."""
    company_id, err = _today_company()
    if err:
        return err
    return jsonify(work_queue.standing(company_id))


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
    if run.get("status") == RUN_FAILED and not out["final_report"]:
        out["error"] = _public_run_error(snap.get("error"))      # the page offers a new start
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
# audit-ready Excel ledger. The writer's model cost is recorded on the run.
# ---------------------------------------------------------------------------
_RECON_ROLE_FIELDS = commerce_workflows.RECON_ROLES
_RECON_ROLE_CN = commerce_workflows.RECON_LABELS


@app.get("/api/workflows")
def commerce_workflow_catalogue():
    if not _current_customer():
        return jsonify({"error": "请先登录。"}), 401
    return jsonify(commerce_workflows.catalogue())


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
    auth + upload screening, then dispatches _run_recon."""
    config.load_env()
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再对账。"}), 401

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
    memory = SharedMemory(job_id, owner_account_id=customer["id"], store_dir=MEMORY_DIR, goal=goal,
                          output_dir=os.path.join(OUTPUT_DIR, job_id))
    JOBS[job_id] = memory

    files_by_role = workflow_chassis.save_role_uploads(
        role_files, os.path.join(UPLOAD_DIR, job_id), _inbox_safe_filename,
        role_prefix=True, memory=memory, role_labels=_RECON_ROLE_CN)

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
                    period_label=period_label,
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
        "review": report.get("review"),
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
# The web search runs ONCE per day in the shared collection job (or on POST
# /api/market-intel/collect); an on-demand run only personalizes the latest pool.
# ---------------------------------------------------------------------------
_MI_DISABLED_MESSAGE = ("市场情报未开启：在服务器的 .env 中设置 MI_ENABLED=1 和博查搜索密钥 "
                        "MI_SEARCH_API_KEY，重启后每天早 8 点自动采集。")
_MI_NOT_HERE = "这个站点还没有开启市场情报，" + site_owner.OWNERS_TURN


@app.route("/api/market-intel/watchlist", methods=["GET"])
def market_intel_watchlist_get():
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    wl = (metrics_store.get_mi_watchlist(company_id) if company_id else None) or {}
    return jsonify({"watchlist": wl, "sections": [t for _k, t in config.MI_SECTIONS],
                    # Off until MI_ENABLED=1: no daily collection runs, so the page says so.
                    # Only who runs the site reads how to turn it on.
                    "enabled": config.mi_enabled(), "seller": not _runs_site(customer)})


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
    web search)."""
    config.load_env()
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再生成跨境市场情报日报。"}), 401

    company_id = metrics_store.get_or_create_company(
        customer.get("email"),
        company_name=customer.get("company") or customer.get("name"))
    watchlist = metrics_store.get_mi_watchlist(company_id)
    if not watchlist:
        return jsonify({"error": "请先在「关注列表」中设置平台、市场与类目。"}), 400
    pool = metrics_store.get_latest_mi_pool()
    if not pool and not config.mi_enabled():
        return jsonify({"code": "mi_disabled", "error": (
            _MI_DISABLED_MESSAGE if _runs_site(customer) else _MI_NOT_HERE)}), 409
    if not pool:
        return jsonify({"error": "今日情报尚未采集，系统每天早 8 点自动采集并送达。"}), 409

    period_label = pool.get("period_label")
    job_id = uuid.uuid4().hex[:12]
    goal = f"跨境市场情报日报：{period_label}"
    memory = SharedMemory(job_id, owner_account_id=customer["id"], store_dir=MEMORY_DIR, goal=goal,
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
                    company_id=company_id, run_id=run_id, account_id=customer["id"]),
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
@limiter.limit(config.run_rate_limit, key_func=_run_rate_key)
def market_intel_collect():
    """Run the shared web-search collection now (instead of waiting for the daily
    08:00 job), so 立即生成 has a fresh pool to personalize. It searches for every account
    on the site's own search key: where each seller's own key pays, only the owner may."""
    config.load_env()
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if config.sellers_pay() and not _is_owner(customer):
        return jsonify({"error": "情报每天早 8 点为所有人自动采集一次，只有站点所有者可以提前采集。",
                        "code": "owner_only"}), 403
    pool = _collect_market_intel_pool()
    if not pool:
        return jsonify({"error": "没有任何启用的关注列表，无法采集。"}), 409
    return jsonify({"period_label": pool.get("period_label"),
                    "kept": pool.get("kept_count", 0),
                    "dropped": pool.get("dropped_count", 0),
                    "queries": pool.get("query_count", 0)})


# ---------------------------------------------------------------------------
# 现金位置 / 资金跑道 — the 跨境财务 capstone. A READ-ONLY consumer of the hub.
# ---------------------------------------------------------------------------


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
    """Save the editable assumptions / manual inputs / prefs (partial update)."""
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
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
    current settings."""
    config.load_env()
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再生成现金位置报告。"}), 401

    company_id = metrics_store.get_or_create_company(
        customer.get("email"),
        company_name=customer.get("company") or customer.get("name"))
    body = request.get_json(silent=True) or {}
    period_label = (body.get("period") or "").strip() or None

    job_id = uuid.uuid4().hex[:12]
    goal = "现金位置与资金跑道"
    memory = SharedMemory(job_id, owner_account_id=customer["id"], store_dir=MEMORY_DIR, goal=goal,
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
        kwargs=dict(memory=memory, period_label=period_label,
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
    _sync_lasting_item(company_id, "settlement_exceptions", exc_id, label)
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
# PARALLELS /api/recon/* (对账 is untouched). Same auth/upload
# screening + customer-safe payloads. The aging report can auto-deliver; 催收 messages
# NEVER auto-send — only a human reaches 'sent': by /api/ar/dunning/<id>/send, or by marking one
# they sent from their own mailbox (/mark-sent).
# ===========================================================================
_AR_ROLE_FIELDS = commerce_workflows.AR_ROLES
_AR_ROLE_CN = commerce_workflows.AR_LABELS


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
    /api/recon/run's auth + upload screening, then dispatches
    _run_ar."""
    config.load_env()
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再核算应收。"}), 401

    format_key = (request.form.get("format_key") or "").strip()
    period_label = (request.form.get("period") or "").strip()
    try:        # the day the invoice list was saved on the seller's computer
        saved_on = datetime.strptime(request.form.get("invoices_saved_on") or "", "%Y-%m-%d")
        saved_on = min(saved_on.date(), operator_items.business_today())
    except ValueError:
        saved_on = None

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
    memory = SharedMemory(job_id, owner_account_id=customer["id"], store_dir=MEMORY_DIR, goal=goal,
                          output_dir=os.path.join(OUTPUT_DIR, job_id))
    JOBS[job_id] = memory

    files_by_role = workflow_chassis.save_role_uploads(
        role_files, os.path.join(UPLOAD_DIR, job_id), _inbox_safe_filename,
        role_prefix=True, memory=memory, role_labels=_AR_ROLE_CN)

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
                    period_label=period_label, saved_on=saved_on,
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
    _sync_lasting_item(company_id, "ar_flags", flag_id, label)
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
        company_id, run_id=run_id, state=state),
        "own_mailbox": not _site_mails_customers_of(customer)})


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


def _site_mails_customers_of(customer):
    """Whether the mail address of this site may write to the customers of this account. Where every
    seller uses their own mailbox (config.own_mailbox_for_reminders), only for the owner: a mail
    service freezes the address when a stranger complains, and with it every password link."""
    return not config.own_mailbox_for_reminders() or _is_owner(customer)


def _reminder_is_closed(msg):
    """Why this 催收 message cannot be sent, or marked as sent, any more: an answer, or None."""
    if not msg:
        return jsonify({"error": "无权操作该草稿，或草稿不存在。"}), 404
    if msg.get("tier") == DUNNING_TIER_HANDOFF or not (msg.get("body") or "").strip():
        return jsonify({"error": "该条目为转人工/法务，无可发送的催收消息。"}), 400
    if msg.get("state") in (DUNNING_STATE_SENDING, DUNNING_STATE_UNKNOWN):
        return jsonify({"error": "上一笔发送尚未确认，请核实送达情况后再处理。"}), 409
    if msg.get("state") == DUNNING_STATE_SENT:
        return jsonify({"error": "该催收消息已发送，请勿重复发送。"}), 409
    if msg.get("state") == DUNNING_STATE_DISMISSED:
        return jsonify({"error": "该催收草稿已忽略。"}), 409
    return None


@app.route("/api/ar/dunning/<int:msg_id>/send", methods=["POST"])
def ar_dunning_send(msg_id):
    """THE BLOCKING human approve-then-send action — the ONLY path that sends a 催收
    message. The orchestrator + scheduler NEVER reach this. Sends the (edited or
    drafted) body over email (to a confirmed recipient, and only for an account whose
    customers this site may write to) or the 企业微信 group relay, logs a deliveries row,
    then stamps sent_at (the cadence anchor for no-double-dun)."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "功能暂不可用。"}), 503
    msg = metrics_store.get_dunning_message(company_id, msg_id)
    closed = _reminder_is_closed(msg)
    if closed:
        return closed

    # Validate the send target BEFORE claiming, so a bad request never burns the claim.
    data = request.get_json(silent=True) or {}
    channel = (data.get("channel") or "email").strip()
    body = msg.get("body") or ""
    if channel == "email":
        if not _site_mails_customers_of(customer):
            return jsonify({"error": "本站的邮箱不会写信给你的客户。请刷新页面，复制文字或用你的邮箱打开，"
                            "自己发出后再点「标记为已发送」。", "code": "own_mailbox"}), 403
        to = (data.get("to") or "").strip()
        if not to:
            return jsonify({"error": "请填写收件人邮箱。"}), 400
    elif channel == "wechat":
        webhook = metrics_store.get_branding(company_id).get("wechat_webhook")
    else:
        return jsonify({"error": "不支持的发送渠道。"}), 400

    # Atomically claim the row BEFORE the network send: a concurrent double-click /
    # retried request / second tab loses the race here and cannot double-dun.
    claim = metrics_store.claim_dunning_for_send(company_id, msg_id, channel)
    if claim is None:
        return jsonify({"error": "无权操作该草稿，或草稿不存在。"}), 404
    if claim.get("already_sent"):
        return jsonify({"error": "该催收消息已发送，请勿重复发送。"}), 409
    prior_state = claim.get("prior_state")

    body = claim["message"]["body"]
    if channel == "email":
        ok, err = delivery.send_email(to, "应收账款付款提醒", body)
    else:  # wechat (validated above)
        ok, err = delivery.send_wechat_webhook(webhook, body)

    if not ok and isinstance(err, delivery.DeliveryUncertain):
        metrics_store.mark_dunning_unknown(company_id, msg_id, claim["claimed_at"])
        return jsonify({"ok": False, "state": "unknown",
                        "error": "发送结果待确认，请检查收件记录。"}), 409
    did = metrics_store.record_delivery(
        channel, DELIVERY_SENT if ok else DELIVERY_FAILED,
        run_id=msg.get("run_id"), error=(None if ok else err))
    if not ok:
        # Delivery failed — release the claim so the human can retry.
        metrics_store.release_dunning_claim(company_id, msg_id, prior_state, claim["claimed_at"])
        return jsonify({"ok": False, "error": _mail_error(customer, err) or "发送失败"}), 502
    updated = metrics_store.finalize_dunning_sent(
        company_id, msg_id, channel=channel, delivery_id=did, claimed_at=claim["claimed_at"])
    return jsonify({"ok": True, "message": updated})


@app.post("/api/ar/dunning/<int:msg_id>/mark-sent")
def ar_dunning_mark_sent(msg_id):
    """The seller sent this 催收 message from their own mailbox. Nothing is sent here: it is
    recorded like one that was, so that the customer is not reminded again too soon."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "功能暂不可用。"}), 503
    updated = metrics_store.mark_dunning_sent(
        company_id, msg_id, (request.get_json(silent=True) or {}).get("body"))
    if not updated:
        return _reminder_is_closed(metrics_store.get_dunning_message(company_id, msg_id)) or (
            jsonify({"error": "还没有标记：这封催收消息刚刚在别处改过。请核对现在的文字和你发出的是否一样，"
                              "再标记一次。", "code": "text_changed"}), 409)
    return jsonify({"ok": True, "message": updated})


@app.post("/api/ar/dunning/<int:msg_id>/undo-sent")
def ar_dunning_undo_sent(msg_id):
    """Take back a mark set by mistake. Never for a message that the app itself sent."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "功能暂不可用。"}), 503
    updated = metrics_store.undo_dunning_mark(company_id, msg_id)
    if not updated:
        return jsonify({"error": "不能撤回：只有你自己标记的可以撤回，而且这位客户后来不能有新的催收记录。"}), 409
    return jsonify({"ok": True, "message": updated})


@app.post("/api/ar/dunning/<int:msg_id>/reconcile")
def ar_dunning_reconcile(msg_id):
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    received = (request.get_json(silent=True) or {}).get("received")
    if type(received) is not bool:
        return jsonify({"error": "请先核实送达记录。"}), 400
    updated = metrics_store.reconcile_dunning(company_id, msg_id, received)
    if not updated:
        return jsonify({"error": "未找到可核实的发送记录。"}), 409
    return jsonify({"ok": True, "message": updated})


# ---------------------------------------------------------------------------
# 跨境财务 engines (三流合一 / 退税 / 发票审核 / 无票免税) — ONE shared, kind-parameterized
# surface. The engines own the figures. Fusion can prioritize existing exceptions.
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
    auth + upload screening, then dispatches _run_crossborder."""
    config.load_env()
    if not _cb_kind_or_404(kind):
        return jsonify({"error": "未知的核验类型。"}), 404
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再使用核验。"}), 401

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
    memory = SharedMemory(job_id, owner_account_id=customer["id"], store_dir=MEMORY_DIR, goal=goal,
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
    _sync_lasting_item(company_id, "crossborder_flags", flag_id, label)
    return jsonify({"ok": True, "flag": updated})


# ---------------------------------------------------------------------------
# 今日 — the morning page (daily operator step 3). Python assembles it from the lasting
# items (operator_items) and the latest 现金位置 run, scoped to the account's company like
# /api/recon/*. Actions reuse the worklist classify functions; nothing here sends or pays.
# ---------------------------------------------------------------------------
def _sync_lasting_item(company_id, table, row_id, label):
    """A classify on an old worklist page also decides the lasting item that points at
    the row, so the two views never disagree. Never fails the classify itself."""
    try:
        operator_items.decide_from_worklist(company_id, table, row_id, label)
    except Exception:  # noqa: BLE001 — the classify itself already succeeded
        app.logger.exception("lasting item sync failed for %s:%s", table, row_id)


def _today_company():
    """(company_id, None) for a signed-in account, else (None, error response)."""
    customer, company_id = _brain_company()
    if not customer:
        return None, (jsonify({"error": "请先登录。"}), 401)
    if not company_id:
        return None, (jsonify({"error": "功能暂不可用。"}), 503)
    return company_id, None


@app.route("/api/today")
def today_data():
    """The whole morning page. `since` is the browser's previous visit (ISO time)."""
    company_id, err = _today_company()
    if err:
        return err
    return jsonify(operator_today.build(company_id, since=request.args.get("since")))


@app.route("/api/today/items/<int:item_id>/decide", methods=["POST"])
def today_decide(item_id):
    """One of the item's actions. Classifies its newest worklist row with the old page's
    label (learned rules keep working), then records the decision on the item."""
    company_id, err = _today_company()
    if err:
        return err
    action = ((request.get_json(silent=True) or {}).get("action") or "").strip()
    if not action:
        return jsonify({"error": "请选择处理方式。"}), 400
    try:
        out = operator_today.act(company_id, item_id, action)
    except operator_today.UnknownAction:
        return jsonify({"error": "这个事项没有该处理方式。"}), 400
    if out is None:
        return jsonify({"error": "无权操作该事项，或事项不存在、已关闭。"}), 404
    return jsonify({"ok": True, **out})


@app.route("/api/today/items/<int:item_id>/snooze", methods=["POST"])
def today_snooze(item_id):
    """Hide an item for 3 or 7 days. It wakes early if its amount grows or a deadline
    comes close."""
    company_id, err = _today_company()
    if err:
        return err
    days = (request.get_json(silent=True) or {}).get("days")
    if type(days) is not int or days not in operator_today.SNOOZE_DAYS:
        return jsonify({"error": "暂缓天数只能选 3 天或 7 天。"}), 400
    out = operator_items.snooze(company_id, item_id, days)
    if out is None:
        return jsonify({"error": "无权操作该事项，或事项不存在、已关闭、等待确认。"}), 404
    return jsonify({"ok": True, "item": out})


@app.route("/api/today/history")
def today_history():
    """?item=<id>: the item and its append-only history, oldest first."""
    company_id, err = _today_company()
    if err:
        return err
    item_id = request.args.get("item", type=int)
    item = operator_items.get_item(company_id, item_id) if item_id else None
    if item is None:
        return jsonify({"error": "无权查看该事项，或事项不存在。"}), 404
    return jsonify({"item": item, "events": operator_items.item_history(company_id, item_id)})


@app.route("/api/today/items/<int:item_id>/undo", methods=["POST"])
def today_undo(item_id):
    """Reverse a closure in one click: the item is open again."""
    company_id, err = _today_company()
    if err:
        return err
    out = operator_items.undo_close(company_id, item_id)
    if out is None:
        return jsonify({"error": "无权操作该事项，或该事项没有被关闭。"}), 404
    return jsonify({"ok": True, "item": out})


@app.route("/api/today/held/<int:run_id>/confirm", methods=["POST"])
def today_confirm_held(run_id):
    """The seller confirms a held batch: every item still held by that upload closes."""
    company_id, err = _today_company()
    if err:
        return err
    closed = operator_items.confirm_held(company_id, run_id)
    if not closed:
        return jsonify({"error": "这次上传没有等待确认的关闭。"}), 404
    return jsonify({"ok": True, "closed": closed})


@app.route("/api/today/held/<int:run_id>/reject", methods=["POST"])
def today_reject_held(run_id):
    """The seller rejects a held batch: every item goes back to the state it had."""
    company_id, err = _today_company()
    if err:
        return err
    released = operator_items.reject_held(company_id, run_id)
    if not released:
        return jsonify({"error": "这次上传没有等待确认的关闭。"}), 404
    return jsonify({"ok": True, "released": released})


def _digest_payload(company_id, customer):
    """The 今日晨报 setting as the page shows it. Says only whether each channel is
    configured, never the SMTP host or the webhook address."""
    job = operator_digest.get_job(company_id)
    latest = {}      # the newest attempt per channel
    for d in (metrics_store.list_deliveries(job_id=job["id"], limit=20) if job else []):
        latest.setdefault(d["channel"], {**d, "error": _mail_error(customer, d["error"])})
    return {
        "enabled": bool(job and job["active"]),
        "time": (operator_digest.job_time(job) if job else operator_digest.DEFAULT_TIME),
        "channels": (job["delivery_channels"] if job else ["email"]),
        "next_run_at": _job_next_run_at(job) if job else None,
        "last_deliveries": list(latest.values()),
        "last_run_at": (job or {}).get("last_run_at"),
        "nothing_last_run": (job or {}).get("last_status") == operator_digest.STATUS_NOTHING,
        "email": customer.get("email") or "",
        "email_ready": delivery.email_settings_from_env() is not None,
        "wechat_ready": bool(metrics_store.get_branding(company_id).get("wechat_webhook")),
    }


@app.route("/api/today/digest", methods=["GET", "POST"])
def today_digest():
    """The seller's 今日晨报 setting. POST {enabled, time: "HH:MM", channels} turns it on,
    changes it or pauses it; it is off until the seller turns it on."""
    company_id, err = _today_company()
    if err:
        return err
    customer = _current_customer()
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        enabled = data.get("enabled")
        if not isinstance(enabled, bool):
            return jsonify({"error": "请选择开启或关闭晨报。"}), 400
        if operator_digest.parse_time(data.get("time")) is None:
            return jsonify({"error": "请填写发送时间，例如 08:30。"}), 400
        channels = [c for c in _clean_channels(data.get("channels"))
                    if c in operator_digest.CHANNELS]
        if enabled and not channels:
            return jsonify({"error": "请至少选择一个送达渠道。"}), 400
        if (enabled and "wechat" in channels
                and not metrics_store.get_branding(company_id).get("wechat_webhook")):
            return jsonify({"error": "请先在「定时与送达」保存企业微信群机器人地址。"}), 400
        if enabled or operator_digest.get_job(company_id):
            operator_digest.save_job(company_id, enabled=enabled, time=data["time"],
                                     channels=channels)
            SCHEDULER.reload()
    return jsonify(_digest_payload(company_id, customer))


def _start_pickup_check(company_id, account_id):
    """Look in the folder now, in the background: files dropped in a moment ago are given
    time to finish. Does nothing when a check is already running."""
    def _go():
        try:
            file_pickup.check(company_id, account_id, patient=True)
        except Exception:
            app.logger.exception("file pickup failed for company %s", company_id)

    threading.Thread(target=_go, daemon=True).start()


@app.route("/api/today/pickup", methods=["GET", "POST"])
def today_pickup():
    """The seller's 自动收取文件 setting and what the last check saw. POST {enabled} turns it
    on or off; it is off until the seller turns it on. On a server only the owner has it: the
    answer to anybody else is {offered: false}, and a POST is refused."""
    company_id, err = _today_company()
    if err:
        return err
    if request.method == "POST":
        if refused := _no_folder(company_id):
            return refused
        enabled = (request.get_json(silent=True) or {}).get("enabled")
        if not isinstance(enabled, bool):
            return jsonify({"error": "请选择开启或关闭自动收取。"}), 400
        try:
            file_pickup.save_job(company_id, enabled=enabled)
        except OSError:
            return jsonify({"error": "文件夹无法创建，请检查磁盘空间和 PICKUP_DIR 的写入权限。" if (
                _runs_site(_current_customer())) else
                f"文件夹无法创建，{site_owner.OWNERS_TURN}"}), 500
        SCHEDULER.reload()
    return jsonify(file_pickup.payload(company_id))


@app.route("/api/today/pickup/check", methods=["POST"])
@limiter.limit(config.run_rate_limit, key_func=_run_rate_key)
def today_pickup_check():
    """立即检查: look in the folder now instead of at the next five minutes."""
    company_id, err = _today_company()
    if err:
        return err
    if refused := _no_folder(company_id):
        return refused
    if not (file_pickup.get_job(company_id) or {}).get("active"):
        return jsonify({"error": "请先开启自动收取。"}), 400
    _start_pickup_check(company_id, _current_customer()["id"])
    return jsonify({**file_pickup.payload(company_id), "checking": True})


# ---------------------------------------------------------------------------
# AI 获客 — 产品成本表 and what each product can afford to spend on winning an order
# (acq_costs), 广告词清理 (acq_imports, acq_amazon_engine), 流失诊断 (acq_diagnosis,
# acq_traffic_engine), 达人利润榜 (acq_creators, acq_tiktok_engine), 邀请与样品跟进
# (acq_outreach), 本周行动 and 效果追踪 (acq_actions) and 发现新品 (disc_candidates, disc_trends,
# disc_ideas, disc_rules, disc_market, disc_test). Listing 改进 and 商品图片 are a section of their
# own, 商品素材 (studio): only their addresses still start with /api/acquisition.
# Figures only, no model and no run, except the buttons that ask for a text or a sorting.
# ---------------------------------------------------------------------------
def _json_dict():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _product_error(e):
    return jsonify({"error": str(e), "errors": e.messages}), e.status


# ---------------------------------------------------------------------------
# 模型密钥 — the account's own API keys. A key goes in and never comes out: every answer
# holds at most its last four characters.
# ---------------------------------------------------------------------------
def _needs_key(company_id):
    """The refusal of work that a model does, for an account no key can pay for, else None. Asked
    before the work starts and before its files are read."""
    why = model_keys.missing(company_id)
    return (jsonify({"error": why, "code": "no_models_configured"}), 400) if why else None


def _model_keys(act=None, *args):
    """Do one thing with the account's keys, then answer with the whole page."""
    config.load_env()
    company_id, err = _today_company()
    if err:
        return err
    try:
        if act:
            act(company_id, *args)
        return jsonify(model_keys.payload(company_id))
    except acq_costs.ProductError as e:
        return _product_error(e)


@app.route("/api/model-keys")
def model_keys_page():
    """The providers, which of them the account has a key for, and what its last test said."""
    return _model_keys()


@app.route("/api/model-keys/<provider>", methods=["POST"])
@limiter.limit(config.model_key_rate_limit, key_func=_run_rate_key)
def model_key_save(provider):
    """{region, api_key}: test the key at the provider, and store it when it is accepted."""
    return _model_keys(model_keys.save, provider, _json_dict())


@app.route("/api/model-keys/<provider>/check", methods=["POST"])
@limiter.limit(config.model_key_rate_limit, key_func=_run_rate_key)
def model_key_check(provider):
    """Test the stored key again."""
    return _model_keys(model_keys.check, provider)


@app.route("/api/model-keys/<provider>", methods=["DELETE"])
def model_key_delete(provider):
    return _model_keys(model_keys.delete, provider)


# ---------------------------------------------------------------------------
# 使用记录 and 我的数据 — what is recorded about an account and who decides that (usage.py), a copy
# of all its data and its deletion (account_data.py), and what the owner of the site reads
# (usage_report.py). Design: docs/usage-records.md.
# ---------------------------------------------------------------------------
def _is_owner(customer):
    return bool(customer) and customer["id"] == CUSTOMERS.owner_id()


def _runs_site(customer):
    """site_owner.runs_it for a signed-in account: who can read about a setting of the server."""
    return bool(customer) and (not config.is_production() or _is_owner(customer))


def _usage_view(customer, company_id):
    return jsonify({**usage.standing(company_id), "is_owner": _is_owner(customer),
                    "runs_site": _runs_site(customer)})


@app.route("/api/usage")
def usage_standing():
    """Whether this account is recorded, and what the notice has to say."""
    company_id, err = _today_company()
    return err or _usage_view(_current_customer(), company_id)


@app.route("/api/usage", methods=["POST"])
def usage_choose():
    """{recording, place}: the seller's answer to the notice, or the switch in 设置."""
    company_id, err = _today_company()
    if err:
        return err
    data = _json_dict()
    if not isinstance(data.get("recording"), bool) or data.get("place") not in (
            usage.ON_NOTICE, usage.IN_SETTINGS):
        return jsonify({"error": "请求格式不对，请刷新页面。"}), 400
    usage.choose(company_id, data["recording"], data["place"])
    sales_totals.refresh(company_id)
    return _usage_view(_current_customer(), company_id)


@app.route("/api/usage", methods=["DELETE"])
def usage_clear():
    """Delete everything recorded so far."""
    company_id, err = _today_company()
    if err:
        return err
    usage.clear(company_id)
    return _usage_view(_current_customer(), company_id)


@app.route("/api/usage/page", methods=["POST"])
@limiter.limit("120 per minute", key_func=_run_rate_key)
def usage_page():
    """{path}: the seller opened a page."""
    company_id, err = _today_company()
    if err:
        return err
    usage.page(company_id, _json_dict().get("path"))
    return "", 204


def _storage_view(customer, company_id, oldest=storage.OLD_SECONDS):
    """How much room the account takes. `old` is what 清理 would free, and stands only in the answer
    for 设置, because it looks at every file."""
    out = storage.standing(customer["id"], company_id, oldest)
    if not oldest:
        out["old"] = storage.old_uploads(customer["id"], company_id)
    return jsonify(out)


@app.route("/api/storage")
def storage_standing():
    """How much room this account takes. Every page asks, for the bar on top, and is not kept
    waiting where there is no limit; 设置 asks with ?look=1 and gets the figures of this moment."""
    company_id, err = _today_company()
    if err:
        return err
    if request.args.get("look") != "1" and config.storage_limit_bytes() is None:
        return jsonify({"limit": None, "state": storage.OK})
    return _storage_view(_current_customer(), company_id,
                         0 if request.args.get("look") == "1" else storage.OLD_SECONDS)


@app.route("/api/storage/tidy", methods=["POST"])
@limiter.limit(config.upload_rate_limit, key_func=_run_rate_key)
def storage_tidy():
    """Delete the uploads that nothing needs any more. Reports and figures stay."""
    company_id, err = _today_company()
    if err:
        return err
    held = _company_upload_lock(company_id)     # no upload takes over files from the newest state now
    if held is None:
        return jsonify({"error": storage.BUSY}), 409
    customer = _current_customer()
    with held:
        storage.tidy(customer["id"], company_id)
    return _storage_view(customer, company_id, 0)


@app.route("/api/terms")
def terms_standing():
    """Which version this account accepted and whether it has to accept a newer one. {} where nobody
    is asked."""
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    return jsonify(terms.standing(customer["id"]) or {})


@app.route("/api/terms", methods=["POST"])
@limiter.limit(config.auth_rate_limit)
def terms_accept():
    """{version}: the account accepts the version that was on the screen."""
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not terms.accept(customer["id"], _json_dict().get("version")):
        return jsonify({"error": "使用条款已经换了版本。请刷新页面，看过新的再同意。",
                        "code": "terms_changed"}), 409
    return jsonify(terms.standing(customer["id"]) or {})


@app.route("/api/account/export")
@limiter.limit("6 per hour", key_func=_run_rate_key)
def account_export():
    """Everything this install keeps about the account, as a ZIP file."""
    company_id, err = _today_company()
    if err:
        return err
    return send_file(account_data.export(_current_customer(), company_id),
                     mimetype="application/zip", as_attachment=True,
                     download_name=f"tangent-my-data-{operator_items.business_today()}.zip")


@app.route("/api/account/password", methods=["POST"])
@limiter.limit(config.auth_rate_limit)
def account_password():
    """{password, new_password}: change the password. Other devices are signed out, this one
    stays."""
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    data = _json_dict()
    password, new = data.get("password"), data.get("new_password")
    if not isinstance(new, str) or len(new) < 8:
        return jsonify({"error": "新密码至少 8 位。"}), 400
    if not isinstance(password, str) or not CUSTOMERS.verify_login(customer["email"], password):
        return jsonify({"error": "现在的密码不对，没有修改。", "code": "wrong_password"}), 403
    CUSTOMERS.set_password(customer["id"], new, sign_out=True, within=access.end_password_links)
    _login_session(customer)
    metrics_store.write_audit(customer["id"], AUDIT_PASSWORD_CHANGE, _client_ip(),
                              detail=access.IN_SETTINGS)
    _password_changed(customer)
    return jsonify({"ok": True})


@app.route("/api/account/delete", methods=["POST"])
@limiter.limit(config.auth_rate_limit)
def account_delete():
    """{password}: delete the account and everything it owns, for good."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "功能暂不可用。"}), 503
    password = _json_dict().get("password")
    if not isinstance(password, str) or not CUSTOMERS.verify_login(customer["email"], password):
        return jsonify({"error": "密码不对，没有删除任何东西。", "code": "wrong_password"}), 403
    try:
        left = account_data.delete(customer, company_id)
    except acq_costs.ProductError as e:
        return _product_error(e)
    for job_id, memory in list(JOBS.items()):
        if memory.snapshot().get("owner_account_id") == customer["id"]:
            JOBS.pop(job_id, None)
    for job_id, job in list(IMPORT_JOBS.items()):
        if job.get("customer_id") == customer["id"]:
            IMPORT_JOBS.pop(job_id, None)
    session.clear()
    SCHEDULER.reload()
    metrics_store.write_audit(None, AUDIT_ADMIN, detail=f"account of company {company_id} deleted")
    if left:
        logging.getLogger("tangent").warning("files of deleted company %s are left: %s",
                                             company_id, left)
    return jsonify({"ok": True, "left": len(left)})


def _messages(act=lambda customer: None):
    """The seller's own conversation with the owner of the site, after `act(customer)`."""
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if _is_owner(customer):
        return jsonify({"error": "你就是站点所有者。", "code": "is_owner"}), 409
    try:
        act(customer)
    except acq_costs.ProductError as e:
        return _product_error(e)
    answer = jsonify(support.conversation(customer["id"]))
    answer.headers["Cache-Control"] = "no-store"
    return answer


@app.route("/api/messages")
def messages():
    return _messages()


@app.route("/api/messages", methods=["POST"])
def message_write():
    """{text, page, code}: 给站点所有者留言. The page shows what goes along before it is sent."""
    data = _json_dict()
    return _messages(lambda customer: support.write(
        customer["id"], data.get("text"), data.get("page"), data.get("code")))


@app.route("/api/messages/read", methods=["POST"])
def messages_read():
    """The seller has seen the answers."""
    return _messages(lambda customer: support.read(customer["id"]))


def _for_owner(build):
    """The answer of `build`, for the owner of the site alone."""
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not _is_owner(customer):
        return jsonify({"error": "只有站点所有者可以打开这个页面。", "code": "owner_only"}), 403
    return build()


@app.route("/api/owner/usage")
def owner_usage():
    """How every account uses the app in the last `days`; with `account`, one of them."""
    def build():
        data = usage_report.overview(request.args.get("days", 30, type=int),
                                     request.args.get("account", type=int))
        return jsonify(data) if data else (jsonify({"error": "There is no such account."}), 404)
    return _for_owner(build)


# Who may come in (access.py). Each change answers with the whole list and is written to the audit
# log. A link stands in one answer, for the owner to copy, or in one mail, and nowhere else.
def _owner_does(act):
    """Let the owner do one thing: `act(owner)` returns what the answer holds beside the list and
    the state of the mail."""
    owner = _current_customer()

    def build():
        try:
            more = act(owner) or {}
        except access.Refused as e:
            return jsonify({"error": str(e)}), e.status
        answer = jsonify({**access.overview(owner["id"]), "mail": account_mail.standing(), **more})
        answer.headers["Cache-Control"] = "no-store"
        return answer
    return _for_owner(build)


def _seller(owner, account_id):
    """The account the owner wants to change, which is never the owner's own."""
    if account_id == owner["id"]:
        raise access.Refused("This is your own account.", 409)
    account = CUSTOMERS.get_by_id(account_id)
    if not account:
        raise access.Refused("There is no such account.", 404)
    return account


@app.route("/api/owner/accounts")
def owner_accounts():
    """Every account with its last sign-in, and the open invitations."""
    return _owner_does(lambda owner: None)


@app.route("/api/owner/history")
def owner_history():
    """Sign-ins, password changes and what the owner did, for one `account`."""
    account_id = request.args.get("account")

    def build():
        if not CUSTOMERS.get_by_id(account_id):
            return jsonify({"error": "There is no such account."}), 404
        return jsonify({"history": access.history(account_id)})
    return _for_owner(build)


@app.route("/api/owner/invitations", methods=["POST"])
def owner_invite():
    """{email, by_email}: a one-time link to join. For an address with an open invitation, a new
    one. With `by_email` the app sends it, and the answer holds the link only when that failed: a
    link that nobody else has seen proves that the address belongs to whoever uses it."""
    def act(owner):
        data = _json_dict()
        by_email = data.get("by_email") is True
        if by_email and not account_mail.on():
            raise access.Refused(account_mail.NOT_SET_UP, 409)
        made = access.invite(data.get("email"))
        access.record(owner, "invite", f"link:{made['id']}", _client_ip())
        if by_email:
            made["mail"] = account_mail.invitation(made)
            if made["mail"]["sent"]:
                del made["link"]
        return {"made": {**made, "kind": LINK_INVITE}}
    return _owner_does(act)


@app.route("/api/owner/mail/test", methods=["POST"])
@limiter.limit(config.auth_rate_limit)
def owner_mail_test():
    """Send a test email to the owner's own address."""
    def act(owner):
        if not account_mail.on():
            raise access.Refused(account_mail.NOT_SET_UP, 409)
        return {"tested": account_mail.test(owner)}
    return _owner_does(act)


# What went wrong (owner_watch.py), and the messages of the sellers (support.py). A seller sees and
# writes only the own conversation; all of them are for the owner alone.
@app.route("/api/owner/problems")
def owner_problems():
    """What failed in the last days and for whom, and whether timed work, email and disk are fine."""
    return _for_owner(lambda: jsonify(owner_watch.standing(here=SCHEDULER.running)))


def _owner_writes(act):
    """One thing the owner does with the messages: `act(owner, data)`. The answer holds all of
    them again."""
    def build():
        try:
            more = act(_current_customer(), _json_dict()) or {}
        except access.Refused as e:
            return jsonify({"error": str(e)}), e.status
        answer = jsonify({**support.conversations(), **more})
        answer.headers["Cache-Control"] = "no-store"
        return answer
    return _for_owner(build)


@app.route("/api/owner/messages")
def owner_messages():
    return _owner_writes(lambda owner, data: None)


@app.route("/api/owner/messages/read", methods=["POST"])
def owner_messages_read():
    """{account}: the owner has read what this seller wrote."""
    return _owner_writes(lambda owner, data: support.read(data.get("account"), by_owner=True))


@app.route("/api/owner/messages/translate", methods=["POST"])
@limiter.limit(config.run_rate_limit, key_func=_run_rate_key)
def owner_message_translate():
    """{id}: a message in English, by a model that the owner pays for."""
    config.load_env()
    return _owner_writes(lambda owner, data: support.translate(_brain_company()[1], data.get("id")))


@app.route("/api/owner/answers/translate", methods=["POST"])
@limiter.limit(config.run_rate_limit, key_func=_run_rate_key)
def owner_answer_translate():
    """{account, text}: the owner's answer in Chinese, to look at before it is sent."""
    config.load_env()
    return _owner_writes(lambda owner, data: support.prepare(
        _brain_company()[1], data.get("account"), data.get("text")))


@app.route("/api/owner/answers", methods=["POST"])
@limiter.limit(config.auth_rate_limit)
def owner_answer():
    """{account, draft} sends the translated answer; {account, text} one as it was written."""
    return _owner_writes(lambda owner, data: {"mailed": support.send(
        data.get("account"), draft=data.get("draft"), text=data.get("text"))})


@app.route("/api/owner/invitations/<int:link_id>", methods=["DELETE"])
def owner_withdraw(link_id):
    def act(owner):
        access.withdraw(link_id)
        access.record(owner, "withdraw", f"link:{link_id}", _client_ip())
    return _owner_does(act)


@app.route("/api/owner/accounts/<account_id>/reset-link", methods=["POST"])
def owner_reset_link(account_id):
    """A one-time link with which a seller sets a new password."""
    def act(owner):
        made = access.reset(_seller(owner, account_id))
        access.record(owner, "reset", account_id, _client_ip())
        return {"made": {**made, "kind": LINK_RESET}}
    return _owner_does(act)


@app.route("/api/owner/accounts/<account_id>/blocked", methods=["POST"])
def owner_block(account_id):
    """{blocked}: keep an account out, or let it in again. Its data stays."""
    def act(owner):
        blocked = _json_dict().get("blocked")
        if not isinstance(blocked, bool):
            raise access.Refused("Say whether the account is to be blocked.")
        if _is_blocked(_seller(owner, account_id)) != blocked:
            CUSTOMERS.set_blocked(account_id, blocked)
            access.record(owner, "block" if blocked else "unblock", account_id, _client_ip())
    return _owner_does(act)


def _rooms():
    """How much room every account takes. The files of all accounts are looked at, so the page asks
    for this apart from the list."""
    rooms = []
    for account in access.overview(CUSTOMERS.owner_id())["accounts"]:
        company_id = metrics_store.get_or_create_company(account["email"])
        if company_id:
            rooms.append({"id": account["id"], "email": account["email"], "owner": account["owner"],
                          "own": storage.own_limit(company_id),
                          **storage.standing(account["id"], company_id)})
    return {"rooms": rooms, "standard": config.storage_limit_bytes()}


@app.route("/api/owner/storage")
def owner_storage():
    """The room every account takes, and its limit."""
    return _for_owner(lambda: jsonify(_rooms()))


@app.route("/api/owner/terms")
def owner_terms():
    """Whether sellers are asked to accept the terms of use, what is missing, and who did."""
    return _for_owner(lambda: jsonify(terms.overview()))


@app.route("/api/owner/accounts/<account_id>/storage", methods=["POST"])
def owner_storage_limit(account_id):
    """{gb}: another limit for one account. null: the same as everybody again."""
    owner = _current_customer()

    def build():
        try:
            seller, size = _seller(owner, account_id), _json_dict().get("gb")
            if config.storage_limit_bytes() is None:
                raise access.Refused("There is no storage limit on this site (STORAGE_LIMIT_GB).", 409)
            if size is not None and (isinstance(size, bool) or not isinstance(size, (int, float))
                                     or not 0 < size <= 10000):
                raise access.Refused("Enter the limit in GB, for example 5.")
        except access.Refused as e:
            return jsonify({"error": str(e)}), e.status
        storage.set_limit(metrics_store.get_or_create_company(seller["email"]),
                          size and int(size * 1024 ** 3))
        access.record(owner, "room", account_id, _client_ip())
        return jsonify(_rooms())
    return _for_owner(build)


@app.route("/api/owner/usage/csv")
def owner_download():
    """One `table` of /owner as a CSV file."""
    def build():
        table = request.args.get("table")
        if table not in usage_report.TABLES:
            return jsonify({"error": "There is no such table."}), 404
        days = request.args.get("days", 30, type=int)
        return Response(usage_report.download(table, days), mimetype="text/csv", headers={
            "Content-Disposition": f'attachment; filename="usage-{table}-'
                                   f'{operator_items.business_today()}.csv"'})
    return _for_owner(build)


# ---------------------------------------------------------------------------
# 商品素材 — the products whose text and pictures are made on /studio. The work itself is under
# /api/acquisition/listing (acq_listing) and /api/acquisition/pictures (acq_pictures).
# ---------------------------------------------------------------------------
def _studio(act=None, *args):
    """Do one thing with the list of products, then answer with all of it. `product_id` is the
    ID of the product that was added or changed."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        code = act(company_id, *args) if act else None
        return jsonify({**studio.payload(company_id), "product_id": code})
    except acq_costs.ProductError as e:
        return _product_error(e)


@app.route("/api/studio")
def studio_data():
    return _studio()


@app.route("/api/studio/products", methods=["POST"])
def studio_add():
    """{platform, name, product_id}: a product needs no costs, and no ID before it is in the
    store."""
    return _studio(studio.add, _json_dict())


@app.route("/api/studio/products/<platform>/<product_id>", methods=["POST", "DELETE"])
def studio_product(platform, product_id):
    """POST changes the name or the ID of a product added here ({name, product_id}); its text and
    photos go along. DELETE forgets it, with its text and photos."""
    if request.method == "DELETE":
        return _studio(studio.remove, platform, product_id)
    return _studio(studio.edit, platform, product_id, _json_dict())


# ---------------------------------------------------------------------------
# 聊天 — ask about the shop, get a short report (chat.py). A ready-made question uses no model; a
# typed one is answered in the background, on the account's own key and never on the server's.
# ---------------------------------------------------------------------------
def _chat_id(data):
    """The chat a question belongs to, or None for a new one."""
    value = data.get("chat")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise acq_costs.ProductError(chat.GONE, 404)
    return value


@app.route("/api/chat")
def chat_home():
    """The chats so far, today's summary, the ready-made questions, and whether the account has
    a key for typed ones."""
    config.load_env()
    company_id, err = _today_company()
    return err or jsonify(chat.home(company_id))


@app.route("/api/chat/start", methods=["DELETE"])
def chat_start_away():
    """Put the list of first steps away for good."""
    company_id, err = _today_company()
    if err:
        return err
    first_steps.put_away(company_id)
    return jsonify({"ok": True})


@app.route("/api/chat/ready", methods=["POST"])
def chat_ready():
    """{topic, chat}: a ready-made question, answered at once."""
    company_id, err = _today_company()
    if err:
        return err
    data = _json_dict()
    try:
        return jsonify(chat.read(company_id, chat.ready(company_id, data.get("topic"),
                                                        _chat_id(data))))
    except acq_costs.ProductError as e:
        return _product_error(e)


@app.route("/api/chat/ask", methods=["POST"])
@limiter.limit(config.chat_rate_limit, key_func=_run_rate_key)
def chat_ask():
    """{question, chat}: a typed question. Answers at once with the chat; the page asks for it
    again until it is no longer `writing`."""
    config.load_env()
    company_id, err = _today_company()
    if err:
        return err
    data = _json_dict()
    try:
        who = model_keys.payer(company_id, own=True)
        with providers.paid_by(who):
            job = chat.begin(company_id, data.get("question"), _chat_id(data))
    except acq_drafts.NoModel as e:
        return jsonify({"error": str(e), "code": "no_models_configured"}), e.status
    except acq_costs.ProductError as e:
        return _product_error(e)
    threading.Thread(target=_write_draft, daemon=True, kwargs={
        "module": chat, "company_id": company_id, "who": who, "job": job}).start()
    return jsonify(chat.read(company_id, job["chat_id"])), 202


@app.route("/api/chat/files", methods=["POST"])
def chat_upload():
    """Files dropped into the chat (`files`, with `saved_on` for each; `chat`; `answers`, a JSON
    object). Answers with the chat, or with {ask}: something only the seller knows. Then nothing
    was stored, and the page sends the same files again with the answer. No model is called. A
    report is read in memory and only its rows are kept; finance exports and photos are kept
    like those of their own pages."""
    company_id, err = _today_company()
    if err:
        return err
    customer, _company = _brain_company()
    uploads = [f for f in request.files.getlist("files") if f and f.filename]
    if not uploads:
        return jsonify({"error": "请选择文件。"}), 400
    try:
        chat_id = int(request.form["chat"]) if request.form.get("chat") else None
        answers = json.loads(request.form.get("answers") or "{}")
        if not isinstance(answers, dict) or not all(isinstance(v, str) for v in answers.values()):
            raise ValueError
    except ValueError:
        return jsonify({"error": "请求格式不对，请刷新页面。"}), 400
    try:
        workflow_chassis.screen_uploads([("files", "文件", f) for f in uploads],
                                        config.MAX_UPLOAD_BYTES_PER_FILE)
        saved = _saved_on(len(uploads)) or [None] * len(uploads)
        chat_id = chat.files(company_id, [(f.filename, f.read(), day) for f, day in
                                          zip(uploads, saved)], answers, chat_id,
                             customer["id"])
    except chat_files.Question as q:
        return jsonify({"ask": q.data})
    except workflow_chassis.UploadError as e:
        return jsonify({"error": e.message}), e.status
    except acq_costs.ProductError as e:
        return _product_error(e)
    return jsonify(chat.read(company_id, chat_id))


@app.route("/api/chat/<int:conversation_id>", methods=["GET", "DELETE"])
def chat_one(conversation_id):
    company_id, err = _today_company()
    if err:
        return err
    try:
        if request.method == "DELETE":
            chat.delete(company_id, conversation_id)
            return jsonify({"ok": True})
        return jsonify(chat.read(company_id, conversation_id))
    except acq_costs.ProductError as e:
        return _product_error(e)


# ---------------------------------------------------------------------------
# 代理 — the seller types a goal, and the agent does the steps (agent.py). It works in a thread, on
# the account's own key only; what it may do alone is the table in agent_rules.py.
# ---------------------------------------------------------------------------
def _agent(act):
    """Do one thing with a goal and answer with that goal. act(company id, account id) gives a goal,
    or the job that goes on with it, or (goal, job)."""
    config.load_env()
    company_id, err = _today_company()
    if err:
        return err
    try:
        found = act(company_id, _current_customer()["id"])
        goal, job = found if isinstance(found, tuple) else (
            (found["g"], found) if isinstance(found, dict) else (found, None))
        if job:
            threading.Thread(target=agent.run, kwargs=job, daemon=True).start()
        return jsonify(agent.read(company_id, goal.id)), 202 if job else 200
    except acq_drafts.NoModel as e:
        return jsonify({"error": str(e), "code": "no_models_configured"}), e.status
    except acq_costs.ProductError as e:
        return _product_error(e)


@app.route("/api/agent")
def agent_home():
    """The switch 代理 / 手动, the money of today, and the goals so far."""
    config.load_env()
    company_id, err = _today_company()
    return err or jsonify(agent.home(company_id))


@app.route("/api/agent/settings", methods=["POST"])
def agent_settings():
    """{mode: agent | manual, limit}: switching to manual pauses what is being done. `limit` is US
    dollars a day."""
    company_id, err = _today_company()
    if err:
        return err
    data = _json_dict()
    try:
        agent.switch(company_id, data.get("mode"), data.get("limit"))
        return jsonify(agent.home(company_id))
    except acq_costs.ProductError as e:
        return _product_error(e)


@app.route("/api/agent/goals", methods=["POST"])
@limiter.limit(config.agent_rate_limit, key_func=_run_rate_key)
def agent_goal():
    """{text, ask, mark}: what the seller said, typed now and spoken later: a goal, "停", or the
    answer to the question `ask` that is on the screen."""
    data = _json_dict()
    return _agent(lambda company_id, account_id: agent.say(
        company_id, account_id, data.get("text"), data.get("ask"), data.get("mark")))


@app.route("/api/agent/goals/<int:run_id>", methods=["GET", "DELETE"])
def agent_one(run_id):
    """One goal with every step. DELETE forgets it; what was done stays done."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        if request.method == "DELETE":
            agent_store.delete(company_id, run_id)
            return jsonify({"ok": True})
        return jsonify(agent.read(company_id, run_id))
    except acq_costs.ProductError as e:
        return _product_error(e)


@app.route("/api/agent/goals/<int:run_id>/answer", methods=["POST"])
@limiter.limit(config.agent_rate_limit, key_func=_run_rate_key)
def agent_answer(run_id):
    """{ask, mark, yes} or {ask, mark, text}: `mark` stands for the text the seller read, so a yes
    never counts for another one."""
    data = _json_dict()
    return _agent(lambda company_id, _account: agent.answer(
        company_id, run_id, data.get("ask"), data.get("mark"), yes=data.get("yes"),
        text=data.get("text")))


@app.route("/api/agent/goals/<int:run_id>/stop", methods=["POST"])
def agent_stop(run_id):
    return _agent(lambda company_id, _account: agent.stop(company_id, run_id))


@app.route("/api/agent/goals/<int:run_id>/pause", methods=["POST"])
def agent_pause(run_id):
    """{things}: the seller clicked or typed in something the agent is working on."""
    things = _json_dict().get("things")
    return _agent(lambda company_id, _account: agent.pause(company_id, run_id, [
        str(t)[:120] for t in (things if isinstance(things, list) else [])]))


@app.route("/api/agent/goals/<int:run_id>/go-on", methods=["POST"])
@limiter.limit(config.agent_rate_limit, key_func=_run_rate_key)
def agent_go_on(run_id):
    return _agent(lambda company_id, _account: agent.go_on(company_id, run_id))


@app.route("/api/agent/goals/<int:run_id>/steps/<int:number>/undo", methods=["POST"])
def agent_undo(run_id, number):
    """Take back what one step did."""
    return _agent(lambda company_id, _account: agent.undo(company_id, run_id, number))


@app.route("/api/chat/<int:conversation_id>/pdf")
def chat_pdf(conversation_id):
    """One answer (`turn`) as a PDF."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        packed, name = chat.pdf(company_id, conversation_id,
                                request.args.get("turn", type=int))
    except acq_costs.ProductError as e:
        return _product_error(e)
    return send_file(io.BytesIO(packed), mimetype="application/pdf", as_attachment=True,
                     download_name=name)


@app.route("/api/acquisition")
def acquisition_data():
    """总览: platforms, products, every computed limit, 本周行动 and 效果追踪."""
    company_id, err = _today_company()
    if err:
        return err
    return jsonify({**acq_costs.payload(company_id), **acq_actions.overview(company_id),
                    "creators_due": acq_outreach.due(company_id)})


@app.route("/api/acquisition/products", methods=["POST"])
@app.route("/api/acquisition/products/<int:product_id>", methods=["POST"])
def acquisition_save_product(product_id=None):
    """Add a product to the cost sheet, or change one of the seller's own."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        product = acq_costs.save_product(company_id, _json_dict(), product_id)
    except acq_costs.ProductError as e:
        return _product_error(e)
    if product is None:
        return jsonify({"error": "无权操作该商品，或商品不存在。"}), 404
    return jsonify({"ok": True, "product": product})


@app.route("/api/acquisition/products/<int:product_id>", methods=["DELETE"])
def acquisition_delete_product(product_id):
    company_id, err = _today_company()
    if err:
        return err
    if not acq_costs.delete_product(company_id, product_id):
        return jsonify({"error": "无权操作该商品，或商品不存在。"}), 404
    return jsonify({"ok": True})


@app.route("/api/acquisition/products/<int:product_id>/tiktok", methods=["POST"])
def acquisition_save_tiktok(product_id):
    """佣金 + 广告上限: {commission_pct, creator_share_pct} are kept with the product, and
    the product comes back with the new ad target. With {total_sales} the share is worked
    out from the stored affiliate orders."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        product = acq_costs.save_tiktok(
            company_id, product_id, acq_creators.fill_share(company_id, product_id, _json_dict()))
    except acq_costs.ProductError as e:
        return _product_error(e)
    if product is None:
        return jsonify({"error": "无权操作该商品，或它不是 TikTok Shop 的商品。"}), 404
    return jsonify({"ok": True, "product": product})


@app.route("/api/acquisition/products/import", methods=["POST"])
def acquisition_import():
    """Fill the cost sheet from one .xlsx / .csv file. All or nothing. The file is read in
    memory and not kept."""
    company_id, err = _today_company()
    if err:
        return err
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"error": "请选择文件。"}), 400
    try:
        workflow_chassis.screen_uploads([("file", "产品成本表", f)],
                                        config.MAX_UPLOAD_BYTES_PER_FILE)
        out = acq_costs.import_products(company_id, f.read(), f.filename)
    except workflow_chassis.UploadError as e:
        return jsonify({"error": e.message}), e.status
    except acq_costs.ProductError as e:
        return _product_error(e)
    return jsonify({"ok": True, **out})


@app.route("/api/acquisition/template")
def acquisition_template():
    """An empty 产品成本表 to fill in."""
    _company_id, err = _today_company()
    if err:
        return err
    return send_file(
        io.BytesIO(acq_costs.template_xlsx()), as_attachment=True,
        download_name="产品成本表模板.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@app.route("/api/acquisition/ads")
def acquisition_ads():
    """广告词清理: every search term's verdict, from the stored reports and the cost sheet."""
    company_id, err = _today_company()
    if err:
        return err
    return jsonify(acq_actions.search_terms(company_id))


def _saved_on(count):
    """The days `count` uploaded files were saved on the seller's computer, or nothing when
    the page did not send one for each."""
    days, today = request.form.getlist("saved_on"), operator_items.business_today()
    try:
        days = [min(datetime.strptime(d, "%Y-%m-%d").date(), today) for d in days]
    except ValueError:
        return []
    return days if len(days) == count else []


@app.route("/api/acquisition/ads", methods=["POST"])
def acquisition_ads_import():
    """Add Amazon ad reports (`files`, .xlsx / .csv). All or nothing. The files are read in
    memory and only their rows are kept. `currency` is used when a file does not name one;
    `saved_on`, one per file, is the day it was saved on the seller's computer."""
    company_id, err = _today_company()
    if err:
        return err
    files = [f for f in request.files.getlist("files") if f and f.filename]
    if not files:
        return jsonify({"error": "请选择文件。"}), 400
    try:
        workflow_chassis.screen_uploads([("files", "广告报告", f) for f in files],
                                        config.MAX_UPLOAD_BYTES_PER_FILE)
        reports = acq_imports.import_reports(
            company_id, [(f.filename, f.read()) for f in files], request.form.get("currency"),
            _saved_on(len(files)))
    except workflow_chassis.UploadError as e:
        return jsonify({"error": e.message}), e.status
    except acq_costs.ProductError as e:
        return _product_error(e)
    return jsonify({"ok": True, "reports": reports})


@app.route("/api/acquisition/ads", methods=["DELETE"])
def acquisition_ads_clear():
    """Forget the stored ad reports. The seller's answers stay."""
    company_id, err = _today_company()
    if err:
        return err
    return jsonify({"ok": True, "deleted": acq_imports.clear_reports(company_id)})


@app.route("/api/acquisition/ads/export")
def acquisition_ads_export():
    """Every judged search term as an Excel table to work through in Amazon."""
    company_id, err = _today_company()
    if err:
        return err
    return send_file(
        io.BytesIO(acq_actions.export_xlsx(company_id)), as_attachment=True,
        download_name=f"广告词清理-{operator_items.business_today().isoformat()}.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@app.route("/api/acquisition/ads/brand", methods=["POST"])
def acquisition_brand_words():
    """{words}: the seller's own brand words, which are never suggested for 停投."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        words = acq_actions.save_brand_words(company_id, _json_dict().get("words"))
    except acq_costs.ProductError as e:
        return _product_error(e)
    return jsonify({"ok": True, "brand_words": words})


@app.route("/api/acquisition/traffic")
def acquisition_traffic():
    """流失诊断: why each product sells less than in the four weeks before."""
    company_id, err = _today_company()
    if err:
        return err
    return jsonify(acq_actions.diagnosis(company_id))


@app.route("/api/acquisition/traffic", methods=["POST"])
def acquisition_traffic_import():
    """Add a traffic report or search query reports (`files`, .xlsx / .csv) for the period
    `date_from` to `date_to`. All or nothing; only the rows are kept. `product_id` is used
    when a search query report does not say which product it is about."""
    company_id, err = _today_company()
    if err:
        return err
    files = [f for f in request.files.getlist("files") if f and f.filename]
    if not files:
        return jsonify({"error": "请选择文件。"}), 400
    try:
        workflow_chassis.screen_uploads([("files", "流量报告", f) for f in files],
                                        config.MAX_UPLOAD_BYTES_PER_FILE)
        reports = acq_imports.import_period_reports(
            company_id, [(f.filename, f.read()) for f in files], request.form.get("date_from"),
            request.form.get("date_to"), request.form.get("product_id"))
    except workflow_chassis.UploadError as e:
        return jsonify({"error": e.message}), e.status
    except acq_costs.ProductError as e:
        return _product_error(e)
    return jsonify({"ok": True, "reports": reports})


@app.route("/api/acquisition/traffic", methods=["DELETE"])
def acquisition_traffic_delete():
    """Forget one stored report: ?kind=&from=&to=&product_id=. The seller's answers stay."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        deleted = acq_imports.delete_period_report(
            company_id, request.args.get("kind"), request.args.get("from"),
            request.args.get("to"), request.args.get("product_id"))
    except acq_costs.ProductError as e:
        return _product_error(e)
    if not deleted:
        return jsonify({"error": "这份报告不存在。"}), 404
    return jsonify({"ok": True, "deleted": deleted})


def _listing_page(company_id, product_id):
    """One product's listing as the page needs it. A model's error can quote a key."""
    page = acq_listing.payload(company_id, product_id)
    return jsonify({**page, "error": page["error"] and _public_run_error(page["error"])})


@app.route("/api/acquisition/listing")
def acquisition_listings():
    """Listing 改进: the products, the ones a better listing can help first; with ?product=
    everything about that one."""
    company_id, err = _today_company()
    if err:
        return err
    if not request.args.get("product"):
        return jsonify(acq_listing.overview(company_id))
    try:
        return _listing_page(company_id, request.args["product"])
    except acq_costs.ProductError as e:
        return _product_error(e)


@app.route("/api/acquisition/listing/state")
def acquisition_listing_state():
    """Whether the draft of ?product= is still being written."""
    company_id, err = _today_company()
    if err:
        return err
    return jsonify({"state": acq_listing.state(company_id, request.args.get("product", ""))})


@app.route("/api/acquisition/listing/<product_id>", methods=["POST", "DELETE"])
def acquisition_listing(product_id):
    """POST stores the form (title, highlights, bullets, or fresh for a product without a
    listing; facts, keyword, supplier, others, reviews, clear_reviews, and a review file as
    `file`) and checks it without a model; the file is read in memory and only its reviews are
    kept. DELETE forgets it all."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        if request.method == "DELETE":
            return jsonify({"ok": True, "deleted": acq_listing.delete(company_id, product_id)})
        f = request.files.get("file")
        f = f if f and f.filename else None
        if f:
            workflow_chassis.screen_uploads([("file", "评论文件", f)],
                                            config.MAX_UPLOAD_BYTES_PER_FILE)
        acq_listing.save(company_id, product_id, request.form,
                         (f.read(), f.filename) if f else None)
        return _listing_page(company_id, product_id)
    except workflow_chassis.UploadError as e:
        return jsonify({"error": e.message}), e.status
    except acq_costs.ProductError as e:
        return _product_error(e)


def _write_draft(module, company_id, who, job):
    with model_keys.account(company_id, who):
        module.write(**job)


def _start_draft(module, company_id, which, **what):
    """Claim the row, then let a model write in the background, with the account's own keys
    where it has them. Who pays is asked once, so the whole draft is paid for by one. `what`
    says which work, where a module has more than one."""
    try:
        who = model_keys.payer(company_id, own=True)
        with providers.paid_by(who):
            job = module.begin(company_id, which, **what)
    except acq_costs.ProductError as e:
        body, status = _product_error(e)
        if isinstance(e, acq_drafts.NoModel):
            body = jsonify({"error": str(e), "code": "no_models_configured"})
        return body, status
    threading.Thread(target=_write_draft, daemon=True, kwargs={
        "module": module, "company_id": company_id, "who": who, "job": job}).start()
    return jsonify({"ok": True, "state": "writing"}), 202


@app.route("/api/acquisition/listing/<product_id>/draft", methods=["POST"])
@limiter.limit(config.run_rate_limit, key_func=_run_rate_key)
def acquisition_listing_draft(product_id):
    """写新文案: a model reads the stored reviews and drafts the text, in the background. The
    page asks /state until it is done."""
    config.load_env()
    company_id, err = _today_company()
    if err:
        return err
    return _start_draft(acq_listing, company_id, product_id)


@app.route("/api/acquisition/listing/<product_id>/facts", methods=["POST"])
@limiter.limit(config.run_rate_limit, key_func=_run_rate_key)
def acquisition_listing_facts(product_id):
    """从资料里找事实: a model looks for product facts in the stored supplier's text, in the
    background. They are suggestions: only the ones the seller ticks become product facts."""
    config.load_env()
    company_id, err = _today_company()
    if err:
        return err
    return _start_draft(acq_listing, company_id, product_id, task=acq_listing.SUPPLIER)


@app.route("/api/acquisition/listing/<product_id>/text", methods=["POST"])
def acquisition_listing_text(product_id):
    """{title, highlights, bullets}: the seller's own version of the draft, checked again."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        acq_listing.edit(company_id, product_id, _json_dict())
        return _listing_page(company_id, product_id)
    except acq_costs.ProductError as e:
        return _product_error(e)


@app.route("/api/acquisition/listing/<product_id>/live", methods=["POST"])
def acquisition_listing_live(product_id):
    """已上线: the seller put the text in Amazon. The app itself never edits a listing."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        acq_listing.go_live(company_id, product_id)
        return _listing_page(company_id, product_id)
    except acq_costs.ProductError as e:
        return _product_error(e)


# ---------------------------------------------------------------------------
# 商品图片 — sets of pictures for each store, made from the seller's own photos. No model.
# ---------------------------------------------------------------------------
def _pictures(platform, product_id, act=None, *args):
    """Do one thing with a product's photos, then answer with its whole page."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        if act:
            act(company_id, platform, product_id, *args)
        return jsonify(acq_pictures.payload(company_id, platform, product_id))
    except acq_costs.ProductError as e:
        return _product_error(e)


def _picture_args():
    return request.args.get("platform", ""), request.args.get("product_id", "")


def _picture_file(call, *args):
    """call() gives (bytes, type or file name). Its address changes when the picture does."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        raw, kind = call(company_id, *args)
    except acq_costs.ProductError as e:
        return _product_error(e)
    response = Response(raw, mimetype=kind if "/" in kind else "image/jpeg")
    response.headers["Cache-Control"] = "private, max-age=600"
    response.headers["X-Content-Type-Options"] = "nosniff"
    if "/" not in kind:
        response.headers.set("Content-Disposition", "inline", filename=kind)
    return response


def _picture_upload(field, label, most=config.MAX_UPLOAD_BYTES_PER_FILE):
    """(bytes, name) of the one file of a form, screened."""
    f = request.files.get(field)
    if not f or not f.filename:
        raise workflow_chassis.UploadError(f"请选择{label}。")
    workflow_chassis.screen_uploads([(field, label, f)], most)
    return f.read(), f.filename


@app.route("/api/acquisition/pictures")
def acquisition_picture_products():
    """The products of ?platform=, and how many photos each has."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        return jsonify(acq_pictures.overview(company_id, request.args.get("platform", "")))
    except acq_costs.ProductError as e:
        return _product_error(e)


@app.route("/api/acquisition/pictures/product")
def acquisition_pictures():
    """Everything about the pictures of one product: ?platform=&product_id=."""
    return _pictures(*_picture_args())


@app.route("/api/acquisition/pictures/<platform>/<product_id>", methods=["DELETE"])
def acquisition_pictures_delete(platform, product_id):
    """Forget a product's pictures, the photos included."""
    return _pictures(platform, product_id, acq_pictures.delete)


@app.route("/api/acquisition/pictures/<platform>/<product_id>/photos", methods=["POST"])
@limiter.limit(config.acq_photo_rate_limit, key_func=_run_rate_key)
def acquisition_photo_add(platform, product_id):
    """One photo as `photo`. It is measured, stored without its metadata, and outlined when its
    background is plain."""
    try:
        raw, name = _picture_upload("photo", "照片")
    except workflow_chassis.UploadError as e:
        return jsonify({"error": e.message}), e.status
    return _pictures(platform, product_id, acq_pictures.add_photo, raw, name)


@app.route("/api/acquisition/pictures/<platform>/<product_id>/photos/<photo_id>",
           methods=["POST", "DELETE"])
def acquisition_photo(platform, product_id, photo_id):
    """POST {angle, marks, crop, main}: what the seller says about a photo."""
    if request.method == "DELETE":
        return _pictures(platform, product_id, acq_pictures.delete_photo, photo_id)
    return _pictures(platform, product_id, acq_pictures.edit_photo, photo_id, _json_dict())


@app.route("/api/acquisition/pictures/photo")
def acquisition_photo_view():
    """One photo (&photo_id=), or its outline with &what=outline, both at the size the outline
    is corrected at."""
    what = request.args.get("what", "photo")
    if what not in ("photo", "outline"):
        return jsonify({"error": "没有这个地址。"}), 404
    return _picture_file(acq_pictures.view, *_picture_args(),
                         request.args.get("photo_id", ""), what)


@app.route("/api/acquisition/pictures/<platform>/<product_id>/photos/<photo_id>/outline",
           methods=["POST", "DELETE"])
def acquisition_photo_outline(platform, product_id, photo_id):
    """POST a corrected outline as the PNG `mask`, or {ok} for the one that is there. DELETE
    asks the app to look for it again."""
    if request.method == "DELETE":
        return _pictures(platform, product_id, acq_pictures.suggest_again, photo_id)
    if not request.files:
        return _pictures(platform, product_id, acq_pictures.confirm_outline, photo_id,
                         _json_dict().get("ok") is True)
    try:
        raw, _name = _picture_upload("mask", "轮廓")
    except workflow_chassis.UploadError as e:
        return jsonify({"error": e.message}), e.status
    return _pictures(platform, product_id, acq_pictures.save_outline, photo_id, raw)


@app.route("/api/acquisition/pictures/<platform>/<product_id>/details", methods=["POST"])
def acquisition_picture_details(platform, product_id):
    """{unit, height, width, depth, size_photo, facts, texts}: for the pictures with text."""
    return _pictures(platform, product_id, acq_pictures.save_details, _json_dict())


@app.route("/api/acquisition/pictures/picture")
def acquisition_picture():
    """One picture of a store's set (&store=&at=): a small preview, or the finished file with
    &full=1."""
    return _picture_file(acq_pictures.picture, *_picture_args(), request.args.get("store", ""),
                         request.args.get("at", -1, type=int), request.args.get("full") == "1")


@app.route("/api/acquisition/pictures/package")
@limiter.limit(config.acq_photo_rate_limit, key_func=_run_rate_key)
def acquisition_picture_set():
    """A store's whole set (&store=). The seller uploads it by hand; the app changes no listing."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        packed, name = acq_pictures.package(company_id, *_picture_args(),
                                            request.args.get("store", ""))
    except acq_costs.ProductError as e:
        return _product_error(e)
    return send_file(packed, mimetype="application/zip", as_attachment=True, download_name=name)


# ---------------------------------------------------------------------------
# 商品视频 — one video per store, from the finished pictures and the seller's own clips. No model.
# ---------------------------------------------------------------------------
def _videos(platform, product_id, act=None, *args):
    """Do one thing with a product's videos, then answer with its whole page."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        if act:
            act(company_id, platform, product_id, *args)
        return jsonify(acq_videos.payload(company_id, platform, product_id))
    except acq_costs.ProductError as e:
        return _product_error(e)


@app.route("/api/studio/videos")
def studio_video_products():
    """The products of ?platform=, with how many photos, clips and videos each has."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        return jsonify(acq_videos.overview(company_id, request.args.get("platform", "")))
    except acq_costs.ProductError as e:
        return _product_error(e)


@app.route("/api/studio/videos/product")
def studio_videos():
    """Everything about the videos of one product: ?platform=&product_id=."""
    return _videos(*_picture_args())


@app.route("/api/studio/videos/<platform>/<product_id>", methods=["DELETE"])
def studio_videos_delete(platform, product_id):
    """Forget a product's clips and videos. Its photos stay."""
    return _videos(platform, product_id, acq_videos.delete)


@app.route("/api/studio/videos/<platform>/<product_id>/clips", methods=["POST"])
@limiter.limit(config.acq_photo_rate_limit, key_func=_run_rate_key)
def studio_clips(platform, product_id):
    """One clip as the file `clip`, or {clips: [{id, start, length, caption}]} for all of them in
    their order."""
    if not request.files:
        return _videos(platform, product_id, acq_videos.save_clips, _json_dict())
    try:
        raw, name = _picture_upload("clip", "视频",
                                    acq_videos.pack()["rules"]["max_clip_mb"] * 1024 * 1024)
    except workflow_chassis.UploadError as e:
        return jsonify({"error": e.message}), e.status
    return _videos(platform, product_id, acq_videos.add_clip, raw, name)


@app.route("/api/studio/videos/<platform>/<product_id>/clips/<clip_id>", methods=["DELETE"])
def studio_clip_delete(platform, product_id, clip_id):
    return _videos(platform, product_id, acq_videos.delete_clip, clip_id)


@app.route("/api/studio/videos/clip")
def studio_clip_poster():
    """The small picture of a clip (&clip_id=)."""
    return _picture_file(acq_videos.poster, *_picture_args(), request.args.get("clip_id", ""))


@app.route("/api/studio/videos/<platform>/<product_id>/make", methods=["POST"])
@limiter.limit(config.run_rate_limit, key_func=_run_rate_key)
def studio_video_make(platform, product_id):
    """{store}: make this store's video in the background. The page asks again until it is there."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        job = acq_videos.begin(company_id, platform, product_id,
                               str(_json_dict().get("store") or ""))
    except acq_costs.ProductError as e:
        return _product_error(e)
    threading.Thread(target=acq_videos.make, kwargs=job, daemon=True).start()
    return _videos(platform, product_id)


@app.route("/api/studio/videos/file")
def studio_video_file():
    """A finished video (&store=), to watch or with &download=1 to keep. The seller uploads it by
    hand; the app changes no listing."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        raw, name = acq_videos.video(company_id, *_picture_args(), request.args.get("store", ""))
    except acq_costs.ProductError as e:
        return _product_error(e)
    response = send_file(io.BytesIO(raw), mimetype="video/mp4", download_name=name,
                         as_attachment=request.args.get("download") == "1", conditional=True)
    response.headers["Cache-Control"] = "private, max-age=600"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.route("/api/acquisition/creators")
def acquisition_creators():
    """达人利润榜: what the seller keeps from each TikTok Shop creator."""
    company_id, err = _today_company()
    if err:
        return err
    return jsonify(acq_actions.creators(company_id))


@app.route("/api/acquisition/creators", methods=["POST"])
def acquisition_creators_import():
    """Add affiliate order files (`files`, .xlsx / .csv). All or nothing. The files are read
    in memory and only their order lines are kept, without the buyer's columns. `currency`
    is used when a file does not name one."""
    company_id, err = _today_company()
    if err:
        return err
    files = [f for f in request.files.getlist("files") if f and f.filename]
    if not files:
        return jsonify({"error": "请选择文件。"}), 400
    try:
        workflow_chassis.screen_uploads([("files", "联盟订单", f) for f in files],
                                        config.MAX_UPLOAD_BYTES_PER_FILE)
        out = acq_imports.import_creator_orders(
            company_id, [(f.filename, f.read()) for f in files], request.form.get("currency"))
    except workflow_chassis.UploadError as e:
        return jsonify({"error": e.message}), e.status
    except acq_costs.ProductError as e:
        return _product_error(e)
    return jsonify({"ok": True, **out})


@app.route("/api/acquisition/creators", methods=["DELETE"])
def acquisition_creators_clear():
    """Forget the stored affiliate orders. Samples and the seller's answers stay."""
    company_id, err = _today_company()
    if err:
        return err
    return jsonify({"ok": True, "deleted": acq_imports.clear_creator_orders(company_id)})


@app.route("/api/acquisition/creators/export")
def acquisition_creators_export():
    """Every creator as an Excel table."""
    company_id, err = _today_company()
    if err:
        return err
    return send_file(
        io.BytesIO(acq_actions.export_creators_xlsx(company_id)), as_attachment=True,
        download_name=f"达人利润榜-{operator_items.business_today().isoformat()}.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@app.route("/api/acquisition/creators/samples", methods=["POST"])
def acquisition_creator_samples():
    """{creator, product, samples, delivered_on?}: how many samples a creator got, and when
    the last one arrived. The order file does not say it."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        acq_creators.save_samples(company_id, _json_dict())
    except acq_costs.ProductError as e:
        return _product_error(e)
    return jsonify({"ok": True})


@app.route("/api/acquisition/outreach")
def acquisition_outreach():
    """邀请与样品跟进: the creators to write to today, the waiting ones and the quota."""
    company_id, err = _today_company()
    if err:
        return err
    return jsonify(acq_outreach.payload(company_id))


@app.route("/api/acquisition/outreach/state")
def acquisition_outreach_state():
    """The creators whose message is still being written."""
    company_id, err = _today_company()
    if err:
        return err
    return jsonify({"writing": acq_outreach.writing(company_id)})


def _outreach(change):
    """Run one change of 邀请与样品跟进 and return the card as it is afterwards."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        done = change(company_id)
    except acq_costs.ProductError as e:
        return _product_error(e)
    return jsonify({**acq_outreach.payload(company_id), "done": done})


@app.route("/api/acquisition/outreach", methods=["POST"])
def acquisition_outreach_add():
    """{creators (one per line), product, commission_pct, sample}: put creators on the list,
    or change the offer of those not contacted yet."""
    return _outreach(lambda company_id: acq_outreach.add(company_id, _json_dict()))


@app.route("/api/acquisition/outreach/facts", methods=["POST"])
def acquisition_outreach_facts():
    """{product, facts, language}: what the messages about a product may say."""
    return _outreach(lambda company_id: acq_outreach.save_facts(company_id, _json_dict()))


@app.route("/api/acquisition/outreach/quota", methods=["POST"])
def acquisition_outreach_quota():
    """{quota}: the seller's own weekly invitation quota on TikTok. Empty forgets it."""
    return _outreach(lambda company_id: acq_outreach.save_quota(
        company_id, _json_dict().get("quota")))


@app.route("/api/acquisition/outreach/<int:creator_id>", methods=["POST", "DELETE"])
def acquisition_outreach_creator(creator_id):
    """POST {to, delivered_on?, samples?}: what happened with a creator on TikTok. DELETE
    takes them off the list with their messages."""
    if request.method == "DELETE":
        return _outreach(lambda company_id: acq_outreach.delete(company_id, creator_id))
    return _outreach(lambda company_id: acq_outreach.move(company_id, creator_id, _json_dict()))


@app.route("/api/acquisition/outreach/<int:creator_id>/draft", methods=["POST"])
@limiter.limit(config.acq_message_rate_limit, key_func=_run_rate_key)
def acquisition_outreach_draft(creator_id):
    """写消息: a model drafts today's message in the background. The page asks /state until
    it is done."""
    config.load_env()
    company_id, err = _today_company()
    if err:
        return err
    return _start_draft(acq_outreach, company_id, creator_id)


@app.route("/api/acquisition/outreach/<int:creator_id>/text", methods=["POST"])
def acquisition_outreach_text(creator_id):
    """{text}: the seller's own version of today's message, checked again."""
    return _outreach(lambda company_id: acq_outreach.edit(company_id, creator_id, _json_dict()))


@app.route("/api/acquisition/outreach/<int:creator_id>/sent", methods=["POST", "DELETE"])
def acquisition_outreach_sent(creator_id):
    """已发送: the seller sent the message on TikTok; the app itself never sends one. DELETE
    takes that back."""
    change = acq_outreach.unsend if request.method == "DELETE" else acq_outreach.sent
    return _outreach(lambda company_id: change(company_id, creator_id))


@app.route("/api/acquisition/actions", methods=["POST"])
def acquisition_decide():
    """{keys, decision: done | declined | later}: what the seller did with suggestions. The
    app itself never changes anything on a platform."""
    company_id, err = _today_company()
    if err:
        return err
    data = _json_dict()
    try:
        saved = acq_actions.decide(company_id, data.get("keys"), data.get("decision"))
    except acq_costs.ProductError as e:
        return _product_error(e)
    return jsonify({"ok": True, "saved": saved})


@app.route("/api/acquisition/actions/<int:action_id>", methods=["DELETE"])
def acquisition_undo(action_id):
    company_id, err = _today_company()
    if err:
        return err
    if not acq_actions.undo(company_id, action_id):
        return jsonify({"error": "这条记录不存在。"}), 404
    return jsonify({"ok": True})


@app.route("/api/acquisition/discover")
def acquisition_discover():
    """发现新品: the 候选清单, each idea with its answer: whether it can make money, the most it
    can lose, what could stop it in the US, whether people still search for it when the stock
    arrives, and whether new sellers get anywhere with it on Amazon."""
    company_id, err = _today_company()
    if err:
        return err
    return jsonify(disc_candidates.payload(company_id))


@app.route("/api/acquisition/discover", methods=["POST"])
@app.route("/api/acquisition/discover/<int:candidate_id>", methods=["POST"])
def acquisition_save_candidate(candidate_id=None):
    """Add an idea to the 候选清单, or change one of the seller's own."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        candidate = disc_candidates.save(company_id, _json_dict(), candidate_id)
    except acq_costs.ProductError as e:
        return _product_error(e)
    if candidate is None:
        return jsonify({"error": "候选清单里没有这个商品，请刷新页面。"}), 404
    return jsonify({"ok": True, "candidate": candidate})


@app.route("/api/acquisition/discover/<int:candidate_id>", methods=["DELETE"])
def acquisition_delete_candidate(candidate_id):
    company_id, err = _today_company()
    if err:
        return err
    if not disc_candidates.delete(company_id, candidate_id):
        return jsonify({"error": "候选清单里没有这个商品，请刷新页面。"}), 404
    return jsonify({"ok": True})


@app.route("/api/acquisition/discover/<int:candidate_id>/trends", methods=["POST"])
def acquisition_candidate_trends(candidate_id):
    """Add Google Trends files (`files`, .csv / .xlsx) for the search words of one idea. All or
    nothing; only the weekly or monthly figures are kept."""
    company_id, err = _today_company()
    if err:
        return err
    files = [f for f in request.files.getlist("files") if f and f.filename]
    if not files:
        return jsonify({"error": "请选择文件。"}), 400
    try:
        workflow_chassis.screen_uploads([("files", "走势文件", f) for f in files],
                                        config.MAX_UPLOAD_BYTES_PER_FILE)
        words = disc_candidates.import_trends(
            company_id, candidate_id, [(f.filename, f.read()) for f in files])
    except workflow_chassis.UploadError as e:
        return jsonify({"error": e.message}), e.status
    except acq_costs.ProductError as e:
        return _product_error(e)
    if words is None:
        return jsonify({"error": "候选清单里没有这个商品，请刷新页面。"}), 404
    return jsonify({"ok": True, "words": words})


def _change_candidate(change, candidate_id, *value):
    """Make one change to an idea and answer with the idea as it is now."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        candidate = change(company_id, candidate_id, *value)
    except acq_costs.ProductError as e:
        return _product_error(e)
    if candidate is None:
        return jsonify({"error": "候选清单里没有这个商品，请刷新页面。"}), 404
    return jsonify({"ok": True, "candidate": candidate})


@app.route("/api/acquisition/discover/<int:candidate_id>/rules", methods=["POST"])
def acquisition_candidate_rules(candidate_id):
    """{answers: {question: answer}}: what the seller knows about certificates, brands and
    patents."""
    return _change_candidate(disc_candidates.answer_rules, candidate_id,
                             _json_dict().get("answers"))


@app.route("/api/acquisition/discover/<int:candidate_id>/recalls", methods=["POST"])
@limiter.limit(config.run_rate_limit, key_func=_run_rate_key)
def acquisition_candidate_recalls(candidate_id):
    """{word}: ask the US safety agency for past recalls of such products. Only the word is
    sent."""
    return _change_candidate(disc_candidates.search_recalls, candidate_id,
                             _json_dict().get("word"))


@app.route("/api/acquisition/discover/<int:candidate_id>/market", methods=["POST", "DELETE"])
def acquisition_candidate_market(candidate_id):
    """Amazon 市场检查: add the two files of one niche (`files`, .csv / .xlsx), all or nothing;
    DELETE forgets the files and the launch numbers of the idea."""
    if request.method == "DELETE":
        return _change_candidate(disc_candidates.clear_market, candidate_id)
    _company, err = _today_company()
    if err:
        return err
    files = [f for f in request.files.getlist("files") if f and f.filename]
    if not files:
        return jsonify({"error": "请选择文件。"}), 400
    try:
        workflow_chassis.screen_uploads([("files", "Amazon 市场文件", f) for f in files],
                                        config.MAX_UPLOAD_BYTES_PER_FILE)
    except workflow_chassis.UploadError as e:
        return jsonify({"error": e.message}), e.status
    return _change_candidate(disc_candidates.import_market, candidate_id,
                             [(f.filename, f.read()) for f in files])


@app.route("/api/acquisition/discover/<int:candidate_id>/launches", methods=["POST"])
def acquisition_candidate_launches(candidate_id):
    """{launched, succeeded}: two numbers Amazon shows only on screen. Empty ones forget them."""
    return _change_candidate(disc_candidates.save_launches, candidate_id, _json_dict())


@app.route("/api/acquisition/discover/<int:candidate_id>/test", methods=["POST", "DELETE"])
def acquisition_candidate_test(candidate_id):
    """试卖 {product_id, start}: the ASIN and the day its ads start; DELETE ends the test. The
    result comes from the ad reports of /api/acquisition/ads."""
    if request.method == "DELETE":
        return _change_candidate(disc_candidates.clear_test, candidate_id)
    return _change_candidate(disc_candidates.start_test, candidate_id, _json_dict())


@app.route("/api/acquisition/discover/<int:candidate_id>/costs", methods=["POST"])
def acquisition_candidate_costs(candidate_id):
    """交接: copy the product and its costs into 产品成本表."""
    return _change_candidate(disc_candidates.hand_over, candidate_id)


def _ideas(change=None):
    """找点子: make one change, then answer with everything the page shows. A model's error can
    quote a key."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        done = change(company_id) if change else None
        page = disc_ideas.payload(company_id)
    except workflow_chassis.UploadError as e:
        return jsonify({"error": e.message}), e.status
    except acq_costs.ProductError as e:
        return _product_error(e)
    for one in page["lists"]:
        one["error"] = one["error"] and _public_run_error(one["error"])
    return jsonify({**page, "done": done})


def _screened(label):
    """The uploaded `files` as [(name, bytes)], read in memory."""
    files = [f for f in request.files.getlist("files") if f and f.filename]
    workflow_chassis.screen_uploads([("files", label, f) for f in files],
                                    config.MAX_UPLOAD_BYTES_PER_FILE)
    return [(f.filename, f.read()) for f in files]


@app.route("/api/acquisition/discover/ideas")
def acquisition_ideas():
    """找点子: the lists of rising searches, sorted and judged."""
    return _ideas()


@app.route("/api/acquisition/discover/ideas", methods=["POST"])
def acquisition_ideas_save():
    """Keep the list of one `category`: a Google Trends file as `files`, or pasted `text`.
    Nothing is sorted yet."""
    def save(company_id):
        files = _screened("搜索列表")
        if len(files) > 1:
            raise acq_costs.ProductError("一个类目请只上传一份列表。")
        return disc_ideas.save_list(company_id, request.form.get("category"),
                                    files[0] if files else None, request.form.get("text", ""))
    return _ideas(save)


@app.route("/api/acquisition/discover/ideas/settings", methods=["POST"])
def acquisition_ideas_settings():
    """{lead_weeks, branded}: what every idea is judged with."""
    return _ideas(lambda company_id: disc_ideas.save_settings(company_id, _json_dict()))


@app.route("/api/acquisition/discover/ideas/<int:list_id>", methods=["DELETE"])
def acquisition_ideas_delete(list_id):
    return _ideas(lambda company_id: disc_ideas.delete(company_id, list_id))


@app.route("/api/acquisition/discover/ideas/state")
def acquisition_ideas_state():
    """Whether one `list` is still being sorted."""
    company_id, err = _today_company()
    if err:
        return err
    try:
        return jsonify({"state": disc_ideas.state(
            company_id, request.args.get("list", type=int))})
    except acq_costs.ProductError as e:
        return _product_error(e)


@app.route("/api/acquisition/discover/ideas/<int:list_id>/sort", methods=["POST"])
@limiter.limit(config.run_rate_limit, key_func=_run_rate_key)
def acquisition_ideas_sort(list_id):
    """分类: one model call sorts the words, in the background. The page asks /state."""
    config.load_env()
    company_id, err = _today_company()
    if err:
        return err
    return _start_draft(disc_ideas, company_id, list_id)


@app.route("/api/acquisition/discover/ideas/<int:list_id>/trends", methods=["POST"])
def acquisition_ideas_trends(list_id):
    """Add five-year Google Trends files (`files`) for the products of one list."""
    def save(company_id):
        files = _screened("走势文件")
        if not files:
            raise acq_costs.ProductError("请选择文件。")
        return disc_ideas.import_trends(company_id, list_id, files)
    return _ideas(save)


@app.route("/api/acquisition/discover/ideas/<int:list_id>/word", methods=["POST"])
def acquisition_ideas_word(list_id):
    """{word, kind} corrects the sorting; {word, do} is "add" (to the 候选清单), "hide" or
    "show"."""
    data = _json_dict()
    word, what = acq_costs.as_text(data.get("word")), data.get("do")

    def change(company_id):
        if what == "add":
            disc_ideas.add(company_id, list_id, word)
        elif what == "hide":
            disc_ideas.hide(company_id, list_id, word)
        elif what == "show":
            disc_ideas.show(company_id, word)
        else:
            disc_ideas.fix(company_id, list_id, word, data.get("kind"))
        return word
    return _ideas(change)


@app.route("/api/crossborder/<kind>/schedule", methods=["POST"])
@limiter.limit(config.run_rate_limit, key_func=_run_rate_key)
def crossborder_schedule(kind):
    """Create a 定时任务 that auto-runs this 跨境财务 engine on the uploaded role files and
    delivers the read-only report on cadence. The files are
    persisted (encrypted) and pinned to the job (fixed_file_paths = [{role,path}])."""
    config.load_env()
    if not _cb_kind_or_404(kind):
        return jsonify({"error": "未知的核验类型。"}), 404
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "公司大脑暂不可用。"}), 503

    cfg = crossborder_orchestrator.REGISTRY[kind]
    name_cn = (request.form.get("name") or cfg["label"]).strip() or cfg["label"]
    cron_expr = (request.form.get("cron") or "").strip()
    if not _valid_cron(cron_expr):
        return jsonify({"error": "频率无效（cron 表达式无法解析）。"}), 400
    channels = _clean_channels((request.form.get("channels") or "").split(","))
    if not channels:
        return jsonify({"error": "请至少选择一个送达渠道。"}), 400
    if refused := _schedules_full(company_id):
        return refused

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
    sched_dir = os.path.join(UPLOAD_DIR, "cbsched", str(company_id), uuid.uuid4().hex[:16])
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


# ---------------------------------------------------------------------------
# ONBOARDING WIZARD (Phase 10) — first login → first finished report in 5 steps.
#
# Every step has its own endpoint; completing/skipping a step writes ONE
# onboarding_events row (the funnel + the wizard's resumable state both derive
# from that log). Step 4 reuses the EXACT interactive run pipeline (cost
# recorded, live feed via /api/status); step 5 creates the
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
    _run_team(memory, company_id, run_id, industry_key)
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
    through the SAME pipeline as any interactive run. Returns {job_id};
    the wizard polls /api/status/<job_id> for the live agent feed."""
    config.load_env()
    customer, company_id = _onboarding_ctx()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "公司档案暂不可用。"}), 503
    refused = _needs_key(company_id)
    if refused:
        return refused

    latest = metrics_store.latest_upload_dir(company_id)
    files = metrics_store.list_files(latest) if latest else []
    if not files:
        return jsonify({"error": "还没有数据：请先上传文件或选择「用示例数据体验」。"}), 400

    job_id = "onboard-" + uuid.uuid4().hex[:10]
    memory = SharedMemory(job_id, owner_account_id=customer["id"], store_dir=MEMORY_DIR, goal=ONBOARDING_FIRST_GOAL,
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
    Monday-08:00 weekly job with the chosen delivery channels."""
    customer, company_id = _onboarding_ctx()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if not company_id:
        return jsonify({"error": "公司档案暂不可用。"}), 503
    data = request.get_json(silent=True) or {}
    channels = _clean_channels(data.get("channels")) or ["email"]

    # Idempotent: a second click updates the existing wizard job, never
    # duplicates. Matched by NAME ONLY — matching on cron too meant a legacy
    # row (pre Monday-cron fix, "0 8 * * 1") slipped past the dedupe and one
    # wizard click created a SECOND weekly job (double weekly delivery). The
    # update also re-points the cron, so any legacy Tuesday row is healed here
    # as well as by migration 0005.
    existing = [j for j in metrics_store.list_scheduled_jobs(company_id)
                if j["name_cn"] == ONBOARDING_WEEKLY_JOB_NAME]
    if refused := _schedules_full(company_id, but=existing[0]["id"] if existing else None):
        return refused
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
# HELP CENTER & CHANGELOG (Phase 10)
# ---------------------------------------------------------------------------
def _feedback_link():
    """问题反馈 at the end of the help pages: for a seller the messages to the owner of the site,
    for the owner the project, for a visitor what the owner has set up."""
    customer = _current_customer()
    if customer and not _is_owner(customer):
        return '<a href="/settings#messages">问题反馈</a>'
    url = config.issues_url() if customer else _visitors_help()["url"]
    if url:
        return '<a href="%s" target="_blank" rel="noopener">问题反馈</a>' % _h(url)
    contact = _visitors_help()["contact"]
    return "<span>问题反馈：%s</span>" % _h(contact) if contact else ""


def _public_page(title, body_html, active=None, extra_nav="", status=200, lang="zh-CN"):
    """A standalone server-rendered page (help docs, changelog, an unknown address) in the look
    of the app (ui.css, style.css .doc): one column of text, the line under its title and the
    planet below it (js/planet.js), with the shared top nav."""
    nav_links = "".join(
        '<a href="/help/%s"%s>%s</a>'
        % (d["slug"], ' class="active" aria-current="page"' if d["slug"] == active else "",
           _h(d["title"]))
        for d in helpdocs.list_help_docs())
    nav = ('<header class="doc-top"><a class="brand" href="/">' + _BRAND_MARK
           + '<b class="brand-name">' + _h(config.product_name()) + "</b></a>"
           '<a class="quiet s" href="/">返回控制台</a></header>'
           '<nav class="doc-nav" aria-label="帮助">' + nav_links
           + '<a href="/changelog"%s>更新日志</a>'
             % (' class="active" aria-current="page"' if active == "changelog" else "")
           + extra_nav
           + _feedback_link() + "</nav>")
    # The line lies under the title, on the lower edge of an empty band.
    body = body_html.replace("</h1>", '</h1><div class="stage flat" data-stage></div>', 1)
    return Response(
        f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="theme-color" content="#04060d">'
        "<title>" + _h(title) + " · " + _h(config.product_name()) + "</title>"
        '<link rel="icon" type="image/svg+xml" href="/assets/favicon.svg">'
        '<link rel="stylesheet" href="/fonts.css"><link rel="stylesheet" href="/ui.css">'
        '<link rel="stylesheet" href="/style.css"></head><body class="doc">'
        '<canvas id="globe" aria-hidden="true"></canvas><div id="labels" hidden></div>'
        + nav + '<main id="view"><article class="prose cover%s" data-camera="soon">' % (" short" if status != 200 else "")
        + body + '</article></main><script type="module" src="/js/planet.js"></script></body></html>',
        status=status, mimetype="text/html; charset=utf-8")


# The mark of the app: a curve and the line that touches it (as in frontend/index.html).
_BRAND_MARK = (
    '<span class="brand-mark" aria-hidden="true"><svg class="mark" viewBox="0 0 40 40">'
    '<path d="M5.6 39A29 29 0 0 1 38 9.3"/><line x1="2.6" y1="19" x2="35.5" y2="3.7"/></svg></span>')


@app.errorhandler(404)
def _unknown_page(e):
    """An address nobody serves, opened as a page. Files and the API keep their plain answer."""
    if request.method != "GET" or request.path.startswith("/api/") or "." in request.path:
        return e
    return _public_page("没有这个页面", "<h1>没有这个页面</h1><p>地址可能写错了，或者页面已经搬走。</p>"
                        '<p><a class="run-btn" href="/">回到首页</a></p>', status=404)


@app.route("/help")
def help_index():
    """The help center's landing page → the 快速上手 doc."""
    return redirect("/help/quickstart")


@app.route("/help/<slug>")
def help_doc(slug):
    """One markdown help doc, rendered server-side. Unknown slug → 404."""
    md = helpdocs.load_help_doc(slug)
    if md is None:
        return _public_page("没有这篇帮助文档", "<h1>没有这篇帮助文档</h1><p>请从上面选一篇。</p>",
                            status=404)
    title = helpdocs.help_doc_title(slug) or "帮助"
    return _public_page(title, helpdocs.render_markdown(md), active=slug)


@app.route("/help/terms")
def terms_page():
    """使用条款, for everybody: a visitor reads them before signing up."""
    note = "" if terms.in_force() else (
        "> **这份条款还没有生效，现在不用同意。** 方括号里的内容要由站点所有者填写。\n\n"
        if config.terms_of_use() else "> 这个站点不要求同意使用条款，下面的文字仅供参考。\n\n")
    head, _, text = terms.text(terms.CHINESE).partition("\n")          # the note stands under the title
    return _public_page("使用条款", helpdocs.render_markdown(f"{head}\n\n{note}{text}"))


@app.route("/help/terms/en")
def terms_page_english():
    """The same in English, for the owner of the site and a lawyer."""
    return _public_page("Terms of use", helpdocs.render_markdown(terms.text(terms.ENGLISH)), lang="en")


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


# ---- Onboarding import (导入历史数据) -------------------------------------
class _ImportUploadRejected(ValueError):
    """A friendly, customer-facing refusal raised by _parse_import_files."""


_IMPORT_JOB_ID = re.compile(r"^[0-9a-f]{12}$")
_IMPORT_JOB_LOCK = threading.Lock()
_IMPORT_JOB_RETENTION_SECONDS = 7 * 24 * 3600


def _import_job_path(job_id):
    """The on-disk recovery record for one import job, or None for an unsafe id."""
    if not isinstance(job_id, str) or not _IMPORT_JOB_ID.match(job_id):
        return None
    return os.path.join(UPLOAD_DIR, "import_jobs", job_id + ".json")


def _import_job_lock(job_id, wait=0.0):
    """Held by the process that works on an import, for as long as it does. None: another one has
    it."""
    return file_lock.take(_import_job_path(job_id)[:-len(".json")] + ".lock", wait)


def _public_import_job(job):
    """Progress payload: never expose ownership ids or the retained input text."""
    out = {k: v for k, v in job.items() if not k.startswith("_")
           and k not in ("company_id", "customer_id")}
    out["can_retry"] = bool(job.get("_inputs")) and out.get("status") in ("error",
                                                                            "interrupted")
    return out


def _prune_import_jobs(directory):
    cutoff = time.time() - _IMPORT_JOB_RETENTION_SECONDS
    try:
        for name in os.listdir(directory):
            if not name.endswith((".json", ".lock")):
                continue
            path = os.path.join(directory, name)
            try:
                if os.path.getmtime(path) < cutoff:
                    os.remove(path)
            except OSError:
                continue
    except OSError:
        pass


def _persist_import_job(job):
    """Write a recovery record so a server restart does not erase import progress.

    The parsed input text is retained (encrypted through the normal upload
    crypto path) so a failed file can be retried after a restart without the
    operator re-uploading the whole batch. Persistence is best-effort: failure
    never fails the import itself."""
    path = _import_job_path(job.get("job_id"))
    if not path or not job.get("company_id"):
        return
    try:
        directory = os.path.dirname(path)
        os.makedirs(directory, mode=0o700, exist_ok=True)
        record = {k: v for k, v in job.items() if not k.startswith("_")}
        record["_onboarding"] = bool(job.get("_onboarding"))
        record["_inputs"] = [[name, crypto.encrypt_string(text)]
                             for name, text in (job.get("_inputs") or [])]
        payload = json.dumps(record, ensure_ascii=False).encode("utf-8")
        with _IMPORT_JOB_LOCK:
            temp = path + ".tmp"
            with open(temp, "wb") as fh:
                os.chmod(temp, 0o600)
                fh.write(payload)
            os.replace(temp, path)
            _prune_import_jobs(directory)
    except (OSError, TypeError, ValueError):
        pass


def _load_import_job(job_id, held=False):
    """Load a persisted job. A job left running by a dead server is reported as
    interrupted; its working file becomes retryable. One that another process works on is
    reported as it is. `held`: the caller has the lock of the job. Returns None when the
    record is absent or unreadable."""
    path = _import_job_path(job_id)
    if not path or not os.path.isfile(path):
        return None
    # The lock comes first: an import that ends in between is then read as finished.
    lock = None if held else _import_job_lock(job_id)
    try:
        return _read_import_job(path, at_work=not held and lock is None)
    finally:
        if lock:
            lock.close()


def _read_import_job(path, at_work):
    try:
        with open(path, "rb") as fh:
            record = json.loads(fh.read().decode("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    files = record.get("files")
    if not isinstance(files, list):
        return None
    for item in files:
        if isinstance(item, dict) and item.get("status") == "working" and not at_work:
            item["status"] = "error"
            item["error"] = item.get("error") or "处理中断了，这个文件没有读完，请重新导入。"
    record["done"] = sum(1 for item in files
                         if isinstance(item, dict)
                         and item.get("status") in ("done", "error"))
    if record.get("status") in ("running", "waiting") and not at_work:
        record["status"] = "interrupted"
    record["_onboarding"] = bool(record.get("_onboarding"))
    inputs = []
    for pair in record.pop("_inputs", None) or []:
        if not isinstance(pair, list) or len(pair) != 2:
            inputs = None
            break
        text = crypto.decrypt_string_strict(pair[1])
        if text is None:
            inputs = None
            break
        inputs.append((pair[0], text))
    record["_inputs"] = inputs
    return record


def _import_job(job_id, company_id, held=False):
    """The account's import as it stands now, or None. While it runs in this process, and once it
    is done, that is what memory says; else its record, because another process may have gone on
    with it."""
    job = IMPORT_JOBS.get(job_id)
    if job is None or job.get("status") not in ("running", "waiting", "done"):
        job = _load_import_job(job_id, held) or job
    return job if job and job.get("company_id") == company_id else None


def _start_import(job, held, customer_id, files, **how):
    """Work on an import in the background, with the lock of the job until it is over."""
    IMPORT_JOBS[job["job_id"]] = job
    _persist_import_job(job)

    def work():
        with held:
            _run_import_job(job, customer_id, job["company_id"], files, **how)
    threading.Thread(target=work, daemon=True).start()


def _delete_import_job(job):
    path = _import_job_path(job.get("job_id"))
    if not path:
        return
    try:
        with _IMPORT_JOB_LOCK:
            os.remove(path)
    except OSError:
        pass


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
    duration."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    refused = _needs_key(company_id)
    if refused:
        return refused
    try:
        parsed = _parse_import_files(request.files.getlist("files"))
    except _ImportUploadRejected as e:
        return jsonify({"error": str(e)}), 400
    if not parsed:
        return jsonify({"error": "请上传至少一个文件。"}), 400
    total, items = 0.0, []
    with model_keys.account(company_id), providers.small_job():
        members = (fusion_runtime.workflow_models()
                   if workflow_enabled("import") and providers.server_pays()
                   else [providers.payable(config.extraction_model())])
    if not members:
        return jsonify({"error": "历史导入没有可用模型，请先检查 Fusion 配置。"}), 503
    judge = config.fuser_fallback_model()
    if judge not in members:
        judge = members[0]
    for name, text in parsed:
        in_tok = max(1, len(text) // 4)
        c = sum(config.cost_cny(model, in_tok, IMPORT_EST_OUTPUT_TOKENS) for model in members)
        if len(members) > 1:
            judge_input = in_tok + len(members) * IMPORT_EST_OUTPUT_TOKENS
            c += config.cost_cny(judge, judge_input, IMPORT_EST_OUTPUT_TOKENS)
        total += c
        items.append({"name": name, "chars": len(text), "cost": round(c, 4)})
    out = {"file_count": len(parsed),
           "estimated_seconds": IMPORT_EST_SECONDS_PER_FILE * len(parsed) * (2 if len(members) > 1 else 1),
           "estimated_cost": round(total, 4), "files": items}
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
    refused = _needs_key(company_id)
    if refused:
        return refused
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
        "customer_id": customer["id"],  # needed to record the wizard step after a retry
        "status": "running",          # running | done
        "total": len(parsed),
        "done": 0,
        "cost": 0.0,
        "files": [{"name": name, "status": "pending", "metrics": 0}
                  for name, _ in parsed],
        "_inputs": parsed,           # retained (encrypted on disk) for file-level retry
        "_onboarding": onboarding_step,
    }
    _start_import(job, _import_job_lock(job_id), customer["id"], parsed,
                  onboarding_step=onboarding_step)
    return jsonify({"job_id": job_id})


@app.route("/api/company-brain/import/<job_id>")
def brain_import_status(job_id):
    """Progress poll. Login + ownership gated (jobs are per-company).
    Any web process may be asked. After a server restart the persisted record is
    returned as "interrupted" so the operator sees what completed and can retry
    the rest."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    job = _import_job(job_id, company_id)
    if job is None:
        # Same 404 for "never existed" and "not yours" — no existence oracle.
        return jsonify({"error": "未知的导入任务。"}), 404
    return jsonify(_public_import_job(job))


@app.route("/api/company-brain/import/<job_id>/retry", methods=["POST"])
@limiter.limit(config.upload_rate_limit, key_func=_run_rate_key)
def brain_import_retry(job_id):
    """Re-run only the files that did not finish, without replaying the ones
    that already stored metrics (which would duplicate rows in the brain).

    A human triggers this explicitly — no model work or spending is resumed
    automatically. Works within the same process and after a restart when the
    persisted inputs are still decryptable."""
    customer, company_id = _brain_company()
    if not customer:
        return jsonify({"error": "请先登录。"}), 401
    if _import_job(job_id, company_id) is None:
        return jsonify({"error": "未知的导入任务。"}), 404
    held = _import_job_lock(job_id, wait=2)
    if held is None:
        return jsonify({"error": "导入仍在进行中，请稍候。"}), 409
    try:
        job = _import_job(job_id, company_id, held=True)
        if job is None:
            return jsonify({"error": "未知的导入任务。"}), 404
        if job.get("status") in ("running", "waiting"):
            return jsonify({"error": "导入仍在进行中，请稍候。"}), 409
        files = job.get("files") or []
        indices = [i for i, item in enumerate(files) if item.get("status") != "done"]
        if not indices:
            return jsonify({"error": "没有需要重试的文件。"}), 409
        refused = _needs_key(company_id)
        if refused:
            return refused
        inputs = job.get("_inputs")
        if inputs is None or len(inputs) != len(files):
            return jsonify({"error": "导入输入已不可用（可能已过期或加密密钥变更），"
                                    "请重新上传未完成的文件。"}), 409
        for i in indices:
            files[i]["status"] = "pending"
            files[i].pop("error", None)
        job["status"] = "running"
        _start_import(job, held, job.get("customer_id") or customer["id"], inputs,
                      only_indices=indices, onboarding_step=bool(job.get("_onboarding")))
        held = None                         # the import gives it back
        return jsonify({"job_id": job_id, "retrying": len(indices)})
    finally:
        if held:
            held.close()


def _run_import_job(job, customer_id, company_id, files, **how):
    """_import_files when it is its turn (work_queue.py), paid for by the account."""
    def waits(text):
        job.update(status="waiting", waits=text)
        _persist_import_job(job)
    try:
        with work_queue.turn(company_id, "import", job=job.get("job_id", ""), waits=waits,
                             alive=lambda: _persist_import_job(job)):
            job.pop("waits", None)
            with model_keys.account(company_id):
                _import_files(job, customer_id, company_id, files, **how)
    except work_queue.Stopped as e:
        for item in job["files"]:
            if item.get("status") == "pending":
                item.update(status="error", error=str(e))
        job.pop("waits", None)
        job["status"] = "error"
        _persist_import_job(job)


def _import_files(job, customer_id, company_id, files, llm=None,
                  onboarding_step=False, only_indices=None):
    """Extract metrics from each historical file into the company brain.
    Each call's ¥ cost is tallied
    on the job and recorded on its run row. `llm` is an injection seam for tests;
    production builds the real router.

    `only_indices` re-processes a subset (the files still not done after a
    failure or restart) without replaying files whose metrics are already in
    the brain, so a recovery never duplicates rows.

    `onboarding_step` marks a wizard-context import (step ④ 导入历史数据,
    Phase 8): when the job actually finishes SUCCEEDED, the step-4 funnel event
    is recorded — succeeded-only, like the generate step, for funnel honesty
    (the skip path is the wizard's existing /api/onboarding/skip)."""
    onboarding_step = bool(onboarding_step or job.get("_onboarding"))
    job["status"] = "running"
    cost_before = float(job.get("cost") or 0.0)

    def tally(model, input_tokens, output_tokens):
        try:
            job["cost"] += config.cost_cny(model, input_tokens, output_tokens)
        except Exception:
            pass
        usage.model_call(run_id, model, input_tokens, output_tokens)

    try:
        # kind="import": back-fills never appear in 历史报告 (Phase 6 B1).
        run_id = metrics_store.create_run(company_id, "历史数据导入 (historical import)",
                                          kind=RUN_KIND_IMPORT)
    except Exception:
        run_id = None

    job["run_id"] = run_id
    _persist_import_job(job)
    try:
        router = (llm or workflow_chassis.run_models(
            "import", company_id, run_id, memory=None, cost_listener=tally,
            legacy_factory=ModelRouter) or ModelRouter(cost_listener=tally))
    except Exception:
        job["status"] = "error"
        if run_id:
            metrics_store.finish_run(run_id, RUN_FAILED)
        _persist_import_job(job)
        return
    if getattr(router, "fusion_enabled", False):
        job["fusion"] = {"workflow": "import", "steps": []}
    final_status = RUN_SUCCEEDED
    indices = list(range(len(files))) if only_indices is None else list(only_indices)
    for i in indices:
        if i < 0 or i >= len(files):
            continue
        name, text = files[i]
        fj = job["files"][i] if i < len(job["files"]) else None
        if fj:
            fj["status"] = "working"
            fj.pop("error", None)
            _persist_import_job(job)
        try:
            n = metrics_store.extract_metrics_to_db(text, company_id, run_id, llm=router,
                                                    require_result=bool(getattr(router, "fusion_enabled", False)))
            if fj:
                fj["status"] = "done"
                fj["metrics"] = n
        except Exception as e:
            final_status = RUN_FAILED
            if fj:
                fj["status"] = "error"
                fj["error"] = str(e)
        if "fusion" in job:
            job["fusion"]["steps"] = [
                {"step": event["step"], "outcome": event["outcome"]} for event in router.trace]
        job["done"] = sum(1 for item in job["files"]
                          if item.get("status") in ("done", "error"))
        _persist_import_job(job)

    try:
        if run_id:
            metrics_store.finish_run(run_id, final_status,
                                     total_cost_yuan=round(max(0.0, job["cost"] - cost_before), 4))
    except Exception:
        pass

    if onboarding_step and final_status == RUN_SUCCEEDED:
        try:
            metrics_store.record_onboarding_event(customer_id, 4,
                                                  ONBOARDING_COMPLETED)
        except Exception:
            pass

    all_done = all(item.get("status") == "done" for item in job.get("files") or [])
    if job["status"] == "running":
        job["status"] = "done" if final_status == RUN_SUCCEEDED and all_done else "error"
    # Once all is done there is nothing to recover: the record stays, so that every web process can
    # say so, but without the parsed inputs.
    _persist_import_job({**job, "_inputs": []} if job["status"] == "done" else job)


# ---------------------------------------------------------------------------
# Customer Fusion chat — sign-in-required, multi-turn, per-conversation memory.
# ---------------------------------------------------------------------------
# Fusion — the signed-in, multi-turn chatbot. Each conversation persists (encrypted at
# rest) and every call runs on the model keys configured in .env. Turns are bounded by a
# per-account rate limit and the council size; model NAMES are shown by design (the
# picker + the per-model voices), but ¥ cost and token counts are never returned.
@app.route("/api/fusion/models", methods=["GET"])
def fusion_models():
    """The Fusion picker's model list — names only, NO ¥ pricing. Text models only (the
    only kind that can be fused), without those their provider no longer lists, plus the
    per-turn council cap. Sign-in required: the `available` flags reveal which provider
    keys this server has."""
    if not _current_customer():
        return jsonify({"error": "请先登录后再使用 Fusion。", "login_required": True}), 401
    config.load_env()  # pick up any provider keys added since startup
    out = [{"id": m["id"], "label": m["label"], "provider": m["provider"],
            "provider_label": config.PROVIDERS.get(m["provider"], {}).get("label", m["provider"]),
            "tier": m.get("tier", ""),
            # Whether this model can actually run now (its provider key is set). Lets
            # the picker default to working models + mark the rest.
            "available": providers.model_available(m["id"]),
            # Whether the model accepts image input — the picker badges these so a user with
            # an attached image knows which models can read it.
            "vision": config.model_has_vision(m["id"]),
            # Whether the "live web search" toggle reaches a real search for this model.
            "search": config.model_supports_web_search(m["id"])}
           for m in config.MODEL_CHOICES
           if m.get("kind", "text") == "text" and m.get("listed", True)]
    return jsonify({"models": out, "model_cap": config.fusion_model_cap()})


def _clamp_messages_chars(messages, max_chars):
    """Drop oldest turns until total content is under max_chars (input-cost bound for
    long chats). Always keeps the final (latest user) turn."""
    total = sum(len(m["content"]) for m in messages)
    i = 0
    while total > max_chars and i < len(messages) - 1:
        total -= len(messages[i]["content"])
        i += 1
    return messages[i:]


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


def _fusion_pick_models(models):
    """Resolve a requested model list into this turn's council: text models only,
    de-duplicated, ONLY those whose provider key is configured, capped at
    config.fusion_model_cap(). Returns (picked, error_response) — error_response is a
    ready 400 when nothing usable was asked for."""
    requested, seen = [], set()
    for mid in (models or []):
        if not isinstance(mid, str) or mid in seen:
            continue
        if config.get_model(mid) and config.is_text_model(mid):
            seen.add(mid)
            requested.append(mid)
    if not requested:
        return [], (jsonify({"error": "Pick at least one text model."}), 400)
    picked = [m for m in requested if providers.model_available(m)]
    if not picked:
        keys = sorted({config.PROVIDERS.get(config.provider_for(m), {}).get("env_key")
                       for m in requested} - {None, ""})
        return [], (jsonify({
            "error": "所选模型还没有配置 API 密钥。请在服务器的 .env 中设置 "
                     + "、".join(keys) + " 后重试。",
            "code": "no_models_configured", "env_keys": keys}), 400)
    return picked[:config.fusion_model_cap()], None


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


@app.route("/api/fusion/chat", methods=["POST"])
@limiter.limit(config.fusion_account_rate_limit, key_func=_fusion_account_key)
def fusion_chat():
    """Fusion chat — sign-in required. The multi-turn flow with per-conversation memory
    (persisted + encrypted). Model NAMES are returned, ¥ never is."""
    config.load_env()  # pick up any provider keys added since startup
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再使用 Fusion。", "login_required": True}), 401
    return _fusion_chat_member(customer)


def _fusion_chat_member(customer):
    """The signed-in flow: load prior turns from the (encrypted) conversation, append the
    new user turn, fan out + fuse, persist both turns with the turn's ¥ cost. Body:
    {"conversation_id"?, "text", "models", "fuser"}."""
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

    # An explicit workflow command is resolved before creating a chat or calling a model.
    # Clients collect the declared inputs and submit to the existing, owner-checked route.
    if text.split(maxsplit=1)[0].lower() == "/workflow":
        definition = commerce_workflows.catalogue()
        command = text.split(maxsplit=1)
        if len(command) == 1:
            return jsonify(definition)
        requested = command[1].strip().lower()
        for task in definition["workflows"]:
            if task["id"] == requested:
                return jsonify({"status": "inputs_required", "workflow": task})
        for task in definition["planned"]:
            if task["id"] == requested:
                return jsonify({"status": "planned", "workflow": task}), 409
        return jsonify({"error": "工作流不存在。", "code": "unknown_workflow"}), 404

    models = data.get("models")
    if not isinstance(models, list) or not models:
        return jsonify({"error": "Pick at least one model."}), 400

    # Resolve + validate the council BEFORE touching a conversation, so a bad request never
    # leaves an orphan empty conversation behind in the rail.
    picked, err = _fusion_pick_models(models)
    if err:
        return err
    fuser = (data.get("fuser") or "auto").strip()
    # Live web search: models that support it (Claude / Qwen) search; the rest answer
    # normally.
    web_search = bool(data.get("web_search"))
    from agent_team import fusion_tools, workflow_fusion
    agent_mode = bool(data.get("agent"))

    # Resolve / create the conversation (account-owned; 404 on a foreign/missing id).
    conversation_id = data.get("conversation_id")
    council_tools = agent_mode and workflow_fusion.workflow_enabled("fusion_agent")
    turn_key = data.get("request_id") or request.headers.get("Idempotency-Key")
    if council_tools and turn_key is not None:
        if not isinstance(turn_key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", turn_key):
            return jsonify({"error": "无效的请求标识。"}), 400
        if conversation_id:
            _, err = _fusion_owned_convo_or_404(conversation_id, customer)
            if err:
                return err
        try:
            conversation_id, claimed = fusion_tools.claim_chat_request(
                customer["id"], turn_key, conversation_id,
                [conversation_id, text, picked, fuser, data.get("attachment_ids"), web_search])
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 409
        if not claimed:
            _, err = _fusion_owned_convo_or_404(conversation_id, customer)
            return err or (jsonify({"error": "请求已接收，请查看原对话中的进度和文件。",
                                    "code": "agent_request_exists", "conversation_id": conversation_id}), 409)
    if conversation_id:
        convo, err = _fusion_owned_convo_or_404(conversation_id, customer)
        if err:
            return err
        persona = convo.get("system_prompt")   # per-conversation persona (R6), if set
        prior = metrics_store.get_fusion_messages(conversation_id)
    else:
        conversation_id = metrics_store.create_fusion_conversation(customer["id"])
        prior, persona = [], None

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
                                 "视觉的模型（如 Qwen4 Max）。"}), 400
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
    if persona:
        messages = [{"role": "system", "content": persona}] + messages

    # Persist the user turn FIRST so the question is always recorded (even if the fan-out
    # then fails) — never a half-saved conversation. The plain question is stored; the
    # attachment text lives in fusion_attachments, linked to this turn by message_index.
    turn = metrics_store.append_fusion_message(conversation_id, "user", text, return_index=True)
    if turn is None:
        return jsonify({"error": "对话不存在。"}), 404
    user_message_id, user_index = turn
    if atts:
        metrics_store.link_fusion_attachments(conversation_id, customer["id"],
                                              [a["id"] for a in atts], user_index)

    collected_files = []
    if council_tools:
        out_dir = os.path.join(fusion_attachments.generated_files_dir(customer["id"], conversation_id),
                               str(user_message_id))
        build = fusion_attachments.make_tool_executor(customer["id"], conversation_id, out_dir, collected_files)

        def execute_owned(name, args):
            _, err = _fusion_owned_convo_or_404(conversation_id, customer)
            if err:
                raise providers.LLMError("对话已关闭，无法写入文件。")
            return build(name, args)

        answers, fused, usage = fusion_tools.chat_tools(
            messages=messages, models=picked,
            fuser=config.fuser_fallback_model() if fuser == "auto" else fuser,
            vision_final=vision_final, specs=deliverables.specs_for(fusion_attachments.AGENT_TOOL_NAMES),
            executor=execute_owned, scope=(customer["id"], conversation_id, "fusion_agent", user_message_id),
            web_search=web_search)
    elif agent_mode:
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
        def evidence_for(model):
            if vision_final and config.model_has_vision(model):
                return messages[:-1] + [vision_final]
            return messages

        # Chat retains its operator-configured default judge. The original persona,
        # attachment evidence and conversation history accompany the candidate answers.
        judge = config.fuser_fallback_model() if fuser == "auto" else fuser
        council = fusion_runtime.run_council(
            messages, picked, fuser=judge, max_tokens=1024, judge_max_tokens=1600,
            web_search=web_search, messages_for_model=evidence_for)
        answers, fused = council.answers, council.chat_answer()

    # Include received usage even for a syntactically invalid or truncated response.
    if not agent_mode:
        usage = council.usage
    elif not council_tools:
        usage = [a for a in answers if "input_tokens" in a]
        if fused and "input_tokens" in fused:
            usage.append(dict(fused, model=fused["by"]))
    total_cost = sum(config.cost_cny(a["model"], a.get("input_tokens", 0),
                                     a.get("output_tokens", 0)) for a in usage)
    in_tok = sum(a.get("input_tokens", 0) for a in usage)
    out_tok = sum(a.get("output_tokens", 0) for a in usage)

    # Persist the assistant turn. The per-model voices + the fused reply are stored
    # encrypted. A turn where EVERY model failed is a 'failed' marker (no fused text
    # re-enters context) — never a half-saved success.
    breakdown = [{k: a.get(k) for k in ("model", "label", "ok", "text", "error") if k in a}
                 for a in answers]
    if fused:
        assistant_turn = metrics_store.append_fusion_message(
            conversation_id, "assistant", fused["text"], answers=breakdown,
            fused_meta={"by": fused.get("by"), "by_label": fused.get("by_label"),
                        "note": fused.get("note")},
            models_used=picked, input_tokens=in_tok, output_tokens=out_tok,
            cost_yuan=total_cost, status="ok", return_index=True)
    else:
        assistant_turn = metrics_store.append_fusion_message(
            conversation_id, "assistant", "", answers=breakdown, models_used=picked,
            input_tokens=in_tok, output_tokens=out_tok, cost_yuan=total_cost,
            status="failed", return_index=True)
    # Use the committed index; concurrent turns can interleave.
    if collected_files and assistant_turn:
        metrics_store.link_fusion_attachments(conversation_id, customer["id"],
                                              [f["id"] for f in collected_files], assistant_turn[1])

    # Public shape — model NAMES stay (the voices are shown by design), NEVER ¥ / tokens.
    public_answers = [{k: a[k] for k in ("model", "label", "ok", "text", "error") if k in a}
                      for a in answers]
    public_fused = ({k: fused[k] for k in ("text", "by", "by_label", "note", "outcome") if k in fused}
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
    cid = metrics_store.create_fusion_conversation(customer["id"], title=title)
    return jsonify({"conversation_id": cid, "title": title})


@app.route("/api/fusion/conversations/<int:conversation_id>/attach", methods=["POST"])
def fusion_conversation_attach(conversation_id):
    """Attach a document (PDF / Excel / CSV / Word / text) to one of the signed-in account's
    Fusion conversations. The raw file is stored encrypted; its parsed text is injected into
    the next chat turn so every council member reads it. Sign-in required. Returns the
    attachment's metadata (filename / size / char_count; never ¥ or the stored path)."""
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

    Requires sign-in, like /api/run."""
    config.load_env()
    customer = _current_customer()
    if not customer:
        return jsonify({"error": "请先登录后再生成报告。"}), 401
    convo, err = _fusion_owned_convo_or_404(conversation_id, customer)
    if err:
        return err


    msgs = metrics_store.get_fusion_messages(conversation_id)
    if not any(m.get("role") == "user" and (m.get("content") or "").strip() for m in msgs):
        return jsonify({"error": "这条对话还没有内容，无法生成报告。"}), 400

    transcript = _fusion_seed_transcript(convo, msgs)
    seed_docs = _fusion_seed_documents(conversation_id, customer)
    title = (convo.get("title") or "").strip() or "Fusion 对话"
    goal = (f"基于以下 Fusion 对话整理一份正式的经营分析报告（主题：{title}）。"
            "请综合对话中讨论的要点与随附的数据文件，输出结论先行、每个数字都可溯源的一页式报告。")

    job_id = uuid.uuid4().hex[:12]
    memory = SharedMemory(job_id, owner_account_id=customer["id"], store_dir=MEMORY_DIR, goal=goal,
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
        args=(memory, company_id, run_id, industry_key), daemon=True)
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
def main():
    """`python app.py`: a quick key check, the in-process scheduler (unless
    RUN_SCHEDULER=0), then the development server on 127.0.0.1:$PORT."""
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
    # load_dotenv=False: .env is config.load_env()'s job (it honors SKIP_DOTENV);
    # Flask's own loader would read .env even when SKIP_DOTENV=1.
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True,
            load_dotenv=False)


if __name__ == "__main__":
    main()
