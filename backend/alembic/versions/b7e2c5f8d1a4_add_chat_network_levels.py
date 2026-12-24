"""add the network levels of the chat environments and the header of a secret

Revision ID: b7e2c5f8d1a4
Revises: a9d4e7f2c1b8
Create Date: 2026-12-25 09:00:00.000000

SKY-1408. An environment from before keeps the hosts that it reached: with no
hosts it gets the level ``none``, else ``limited`` without the package hosts.
A user who has a chat but no stored default environment had no network either,
so this stores that default with ``none``. Only the user can open more.
``user_secrets.header`` makes a saved secret a network secret.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID, uuid5

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "b7e2c5f8d1a4"
down_revision: str | None = "a9d4e7f2c1b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The name space of ``default_environment_id``.
_DEFAULTS = UUID("6c0c5bd2-5b0c-4a52-9c9b-0a8f5a0f1d6e")


def upgrade() -> None:
    """Add the columns, and keep the network of every environment as it was."""
    # A backend of the old version can still insert rows; they stay closed.
    op.add_column("chat_environments", sa.Column("network_level", sa.String(16), nullable=False, server_default="none"))
    op.add_column(
        "chat_environments",
        sa.Column("allow_package_managers", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("user_secrets", sa.Column("header", sa.String(128), nullable=True))
    json_store = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
    environments = sa.table(
        "chat_environments",
        sa.column("id", sa.String),
        sa.column("username", sa.String),
        sa.column("name", sa.String),
        sa.column("setup_script", sa.Text),
        sa.column("allowed_hosts", json_store),
        sa.column("network_level", sa.String),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    chats = sa.table("agent_conversations", sa.column("username", sa.String))
    bind = op.get_bind()
    stored = bind.execute(sa.select(environments.c.id, environments.c.allowed_hosts)).all()
    with_hosts = [{"key": row.id} for row in stored if row.allowed_hosts]
    if with_hosts:
        bind.execute(
            environments.update().where(environments.c.id == sa.bindparam("key")).values(network_level="limited"),
            with_hosts,
        )
    known, now = {row.id for row in stored}, datetime.now(UTC)
    defaults = [
        {
            "id": key,
            "username": username,
            "name": "Default",
            "setup_script": "",
            "allowed_hosts": [],
            "network_level": "none",
            "created_at": now,
            "updated_at": now,
        }
        for username in bind.scalars(sa.select(chats.c.username).distinct())
        if (key := str(uuid5(_DEFAULTS, username))) not in known
    ]
    if defaults:
        bind.execute(environments.insert(), defaults)


def downgrade() -> None:
    """Drop the columns. A network secret must not become a plain one, so it goes too."""
    op.execute(sa.text("DELETE FROM user_secrets WHERE header IS NOT NULL"))
    op.drop_column("user_secrets", "header")
    op.drop_column("chat_environments", "allow_package_managers")
    op.drop_column("chat_environments", "network_level")
