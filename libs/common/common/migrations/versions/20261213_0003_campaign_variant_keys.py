"""campaign variant_keys: every rendered layout option, for the reviewer to choose from

A JSONB column with a constant server default: PostgreSQL 11+ stores the default in the
catalog instead of rewriting the table, so this is safe on a live table.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-13 12:00:00+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "campaigns",
        sa.Column(
            "variant_keys",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("campaigns", "variant_keys")
