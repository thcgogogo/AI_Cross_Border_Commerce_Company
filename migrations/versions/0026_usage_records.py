"""使用记录: what was chosen, what happened, model calls, sales totals.

All four tables of the feature at once. Nothing is filled in from the past: an account is
recorded from the day it has seen the notice.
Frozen literals only (no imports of current constants), per project convention.
"""
import sqlalchemy as sa
from alembic import op

revision = "0026_usage_records"
down_revision = "0025_discover"
branch_labels = None
depends_on = None


def _create(name, *cols, indexes):
    """Create the table and its indexes unless it already exists (a SQLite install
    that booted the newer code first gets it from create_all)."""
    if sa.inspect(op.get_bind()).has_table(name):
        return
    op.create_table(
        name,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
        *cols)
    for label, columns in indexes.items():
        op.create_index("ix_" + name + "_" + label, name, list(columns))


def upgrade():
    text = lambda name, size, nullable=False: sa.Column(name, sa.String(size), nullable=nullable)
    whole = lambda name, nullable=True: sa.Column(name, sa.Integer(), nullable=nullable)
    yes_no = lambda name: sa.Column(name, sa.Boolean(), nullable=False)
    money = lambda name: sa.Column(name, sa.Numeric(16, 2), nullable=True)
    day = lambda name, nullable=False: sa.Column(name, sa.Date(), nullable=nullable)
    at = lambda name: sa.Column(name, sa.DateTime(), nullable=False)
    by_day = {"company_day": ("company_id", "day"), "day": ("day",)}

    _create(
        "usage_choices",
        text("notice", 16), yes_no("recording"), text("place", 16), at("created_at"),
        indexes={"company_id": ("company_id",)},
    )
    _create(
        "usage_events",
        text("kind", 8), text("name", 64), yes_no("ok"), whole("status"),
        text("reason", 64, True), whole("took_ms"), whole("files"),
        sa.Column("file_bytes", sa.BigInteger(), nullable=True), text("file_kinds", 255, True),
        day("day"), at("created_at"),
        indexes=by_day,
    )
    _create(
        "usage_model_calls",
        text("work", 32), text("provider", 32, True), text("model", 64), yes_no("own_key"),
        whole("input_tokens", False), whole("output_tokens", False),
        sa.Column("cost_cny", sa.Numeric(12, 6), nullable=True),
        day("day"), at("created_at"),
        indexes=by_day,
    )
    _create(
        "sales_totals",
        text("source", 16), text("platform", 32), text("currency", 8), day("month", True),
        day("date_from"), day("date_to"), money("sales"), whole("orders"), whole("units"),
        money("refunds"), at("updated_at"),
        sa.UniqueConstraint("company_id", "source", "platform", "currency", "date_from",
                            "date_to", name="uq_sales_total"),
        indexes={"company_id": ("company_id",)},
    )


def downgrade():
    for table in ("sales_totals", "usage_model_calls", "usage_events", "usage_choices"):
        op.drop_table(table)
