"""
models.py — the database schema.

The company's long-term memory ("company brain"):

  companies           one row per account (keyed on the login email)
  runs                one row per job (report team or workflow), with status + ¥ cost
  metrics             every concrete numeric business metric an analysis found
  company_profile     a JSON blob: industry, fiscal convention, KPI defs, settings
  glossary            company-specific term → definition
  report_preferences  the user's standing instructions for how reports look
  scheduled_jobs      a saved "定时任务": cron + goal + delivery channels
  deliveries          one row per attempt to email / WeChat a finished report
  feedback            one 👍/👎 (+ optional comment) on a report section

Accounts and operations:

  accounts            website sign-in (the owner + invited emails)
  scheduler_heartbeat the scheduler liveness marker
  phone_codes         pending SMS verification codes (hash only), when SMS is on
  audit_log           append-only security trail (login, password change, download)
  onboarding_events   the setup wizard's progress: one row per (account, step, action)
  changelog_seen      which CHANGELOG entry each account last viewed (新功能 badge)
  account_links       one-time links to join or to set a new password (hash only)

The workflows (对账, 应收账款 + 催收, 跨境财务, 市场情报, 现金位置), AI 获客 and Fusion chat
have their own tables further down; each section says what it stores. The last two sections are
使用记录 (what the owner of the site may see about how each account uses the app) and what a server
with several sellers needs around that.

Written in the classic-declarative style so the same code runs on SQLAlchemy
1.4 and 2.x. Each model subclasses the shared Base from db.py.
"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship

from .db import Base

# The allowed values for runs.status (kept here so the rest of the app imports
# them from one place instead of re-typing the strings).
RUN_RUNNING = "running"
RUN_SUCCEEDED = "succeeded"
RUN_FAILED = "failed"
# No longer set (runs have no spend budget); kept so runs from older versions load.
RUN_STOPPED_BUDGET = "stopped_budget"
RUN_STATUSES = (RUN_RUNNING, RUN_SUCCEEDED, RUN_FAILED, RUN_STOPPED_BUDGET)

# The allowed values for runs.kind (Phase 6 B1): what produced the row.
RUN_KIND_REPORT = "report"   # interactive / scheduled report-team run
RUN_KIND_IMPORT = "import"   # 历史数据导入 back-fill — hidden from 历史报告
RUN_KIND_RECON = "recon"     # 对账 / 平台结算核对 — a settlement-reconciliation run
RUN_KIND_AR = "ar"           # 应收账款管理 + 催收 — an AR aging + dunning-draft run
RUN_KIND_CROSSBORDER = "crossborder"  # 跨境财务 三流合一/退税/发票/无票免税 — one shared kind
RUN_KIND_FUSION_SEED = "fusion_seed"  # a full report seeded FROM a Fusion conversation (R6 hand-off)
RUN_KIND_MARKET_INTEL = "market_intel"  # 市场情报周报 — a per-customer weekly market-intelligence report
RUN_KIND_MI_COLLECT = "mi_collect"  # 市场情报 SHARED weekly web-search collection (infra, not per customer)
RUN_KIND_ACQ_DRAFT = "acq_draft"  # 获客: one Listing 改进 draft, kept for its model cost
RUN_KIND_CASH_POSITION = "cash_position"  # 现金位置/资金跑道 — forward cash capstone consuming the 跨境财务 hub
# `runs.kind` is a plain String(32), so a new kind needs no enum migration. Rows
# from older versions may still carry "device_run".
RUN_KINDS = (RUN_KIND_REPORT, RUN_KIND_IMPORT, RUN_KIND_RECON,
             RUN_KIND_AR, RUN_KIND_CROSSBORDER, RUN_KIND_FUSION_SEED,
             RUN_KIND_MARKET_INTEL, RUN_KIND_MI_COLLECT, RUN_KIND_CASH_POSITION,
             RUN_KIND_ACQ_DRAFT)

# Where a scheduled run gets its input files from.
SOURCE_LATEST_UPLOAD = "latest_upload"   # the most recent files the account uploaded
SOURCE_FIXED_FILES = "fixed_files"       # an explicit, pinned list of file paths
SOURCE_MODES = (SOURCE_LATEST_UPLOAD, SOURCE_FIXED_FILES)

# The outcome of a single delivery attempt (one row per channel per run).
DELIVERY_SENT = "sent"
DELIVERY_FAILED = "failed"
DELIVERY_SKIPPED = "skipped"             # a gated fire — nothing was generated
DELIVERY_STATUSES = (DELIVERY_SENT, DELIVERY_FAILED, DELIVERY_SKIPPED)

# A reader's reaction to one report section (Phase 6 feedback loop).
VOTE_UP = "up"
VOTE_DOWN = "down"
VOTE_VALUES = (VOTE_UP, VOTE_DOWN)

# An account's lifecycle state (Phase 7 — accounts moved out of the JSON store).
ACCOUNT_ACTIVE = "active"
ACCOUNT_SUSPENDED = "suspended"
ACCOUNT_STATUSES = (ACCOUNT_ACTIVE, ACCOUNT_SUSPENDED)

# Phase 8 — what a pending SMS code is for (gates which flow may consume it).
CODE_SIGNUP = "signup"
CODE_RESET = "reset"
CODE_PURPOSES = (CODE_SIGNUP, CODE_RESET)

# Phase 8 — audit_log.action values (the security-relevant events we record).
AUDIT_LOGIN = "login"
AUDIT_PASSWORD_CHANGE = "password_change"
AUDIT_DOWNLOAD = "download"
# No longer written; kept so audit rows from older versions still load.
AUDIT_TOPUP = "topup"
AUDIT_ADMIN = "admin_action"
AUDIT_ACTIONS = (AUDIT_LOGIN, AUDIT_PASSWORD_CHANGE, AUDIT_TOPUP,
                 AUDIT_DOWNLOAD, AUDIT_ADMIN)

# Phase 10 — what happened at one onboarding-wizard step. The funnel query counts
# DISTINCT accounts per (step, completed); "started" (recorded once at step 0 when
# the wizard opens) is the funnel's denominator.
ONBOARDING_STARTED = "started"
ONBOARDING_COMPLETED = "completed"
ONBOARDING_SKIPPED = "skipped"
ONBOARDING_EVENT_KINDS = (ONBOARDING_STARTED, ONBOARDING_COMPLETED, ONBOARDING_SKIPPED)
# The wizard's steps, so every module agrees on the numbering. 0 is the wizard
# itself opening; 1–6 are the six spec steps (公司信息 → 数据 → KPI →
# 历史导入 → 首份报告 → 定时; plan §3.10, Phase 8).
ONBOARDING_STEPS = (0, 1, 2, 3, 4, 5, 6)
ONBOARDING_LAST_STEP = 6


class Company(Base):
    """One per account. `account_email` mirrors the account's login email — a
    natural key, not a SQL FK."""
    __tablename__ = "companies"

    id = Column(Integer, primary_key=True)
    account_email = Column(String(320), unique=True, nullable=False, index=True)
    company_name = Column(String(255))
    industry = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    runs = relationship("Run", back_populates="company",
                        cascade="all, delete-orphan")
    metrics = relationship("Metric", back_populates="company",
                          cascade="all, delete-orphan")
    profile = relationship("CompanyProfile", back_populates="company",
                          uselist=False, cascade="all, delete-orphan")
    glossary = relationship("GlossaryTerm", back_populates="company",
                           cascade="all, delete-orphan")
    report_preferences = relationship("ReportPreference", back_populates="company",
                                     cascade="all, delete-orphan")
    scheduled_jobs = relationship("ScheduledJob", back_populates="company",
                                 cascade="all, delete-orphan")
    feedback = relationship("Feedback", back_populates="company",
                           cascade="all, delete-orphan")


class Run(Base):
    """One agent-team job."""
    __tablename__ = "runs"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    goal_text = Column(Text)
    started_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    finished_at = Column(DateTime, nullable=True)
    status = Column(Enum(*RUN_STATUSES, name="run_status"),
                    default=RUN_RUNNING, nullable=False)
    # What produced this row (one of RUN_KINDS), e.g. "report" or "import"
    # (历史数据导入 back-fill, which never appears in 历史报告).
    kind = Column(String(32), nullable=False, default=RUN_KIND_REPORT,
                  server_default=RUN_KIND_REPORT)
    total_cost_yuan = Column(Float, default=0.0)          # model spend, recorded only
    report_path = Column(String(255), nullable=True)

    company = relationship("Company", back_populates="runs")
    metrics = relationship("Metric", back_populates="run",
                          cascade="all, delete-orphan")


class Metric(Base):
    """A single concrete numeric business metric extracted from an analysis."""
    __tablename__ = "metrics"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    run_id = Column(Integer, ForeignKey("runs.id"), nullable=False, index=True)
    period_label = Column(String(64))          # e.g. "2026-W23" or "2026-05"
    period_start = Column(Date, nullable=True)
    period_end = Column(Date, nullable=True)
    metric_name = Column(String(128))          # snake_case English, e.g. total_sales
    metric_name_cn = Column(String(128))       # Chinese name, e.g. 总销售额
    value = Column(Float)
    unit = Column(String(32))                  # e.g. "CNY", "orders", "%"
    dimension = Column(String(128), nullable=True)   # e.g. "region=华东"
    source_file = Column(String(255))
    source_sheet = Column(String(255), nullable=True)
    source_detail = Column(String(255), nullable=True)  # e.g. "rows 2-145"

    company = relationship("Company", back_populates="metrics")
    run = relationship("Run", back_populates="metrics")


class CompanyProfile(Base):
    """A JSON blob of durable facts about the company: industry, fiscal-week
    convention, org notes, KPI definitions, column mappings (filled in Phase 3)."""
    __tablename__ = "company_profile"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"),
                        unique=True, nullable=False, index=True)
    profile_json = Column(Text)

    company = relationship("Company", back_populates="profile")


class GlossaryTerm(Base):
    """A company-specific term and its definition."""
    __tablename__ = "glossary"
    __table_args__ = (UniqueConstraint("company_id", "term", name="uq_glossary_company_term"),)

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    term = Column(String(255), nullable=False)
    definition = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    company = relationship("Company", back_populates="glossary")


class ReportPreference(Base):
    """A standing instruction for how the user wants reports written/formatted."""
    __tablename__ = "report_preferences"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    instruction = Column(Text)
    active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    company = relationship("Company", back_populates="report_preferences")


class ScheduledJob(Base):
    """A saved "定时任务": a cron expression plus everything needed to run the
    normal pipeline headlessly and deliver the result. The scheduler reads the
    active rows at boot and on change; each fire runs exactly like an interactive
    run."""
    __tablename__ = "scheduled_jobs"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    name_cn = Column(String(255), nullable=False)
    cron_expr = Column(String(128), nullable=False)        # 5-field cron, e.g. "0 8 * * mon"
                                                           # (named weekday — APScheduler numbers
                                                           # day_of_week 0=Monday, so numeric "1"
                                                           # silently means TUESDAY here)
    industry_override = Column(String(64), nullable=True)  # None/"" => use the profile
    goal_template = Column(Text)                           # e.g. "生成上周经营周报"
    # None/"" => the report team (default). A 跨境财务 kind (threeflow/rebate/invoice/
    # vatexempt) auto-delivers that engine's read-only report on cadence; for those the
    # role→path map lives in fixed_file_paths as [{"role","path"}]. (AR 催收 never auto-sends.)
    engine_kind = Column(String(32), nullable=True)
    source_mode = Column(Enum(*SOURCE_MODES, name="source_mode"),
                         default=SOURCE_LATEST_UPLOAD, nullable=False)
    fixed_file_paths = Column(Text, nullable=True)         # JSON list, only for fixed_files
    delivery_channels = Column(Text)                       # JSON list, e.g. ["email","wechat"]
    active = Column(Boolean, default=True, nullable=False)
    last_run_at = Column(DateTime, nullable=True)
    last_status = Column(String(64), nullable=True)        # a run status, or e.g. "skipped_no_account"
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    company = relationship("Company", back_populates="scheduled_jobs")
    deliveries = relationship("Delivery", back_populates="job",
                             cascade="all, delete-orphan")


class Delivery(Base):
    """One attempt to push a finished report out a single channel (email / WeChat),
    or a "system" row recording a scheduled fire that produced nothing. Credentials
    and webhook URLs are NEVER stored here — only the channel name and the outcome."""
    __tablename__ = "deliveries"

    id = Column(Integer, primary_key=True)
    job_id = Column(Integer, ForeignKey("scheduled_jobs.id"), nullable=True, index=True)
    run_id = Column(Integer, ForeignKey("runs.id"), nullable=True, index=True)
    channel = Column(String(32), nullable=False)           # "email" | "wechat" | "system"
    status = Column(Enum(*DELIVERY_STATUSES, name="delivery_status"),
                    default=DELIVERY_SENT, nullable=False)
    error = Column(Text, nullable=True)                    # human-readable reason on failure/skip
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    job = relationship("ScheduledJob", back_populates="deliveries")


class Feedback(Base):
    """One reader reaction to a single report section (Phase 6 feedback loop):
    a 👍/👎 plus an optional free-text comment, kept for later analysis."""
    __tablename__ = "feedback"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    run_id = Column(Integer, ForeignKey("runs.id"), nullable=True, index=True)
    section_title = Column(String(255))                    # which report section
    vote = Column(Enum(*VOTE_VALUES, name="feedback_vote"), nullable=False)
    comment = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    company = relationship("Company", back_populates="feedback")


class Account(Base):
    """One person who can sign in: the owner (the first account) or an invited
    email. The password is stored ONLY as a salted hash (bcrypt; legacy Werkzeug
    hashes are re-hashed on the next login) and is never returned or logged."""
    __tablename__ = "accounts"

    # The id keeps its historical "cus_<hex>" form so existing session cookies and
    # the companies.account_email natural key keep resolving unchanged.
    id = Column(String(32), primary_key=True)
    email = Column(String(320), unique=True, nullable=True, index=True)
    phone = Column(String(32), nullable=True)              # for SMS reset, when SMS is on
    name = Column(String(255))
    company = Column(String(255), nullable=True)
    password_hash = Column(String(255), nullable=True)     # salted hash only — never plaintext
    status = Column(Enum(*ACCOUNT_STATUSES, name="account_status"),
                    default=ACCOUNT_ACTIVE, nullable=False)
    # A server-side token embedded in the signed session cookie. "Log out
    # everywhere" (and a password reset) rotates it, which invalidates every cookie
    # still carrying the old value. NULL on old rows => the check is skipped.
    session_token = Column(String(32), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class SchedulerHeartbeat(Base):
    """A liveness marker the dedicated scheduler process writes every ~minute.

    /healthz reads the latest beat: if it is older than config.HEARTBEAT_STALE_SECS
    the scheduler is reported stale (so killing its container is observable within
    ~2 min). A single logical row is reused (keyed by `name`), so this never grows.
    marks.py keeps a few more names here, with a time each."""
    __tablename__ = "scheduler_heartbeat"

    id = Column(Integer, primary_key=True)
    name = Column(String(64), unique=True, nullable=False, default="scheduler")
    beat_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class PhoneCode(Base):
    """A pending SMS verification code (Phase 8). We persist ONLY a SHA-256 hash of
    the 6-digit code — never the code itself. One row per send, so the rows double
    as the per-phone send-rate log (≤ SMS_MAX_SENDS_PER_HOUR per rolling hour).
    `attempts` counts wrong guesses; once it reaches SMS_MAX_VERIFY_ATTEMPTS the
    code is burned (consumed=True), so a further try fails even with the right
    digits. A code is valid only while unconsumed and before `expires_at`."""
    __tablename__ = "phone_codes"

    id = Column(Integer, primary_key=True)
    phone = Column(String(32), nullable=False, index=True)
    code_hash = Column(String(64), nullable=False)             # SHA-256 hex of the code
    purpose = Column(Enum(*CODE_PURPOSES, name="code_purpose"), nullable=False)
    attempts = Column(Integer, nullable=False, default=0)
    consumed = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    expires_at = Column(DateTime, nullable=False)


class AuditLog(Base):
    """An append-only security audit trail (Phase 8): who did what, from where, and
    when. A row is written on login, password change and download. It holds NO
    secrets — `detail` is a short, scrubbed note (a filename, a target id), never a
    password, API key, or webhook URL."""
    __tablename__ = "audit_log"

    id = Column(Integer, primary_key=True)
    account_id = Column(String(32), nullable=True, index=True)   # loose ref to accounts.id
    action = Column(Enum(*AUDIT_ACTIONS, name="audit_action"), nullable=False, index=True)
    ip = Column(String(64), nullable=True)
    detail = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)


class OnboardingEvent(Base):
    """One onboarding-wizard funnel event (Phase 10): account X did `event` at
    `step`. Append-only — the wizard's resumable state and the admin funnel are
    both derived from these rows (latest action per step wins for the state;
    DISTINCT accounts per step for the funnel)."""
    __tablename__ = "onboarding_events"

    id = Column(Integer, primary_key=True)
    account_id = Column(String(32), nullable=False, index=True)   # loose ref accounts.id
    step = Column(Integer, nullable=False, index=True)            # 0 (wizard) … 6
    event = Column(Enum(*ONBOARDING_EVENT_KINDS, name="onboarding_event_kind"),
                   nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)


class ChangelogSeen(Base):
    """Which CHANGELOG.md entry an account last viewed (Phase 10). One row per
    account, upserted when /changelog is viewed; the 新功能 menu badge shows while
    the newest entry id differs from `last_seen`."""
    __tablename__ = "changelog_seen"

    id = Column(Integer, primary_key=True)
    account_id = Column(String(32), unique=True, nullable=False, index=True)
    last_seen = Column(String(64), nullable=True)    # the newest entry id at view time
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)


# ---------------------------------------------------------------------------
# 对账 / 平台结算核对 (settlement reconciliation) — the CUSTOMER-scoped feature.
# These two tables hold one customer's per-run
# settlement result (summary) and the non-blocking exception worklist. Every
# number in them is produced by the deterministic settlement_engine, never an
# LLM. Bucket/cause/status are kept as plain String columns (the runs.kind
# precedent) so the value sets can grow without a Postgres enum migration.
# ---------------------------------------------------------------------------

# Per-layer match buckets the engine assigns to every line.
SETTLE_BUCKET_MATCHED = "matched"               # 已匹配
SETTLE_BUCKET_UNMATCHED_OURS = "unmatched_ours"  # 单边挂账(本方)
SETTLE_BUCKET_UNMATCHED_THEIRS = "unmatched_theirs"  # 单边挂账(对方)
SETTLE_BUCKET_PARTIAL = "partial"               # 部分匹配
SETTLE_BUCKETS = (SETTLE_BUCKET_MATCHED, SETTLE_BUCKET_UNMATCHED_OURS,
                  SETTLE_BUCKET_UNMATCHED_THEIRS, SETTLE_BUCKET_PARTIAL)

# An exception worklist item's lifecycle.
SETTLE_EXC_OPEN = "open"
SETTLE_EXC_CLASSIFIED = "classified"
SETTLE_EXC_RESOLVED = "resolved"
SETTLE_EXC_STATUSES = (SETTLE_EXC_OPEN, SETTLE_EXC_CLASSIFIED, SETTLE_EXC_RESOLVED)


class SettlementReport(Base):
    """One 对账 run's result summary (customer-scoped). One row per (company, run),
    upserted on re-runs. `summary_json` holds the full engine output blob (headline
    figures, per-layer bucket counts, attributions, bridge-balance); the headline
    `unexplained_amount` / `unexplained_count` and `bridge_ok` are denormalized for
    the 对账 history list. `platform` is the platform key (e.g. "wechat_pay")."""
    __tablename__ = "settlement_reports"
    __table_args__ = (UniqueConstraint("company_id", "run_id",
                                       name="uq_settlement_report_company_run"),)

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    run_id = Column(Integer, ForeignKey("runs.id"), nullable=False, index=True)
    account_id = Column(String(32), nullable=True, index=True)   # loose ref accounts.id
    platform = Column(String(32), nullable=True)
    period_label = Column(String(64), nullable=True)
    summary_json = Column(Text, nullable=True)
    bridge_ok = Column(Boolean, nullable=False, default=True, server_default="1")
    unexplained_amount = Column(Numeric(12, 2), nullable=False, default=0,
                                server_default="0")
    unexplained_count = Column(Integer, nullable=False, default=0, server_default="0")
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class SettlementException(Base):
    """One row of the non-blocking 异常工作清单. The customer's one-tap classify
    (这是退款 / 已核对 / 挂账) flips `status` + records `user_label`; a generalized
    rule is also written to the company brain so the NEXT run auto-classifies the
    same kind of line. `detail_json` carries the matched/raw rows for display."""
    __tablename__ = "settlement_exceptions"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    run_id = Column(Integer, ForeignKey("runs.id"), nullable=False, index=True)
    layer = Column(String(16), nullable=True)        # L1 | L2 | L3
    bucket = Column(String(24), nullable=True)       # SETTLE_BUCKET_*
    cause = Column(String(48), nullable=True)        # attributed cause (中文) or "未解释"
    amount = Column(Numeric(12, 2), nullable=False, default=0, server_default="0")
    platform_ref = Column(String(128), nullable=True)
    bank_ref = Column(String(128), nullable=True)
    ledger_ref = Column(String(128), nullable=True)
    status = Column(String(16), nullable=False, default=SETTLE_EXC_OPEN,
                    server_default=SETTLE_EXC_OPEN)
    user_label = Column(String(48), nullable=True)   # the one-tap classification
    detail_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)


# ===========================================================================
# 应收账款管理 + 催收 (AR aging + dunning) — Phase-0 MVP (2026-06-19).
# A NEW, additive workflow that PARALLELS 对账 (settlement_*); the two share no code
# today (a later chassis extraction will dedupe what is genuinely identical). These
# tables mirror SettlementReport / SettlementException conventions, plus a fresh
# DunningMessage table (the no-double-dun sent-state, which 对账 has no analog for).
# ===========================================================================

# 异常分级 — AR grade (NEW; 对账 has no grader).
AR_GRADE_CONFIRMED = "确定"   # clearly overdue, clean fully-applied data
AR_GRADE_SUSPECTED = "疑似"   # disputed / partial / unapplied / pending-recon / over-limit
AR_GRADES = (AR_GRADE_CONFIRMED, AR_GRADE_SUSPECTED)

# AR exception-worklist lifecycle (mirrors SETTLE_EXC_*).
AR_FLAG_OPEN = "open"
AR_FLAG_CLASSIFIED = "classified"
AR_FLAG_RESOLVED = "resolved"
AR_FLAG_STATUSES = (AR_FLAG_OPEN, AR_FLAG_CLASSIFIED, AR_FLAG_RESOLVED)

# 催收 escalation tiers. The first three produce a customer draft; handoff is an
# internal 转人工/法务 row that NEVER becomes an auto-message.
DUNNING_TIER_REMINDER = "reminder"      # 提醒
DUNNING_TIER_URGE = "urge"              # 催促
DUNNING_TIER_FINAL = "final_notice"     # 最终通知
DUNNING_TIER_HANDOFF = "handoff"        # 转人工/法务
DUNNING_TIERS = (DUNNING_TIER_REMINDER, DUNNING_TIER_URGE, DUNNING_TIER_FINAL,
                 DUNNING_TIER_HANDOFF)

# 催收 draft lifecycle. The ONLY edges into SENT are a human's: the send button, or the seller's
# word that they sent it from their own mailbox (channel DUNNING_BY_HAND).
DUNNING_STATE_DRAFT = "draft"
DUNNING_STATE_EDITED = "edited"
DUNNING_STATE_APPROVED = "approved"
DUNNING_STATE_SENDING = "sending"
DUNNING_STATE_UNKNOWN = "unknown"
DUNNING_STATE_SENT = "sent"
DUNNING_STATE_DISMISSED = "dismissed"
DUNNING_STATES = (DUNNING_STATE_DRAFT, DUNNING_STATE_EDITED, DUNNING_STATE_APPROVED,
                  DUNNING_STATE_SENT, DUNNING_STATE_DISMISSED, DUNNING_STATE_SENDING, DUNNING_STATE_UNKNOWN)
DUNNING_BY_HAND = "by_hand"             # beside email | wechat, which the app itself sent


class ARReport(Base):
    """One 应收账款 run's result summary (customer-scoped). One row per (company, run),
    upserted on re-runs. `summary_json` holds the full engine output blob (headline
    figures, aging buckets, per-invoice/-customer detail, applications, bridge); the
    headline figures are denormalized for the AR history list. `format_key` is the AR
    pack key (e.g. "generic")."""
    __tablename__ = "ar_reports"
    __table_args__ = (UniqueConstraint("company_id", "run_id",
                                       name="uq_ar_report_company_run"),)

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    run_id = Column(Integer, ForeignKey("runs.id"), nullable=False, index=True)
    account_id = Column(String(32), nullable=True, index=True)   # loose ref accounts.id
    format_key = Column(String(32), nullable=True)
    period_label = Column(String(64), nullable=True)
    summary_json = Column(Text, nullable=True)
    bridge_ok = Column(Boolean, nullable=False, default=True, server_default="1")
    total_outstanding = Column(Numeric(12, 2), nullable=False, default=0,
                               server_default="0")
    overdue_total = Column(Numeric(12, 2), nullable=False, default=0, server_default="0")
    dso = Column(Numeric(10, 1), nullable=True)          # None when 数据不足
    suspect_count = Column(Integer, nullable=False, default=0, server_default="0")
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class ARFlag(Base):
    """One row of the non-blocking AR 异常/逾期工作清单. Every overdue invoice lands here
    (确定 = the collection list; 疑似 = verify first), plus customer-level 疑似 flags. The
    customer's one-tap classify (这是争议 / 已确认 / 已收款) flips `status` + records
    `user_label`; a generalized rule is written to the company brain so the NEXT run
    auto-classifies the same line (mirrors SettlementException)."""
    __tablename__ = "ar_flags"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    run_id = Column(Integer, ForeignKey("runs.id"), nullable=False, index=True)
    layer = Column(String(16), nullable=True)        # "AR"
    bucket = Column(String(24), nullable=True)       # aging bucket or "客户"
    grade = Column(String(8), nullable=True)         # 确定 | 疑似
    cause = Column(String(48), nullable=True)        # 逾期应收 | a 疑似 reason | learned
    suspect_reasons = Column(String(255), nullable=True)  # comma-joined reasons
    amount = Column(Numeric(12, 2), nullable=False, default=0, server_default="0")
    customer_ref = Column(String(128), nullable=True)
    invoice_ref = Column(String(128), nullable=True)
    status = Column(String(16), nullable=False, default=AR_FLAG_OPEN,
                    server_default=AR_FLAG_OPEN)
    user_label = Column(String(48), nullable=True)   # the one-tap classification
    detail_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)


# 跨境财务 worklist lifecycle (mirrors SETTLE_EXC_* / AR_FLAG_*).
CB_FLAG_OPEN = "open"
CB_FLAG_CLASSIFIED = "classified"
CB_FLAG_RESOLVED = "resolved"
CB_FLAG_STATUSES = (CB_FLAG_OPEN, CB_FLAG_CLASSIFIED, CB_FLAG_RESOLVED)


class CrossBorderReport(Base):
    """One 跨境财务 engine run's result (三流合一 / 退税 / 发票审核 / 无票免税). ONE shared
    table for the new evidence engines — `engine_kind` distinguishes them — keyed
    (company, run), upserted on re-runs. `summary_json` holds the full deterministic
    engine output; `exception_count` / `bridge_ok` are denormalized for the history
    list. These engines compute every number; no LLM writes a figure."""
    __tablename__ = "crossborder_reports"
    __table_args__ = (UniqueConstraint("company_id", "run_id",
                                       name="uq_crossborder_report_company_run"),)

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    run_id = Column(Integer, ForeignKey("runs.id"), nullable=False, index=True)
    account_id = Column(String(32), nullable=True, index=True)   # loose ref accounts.id
    engine_kind = Column(String(32), nullable=False, index=True)  # threeflow|rebate|invoice|vatexempt
    period_label = Column(String(64), nullable=True)
    summary_json = Column(Text, nullable=True)
    bridge_ok = Column(Boolean, nullable=False, default=True, server_default="1")
    exception_count = Column(Integer, nullable=False, default=0, server_default="0")
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class CrossBorderFlag(Base):
    """One row of a 跨境财务 engine's 不一致/异常 worklist (the engine `exceptions`). The
    customer's one-tap classify flips `status` + records `user_label` (no learned-rule
    loop yet — these engines are stateless re-checks). `engine_kind` scopes the worklist
    to its sub-tab. Mirrors SettlementException / ARFlag conventions."""
    __tablename__ = "crossborder_flags"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    run_id = Column(Integer, ForeignKey("runs.id"), nullable=False, index=True)
    engine_kind = Column(String(32), nullable=False, index=True)
    ref = Column(String(128), nullable=True)         # the transaction/invoice reference
    cause = Column(String(64), nullable=True)        # the inconsistency cause (中文)
    severity = Column(String(8), nullable=True)      # 高 | 中 | 低
    amount = Column(Numeric(14, 2), nullable=False, default=0, server_default="0")
    detail = Column(Text, nullable=True)
    status = Column(String(16), nullable=False, default=CB_FLAG_OPEN,
                    server_default=CB_FLAG_OPEN)
    user_label = Column(String(48), nullable=True)   # the one-tap classification
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class DunningMessage(Base):
    """One 催收 draft (per customer/invoice/tier). The no-double-dun sent-state: `sent_at`
    is the cadence anchor a re-run reads to decide NEW / ESCALATED / LOCKED. The ONLY
    edges into state='sent' are a human's (see DUNNING_BY_HAND) — the orchestrator and
    scheduler never send. `facts_json` carries the engine-injected verbatim numbers;
    `draft_body` is the LLM wording, `edited_body` the human edit. No 对账 analog."""
    __tablename__ = "dunning_messages"
    __table_args__ = (Index("ix_dunning_company_customer_tier_sent",
                            "company_id", "customer_key", "tier", "sent_at"),)

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    run_id = Column(Integer, ForeignKey("runs.id"), nullable=True, index=True)
    account_id = Column(String(32), nullable=True, index=True)
    customer_key = Column(String(128), nullable=False, index=True)
    invoice_key = Column(String(128), nullable=True)   # NULL = account-level (all overdue)
    tier = Column(String(16), nullable=False)          # DUNNING_TIER_*
    channel = Column(String(16), nullable=True)        # email | wechat (picked at send) | by_hand
    grade = Column(String(8), nullable=True)           # 确定 | 疑似 snapshot at draft time
    state = Column(String(16), nullable=False, default=DUNNING_STATE_DRAFT,
                   server_default=DUNNING_STATE_DRAFT)
    days_overdue_at_draft = Column(Integer, nullable=False, default=0, server_default="0")
    amount_at_draft = Column(Numeric(12, 2), nullable=False, default=0, server_default="0")
    facts_json = Column(Text, nullable=True)
    draft_body = Column(Text, nullable=True)
    edited_body = Column(Text, nullable=True)
    audit_warning = Column(Text, nullable=True)        # reviewer-only number-audit flag
    drafted_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    approved_at = Column(DateTime, nullable=True)
    sent_at = Column(DateTime, nullable=True, index=True)   # the cadence-lock anchor
    delivery_id = Column(Integer, nullable=True)       # loose ref deliveries.id
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)


# ---------------------------------------------------------------------------
# Fusion chat — sign-in-required, multi-turn chat with per-conversation memory.
# A conversation is PERSONAL (owned by an ACCOUNT, not a Company): ownership is
# `account_id` (a loose ref to accounts.id, mirroring the Company↔Account
# natural-key convention) and every read/continue compares against the logged-in
# account — NEVER company_id. Message `content` + `answers_json` are ENCRYPTED at
# rest (crypto.encrypt_string) so chat text never sits plaintext in the DB. The
# assistant `content` is the FUSED reply — the canonical text replayed as context
# on later turns — while `answers_json` keeps the per-model voices for redisplay on
# reopen. `cost_yuan` records each turn's model spend.
# ---------------------------------------------------------------------------
FUSION_CONVO_ACTIVE = "active"
FUSION_CONVO_DELETED = "deleted"        # soft-delete: encrypted history is retained
FUSION_CONVO_STATUSES = (FUSION_CONVO_ACTIVE, FUSION_CONVO_DELETED)

FUSION_MSG_OK = "ok"
FUSION_MSG_FAILED = "failed"            # a turn where every model errored (no fused text)
FUSION_MSG_STATUSES = (FUSION_MSG_OK, FUSION_MSG_FAILED)

FUSION_ROLE_USER = "user"
FUSION_ROLE_ASSISTANT = "assistant"
FUSION_ROLES = (FUSION_ROLE_USER, FUSION_ROLE_ASSISTANT)


class FusionConversation(Base):
    """One signed-in Fusion chat thread, owned by an account. Soft-deleted via
    `status` (encrypted history is kept for retention/audit, hidden from the list);
    `message_count` + `last_message_at` are denormalized for the conversation list."""
    __tablename__ = "fusion_conversations"

    id = Column(Integer, primary_key=True)
    account_id = Column(String(32), nullable=False, index=True)   # loose ref accounts.id
    title = Column(String(255), nullable=True)
    status = Column(String(16), nullable=False, default=FUSION_CONVO_ACTIVE,
                    server_default=FUSION_CONVO_ACTIVE)
    is_pinned = Column(Boolean, nullable=False, default=False,    # rail: pinned sort first
                       server_default="0")
    system_prompt = Column(Text, nullable=True)                  # ENCRYPTED — per-convo persona
    message_count = Column(Integer, nullable=False, default=0, server_default="0")
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    last_message_at = Column(DateTime, nullable=True, index=True)


class FusionMessage(Base):
    """One turn of a Fusion conversation. `content` and `answers_json` (the per-model
    breakdown on assistant turns) are ENCRYPTED at rest. The assistant `content` is the
    fused reply — the canonical text replayed as context on later turns; a turn where
    every model errored is a `status='failed'` marker (empty content, never fed back
    into context). `cost_yuan` is the turn's model spend."""
    __tablename__ = "fusion_messages"
    __table_args__ = (Index("ix_fusion_messages_convo_index",
                            "conversation_id", "message_index"),)

    id = Column(Integer, primary_key=True)
    conversation_id = Column(Integer, ForeignKey("fusion_conversations.id"),
                             nullable=False, index=True)
    message_index = Column(Integer, nullable=False)              # 0-based order in thread
    role = Column(String(16), nullable=False)                   # user | assistant
    content = Column(Text, nullable=True)                       # ENCRYPTED at rest
    answers_json = Column(Text, nullable=True)                  # ENCRYPTED — per-model voices
    fused_by = Column(String(64), nullable=True)               # fuser model id (metadata)
    fused_by_label = Column(String(128), nullable=True)
    fused_note = Column(Text, nullable=True)                   # canned fuser note (non-sensitive)
    models_used = Column(String(255), nullable=True)           # comma list (display/debug)
    input_tokens = Column(Integer, nullable=True)
    output_tokens = Column(Integer, nullable=True)
    cost_yuan = Column(Numeric(12, 6), nullable=True)          # the turn's model spend
    status = Column(String(16), nullable=False, default=FUSION_MSG_OK,
                    server_default=FUSION_MSG_OK)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


FUSION_ATTACH_READY = "ready"
FUSION_ATTACH_DELETED = "deleted"        # soft-deleted with its conversation
FUSION_ATTACH_STATUSES = (FUSION_ATTACH_READY, FUSION_ATTACH_DELETED)

FUSION_ATTACH_DOCUMENT = "document"      # parsed to text (file_tools) and injected as context
FUSION_ATTACH_IMAGE = "image"            # sent as native image input to vision models (R2)
FUSION_ATTACH_FILE = "file"              # a deliverable the agent GENERATED (R5) — downloadable


class FusionAttachment(Base):
    """A file a SIGNED-IN user attached to a Fusion conversation. The raw file is stored
    ENCRYPTED at rest (crypto.encrypt_file_in_place); the text extracted by
    file_tools.parse_file is kept ENCRYPTED in `parsed_text` so a chat turn injects it
    without re-reading the file. Account-owned + conversation-scoped (no cross-thread leak);
    soft-deleted with its conversation. `message_index` is NULL while the attachment is
    pending (uploaded before the turn) and stamped when that user turn is persisted."""
    __tablename__ = "fusion_attachments"

    id = Column(Integer, primary_key=True)
    conversation_id = Column(Integer, ForeignKey("fusion_conversations.id"),
                             nullable=False, index=True)
    account_id = Column(String(32), nullable=False, index=True)   # ownership double-check
    message_index = Column(Integer, nullable=True)                # set when the turn persists
    filename = Column(String(255), nullable=False)
    media_type = Column(String(100), nullable=True)
    kind = Column(String(16), nullable=False, default=FUSION_ATTACH_DOCUMENT,
                  server_default=FUSION_ATTACH_DOCUMENT)
    file_size = Column(Integer, nullable=False, default=0)
    content_hash = Column(String(64), nullable=True)              # sha256 (integrity / dedup)
    char_count = Column(Integer, nullable=False, default=0)       # length of parsed_text
    stored_path = Column(String(512), nullable=True)             # encrypted file on disk
    parsed_text = Column(Text, nullable=True)                    # ENCRYPTED extracted text
    status = Column(String(16), nullable=False, default=FUSION_ATTACH_READY,
                    server_default=FUSION_ATTACH_READY)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


# ---------------------------------------------------------------------------
# 市场情报周报 — the weekly market-intelligence report (additive; mirrors the
# 对账/AR additive table pattern). Three tables: the per-company watchlist (the
# paid INPUT), the SHARED weekly intel pool (collected once, reused by every
# customer that week — the COGS split), and the per-customer report summary.
# ---------------------------------------------------------------------------
class MIWatchlist(Base):
    """One row per company: what this customer wants the weekly 市场情报周报 scoped to.
    This is the report's INPUT (the equivalent of 'upload Excel' in the other products),
    configured once at onboarding and editable from the 市场情报 tab. The list fields are
    stored as JSON text. A dedicated table (not CompanyProfile.profile_json) so the weekly
    collection job can enumerate the distinct (platform×market×category) topics to search
    once across all customers."""
    __tablename__ = "mi_watchlists"
    __table_args__ = (UniqueConstraint("company_id", name="uq_mi_watchlist_company"),)

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    platforms = Column(Text, nullable=True)      # JSON list, e.g. ["amazon","temu"]
    markets = Column(Text, nullable=True)        # JSON list, e.g. ["US","DE"]
    category = Column(String(128), nullable=True)
    competitors = Column(Text, nullable=True)    # JSON list of brands / ASINs
    keywords = Column(Text, nullable=True)       # JSON list
    active = Column(Boolean, nullable=False, default=True, server_default="1")
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class MIIntelPool(Base):
    """The SHARED weekly intel artifact — collected ONCE per ISO week (Phase A), then
    sliced/personalized per customer (Phase B). `items_json` holds the recency-gated,
    whitelisted, bucketed, 【N】-anchored items + their source rows. One row per
    `period_label` (e.g. '2026-W25'); reused by every per-customer run that week, which
    is how the product avoids N web-search collections for N customers."""
    __tablename__ = "mi_intel_pool"
    __table_args__ = (UniqueConstraint("period_label", name="uq_mi_pool_period"),)

    id = Column(Integer, primary_key=True)
    period_label = Column(String(32), nullable=False, index=True)   # ISO week, e.g. 2026-W25
    status = Column(String(16), nullable=False, default="ready", server_default="ready")
    query_plan_version = Column(String(32), nullable=True)
    items_json = Column(Text, nullable=True)
    collected_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class MIReport(Base):
    """One 市场情报周报 run's result (customer-scoped). One row per (company, run),
    mirroring SettlementReport. `summary_json` holds the personalized report payload +
    its 【N】 source rows; the final report markdown lives in the run's memory snapshot /
    rendered PDF (same as 对账). `period_label` is the covered week."""
    __tablename__ = "mi_reports"
    __table_args__ = (UniqueConstraint("company_id", "run_id",
                                       name="uq_mi_report_company_run"),)

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    run_id = Column(Integer, ForeignKey("runs.id"), nullable=False, index=True)
    account_id = Column(String(32), nullable=True, index=True)   # loose ref accounts.id
    period_label = Column(String(32), nullable=True)
    summary_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class CashPositionSettings(Base):
    """One row per company: the editable assumptions + manual inputs the 现金位置/资金跑道
    capstone needs that the 跨境财务 hub CANNOT know. The hub is the source of the reconciled
    position; this is everything else (the seller's plans + their timing/FX assumptions). A
    dedicated table (not CompanyProfile.profile_json) so the scheduled cadence job can enumerate
    accounts that opted in, and so the structured blobs round-trip cleanly. All three JSON blobs
    are PROVISIONAL-defaulted by cash_templates until the seller edits them; every value is
    surfaced in the UI as an editable assumption. Mirrors MIWatchlist."""
    __tablename__ = "cash_position_settings"
    __table_args__ = (UniqueConstraint("company_id", name="uq_cash_settings_company"),)

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    # JSON blobs (Text): assumptions = {buffer_cny, fx_rate, horizon_weeks, lags:{...}};
    # manual_inputs = {restock:[...], supplier_terms, ad_budget, fixed_costs, duties, financing};
    # prefs = {trade_mode, cadence, delivery_channels:[...]}.
    assumptions = Column(Text, nullable=True)
    manual_inputs = Column(Text, nullable=True)
    prefs = Column(Text, nullable=True)
    active = Column(Boolean, nullable=False, default=False, server_default="0")
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class CashPositionReport(Base):
    """One 现金位置/资金跑道 run's result (customer-scoped), one row per (company, run),
    mirroring SettlementReport / MIReport. `summary_json` holds the deterministic engine output
    (position + runway + crunch + data_completeness + assumptions + 【N】 source rows); the final
    report markdown lives in the run's memory snapshot / rendered PDF. `bridge_ok` denormalizes
    the engine's per-week self-audit for the history list. Every figure is the engine's — no LLM
    writes a number."""
    __tablename__ = "cash_position_reports"
    __table_args__ = (UniqueConstraint("company_id", "run_id",
                                       name="uq_cash_report_company_run"),)

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    run_id = Column(Integer, ForeignKey("runs.id"), nullable=False, index=True)
    account_id = Column(String(32), nullable=True, index=True)   # loose ref accounts.id
    period_label = Column(String(32), nullable=True)
    summary_json = Column(Text, nullable=True)
    bridge_ok = Column(Boolean, nullable=False, default=True, server_default="1")
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class WorkflowToolReceipt(Base):
    """One durable execution slot per scoped workflow step and tool round."""
    __tablename__ = "workflow_tool_receipts"
    __table_args__ = (UniqueConstraint("scope_key", "action_hash", name="uq_tool_effect"),)
    scope_key = Column(String(64), primary_key=True)
    round_no = Column(Integer, primary_key=True)
    action_hash = Column(String(64), nullable=False)
    observation = Column(Text, nullable=True)  # NULL means the execution outcome is uncertain


class ExperienceConsent(Base):
    __tablename__ = "experience_consent"
    company_id = Column(Integer, ForeignKey("companies.id"), primary_key=True)
    enabled = Column(Boolean, nullable=False, default=False)


class ExperienceStep(Base):
    """Successful Fusion decision for which an owner can supply a correction."""
    __tablename__ = "experience_steps"
    run_id = Column(Integer, ForeignKey("runs.id"), primary_key=True)
    step = Column(String(100), primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    workflow = Column(String(32), nullable=False)
    model = Column(String(100), nullable=False)


class ExperiencePrinciple(Base):
    __tablename__ = "experience_principles"
    __table_args__ = (UniqueConstraint("company_id", "workflow", "step", "digest",
                                       name="uq_experience_principle"),)
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    workflow = Column(String(32), nullable=False)
    step = Column(String(100), nullable=False)
    digest = Column(String(64), nullable=False)
    content = Column(Text, nullable=False)  # encrypted JSON description and triples
    enabled = Column(Boolean, nullable=False, default=True)


class ExperienceCorrection(Base):
    __tablename__ = "experience_corrections"
    feedback_id = Column(Integer, ForeignKey("feedback.id"), primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    step = Column(String(100), nullable=False)
    state = Column(String(16), nullable=False)
    principle_id = Column(Integer, ForeignKey("experience_principles.id"), nullable=True)


class ExperienceUse(Base):
    __tablename__ = "experience_uses"
    run_id = Column(Integer, ForeignKey("runs.id"), primary_key=True)
    principle_id = Column(Integer, ForeignKey("experience_principles.id"), primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    helpful = Column(Boolean, nullable=True)  # set only by an explicit applied-principle rating


# ===========================================================================
# Daily operator — lasting items across uploads (design doc: "Daily operator: lasting
# items and the morning page"). The per-run worklists above stay the per-run detail;
# these tables hold what lasts across runs. Step 1 writes upload_coverage only; the
# ingest that fills operator_items / operator_item_events lands in step 2.
# ===========================================================================

# What an input file covers (coverage.KIND_*): a date range, or a complete list of
# everything outstanding as of `as_of` (应收 lists every unpaid invoice).
COVERAGE_RANGE = "range"
COVERAGE_COMPLETE = "complete"
COVERAGE_KINDS = (COVERAGE_RANGE, COVERAGE_COMPLETE)

# Lifecycle of a lasting item (design doc, "Matching and lifecycle").
ITEM_OPEN = "open"
ITEM_SNOOZED = "snoozed"
ITEM_DECIDED = "decided"
ITEM_OUT_OF_WINDOW = "out_of_window"
ITEM_HELD = "held"
ITEM_CLOSED_BY_DATA = "closed_by_data"
ITEM_STATES = (ITEM_OPEN, ITEM_SNOOZED, ITEM_DECIDED, ITEM_OUT_OF_WINDOW, ITEM_HELD,
               ITEM_CLOSED_BY_DATA)

ITEM_KEY_STRONG = "strong"   # identified by a reference (order / invoice / customer)
ITEM_KEY_WEAK = "weak"       # an aggregate per cause; never closes one by one


class UploadCoverage(Base):
    """One input file of one engine run: the dates its rows actually span, its row
    count and the SHA-256 of its plaintext bytes. Dates come from the parsed rows,
    never from the period label. Replaced as a set when a run is re-saved."""
    __tablename__ = "upload_coverage"
    __table_args__ = (UniqueConstraint("run_id", "role", name="uq_upload_coverage_run_role"),)

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    run_id = Column(Integer, ForeignKey("runs.id"), nullable=False, index=True)
    source_kind = Column(String(32), nullable=False)   # settlement|ar|threeflow|rebate|invoice|vatexempt
    coverage_kind = Column(String(16), nullable=False, default=COVERAGE_RANGE)
    role = Column(String(32), nullable=False)          # the engine's file role
    file_name = Column(String(255), nullable=True)
    date_from = Column(Date, nullable=True)
    date_to = Column(Date, nullable=True)
    as_of = Column(Date, nullable=True)                # complete lists only
    row_count = Column(Integer, nullable=False, default=0)
    dated_rows = Column(Integer, nullable=False, default=0)
    digest = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class OperatorItem(Base):
    """One lasting money problem, kept across uploads: first/last seen, current amount,
    state and the seller's decision. Amounts stay in their own currency and are never
    summed across sources (one order can appear in 对账, 三流合一 and 退税 at once)."""
    __tablename__ = "operator_items"
    __table_args__ = (UniqueConstraint("company_id", "source_kind", "item_key",
                                       name="uq_operator_item_key"),
                      Index("ix_operator_items_company_state", "company_id", "state"))

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    account_id = Column(String(32), nullable=True, index=True)   # loose ref accounts.id
    source_kind = Column(String(32), nullable=False)
    item_key = Column(String(255), nullable=False)
    key_strength = Column(String(8), nullable=False, default=ITEM_KEY_STRONG)
    cause = Column(String(64), nullable=True)
    ref = Column(String(128), nullable=True)
    severity = Column(String(8), nullable=True)
    event_date = Column(Date, nullable=True)
    deadline = Column(Date, nullable=True)
    amount_first = Column(Numeric(14, 2), nullable=False, default=0)
    amount_now = Column(Numeric(14, 2), nullable=False, default=0)
    currency = Column(String(8), nullable=True)
    state = Column(String(16), nullable=False, default=ITEM_OPEN)
    first_seen_run_id = Column(Integer, ForeignKey("runs.id"), nullable=True)
    last_seen_run_id = Column(Integer, ForeignKey("runs.id"), nullable=True)
    held_by_run_id = Column(Integer, ForeignKey("runs.id"), nullable=True)  # the held batch
    first_seen_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    last_seen_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    closed_at = Column(DateTime, nullable=True)
    last_covered_to = Column(Date, nullable=True)   # coverage end of the run that last saw it
    snooze_until = Column(Date, nullable=True)
    decision = Column(String(48), nullable=True)
    decided_at = Column(DateTime, nullable=True)
    latest_row_ref = Column(String(64), nullable=True)  # "<worklist table>:<row id>"


class OperatorItemEvent(Base):
    """Append-only history of a lasting item (new, seen, amount_changed, closed_by_data,
    out_of_window, reopened, held, snoozed, decided). The first table of the action
    ledger: every automatic closure names the run that caused it."""
    __tablename__ = "operator_item_events"

    id = Column(Integer, primary_key=True)
    item_id = Column(Integer, ForeignKey("operator_items.id"), nullable=False, index=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    run_id = Column(Integer, ForeignKey("runs.id"), nullable=True)
    at = Column(DateTime, default=datetime.utcnow, nullable=False)
    kind = Column(String(24), nullable=False)
    amount = Column(Numeric(14, 2), nullable=True)
    actor = Column(String(8), nullable=False, default="system")   # system | user
    note = Column(Text, nullable=True)


# ===========================================================================
# AI 获客 — winning more customers for products the seller already sells (design doc:
# "AI 获客: design of the first six features"). Migration 0024 creates all seven tables at
# once: 产品成本表 (acq_products), 广告词清理 (acq_search_terms), 流失诊断 (acq_traffic), Listing
# 改进 (acq_drafts), 达人利润榜 (acq_creator_orders), 邀请与样品跟进 (acq_creators, acq_drafts)
# and 本周行动 (acq_actions).
# Amounts stay in the product's own currency and are never added across currencies.
# ===========================================================================
ACQ_DRAFT_SAVED = "saved"          # what the seller typed in; nothing written yet
ACQ_DRAFT_WRITING = "writing"
ACQ_DRAFT_OPEN = "draft"
ACQ_DRAFT_USED = "used"            # the seller put it on the platform
ACQ_LISTING = "listing"            # a kind of draft, and of action when it goes live
ACQ_FACTS = "facts"                # a kind of draft: what messages about a product may say
ACQ_PICTURES = "pictures"          # the same: a product's photos and what the seller said about them
ACQ_VIDEOS = "videos"              # the same: a product's clips and the videos made for each store
ACQ_PRODUCT = "product"            # the same: a product added on 商品素材, not in the 产品成本表
ACQ_CHAT = "chat"                  # the same: one question of 聊天 with its answer (chat.py)
ACQ_ACTION_OPEN = "open"
ACQ_ACTION_DONE = "done"            # the seller made the change on the platform
ACQ_ACTION_DECLINED = "declined"
ACQ_ACTION_LATER = "later"          # hidden until snooze_until
ACQ_SOURCE_ADS = "ads"
ACQ_SOURCE_PRODUCTS = "products"
ACQ_SOURCE_QUERIES = "queries"
ACQ_CREATOR_TO_CONTACT = "to_contact"      # the others are in acq_outreach_engine


class AcqProduct(Base):
    """产品成本表: one row per product per platform, typed in or imported by the seller. A
    NULL cost means "not filled in": the product then gets no limit and no verdict, and
    `acq_costs` names what is missing. `costs_at` is when the seller last saved or
    imported the costs, so an old sheet can be flagged."""
    __tablename__ = "acq_products"
    __table_args__ = (UniqueConstraint("company_id", "platform", "product_id", "sku",
                                       name="uq_acq_product"),)

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    platform = Column(String(16), nullable=False)       # an acquisition_packs/ key
    product_id = Column(String(64), nullable=False)     # ASIN / TikTok 商品 ID
    sku = Column(String(128), nullable=False, default="")
    name = Column(String(255), nullable=False, default="")
    currency = Column(String(8), nullable=False)
    price = Column(Numeric(14, 2), nullable=True)           # after discounts
    product_cost = Column(Numeric(14, 2), nullable=True)
    shipping_cost = Column(Numeric(14, 2), nullable=True)   # shipping + fulfilment, per order
    fee_pct = Column(Numeric(6, 3), nullable=True)          # platform fee, % of price
    keep_profit = Column(Numeric(14, 2), nullable=True)     # what the seller wants to keep
    refund_pct = Column(Numeric(6, 3), nullable=True)       # NULL = unknown, treated as 0
    stock = Column(Integer, nullable=True)
    commission_pct = Column(Numeric(6, 3), nullable=True)   # TikTok: what creators are paid
    creator_share_pct = Column(Numeric(6, 3), nullable=True)  # TikTok: % of sales by creators
    costs_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class AcqSearchTerm(Base):
    """One search term over one period: a day of an ad report (`source` = ads), or a week of
    the search query report (`source` = queries, whose market totals sit in `market_json`).
    `source` = products is a row of the advertised product report: which product an ad group
    sells, with the SKU in `term`. Rows of both ad reports keep {country, as_of} in
    `market_json`; `as_of` is the last day of their file. `row_key` identifies the row, so
    uploading the same days again replaces them."""
    __tablename__ = "acq_search_terms"
    __table_args__ = (UniqueConstraint("company_id", "row_key", name="uq_acq_search_term"),)

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    platform = Column(String(16), nullable=False)
    source = Column(String(16), nullable=False)
    row_key = Column(String(64), nullable=False)
    date_from = Column(Date, nullable=False)
    date_to = Column(Date, nullable=False)
    campaign = Column(String(255), nullable=True)
    ad_group = Column(String(255), nullable=True)
    targeting = Column(String(255), nullable=True)
    match_type = Column(String(32), nullable=True)
    term = Column(String(512), nullable=False)
    product_id = Column(String(64), nullable=True)
    impressions = Column(Integer, nullable=True)
    clicks = Column(Integer, nullable=True)
    orders = Column(Integer, nullable=True)
    spend = Column(Numeric(14, 2), nullable=True)
    sales = Column(Numeric(14, 2), nullable=True)
    currency = Column(String(8), nullable=True)
    market_json = Column(Text, nullable=True)
    digest = Column(String(64), nullable=True)          # the upload it came from
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class AcqTraffic(Base):
    """One product's visits and units over the period the seller says a traffic report covers."""
    __tablename__ = "acq_traffic"
    __table_args__ = (UniqueConstraint("company_id", "platform", "product_id", "sku",
                                       "date_from", "date_to", name="uq_acq_traffic"),)

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    platform = Column(String(16), nullable=False)
    product_id = Column(String(64), nullable=False)
    sku = Column(String(128), nullable=False, default="")
    date_from = Column(Date, nullable=False)
    date_to = Column(Date, nullable=False)
    sessions = Column(Integer, nullable=True)
    page_views = Column(Integer, nullable=True)
    units = Column(Integer, nullable=True)
    buy_button_pct = Column(Numeric(6, 3), nullable=True)
    sales = Column(Numeric(14, 2), nullable=True)
    currency = Column(String(8), nullable=True)
    digest = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class AcqCreatorOrder(Base):
    """One SKU line of one creator order. `settlement_status` keeps the platform's own word;
    only settled lines count towards a verdict."""
    __tablename__ = "acq_creator_orders"
    __table_args__ = (UniqueConstraint("company_id", "platform", "order_id", "sku",
                                       name="uq_acq_creator_order"),
                      Index("ix_acq_creator_orders_company_creator", "company_id", "creator"))

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    platform = Column(String(16), nullable=False)
    order_id = Column(String(64), nullable=False)
    sku = Column(String(128), nullable=False, default="")
    product_id = Column(String(64), nullable=True)
    creator = Column(String(128), nullable=False)
    content_id = Column(String(64), nullable=True)
    content_type = Column(String(32), nullable=True)
    ordered_on = Column(Date, nullable=True)
    price = Column(Numeric(14, 2), nullable=True)
    quantity = Column(Integer, nullable=False, default=0)
    refunded_quantity = Column(Integer, nullable=False, default=0)
    commission_pct = Column(Numeric(6, 3), nullable=True)
    commission_amount = Column(Numeric(14, 2), nullable=True)
    settlement_status = Column(String(32), nullable=True)
    currency = Column(String(8), nullable=True)
    digest = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class AcqCreator(Base):
    """One creator and where the seller stands with them, from first contact to samples.
    `product_id`, `currency` and `updated_at` belong to `samples`, the total the seller
    entered for 达人利润榜; the product of an invitation is on its draft. `note` is encrypted
    when the install has keys. The cost of a sample comes from the cost sheet, so
    `sample_cost` stays empty."""
    __tablename__ = "acq_creators"
    __table_args__ = (UniqueConstraint("company_id", "platform", "handle",
                                       name="uq_acq_creator"),)

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    platform = Column(String(16), nullable=False)
    handle = Column(String(128), nullable=False)
    state = Column(String(24), nullable=False, default=ACQ_CREATOR_TO_CONTACT)
    product_id = Column(String(64), nullable=True)
    commission_pct = Column(Numeric(6, 3), nullable=True)
    reminders = Column(Integer, nullable=False, default=0)
    last_contact_on = Column(Date, nullable=True)
    samples = Column(Integer, nullable=False, default=0)
    sample_cost = Column(Numeric(14, 2), nullable=True)
    currency = Column(String(8), nullable=True)
    sample_delivered_on = Column(Date, nullable=True)
    note = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class AcqDraft(Base):
    """Text a model drafted for the seller to edit and copy: a listing or a message to a
    creator. `facts_json` (what it was written from, reviews included), `body` and
    `edited_body` are encrypted like Fusion messages. The app never sends one; `used_at` is
    the seller marking it 已发送 / 已上线. `audit_warning` is why the last attempt failed."""
    __tablename__ = "acq_drafts"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    run_id = Column(Integer, ForeignKey("runs.id"), nullable=True)      # records the model cost
    creator_id = Column(Integer, ForeignKey("acq_creators.id"), nullable=True, index=True)
    platform = Column(String(16), nullable=False)
    product_id = Column(String(64), nullable=True)
    # listing | invite | reminder | checkin | facts | pictures | product (商品素材: one the
    # seller added there) | ideas (发现新品: a list of rising searches) | chat (聊天: a question)
    kind = Column(String(16), nullable=False)
    state = Column(String(16), nullable=False, default=ACQ_DRAFT_OPEN)
    facts_json = Column(Text, nullable=True)
    body = Column(Text, nullable=True)
    edited_body = Column(Text, nullable=True)
    audit_warning = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    used_at = Column(DateTime, nullable=True)


class AcqAction(Base):
    """One suggestion of 本周行动 and what the seller did with it. `baseline_json` holds the
    figures at the moment it was done; 效果追踪 compares later files with them on every
    request, so `outcome_json` stays empty."""
    __tablename__ = "acq_actions"
    __table_args__ = (UniqueConstraint("company_id", "action_key", name="uq_acq_action"),)

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    action_key = Column(String(64), nullable=False)
    platform = Column(String(16), nullable=False)
    product_id = Column(String(64), nullable=True)
    kind = Column(String(32), nullable=False)
    subject = Column(String(512), nullable=True)
    state = Column(String(16), nullable=False, default=ACQ_ACTION_OPEN)
    stake = Column(Numeric(14, 2), nullable=True)
    currency = Column(String(8), nullable=True)
    suggestion_json = Column(Text, nullable=True)
    baseline_json = Column(Text, nullable=True)
    outcome_json = Column(Text, nullable=True)
    snooze_until = Column(Date, nullable=True)
    decided_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)


# ===========================================================================
# 发现新品 — finding new products worth selling, a part of 获客. Migration 0025 creates all
# four tables at once: 候选清单 (disc_candidates), 需求走势和预测 (disc_trend_points,
# disc_forecasts) and Amazon 市场检查 (disc_market_rows). The lists of 找点子
# are acq_drafts of kind "ideas".
# A candidate is not a product yet, so it has no ASIN and cannot live in acq_products.
# ===========================================================================
DISC_CANDIDATE = "candidate"       # on the 候选清单
DISC_REJECTED = "rejected"         # a suggested word the seller does not want to see again
DISC_SOURCE_OWN = "own"            # the seller's own idea
DISC_SOURCE_TRENDS = "trends"      # a rising search of 找点子
DISC_IDEAS = "ideas"               # a kind of acq_drafts: one list of rising searches


class DiscCandidate(Base):
    """One product idea and what the seller knows about it. A NULL figure means "not filled
    in": `disc_candidates` then says 还不知道 and names it. `freight_cost` is paid before the
    first sale and `delivery_cost` only when something sells; together they are the
    `shipping_cost` of 产品成本表. The `*_json` columns belong to later steps: the answers of
    能不能卖, figures Amazon shows only on screen, and the plan of the test sale."""
    __tablename__ = "disc_candidates"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    platform = Column(String(16), nullable=False)       # an acquisition_packs/ key
    country = Column(String(8), nullable=False)
    source = Column(String(16), nullable=False, default=DISC_SOURCE_OWN)
    state = Column(String(16), nullable=False, default=DISC_CANDIDATE)
    name = Column(String(255), nullable=False)
    branded = Column(Boolean, nullable=False)           # sold under the seller's own brand
    words = Column(Text, nullable=True)                 # what buyers search for, one per line
    currency = Column(String(8), nullable=False)
    price = Column(Numeric(14, 2), nullable=True)
    similar_prices = Column(Text, nullable=True)        # JSON list, read off Amazon by hand
    product_cost = Column(Numeric(14, 2), nullable=True)
    freight_cost = Column(Numeric(14, 2), nullable=True)
    delivery_cost = Column(Numeric(14, 2), nullable=True)
    fee_pct = Column(Numeric(6, 3), nullable=True)
    keep_profit = Column(Numeric(14, 2), nullable=True)
    refund_pct = Column(Numeric(6, 3), nullable=True)   # NULL = unknown, treated as 0
    click_cost = Column(Numeric(14, 2), nullable=True)  # what one ad click may cost
    first_batch = Column(Integer, nullable=True)        # units
    one_off_cost = Column(Numeric(14, 2), nullable=True)
    lead_weeks = Column(Integer, nullable=True)         # until the stock can be sold
    product_id = Column(String(64), nullable=True)      # the ASIN, once it is listed
    rules_json = Column(Text, nullable=True)
    market_json = Column(Text, nullable=True)
    test_json = Column(Text, nullable=True)
    costs_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class DiscTrendPoint(Base):
    """One week of one search word in a Google Trends file, on that file's own 0-100 scale.
    A new file replaces all weeks of its word: two files are never on the same scale."""
    __tablename__ = "disc_trend_points"
    __table_args__ = (UniqueConstraint("company_id", "country", "property", "term", "week",
                                       name="uq_disc_trend_point"),)

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    country = Column(String(8), nullable=False)
    property = Column(String(16), nullable=False)       # web search or Google Shopping
    term = Column(String(255), nullable=False)
    week = Column(Date, nullable=False)                 # its first day
    value = Column(Integer, nullable=False)
    digest = Column(String(64), nullable=True)          # the upload it came from
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class DiscForecast(Base):
    """A forecast as it was shown, kept so that a later file can prove it right or wrong. The
    level and its range are multiples of the level in `last_week`, which holds on any scale."""
    __tablename__ = "disc_forecasts"
    __table_args__ = (UniqueConstraint("company_id", "country", "property", "term",
                                       "last_week", "target_week", name="uq_disc_forecast"),)

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    country = Column(String(8), nullable=False)
    property = Column(String(16), nullable=False)
    term = Column(String(255), nullable=False)
    last_week = Column(Date, nullable=False)            # the newest week it was made from
    target_week = Column(Date, nullable=False)
    label = Column(String(16), nullable=False)
    method = Column(String(16), nullable=False)
    level = Column(Numeric(10, 4), nullable=False)
    low = Column(Numeric(10, 4), nullable=False)
    high = Column(Numeric(10, 4), nullable=False)
    tries = Column(Integer, nullable=False)
    wins = Column(Integer, nullable=False)              # tries the seasonal way was closer
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class DiscMarketRow(Base):
    """One line of an Amazon Opportunity Explorer file for a candidate: a product or a search
    term of the niche (`kind`), with what Amazon counted over the past 360 days."""
    __tablename__ = "disc_market_rows"
    __table_args__ = (UniqueConstraint("company_id", "candidate_id", "kind", "row_key",
                                       name="uq_disc_market_row"),)

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    candidate_id = Column(Integer, ForeignKey("disc_candidates.id"), nullable=False, index=True)
    kind = Column(String(16), nullable=False)
    row_key = Column(String(64), nullable=False)
    name = Column(String(512), nullable=False)          # product name or search term
    product_id = Column(String(64), nullable=True)
    brand = Column(String(255), nullable=True)
    launched_on = Column(Date, nullable=True)
    searches = Column(Integer, nullable=True)
    clicks = Column(Integer, nullable=True)
    click_share_pct = Column(Numeric(6, 3), nullable=True)
    conversion_pct = Column(Numeric(6, 3), nullable=True)
    price = Column(Numeric(14, 2), nullable=True)
    currency = Column(String(8), nullable=True)
    extra_json = Column(Text, nullable=True)
    as_of = Column(Date, nullable=True)                 # "Last updated on" in the file
    digest = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


# ===========================================================================
# 使用记录 — what the owner of the site may see about each account (docs/usage-records.md).
# Migration 0026 creates all four tables. usage.py writes the first three and sales_totals.py
# the last. They hold no text a seller typed, no file or product name, no buyer and no key, and
# nothing at all for an account that has not seen the notice or has switched recording off.
# ===========================================================================
USAGE_PAGE = "page"                # the seller opened a page
USAGE_ACTION = "action"            # the seller did something: an entry of usage.yaml
USAGE_RUN = "run"                  # work in the background ended (runs.kind), also on a schedule
USAGE_ERROR = "error"              # a request of no action failed inside the app
USAGE_KINDS = (USAGE_PAGE, USAGE_ACTION, USAGE_RUN, USAGE_ERROR)


class UsageChoice(Base):
    """What one account was told and chose, append-only: the newest row is in force. No row, or
    one of an older notice, means that nothing is recorded."""
    __tablename__ = "usage_choices"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    notice = Column(String(16), nullable=False)         # the version of the notice they saw
    recording = Column(Boolean, nullable=False)
    place = Column(String(16), nullable=False)          # signup | notice | settings
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class UsageEvent(Base):
    """One thing that happened. `name` is a key of usage.yaml, the address of a page, or
    runs.kind. Files are counted and weighed and their kinds noted, never named."""
    __tablename__ = "usage_events"
    __table_args__ = (Index("ix_usage_events_company_day", "company_id", "day"),
                      Index("ix_usage_events_day", "day"))

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    kind = Column(String(8), nullable=False)            # USAGE_KINDS
    name = Column(String(64), nullable=False)
    ok = Column(Boolean, nullable=False, default=True)
    status = Column(Integer, nullable=True)             # the answer's HTTP status
    reason = Column(String(64), nullable=True)          # the app's own code, or an exception's class
    took_ms = Column(Integer, nullable=True)
    files = Column(Integer, nullable=True)
    file_bytes = Column(BigInteger, nullable=True)      # the size of the whole request
    file_kinds = Column(String(255), nullable=True)     # of usage.yaml, or file endings
    day = Column(Date, nullable=False)                  # the seller's day (APP_TIMEZONE)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class UsageModelCall(Base):
    """One answer of a model that was paid for. `cost_cny` is at catalogue prices and NULL when
    the catalogue has no price for the model: unknown, not free."""
    __tablename__ = "usage_model_calls"
    __table_args__ = (Index("ix_usage_model_calls_company_day", "company_id", "day"),
                      Index("ix_usage_model_calls_day", "day"))

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False)
    work = Column(String(32), nullable=False)           # runs.kind, or the kind of draft
    provider = Column(String(32), nullable=True)        # NULL when several answered together
    model = Column(String(64), nullable=False)
    own_key = Column(Boolean, nullable=False, default=False)    # paid by the seller's own key
    input_tokens = Column(Integer, nullable=False, default=0)
    output_tokens = Column(Integer, nullable=False, default=0)
    cost_cny = Column(Numeric(12, 6), nullable=True)
    day = Column(Date, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class SalesTotal(Base):
    """What one kind of file says an account sold in one month (or in the period of a traffic
    report, which has no days). `source` says which sales the file knows of. Two sources see the
    same orders, so they are never added up. NULL means that the file does not say."""
    __tablename__ = "sales_totals"
    __table_args__ = (UniqueConstraint("company_id", "source", "platform", "currency",
                                       "date_from", "date_to", name="uq_sales_total"),)

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    source = Column(String(16), nullable=False)         # a key of `sources` in usage.yaml
    platform = Column(String(32), nullable=False)
    currency = Column(String(8), nullable=False)
    month = Column(Date, nullable=True)                 # its first day; NULL for a period
    date_from = Column(Date, nullable=False)            # the first and last day with a figure
    date_to = Column(Date, nullable=False)
    sales = Column(Numeric(16, 2), nullable=True)
    orders = Column(Integer, nullable=True)
    units = Column(Integer, nullable=True)
    refunds = Column(Numeric(16, 2), nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)


# ===========================================================================
# One server for several sellers. Migration 0027 creates all three tables at once, so that the
# approved test baseline is renewed once. access.py writes the first, support.py the second; nothing
# writes the third yet. All belong to an account and go with it (account_data.py).
# ===========================================================================
LINK_INVITE = "invite"             # its address may create an account
LINK_RESET = "reset"               # its account may set a new password
LINK_FORGOT = "forgot"             # the same, asked for on the sign-in page and sent by email


class AccountLink(Base):
    """A one-time link to join or to set a new password. Its secret is shown or mailed once and
    only the SHA-256 hash is kept. Which links work: access._works."""
    __tablename__ = "account_links"

    id = Column(Integer, primary_key=True)
    kind = Column(String(16), nullable=False)           # LINK_INVITE | LINK_RESET | LINK_FORGOT
    email = Column(String(320), nullable=False, index=True)         # in lower case
    account_id = Column(String(32), nullable=True, index=True)      # of an invitation: once used
    token_hash = Column(String(64), nullable=False, unique=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)
    cancelled_at = Column(DateTime, nullable=True)      # withdrawn, or the password changed
    mailed_at = Column(DateTime, nullable=True)         # the mail server took it from the app


MESSAGE_UNSENT = "unsent"          # in `page` of an answer that the owner has not sent yet


class SupportMessage(Base):
    """What a seller writes to the owner of the site, and the answers (support.py). One
    conversation per account. The texts are encrypted like those of the chats. `body` is what the
    seller reads or wrote; `translation` is the English beside it: made by a model for a message,
    typed by the owner for an answer."""
    __tablename__ = "support_messages"

    id = Column(Integer, primary_key=True)
    account_id = Column(String(32), nullable=False, index=True)
    from_owner = Column(Boolean, nullable=False, default=False)
    body = Column(Text, nullable=False)
    translation = Column(Text, nullable=True)
    page = Column(String(64), nullable=True)            # where the seller was
    error_code = Column(String(64), nullable=True)      # the app's own code, never its text
    read_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class TermsAcceptance(Base):
    """Which version of the terms of use an account accepted, and when (terms.py). Append-only: the
    newest row is in force."""
    __tablename__ = "terms_acceptances"

    id = Column(Integer, primary_key=True)
    account_id = Column(String(32), nullable=False, index=True)
    version = Column(String(16), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


# The states of a goal the seller gave the agent (agent.py).
AGENT_WORKING = "working"           # a thread of one process works on it
AGENT_WAITING = "waiting"           # for the seller's answer to one question
AGENT_PAUSED = "paused"             # until the seller says go on
AGENT_DONE = "done"
AGENT_STOPPED = "stopped"           # by the seller
AGENT_FAILED = "failed"


class AgentGoal(Base):
    """One goal the seller gave the agent, with every step, question and answer. What was typed,
    found and written is encrypted like the chat. Nothing about a goal is kept in memory: it
    waits here for an answer, also over a restart, and any process may go on with it."""
    __tablename__ = "agent_goals"

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    account_id = Column(String(32), nullable=False, index=True)
    state = Column(String(16), nullable=False, default=AGENT_WORKING)
    version = Column(Integer, nullable=False, default=0)    # every change adds one
    goal = Column(Text, nullable=False)
    record = Column(Text, nullable=False)               # what the page shows: steps, question, report
    memory = Column(Text, nullable=False)               # what the agent needs to go on
    cost_micros = Column(Integer, nullable=False, default=0)        # millionths of a US dollar
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    finished_at = Column(DateTime, nullable=True)


class AgentDay(Base):
    """What the agent of one account has spent on models on one day of the seller. Booked before a
    call leaves and corrected after it, so the limit of the day holds over all processes."""
    __tablename__ = "agent_days"
    __table_args__ = (UniqueConstraint("company_id", "day", name="uq_agent_day"),)

    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=False, index=True)
    day = Column(Date, nullable=False)
    spent_micros = Column(Integer, nullable=False, default=0)
