"""Make every linked dataset connector an MCP connection (SKY-1240).

Revision ID: c5d1a7e93b42
Revises: b8e4f2a06c13
Create Date: 2026-12-15 12:00:00.000000

``mcp_server_connections`` gets a ``kind`` column: ``remote`` or ``dataset``.
Each linked dataset connector in ``user_connectors`` gets one ``dataset`` row,
named after its provider, with no server URL and no tokens: the credential
stays in the connector vault. The built-in dataset tools run unattended, so
the row approves them as ``auto``.

A Notion or Hugging Face remote connection with the provider's preset, under
any name, already serves that provider (one connection for each provider), so
it gets the ``auto`` approvals of the dataset tools instead of a second row. A
mode that the row already has stays. Another row with the provider's name
keeps its name, and the provider gets no row; the log names the skipped pairs.
A dataset row has no OAuth client, so its ``client_registration`` is ``none``.

The provider list, titles and tool names are copies, not imports, so this
revision does not change when the code changes.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c5d1a7e93b42"
down_revision: str | Sequence[str] | None = "b8e4f2a06c13"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.runtime.migration")

_TABLE = "mcp_server_connections"
_TITLES = {
    "bigquery": "BigQuery",
    "bitbucket": "Bitbucket",
    "braintrust": "Braintrust",
    "foundry": "Palantir Foundry",
    "gcs": "Google Cloud Storage",
    "github": "GitHub",
    "gitlab": "GitLab",
    "google_drive": "Google Drive",
    "google_sheets": "Google Sheets",
    "huggingface": "Hugging Face",
    "kaggle": "Kaggle",
    "langfuse": "Langfuse",
    "langsmith": "LangSmith",
    "mysql": "MySQL",
    "notion": "Notion",
    "postgres": "PostgreSQL",
    "snowflake": "Snowflake",
    "supabase": "Supabase",
}
_TOOLS = ("dataset_browse", "dataset_preview", "dataset_read")


def _tables() -> tuple[sa.TableClause, sa.TableClause]:
    """Describe the two tables with only the columns this revision uses.

    Returns:
        The connection table and the connector vault table.
    """
    json_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
    connections = sa.table(
        _TABLE,
        sa.column("id", sa.String),
        sa.column("username", sa.String),
        sa.column("name", sa.String),
        sa.column("title", sa.String),
        sa.column("preset", sa.String),
        sa.column("server_url", sa.Text),
        sa.column("kind", sa.String),
        sa.column("status", sa.String),
        sa.column("enabled", sa.Boolean),
        sa.column("tool_approvals", json_type),
        sa.column("client_registration", sa.String),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    vault = sa.table("user_connectors", sa.column("username", sa.String), sa.column("provider", sa.String))
    return connections, vault


def upgrade() -> None:
    """Add the column, then one dataset row or the dataset approvals for each linked provider."""
    op.add_column(_TABLE, sa.Column("kind", sa.String(16), nullable=False, server_default="remote"))
    connections, vault = _tables()
    bind = op.get_bind()
    linked = bind.execute(
        sa.select(vault.c.username, vault.c.provider).where(vault.c.provider.in_(_TITLES)).distinct()
    ).all()
    now = datetime.now(UTC)
    approvals = dict.fromkeys(_TOOLS, "auto")
    for username, provider in linked:
        own = bind.execute(
            sa.select(connections.c.id, connections.c.tool_approvals).where(
                connections.c.username == username, connections.c.preset == provider
            )
        ).all()
        for row in own:
            bind.execute(
                connections.update()
                .where(connections.c.id == row.id)
                .values(tool_approvals={**approvals, **(row.tool_approvals or {})})
            )
        if own:
            continue
        clash = bind.execute(
            sa.select(connections.c.id).where(connections.c.username == username, connections.c.name == provider)
        ).first()
        if clash is not None:
            logger.warning("Connection %s holds the name %s, so the provider gets no dataset row.", clash.id, provider)
            continue
        bind.execute(
            connections.insert().values(
                id=str(uuid4()),
                username=username,
                name=provider,
                title=_TITLES[provider],
                preset=provider,
                server_url="",
                kind="dataset",
                status="connected",
                enabled=True,
                tool_approvals=approvals,
                client_registration="none",
                created_at=now,
                updated_at=now,
            )
        )


def downgrade() -> None:
    """Delete the dataset rows, remove the dataset approvals and drop the column.

    A remote row loses the dataset tool approvals, also ones that the user
    set after the upgrade: the old code has no dataset tools. A later upgrade
    makes the dataset rows again, enabled and with ``auto`` approvals, so it
    turns on again a dataset connection that the user turned off.
    """
    connections, _vault = _tables()
    bind = op.get_bind()
    bind.execute(connections.delete().where(connections.c.kind == "dataset"))
    for row in bind.execute(
        sa.select(connections.c.id, connections.c.tool_approvals).where(connections.c.preset.in_(_TITLES))
    ).all():
        current = dict(row.tool_approvals or {})
        kept = {tool: mode for tool, mode in current.items() if tool not in _TOOLS}
        if kept != current:
            bind.execute(connections.update().where(connections.c.id == row.id).values(tool_approvals=kept))
    with op.batch_alter_table(_TABLE) as batch:
        batch.drop_column("kind")
