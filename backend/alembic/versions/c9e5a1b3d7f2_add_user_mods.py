"""Add the per-identity look mods.

Revision ID: c9e5a1b3d7f2
Revises: b8d4f0a2c6e1
Create Date: 2026-12-22 00:00:00.000000

The assistant can save named look mods for the account. A mod is on while
the custom theme row names it. This only creates a new table; no
existing row changes.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "c9e5a1b3d7f2"
down_revision: str | Sequence[str] | None = "b8d4f0a2c6e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the look mod table idempotently."""
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS user_mods (
            id VARCHAR(36) PRIMARY KEY,
            username VARCHAR(255) NOT NULL,
            name VARCHAR(40) NOT NULL,
            version VARCHAR(32) NOT NULL,
            description VARCHAR(200) NOT NULL DEFAULT '',
            manifest JSONB NOT NULL,
            derived_look JSONB NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            CONSTRAINT uq_user_mods_username_name UNIQUE (username, name)
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_user_mods_username ON user_mods (username)")


def downgrade() -> None:
    """Drop the look mod table."""
    op.execute("DROP TABLE IF EXISTS user_mods")
