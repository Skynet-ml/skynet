"""add the one-call approvals of connector tools

Revision ID: a6d2f9b4c7e1
Revises: a9d4e7f2c1b8
Create Date: 2026-12-24 16:00:00.000000

Adds ``mcp_call_approvals``. After a person approves a connector tool in a
chat on the Mac, the Mac app gets one row here for that call. The hosted MCP
proxy deletes the row when it accepts the call.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a6d2f9b4c7e1"
down_revision: str | None = "a9d4e7f2c1b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the table."""
    op.create_table(
        "mcp_call_approvals",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("username", sa.String(255), nullable=False),
        sa.Column("call_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_mcp_call_approvals_username", "mcp_call_approvals", ["username"])


def downgrade() -> None:
    """Drop the table."""
    op.drop_table("mcp_call_approvals")
