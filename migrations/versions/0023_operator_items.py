"""Daily operator: upload coverage, lasting items and their event history.

Frozen literals only (no imports of current constants), per project convention.
"""
import sqlalchemy as sa
from alembic import op

revision = "0023_operator_items"
down_revision = "0022_private_experience"
branch_labels = None
depends_on = None


def _create(name, *cols, indexes=()):
    """Create the table and its indexes unless it already exists (a SQLite install
    that booted the newer code first gets it from create_all). Returns True if made."""
    if sa.inspect(op.get_bind()).has_table(name):
        return False
    op.create_table(name, *cols)
    for col in indexes:
        op.create_index("ix_" + name + "_" + col, name, [col])
    return True


def upgrade():
    company = lambda: sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"),
                                nullable=False)
    run = lambda name, nullable: sa.Column(name, sa.Integer(), sa.ForeignKey("runs.id"),
                                           nullable=nullable)
    created = lambda name: sa.Column(name, sa.DateTime(), nullable=False)

    _create(
        "upload_coverage",
        sa.Column("id", sa.Integer(), primary_key=True),
        company(), run("run_id", False),
        sa.Column("source_kind", sa.String(32), nullable=False),
        sa.Column("coverage_kind", sa.String(16), nullable=False),
        sa.Column("role", sa.String(32), nullable=False),
        sa.Column("file_name", sa.String(255), nullable=True),
        sa.Column("date_from", sa.Date(), nullable=True),
        sa.Column("date_to", sa.Date(), nullable=True),
        sa.Column("as_of", sa.Date(), nullable=True),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("dated_rows", sa.Integer(), nullable=False),
        sa.Column("digest", sa.String(64), nullable=True),
        created("created_at"),
        sa.UniqueConstraint("run_id", "role", name="uq_upload_coverage_run_role"),
        indexes=("company_id", "run_id"),
    )

    made = _create(
        "operator_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        company(),
        sa.Column("account_id", sa.String(32), nullable=True),
        sa.Column("source_kind", sa.String(32), nullable=False),
        sa.Column("item_key", sa.String(255), nullable=False),
        sa.Column("key_strength", sa.String(8), nullable=False),
        sa.Column("cause", sa.String(64), nullable=True),
        sa.Column("ref", sa.String(128), nullable=True),
        sa.Column("severity", sa.String(8), nullable=True),
        sa.Column("event_date", sa.Date(), nullable=True),
        sa.Column("deadline", sa.Date(), nullable=True),
        sa.Column("amount_first", sa.Numeric(14, 2), nullable=False),
        sa.Column("amount_now", sa.Numeric(14, 2), nullable=False),
        sa.Column("currency", sa.String(8), nullable=True),
        sa.Column("state", sa.String(16), nullable=False),
        run("first_seen_run_id", True), run("last_seen_run_id", True),
        run("held_by_run_id", True),
        created("first_seen_at"), created("last_seen_at"),
        sa.Column("closed_at", sa.DateTime(), nullable=True),
        sa.Column("last_covered_to", sa.Date(), nullable=True),
        sa.Column("snooze_until", sa.Date(), nullable=True),
        sa.Column("decision", sa.String(48), nullable=True),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
        sa.Column("latest_row_ref", sa.String(64), nullable=True),
        sa.UniqueConstraint("company_id", "source_kind", "item_key",
                            name="uq_operator_item_key"),
        indexes=("company_id", "account_id"),
    )
    if made:
        op.create_index("ix_operator_items_company_state", "operator_items",
                        ["company_id", "state"])

    _create(
        "operator_item_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("item_id", sa.Integer(), sa.ForeignKey("operator_items.id"), nullable=False),
        company(), run("run_id", True),
        created("at"),
        sa.Column("kind", sa.String(24), nullable=False),
        sa.Column("amount", sa.Numeric(14, 2), nullable=True),
        sa.Column("actor", sa.String(8), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        indexes=("item_id", "company_id"),
    )


def downgrade():
    for table in ("operator_item_events", "operator_items", "upload_coverage"):
        op.drop_table(table)
