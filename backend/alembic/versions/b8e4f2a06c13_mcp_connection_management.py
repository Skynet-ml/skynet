"""Add the management fields of an MCP server connection (SKY-1231).

Revision ID: b8e4f2a06c13
Revises: a3c9e5d71f20
Create Date: 2026-12-14 12:00:00.000000

Each connection gets a title, its preset, an enabled flag, tool approvals,
the client registration method, the last error and the last use. The status
``reauth_required`` becomes ``needs_auth``. Every existing row used dynamic
client registration, and its title is its name. The server defaults let
the old code insert rows while a rolling deploy runs.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "b8e4f2a06c13"
down_revision: str | Sequence[str] | None = "a3c9e5d71f20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "mcp_server_connections"


def upgrade() -> None:
    """Add the columns, fill them for existing rows and rename the reauth status."""
    json_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
    op.add_column(_TABLE, sa.Column("title", sa.String(200), nullable=True, server_default=""))
    op.add_column(_TABLE, sa.Column("preset", sa.String(40), nullable=True))
    op.add_column(_TABLE, sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.add_column(_TABLE, sa.Column("tool_approvals", json_type, nullable=False, server_default=sa.text("'{}'")))
    op.add_column(_TABLE, sa.Column("client_registration", sa.String(16), nullable=True, server_default="dcr"))
    op.add_column(_TABLE, sa.Column("last_error", sa.String(80), nullable=True))
    op.add_column(_TABLE, sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(f"UPDATE {_TABLE} SET title = name, client_registration = 'dcr'")
    op.execute(f"UPDATE {_TABLE} SET status = 'needs_auth' WHERE status = 'reauth_required'")
    with op.batch_alter_table(_TABLE) as batch:
        batch.alter_column("title", existing_type=sa.String(200), nullable=False)
        batch.alter_column("client_registration", existing_type=sa.String(16), nullable=False)


def downgrade() -> None:
    """Map the statuses back and drop the columns.

    The old code knows no ``failed`` status. A failed connection still has
    its tokens, so it goes back to ``connected``.
    """
    op.execute(f"UPDATE {_TABLE} SET status = 'reauth_required' WHERE status = 'needs_auth'")
    op.execute(f"UPDATE {_TABLE} SET status = 'connected' WHERE status = 'failed'")
    with op.batch_alter_table(_TABLE) as batch:
        for column in (
            "last_used_at",
            "last_error",
            "client_registration",
            "tool_approvals",
            "enabled",
            "preset",
            "title",
        ):
            batch.drop_column(column)
