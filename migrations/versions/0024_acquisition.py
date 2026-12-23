"""AI 获客: cost sheet, search terms, traffic, creator orders, creators, drafts, actions.

All seven tables of the first six features at once; step 1 writes acq_products only.
Frozen literals only (no imports of current constants), per project convention.
"""
import sqlalchemy as sa
from alembic import op

revision = "0024_acquisition"
down_revision = "0023_operator_items"
branch_labels = None
depends_on = None


def _create(name, *cols, indexes=("company_id",)):
    """Create the table and its indexes unless it already exists (a SQLite install
    that booted the newer code first gets it from create_all). Returns True if made."""
    if sa.inspect(op.get_bind()).has_table(name):
        return False
    op.create_table(
        name,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id"), nullable=False),
        *cols)
    for col in indexes:
        op.create_index("ix_" + name + "_" + col, name, [col])
    return True


def upgrade():
    text = lambda name, size, nullable=True: sa.Column(name, sa.String(size), nullable=nullable)
    long_text = lambda name: sa.Column(name, sa.Text(), nullable=True)
    whole = lambda name, nullable=True: sa.Column(name, sa.Integer(), nullable=nullable)
    money = lambda name: sa.Column(name, sa.Numeric(14, 2), nullable=True)
    pct = lambda name: sa.Column(name, sa.Numeric(6, 3), nullable=True)
    day = lambda name, nullable=True: sa.Column(name, sa.Date(), nullable=nullable)
    at = lambda name, nullable=False: sa.Column(name, sa.DateTime(), nullable=nullable)

    _create(
        "acq_products",
        text("platform", 16, False), text("product_id", 64, False), text("sku", 128, False),
        text("name", 255, False), text("currency", 8, False),
        money("price"), money("product_cost"), money("shipping_cost"), pct("fee_pct"),
        money("keep_profit"), pct("refund_pct"), whole("stock"),
        pct("commission_pct"), pct("creator_share_pct"),
        at("costs_at"), at("created_at"), at("updated_at"),
        sa.UniqueConstraint("company_id", "platform", "product_id", "sku",
                            name="uq_acq_product"),
    )
    _create(
        "acq_search_terms",
        text("platform", 16, False), text("source", 16, False), text("row_key", 64, False),
        day("date_from", False), day("date_to", False),
        text("campaign", 255), text("ad_group", 255), text("targeting", 255),
        text("match_type", 32), text("term", 512, False), text("product_id", 64),
        whole("impressions"), whole("clicks"), whole("orders"),
        money("spend"), money("sales"), text("currency", 8),
        long_text("market_json"), text("digest", 64), at("created_at"),
        sa.UniqueConstraint("company_id", "row_key", name="uq_acq_search_term"),
    )
    _create(
        "acq_traffic",
        text("platform", 16, False), text("product_id", 64, False), text("sku", 128, False),
        day("date_from", False), day("date_to", False),
        whole("sessions"), whole("page_views"), whole("units"), pct("buy_button_pct"),
        money("sales"), text("currency", 8), text("digest", 64), at("created_at"),
        sa.UniqueConstraint("company_id", "platform", "product_id", "sku", "date_from",
                            "date_to", name="uq_acq_traffic"),
    )
    if _create(
        "acq_creator_orders",
        text("platform", 16, False), text("order_id", 64, False), text("sku", 128, False),
        text("product_id", 64), text("creator", 128, False),
        text("content_id", 64), text("content_type", 32), day("ordered_on"),
        money("price"), whole("quantity", False), whole("refunded_quantity", False),
        pct("commission_pct"), money("commission_amount"),
        text("settlement_status", 32), text("currency", 8), text("digest", 64),
        at("created_at"),
        sa.UniqueConstraint("company_id", "platform", "order_id", "sku",
                            name="uq_acq_creator_order"),
    ):
        op.create_index("ix_acq_creator_orders_company_creator", "acq_creator_orders",
                        ["company_id", "creator"])
    _create(
        "acq_creators",
        text("platform", 16, False), text("handle", 128, False), text("state", 24, False),
        text("product_id", 64), pct("commission_pct"), whole("reminders", False),
        day("last_contact_on"), whole("samples", False), money("sample_cost"),
        text("currency", 8), day("sample_delivered_on"), long_text("note"),
        at("created_at"), at("updated_at"),
        sa.UniqueConstraint("company_id", "platform", "handle", name="uq_acq_creator"),
    )
    _create(
        "acq_drafts",
        sa.Column("run_id", sa.Integer(), sa.ForeignKey("runs.id"), nullable=True),
        sa.Column("creator_id", sa.Integer(), sa.ForeignKey("acq_creators.id"), nullable=True),
        text("platform", 16, False), text("product_id", 64), text("kind", 16, False),
        text("state", 16, False), long_text("facts_json"), long_text("body"),
        long_text("edited_body"), long_text("audit_warning"),
        at("created_at"), at("updated_at"), at("used_at", True),
        indexes=("company_id", "creator_id"),
    )
    _create(
        "acq_actions",
        text("action_key", 64, False), text("platform", 16, False), text("product_id", 64),
        text("kind", 32, False), text("subject", 512), text("state", 16, False),
        money("stake"), text("currency", 8), long_text("suggestion_json"),
        long_text("baseline_json"), long_text("outcome_json"), day("snooze_until"),
        at("decided_at", True), at("created_at"), at("updated_at"),
        sa.UniqueConstraint("company_id", "action_key", name="uq_acq_action"),
    )


def downgrade():
    for table in ("acq_actions", "acq_drafts", "acq_creators", "acq_creator_orders",
                  "acq_traffic", "acq_search_terms", "acq_products"):
        op.drop_table(table)
