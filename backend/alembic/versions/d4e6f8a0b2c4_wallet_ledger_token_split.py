"""Add the token and cost split to wallet_ledger run rows (SKY-1360).

Revision ID: d4e6f8a0b2c4
Revises: b1d3f5a7c9e2
Create Date: 2026-12-20 12:00:00.000000

SKY-1360: the web Usage tab shows the same blocks as the local Usage tab. A
``run`` row now records its cache-read, cache-write and reasoning tokens, its
cost by token type and its cache savings. The costs are integer micro-USD, so
SQL sums stay exact and a sub-cent part keeps its value. All the columns are
nullable. Existing rows stay null, and the Usage tab reads null as zero, so
there is no backfill.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d4e6f8a0b2c4"
down_revision: str | None = "b1d3f5a7c9e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = (
    "cache_read_tokens",
    "cache_write_tokens",
    "reasoning_tokens",
    "input_cost_micro_usd",
    "cache_read_cost_micro_usd",
    "cache_write_cost_micro_usd",
    "output_cost_micro_usd",
    "cache_savings_micro_usd",
)


def upgrade() -> None:
    """Add the nullable split columns."""
    for column in _COLUMNS:
        op.add_column("wallet_ledger", sa.Column(column, sa.BigInteger(), nullable=True))


def downgrade() -> None:
    """Drop the split columns."""
    with op.batch_alter_table("wallet_ledger") as batch:
        for column in reversed(_COLUMNS):
            batch.drop_column(column)
