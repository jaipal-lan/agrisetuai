"""Drop farmer-direct marketplace (listings / offers / RFQs) — hub-model cutover.

KissanSetu v2 removes farmer-direct selling: buyers purchase from agent-run
godown shelf stock (StockItem), not from farmer Listings via Offers/RFQs. This
migration drops those tables and the order/lot/quality-case columns that pointed
into them. One-way (the hub model fully replaces the farmer-direct model).

Revision ID: d1a2b3c4e5f6
Revises: c9f1b3e5d7a4
"""
from alembic import op

revision = "d1a2b3c4e5f6"
down_revision = "c9f1b3e5d7a4"
branch_labels = None
depends_on = None


def _drop_col(table: str, column: str) -> None:
    with op.batch_alter_table(table) as batch:
        batch.drop_column(column)


def upgrade() -> None:
    # 1) Drop FK columns that point into the farmer-direct tables.
    _drop_col("orders", "offer_id")
    _drop_col("order_lines", "listing_id")
    _drop_col("lots", "source_listing_id")
    _drop_col("quality_cases", "listing_id")

    # 2) Drop the farmer-direct tables. `offers` and `offer_versions` have a
    #    circular FK (offers.accepted_version_id -> offer_versions, and
    #    offer_versions.offer_id -> offers), so no drop order satisfies Postgres,
    #    which enforces FKs on DROP TABLE. Nothing we keep references these six
    #    tables (the inbound FK columns were dropped in step 1), so on Postgres we
    #    CASCADE to let it break the cycle. SQLite does not enforce FKs on drop, so
    #    the plain ordered drop works there.
    tables = ("listing_media", "offer_versions", "rfq_comments",
              "offers", "rfqs", "listings")
    if op.get_bind().dialect.name == "postgresql":
        for table in tables:
            op.execute(f'DROP TABLE IF EXISTS "{table}" CASCADE')
    else:
        for table in tables:
            op.drop_table(table)


def downgrade() -> None:
    raise NotImplementedError(
        "The farmer-direct marketplace teardown is one-way; the hub model replaces it."
    )
