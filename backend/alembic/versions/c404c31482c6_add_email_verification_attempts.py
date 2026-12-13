"""add email_verification_attempts

Revision ID: c404c31482c6
Revises: f1c2a3b4d5e6
Create Date: 2026-12-13 10:00:00.000000

Failed sign-in code guesses per (email, client address), so one client cannot
lock an email's code sign-in for every other client (SKY-1195). The code row's
attempts stays the per-email ceiling. SQLite test schemas come from
create_all; this migration is Postgres-only, matching the storage backend.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "c404c31482c6"
down_revision: str | None = "f1c2a3b4d5e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the email_verification_attempts table."""
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS email_verification_attempts (
            email VARCHAR(255) NOT NULL,
            source VARCHAR(64) NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
            PRIMARY KEY (email, source)
        )
        """
    )


def downgrade() -> None:
    """Drop the email_verification_attempts table."""
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("DROP TABLE IF EXISTS email_verification_attempts")
