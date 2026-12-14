"""campaign product_id and owner_note: what the owner asked for when drafting by hand

product_id also records which product the rotation featured. Both nullable, no default:
catalog-only changes; the foreign key is checked against an indexed primary key.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-14 12:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("campaigns", sa.Column("product_id", sa.Uuid(), nullable=True))
    op.add_column("campaigns", sa.Column("owner_note", sa.Text(), nullable=True))
    op.create_foreign_key(
        op.f("fk_campaigns_product_id_products_offers"), "campaigns", "products_offers",
        ["product_id"], ["id"], ondelete="SET NULL",
    )  # fmt: skip


def downgrade() -> None:
    op.drop_constraint(
        op.f("fk_campaigns_product_id_products_offers"), "campaigns", type_="foreignkey"
    )
    op.drop_column("campaigns", "owner_note")
    op.drop_column("campaigns", "product_id")
