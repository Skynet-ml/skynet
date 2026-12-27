"""Add the computers, paired phones and audit rows of phone control.

Revision ID: d7a4c1e8b2f5
Revises: d8f3a6c1e5b9
Create Date: 2026-12-27 13:00:00.000000

SKY-1736: ``remote_computers``, ``remote_phones`` and ``remote_audit`` start
empty. ``desktop_links`` gets the hash and the end time of the open challenge
that a computer signs to prove its key.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d7a4c1e8b2f5"
down_revision: str | None = "d8f3a6c1e5b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the three tables and add the challenge columns."""
    op.execute("ALTER TABLE desktop_links ADD COLUMN IF NOT EXISTS remote_challenge_hash VARCHAR(64)")
    op.execute("ALTER TABLE desktop_links ADD COLUMN IF NOT EXISTS remote_challenge_expires_at TIMESTAMPTZ")
    op.create_table(
        "remote_computers",
        sa.Column("username", sa.String(length=255), primary_key=True),
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("link_id", sa.String(length=40), nullable=False),
        sa.Column("removal_id", sa.String(length=40), nullable=False, unique=True),
        sa.Column("public_key", sa.String(length=128), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("platform", sa.String(length=16), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_remote_computers_link_id", "remote_computers", ["link_id"])
    op.create_table(
        "remote_phones",
        sa.Column("id", sa.String(length=40), primary_key=True),
        sa.Column("username", sa.String(length=255), nullable=False),
        sa.Column("computer_id", sa.String(length=64), nullable=False),
        sa.Column("phone_id", sa.String(length=64), nullable=False),
        sa.Column("link_id", sa.String(length=40), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("device_public_key", sa.String(length=128), nullable=False),
        sa.Column("command_public_key", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("removal_confirmed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_remote_phones_username", "remote_phones", ["username"])
    op.create_index("ix_remote_phones_link_id", "remote_phones", ["link_id"])
    op.create_table(
        "remote_audit",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("username", sa.String(length=255), nullable=False),
        sa.Column("actor", sa.String(length=40), nullable=False),
        sa.Column("computer_id", sa.String(length=64), nullable=False),
        sa.Column("command_type", sa.String(length=64), nullable=False),
        sa.Column("result", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_remote_audit_username", "remote_audit", ["username"])
    op.create_index("ix_remote_audit_created_at", "remote_audit", ["created_at"])


def downgrade() -> None:
    """Take the ``remote`` scope from every link, then drop the tables and the columns.

    The older release does not know the scope. A later upgrade must not give
    it back without a new approval in the browser.
    """
    for table in ("desktop_link_codes", "desktop_links"):
        op.execute(
            f"UPDATE {table} SET scopes = btrim(replace(' ' || scopes, ' remote', '')) "
            "WHERE ' ' || scopes || ' ' LIKE '% remote %'"
        )
    op.drop_table("remote_audit")
    op.drop_table("remote_phones")
    op.drop_table("remote_computers")
    op.execute("ALTER TABLE desktop_links DROP COLUMN IF EXISTS remote_challenge_expires_at")
    op.execute("ALTER TABLE desktop_links DROP COLUMN IF EXISTS remote_challenge_hash")
