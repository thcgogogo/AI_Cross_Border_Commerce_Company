"""Private experience consent, evidence, principles and ratings."""
import sqlalchemy as sa
from alembic import op

revision = "0022_private_experience"
down_revision = "0021_workflow_tool_receipts"
branch_labels = None
depends_on = None


def upgrade():
    integer = sa.Integer
    company = lambda primary=False: sa.Column("company_id", integer(), sa.ForeignKey("companies.id"),
                                               primary_key=primary, nullable=False)
    run = lambda: sa.Column("run_id", integer(), sa.ForeignKey("runs.id"), primary_key=True)
    step = lambda primary=False: sa.Column("step", sa.String(100), primary_key=primary, nullable=False)
    workflow = lambda: sa.Column("workflow", sa.String(32), nullable=False)

    def create(name, *cols, indexed=True):
        if not sa.inspect(op.get_bind()).has_table(name):
            op.create_table(name, *cols)
            if indexed:
                op.create_index("ix_" + name + "_company_id", name, ["company_id"])

    create("experience_consent", company(True), sa.Column("enabled", sa.Boolean, nullable=False),
           indexed=False)
    create("experience_steps", run(), step(True), company(), workflow(),
           sa.Column("model", sa.String(100), nullable=False))
    create("experience_principles", sa.Column("id", integer(), primary_key=True), company(),
           workflow(), step(), sa.Column("digest", sa.String(64), nullable=False),
           sa.Column("content", sa.Text, nullable=False), sa.Column("enabled", sa.Boolean, nullable=False),
           sa.UniqueConstraint("company_id", "workflow", "step", "digest", name="uq_experience_principle"))
    create("experience_corrections", sa.Column("feedback_id", integer(), sa.ForeignKey("feedback.id"),
           primary_key=True), company(), step(), sa.Column("state", sa.String(16), nullable=False),
           sa.Column("principle_id", integer(), sa.ForeignKey("experience_principles.id")))
    create("experience_uses", run(), sa.Column("principle_id", integer(),
           sa.ForeignKey("experience_principles.id"), primary_key=True), company(),
           sa.Column("helpful", sa.Boolean))


def downgrade():
    for table in ("experience_uses", "experience_corrections", "experience_principles",
                  "experience_steps", "experience_consent"):
        op.drop_table(table)
