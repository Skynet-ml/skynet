"""add chat_share_links and chat_share_grants tables

Revision ID: f1c2a3b4d5e6
Revises: d4f9a2b7c1e3
Create Date: 2026-12-07 10:00:00.000000

Mirrors the dataset sharing tables for agent chats. Both
``conversation_id`` foreign keys cascade, so deleting a chat clears its
sharing rows. ``grantee_username`` is indexed for per-user lookups.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "f1c2a3b4d5e6"
down_revision: str | None = "d4f9a2b7c1e3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the chat_share_links and chat_share_grants tables."""
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS chat_share_links (
            token VARCHAR(48) PRIMARY KEY,
            conversation_id VARCHAR(36) NOT NULL REFERENCES agent_conversations(id) ON DELETE CASCADE,
            created_by VARCHAR(255) NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            revoked_at TIMESTAMP WITH TIME ZONE,
            general_access VARCHAR(16) NOT NULL DEFAULT 'restricted',
            general_role VARCHAR(16) NOT NULL DEFAULT 'viewer'
        )
        """
    )
    op.create_index(
        "ix_chat_share_links_conversation_id",
        "chat_share_links",
        ["conversation_id"],
        if_not_exists=True,
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS chat_share_grants (
            conversation_id VARCHAR(36) NOT NULL REFERENCES agent_conversations(id) ON DELETE CASCADE,
            grantee_username VARCHAR(255) NOT NULL,
            role VARCHAR(16) NOT NULL,
            created_by VARCHAR(255) NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            PRIMARY KEY (conversation_id, grantee_username)
        )
        """
    )
    op.create_index(
        "ix_chat_share_grants_conversation_id",
        "chat_share_grants",
        ["conversation_id"],
        if_not_exists=True,
    )
    op.create_index(
        "ix_chat_share_grants_grantee",
        "chat_share_grants",
        ["grantee_username"],
        if_not_exists=True,
    )


def downgrade() -> None:
    """Drop the chat share-grants and share-links tables and their indexes."""
    op.drop_index("ix_chat_share_grants_grantee", table_name="chat_share_grants", if_exists=True)
    op.drop_index("ix_chat_share_grants_conversation_id", table_name="chat_share_grants", if_exists=True)
    op.execute("DROP TABLE IF EXISTS chat_share_grants")
    op.drop_index("ix_chat_share_links_conversation_id", table_name="chat_share_links", if_exists=True)
    op.execute("DROP TABLE IF EXISTS chat_share_links")
