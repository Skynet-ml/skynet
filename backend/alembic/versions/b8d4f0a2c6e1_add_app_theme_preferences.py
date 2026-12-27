"""Add the per-identity custom color theme.

Revision ID: b8d4f0a2c6e1
Revises: a7c3e9f1b5d2
Create Date: 2026-12-22 00:00:00.000000

The assistant can set one custom color theme for the account. The theme
belongs to the account, so the hosted web app and a linked Mac app show the
same colors. This only creates a new table; no existing row changes.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "b8d4f0a2c6e1"
down_revision: str | Sequence[str] | None = "a7c3e9f1b5d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the custom theme table idempotently."""
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS app_theme_preferences (
            username VARCHAR(255) PRIMARY KEY,
            theme JSONB NOT NULL,
            mod_name VARCHAR(40),
            updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now()
        )
        """
    )


def downgrade() -> None:
    """Drop the custom theme table."""
    op.execute("DROP TABLE IF EXISTS app_theme_preferences")
