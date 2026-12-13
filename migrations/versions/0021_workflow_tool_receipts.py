"""Persist scoped tool execution receipts for safe workflow retries."""
from alembic import op
import sqlalchemy as sa

revision = "0021_workflow_tool_receipts"
down_revision = "0020_oss_drop_business"
branch_labels = None
depends_on = None


def upgrade():
    if not sa.inspect(op.get_bind()).has_table("workflow_tool_receipts"):
        op.create_table(
            "workflow_tool_receipts",
            sa.Column("scope_key", sa.String(64), primary_key=True),
            sa.Column("round_no", sa.Integer(), primary_key=True),
            sa.Column("action_hash", sa.String(64), nullable=False),
            sa.Column("observation", sa.Text(), nullable=True),
            sa.UniqueConstraint("scope_key", "action_hash", name="uq_tool_effect"),
        )


def downgrade():
    op.drop_table("workflow_tool_receipts")
