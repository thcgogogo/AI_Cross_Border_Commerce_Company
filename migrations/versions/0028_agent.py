"""The agent of 聊天: its goals with every step, and what it spent on each day.

Two new tables. Nothing is filled in and no existing table changes.
Frozen literals only (no imports of current constants), per project convention.
"""
import sqlalchemy as sa
from alembic import op

revision = "0028_agent"
down_revision = "0027_account_access"
branch_labels = None
depends_on = None


def _create(name, *cols, indexes):
    """Create the table and its indexes unless it already exists (a SQLite install
    that booted the newer code first gets it from create_all)."""
    if sa.inspect(op.get_bind()).has_table(name):
        return
    op.create_table(name, sa.Column("id", sa.Integer(), primary_key=True), *cols)
    for column in indexes:
        op.create_index(f"ix_{name}_{column}", name, [column])


def upgrade():
    company = lambda: sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False)
    number = lambda name: sa.Column(name, sa.Integer(), nullable=False)
    words = lambda name: sa.Column(name, sa.Text(), nullable=False)
    at = lambda name, nullable=False: sa.Column(name, sa.DateTime(), nullable=nullable)

    _create(
        "agent_goals",
        company(), sa.Column("account_id", sa.String(32), nullable=False),
        sa.Column("state", sa.String(16), nullable=False), number("version"),
        words("goal"), words("record"), words("memory"), number("cost_micros"),
        at("created_at"), at("updated_at"), at("finished_at", True),
        indexes=("company_id", "account_id"),
    )
    _create(
        "agent_days",
        company(), sa.Column("day", sa.Date(), nullable=False), number("spent_micros"),
        sa.UniqueConstraint("company_id", "day", name="uq_agent_day"),
        indexes=("company_id",),
    )


def downgrade():
    for table in ("agent_days", "agent_goals"):
        op.drop_table(table)
