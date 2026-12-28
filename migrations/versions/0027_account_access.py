"""One server for several sellers: one-time links, support messages, accepted terms.

All three tables at once, so that the approved test baseline is renewed once. Only account_links is
used so far. Nothing is filled in and no existing table changes.
Frozen literals only (no imports of current constants), per project convention.
"""
import sqlalchemy as sa
from alembic import op

revision = "0027_account_access"
down_revision = "0026_usage_records"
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
    text = lambda name, size, nullable=False: sa.Column(name, sa.String(size), nullable=nullable)
    at = lambda name, nullable=False: sa.Column(name, sa.DateTime(), nullable=nullable)

    _create(
        "account_links",
        text("kind", 16), text("email", 320), text("account_id", 32, True),
        text("token_hash", 64),
        at("created_at"), at("expires_at"), at("used_at", True), at("cancelled_at", True),
        at("mailed_at", True),
        sa.UniqueConstraint("token_hash"),
        indexes=("email", "account_id"),
    )
    _create(
        "support_messages",
        text("account_id", 32), sa.Column("from_owner", sa.Boolean(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("translation", sa.Text(), nullable=True),
        text("page", 64, True), text("error_code", 64, True),
        at("read_at", True), at("created_at"),
        indexes=("account_id",),
    )
    _create(
        "terms_acceptances",
        text("account_id", 32), text("version", 16), at("created_at"),
        indexes=("account_id",),
    )


def downgrade():
    for table in ("terms_acceptances", "support_messages", "account_links"):
        op.drop_table(table)
