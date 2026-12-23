"""发现新品: candidates, trend points, forecasts, market rows.

All four tables of the feature at once; step 1 writes disc_candidates only.
Frozen literals only (no imports of current constants), per project convention.
"""
import sqlalchemy as sa
from alembic import op

revision = "0025_discover"
down_revision = "0024_acquisition"
branch_labels = None
depends_on = None


def _create(name, *cols, indexes=("company_id",)):
    """Create the table and its indexes unless it already exists (a SQLite install
    that booted the newer code first gets it from create_all)."""
    if sa.inspect(op.get_bind()).has_table(name):
        return
    op.create_table(
        name,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
        *cols)
    for col in indexes:
        op.create_index("ix_" + name + "_" + col, name, [col])


def upgrade():
    text = lambda name, size, nullable=True: sa.Column(name, sa.String(size), nullable=nullable)
    long_text = lambda name: sa.Column(name, sa.Text(), nullable=True)
    whole = lambda name, nullable=True: sa.Column(name, sa.Integer(), nullable=nullable)
    money = lambda name: sa.Column(name, sa.Numeric(14, 2), nullable=True)
    pct = lambda name: sa.Column(name, sa.Numeric(6, 3), nullable=True)
    ratio = lambda name: sa.Column(name, sa.Numeric(10, 4), nullable=False)
    day = lambda name, nullable=True: sa.Column(name, sa.Date(), nullable=nullable)
    at = lambda name: sa.Column(name, sa.DateTime(), nullable=False)

    _create(
        "disc_candidates",
        text("platform", 16, False), text("country", 8, False), text("source", 16, False),
        text("state", 16, False), text("name", 255, False),
        sa.Column("branded", sa.Boolean(), nullable=False), long_text("words"),
        text("currency", 8, False), money("price"), long_text("similar_prices"),
        money("product_cost"), money("freight_cost"), money("delivery_cost"),
        pct("fee_pct"), money("keep_profit"), pct("refund_pct"), money("click_cost"),
        whole("first_batch"), money("one_off_cost"), whole("lead_weeks"),
        text("product_id", 64), long_text("rules_json"), long_text("market_json"),
        long_text("test_json"), at("costs_at"), at("created_at"), at("updated_at"),
    )
    _create(
        "disc_trend_points",
        text("country", 8, False), text("property", 16, False), text("term", 255, False),
        day("week", False), whole("value", False), text("digest", 64), at("created_at"),
        sa.UniqueConstraint("company_id", "country", "property", "term", "week",
                            name="uq_disc_trend_point"),
    )
    _create(
        "disc_forecasts",
        text("country", 8, False), text("property", 16, False), text("term", 255, False),
        day("last_week", False), day("target_week", False),
        text("label", 16, False), text("method", 16, False),
        ratio("level"), ratio("low"), ratio("high"),
        whole("tries", False), whole("wins", False), at("created_at"),
        sa.UniqueConstraint("company_id", "country", "property", "term", "last_week",
                            "target_week", name="uq_disc_forecast"),
    )
    _create(
        "disc_market_rows",
        sa.Column("candidate_id", sa.Integer(), sa.ForeignKey("disc_candidates.id"),
                  nullable=False),
        text("kind", 16, False), text("row_key", 64, False), text("name", 512, False),
        text("product_id", 64), text("brand", 255), day("launched_on"),
        whole("searches"), whole("clicks"), pct("click_share_pct"), pct("conversion_pct"),
        money("price"), text("currency", 8), long_text("extra_json"), day("as_of"),
        text("digest", 64), at("created_at"),
        sa.UniqueConstraint("company_id", "candidate_id", "kind", "row_key",
                            name="uq_disc_market_row"),
        indexes=("company_id", "candidate_id"),
    )


def downgrade():
    for table in ("disc_market_rows", "disc_forecasts", "disc_trend_points",
                  "disc_candidates"):
        op.drop_table(table)
