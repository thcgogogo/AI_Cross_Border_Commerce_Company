"""Open-source cleanup: drop the hosted-SaaS tables and columns

The project is now a self-hosted framework for one seller, so the schema that
served plans, balances, payments, the desktop daemon, the support desk, product
analytics and the anonymous Fusion teaser goes:

  tables   agent_run, agent_install, agent_catalog, devices, fapiao_requests,
           subscriptions, recon_reports (the old payment-provider bill check, not
           对账's settlement_reports), orders, platform_spend, platform_breaker,
           support_requests, lifecycle_events, events, anon_fusion_usage
  columns  accounts: the gateway-key, balance, usage and cap columns, report_credits
           runs: credit_funded, origin, device_id
           scheduled_jobs: budget_cny
           fusion_conversations: model_tier

Look first, like 0002-0019: each object is dropped only if it is there, so this
runs on a database built by any earlier version (Alembic-built, or the SQLite file
older versions built at boot with create_all). Tables go children-first; indexes on
a retired column go before the column; on SQLite a column is dropped by rebuilding
the table (batch mode), quoting the bare-word text defaults older versions wrote
(DEFAULT report) so the rebuilt table is valid. Postgres keeps an enum type after
its table is dropped, so the retired types are dropped explicitly.

agent_team.db holds the same two lists for the SQLite boot path, and
tests/test_migration_0020.py keeps them equal. The lists here are a frozen copy, so
this migration never depends on application code that later changes.

downgrade() recreates the structure only (empty tables; columns nullable or with a
default). The rows upgrade() dropped are not restored.

Revision ID: 0020_oss_drop_business
Revises: 0019_cash_position
Create Date: 2026-12-06
"""
import re

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "0020_oss_drop_business"
down_revision = "0019_cash_position"
branch_labels = None
depends_on = None

# Children before parents (agent_run → agent_catalog, fapiao_requests → orders).
RETIRED_TABLES = (
    "agent_run", "agent_install", "agent_catalog", "devices",
    "fapiao_requests", "subscriptions", "recon_reports", "orders",
    "platform_spend", "platform_breaker", "support_requests",
    "lifecycle_events", "events", "anon_fusion_usage",
)
RETIRED_COLUMNS = {
    "accounts": ("key_hash", "key_prefix", "key_last4", "models_json",
                 "balance_yuan", "spent_yuan", "requests", "usage_json",
                 "rpm_limit", "daily_cap_yuan", "report_credits"),
    "runs": ("credit_funded", "origin", "device_id"),
    "scheduled_jobs": ("budget_cny",),
    "fusion_conversations": ("model_tier",),
}
# Postgres enum types that only the retired tables used.
RETIRED_ENUM_TYPES = (
    "order_type", "order_status", "sub_status", "fapiao_status",
    "device_status", "agent_run_status", "lifecycle_kind", "event_name",
)

_BARE_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_SQL_CONSTANTS = {"NULL", "TRUE", "FALSE",
                  "CURRENT_TIME", "CURRENT_DATE", "CURRENT_TIMESTAMP"}


def _quote_bare_default(inspector, table, column_info):
    """Older versions added SQLite columns with an unquoted text default (DEFAULT
    report), which SQLite reads as the string 'report'. A rebuilt table would render
    it as DEFAULT (report), an expression SQLite rejects, so quote it."""
    default = column_info.get("default")
    if (isinstance(default, str) and _BARE_WORD.fullmatch(default)
            and default.upper() not in _SQL_CONSTANTS):
        column_info["default"] = f"'{default}'"


def upgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    live = set(insp.get_table_names())

    for table in RETIRED_TABLES:
        if table in live:
            op.drop_table(table)

    for table, retired in RETIRED_COLUMNS.items():
        if table not in live:
            continue
        have = {c["name"] for c in insp.get_columns(table)}
        gone = [c for c in retired if c in have]
        if not gone:
            continue
        for ix in insp.get_indexes(table):
            if ix.get("duplicates_constraint"):
                continue  # Postgres drops a constraint's index with its column
            if set(ix.get("column_names") or ()) & set(gone):
                op.drop_index(ix["name"], table_name=table)
        if f"_alembic_tmp_{table}" in live:
            op.drop_table(f"_alembic_tmp_{table}")  # left by an interrupted SQLite rebuild
        with op.batch_alter_table(table, reflect_kwargs={
                "listeners": [("column_reflect", _quote_bare_default)]}) as batch:
            for column in gone:
                batch.drop_column(column)

    if bind.dialect.name == "postgresql":
        for name in RETIRED_ENUM_TYPES:
            op.execute(f"DROP TYPE IF EXISTS {name}")


def downgrade():
    """Recreate the retired structure, empty. The rows upgrade() dropped are gone."""
    insp = sa.inspect(op.get_bind())
    live = set(insp.get_table_names())

    def create(table, *columns, indexes=()):
        if table in live:
            return
        op.create_table(table, *columns)
        for name, cols, unique in indexes:
            op.create_index(name, table, cols, unique=unique)

    def add(table, *columns, indexes=()):
        if table not in live:
            return
        have = {c["name"] for c in insp.get_columns(table)}
        new = [c for c in columns if c.name not in have]
        if new:
            with op.batch_alter_table(table) as batch:
                for column in new:
                    batch.add_column(column)
        existing = {ix["name"] for ix in insp.get_indexes(table)}
        for name, cols in indexes:
            if name not in existing:
                op.create_index(name, table, cols)

    create(
        "orders",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("order_no", sa.String(64), nullable=False),
        sa.Column("account_id", sa.String(32), nullable=False),
        sa.Column("type", sa.Enum("topup", "subscription", "single_report",
                                  name="order_type"), nullable=False),
        sa.Column("plan_code", sa.String(16)),
        sa.Column("amount_yuan", sa.Numeric(12, 2), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("provider_txn_id", sa.String(128)),
        sa.Column("status", sa.Enum("created", "paid", "failed", "refunded",
                                    name="order_status"), nullable=False),
        sa.Column("subject", sa.String(255)),
        sa.Column("refunded_yuan", sa.Numeric(12, 2), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("paid_at", sa.DateTime()),
        indexes=[("ix_orders_account_id", ["account_id"], False),
                 ("ix_orders_created_at", ["created_at"], False),
                 ("ix_orders_order_no", ["order_no"], True),
                 ("ix_orders_paid_at", ["paid_at"], False),
                 ("ix_orders_status", ["status"], False)],
    )
    create(
        "fapiao_requests",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("account_id", sa.String(32), nullable=False),
        sa.Column("order_id", sa.Integer(), sa.ForeignKey("orders.id"), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("tax_no", sa.String(32), nullable=False),
        sa.Column("email", sa.String(320)),
        sa.Column("status", sa.Enum("requested", "issued", "rejected",
                                    name="fapiao_status"), nullable=False),
        sa.Column("note", sa.String(255)),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        indexes=[("ix_fapiao_requests_account_id", ["account_id"], False),
                 ("ix_fapiao_requests_order_id", ["order_id"], False),
                 ("ix_fapiao_requests_status", ["status"], False)],
    )
    create(
        "subscriptions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("account_id", sa.String(32), nullable=False),
        sa.Column("plan_code", sa.String(16), nullable=False),
        sa.Column("status", sa.Enum("active", "past_due", "canceled",
                                    name="sub_status"), nullable=False),
        sa.Column("current_period_start", sa.DateTime(), nullable=False),
        sa.Column("current_period_end", sa.DateTime(), nullable=False),
        sa.Column("cancel_at_period_end", sa.Boolean(), nullable=False),
        sa.Column("renewal_order_no", sa.String(64)),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        indexes=[("ix_subscriptions_account_id", ["account_id"], True)],
    )
    create(
        "recon_reports",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("bill_date", sa.String(10), nullable=False),
        sa.Column("bill_rows", sa.Integer(), nullable=False),
        sa.Column("matched", sa.Integer(), nullable=False),
        sa.Column("mismatch_count", sa.Integer(), nullable=False),
        sa.Column("mismatches_json", sa.Text()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("provider", "bill_date", name="uq_recon_provider_date"),
    )
    create(
        "platform_spend",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("hour_bucket", sa.String(13), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("account_id", sa.String(32)),
        sa.Column("yuan", sa.Numeric(12, 4), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        indexes=[("ix_platform_spend_account_id", ["account_id"], False),
                 ("ix_platform_spend_created_at", ["created_at"], False),
                 ("ix_platform_spend_hour_bucket", ["hour_bucket"], False),
                 ("ix_platform_spend_provider", ["provider"], False)],
    )
    create(
        "platform_breaker",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(64), nullable=False, unique=True),
        sa.Column("tripped", sa.Boolean(), nullable=False),
        sa.Column("scope", sa.String(16)),
        sa.Column("reason", sa.String(255)),
        sa.Column("tripped_at", sa.DateTime()),
        sa.Column("cleared_at", sa.DateTime()),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    create(
        "devices",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("account_id", sa.String(32), nullable=False),
        sa.Column("name", sa.String(128)),
        sa.Column("platform", sa.String(32)),
        sa.Column("token_hash", sa.String(64)),
        sa.Column("pairing_code_hash", sa.String(64)),
        sa.Column("pairing_expires_at", sa.DateTime()),
        sa.Column("status", sa.Enum("pending", "active", "revoked",
                                    name="device_status"), nullable=False),
        sa.Column("last_seen_at", sa.DateTime()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        indexes=[("ix_devices_account_id", ["account_id"], False),
                 ("ix_devices_token_hash", ["token_hash"], False)],
    )
    create(
        "agent_catalog",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("agent_id", sa.String(64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("name_cn", sa.String(128)),
        sa.Column("manifest_json", sa.Text()),
        sa.Column("content_hash", sa.String(71)),
        sa.Column("published", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("agent_id", "version", name="uq_agent_catalog_agent_version"),
        indexes=[("ix_agent_catalog_agent_id", ["agent_id"], False),
                 ("ix_agent_catalog_content_hash", ["content_hash"], False)],
    )
    create(
        "agent_install",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("account_id", sa.String(32), nullable=False),
        sa.Column("agent_id", sa.String(64), nullable=False),
        sa.Column("pinned_version", sa.Integer()),
        sa.Column("active", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("account_id", "agent_id", name="uq_agent_install_account_agent"),
        indexes=[("ix_agent_install_account_id", ["account_id"], False),
                 ("ix_agent_install_agent_id", ["agent_id"], False)],
    )
    create(
        "agent_run",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("runs.id")),
        sa.Column("device_id", sa.String(32)),
        sa.Column("account_id", sa.String(32)),
        sa.Column("agent_catalog_id", sa.Integer(), sa.ForeignKey("agent_catalog.id")),
        sa.Column("agent_id", sa.String(64)),
        sa.Column("manifest_hash", sa.String(71)),
        sa.Column("status", sa.Enum("running", "succeeded", "failed", "stopped",
                                    name="agent_run_status"), nullable=False),
        sa.Column("cost_yuan", sa.Numeric(12, 4), nullable=False),
        sa.Column("report_summary", sa.Text()),
        sa.Column("report_sha256", sa.String(64)),
        sa.Column("report_bytes", sa.Integer()),
        sa.Column("deliverable_kind", sa.String(32)),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime()),
        indexes=[("ix_agent_run_account_id", ["account_id"], False),
                 ("ix_agent_run_agent_catalog_id", ["agent_catalog_id"], False),
                 ("ix_agent_run_agent_id", ["agent_id"], False),
                 ("ix_agent_run_device_id", ["device_id"], False),
                 ("ix_agent_run_run_id", ["run_id"], False)],
    )
    create(
        "support_requests",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("account_id", sa.String(32)),
        sa.Column("email", sa.String(320)),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("page", sa.String(64)),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        indexes=[("ix_support_requests_account_id", ["account_id"], False),
                 ("ix_support_requests_created_at", ["created_at"], False)],
    )
    create(
        "lifecycle_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("account_id", sa.String(32), nullable=False),
        sa.Column("kind", sa.Enum("welcome", "nudge_day3", "receipt",
                                  name="lifecycle_kind"), nullable=False),
        sa.Column("detail", sa.String(255)),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        indexes=[("ix_lifecycle_events_account_id", ["account_id"], False),
                 ("ix_lifecycle_events_kind", ["kind"], False)],
    )
    create(
        "events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("name", sa.Enum("page_view", "fusion_query", "phone_verified",
                                  "account_created", "report_dim",
                                  name="event_name"), nullable=False),
        sa.Column("account_id", sa.String(32)),
        sa.Column("anon_id", sa.String(64)),
        sa.Column("path", sa.String(255)),
        sa.Column("ip_hash", sa.String(64)),
        sa.Column("props", sa.Text()),
        indexes=[("ix_events_account_id", ["account_id"], False),
                 ("ix_events_anon_id", ["anon_id"], False),
                 ("ix_events_created_at", ["created_at"], False),
                 ("ix_events_name", ["name"], False),
                 ("ix_events_name_created", ["name", "created_at"], False)],
    )
    create(
        "anon_fusion_usage",
        sa.Column("anon_id", sa.String(64), primary_key=True),
        sa.Column("used", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )

    add(
        "accounts",
        sa.Column("key_hash", sa.String(64)),
        sa.Column("key_prefix", sa.String(32)),
        sa.Column("key_last4", sa.String(8)),
        sa.Column("models_json", sa.Text()),
        sa.Column("balance_yuan", sa.Numeric(12, 2)),
        sa.Column("spent_yuan", sa.Numeric(12, 2), nullable=False, server_default="0"),
        sa.Column("requests", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("usage_json", sa.Text()),
        sa.Column("rpm_limit", sa.Integer(), nullable=False, server_default="60"),
        sa.Column("daily_cap_yuan", sa.Numeric(12, 2)),
        sa.Column("report_credits", sa.Integer(), nullable=False, server_default="0"),
        indexes=[("ix_accounts_key_hash", ["key_hash"])],
    )
    add(
        "runs",
        sa.Column("credit_funded", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("origin", sa.String(16), nullable=False, server_default="cloud"),
        sa.Column("device_id", sa.String(32)),
        indexes=[("ix_runs_device_id", ["device_id"])],
    )
    add("scheduled_jobs", sa.Column("budget_cny", sa.Float()))
    add("fusion_conversations", sa.Column("model_tier", sa.String(16)))
