"""Keep one setup draft per chat, add the draft's edit lease, and save the chat pane's tabs.

Revision ID: c3e8f1a4d7b2
Revises: a7c4e2f9b1d3

SKY-1148 (one setup draft per chat): ``setup_drafts`` gets a
``conversation_id`` and its key becomes ``(username, conversation_id)``. The
FK to ``agent_conversations`` cascades, so deleting a chat deletes its draft.

The upgrade moves each user's draft to that user's newest chat: a live chat
first, then the latest ``updated_at``. A user with a draft and no chat gets a
new empty chat for it. A deleted mark of a user with no chat holds no setup,
so the upgrade drops it and makes no chat for it.

``lock_client_id`` and ``lock_expires_at`` hold the short edit lease that one
page or one agent turn takes on a chat's setup. ``agent_conversations.pane_tabs``
keeps the chat pane's open tabs.

Postgres only, like the revisions before it: the SQLite test schema comes from
the ORM models. The downgrade keeps one row per user (a live draft first, then
the newest) and drops the other drafts. The chats that the upgrade made stay,
because the user may have used them since.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c3e8f1a4d7b2"
down_revision: str | Sequence[str] | None = "a7c4e2f9b1d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PK = "setup_drafts_pkey"
_FK = "setup_drafts_conversation_id_fkey"
_INDEX = "ix_setup_drafts_conversation_id"


def upgrade() -> None:
    """Move each draft to its owner's newest chat, key drafts by chat, and add the lease and tab columns."""
    op.add_column("setup_drafts", sa.Column("conversation_id", sa.String(36), nullable=True))
    op.execute(
        """
        DELETE FROM setup_drafts d
        WHERE d.deleted
          AND NOT EXISTS (SELECT 1 FROM agent_conversations c WHERE c.username = d.username)
        """
    )
    op.execute(
        """
        INSERT INTO agent_conversations (id, username, title, pinned, created_at, updated_at)
        SELECT gen_random_uuid()::text, d.username, '', false, now(), now()
        FROM setup_drafts d
        WHERE NOT EXISTS (SELECT 1 FROM agent_conversations c WHERE c.username = d.username)
        """
    )
    op.execute(
        """
        UPDATE setup_drafts d
        SET conversation_id = (
            SELECT c.id FROM agent_conversations c
            WHERE c.username = d.username
            ORDER BY (c.archived_at IS NULL) DESC, c.updated_at DESC, c.created_at DESC, c.id
            LIMIT 1
        )
        """
    )
    op.alter_column("setup_drafts", "conversation_id", nullable=False)
    op.drop_constraint(_PK, "setup_drafts", type_="primary")
    op.create_primary_key(_PK, "setup_drafts", ["username", "conversation_id"])
    op.create_foreign_key(_FK, "setup_drafts", "agent_conversations", ["conversation_id"], ["id"], ondelete="CASCADE")
    op.create_index(_INDEX, "setup_drafts", ["conversation_id"])
    op.add_column("setup_drafts", sa.Column("lock_client_id", sa.String(64), nullable=True))
    op.add_column("setup_drafts", sa.Column("lock_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("agent_conversations", sa.Column("pane_tabs", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    """Keep one draft per user, the live and newest one, and drop the chat key, lease and tab columns."""
    op.drop_column("agent_conversations", "pane_tabs")
    op.execute(
        """
        DELETE FROM setup_drafts d
        USING (
            SELECT username, conversation_id,
                   row_number() OVER (
                       PARTITION BY username ORDER BY deleted, updated_at DESC, conversation_id
                   ) AS rank
            FROM setup_drafts
        ) ranked
        WHERE d.username = ranked.username
          AND d.conversation_id = ranked.conversation_id
          AND ranked.rank > 1
        """
    )
    op.drop_column("setup_drafts", "lock_expires_at")
    op.drop_column("setup_drafts", "lock_client_id")
    op.drop_index(_INDEX, table_name="setup_drafts")
    op.drop_constraint(_FK, "setup_drafts", type_="foreignkey")
    op.drop_constraint(_PK, "setup_drafts", type_="primary")
    op.create_primary_key(_PK, "setup_drafts", ["username"])
    op.drop_column("setup_drafts", "conversation_id")
