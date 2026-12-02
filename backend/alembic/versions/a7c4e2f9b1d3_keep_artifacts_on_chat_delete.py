"""Keep an artifact when the chat that made it is deleted.

Revision ID: a7c4e2f9b1d3
Revises: f6c1a2b3d4e5

An artifact is a workspace object, not a part of one chat: any chat of its
owner can list, open and change it. ``artifacts.conversation_id`` now only
names the chat that made it. The upgrade makes the column nullable and
changes its FK from ``ON DELETE CASCADE`` to ``ON DELETE SET NULL``.

A background job can start from a chat that did not make its artifact. The
new ``artifact_jobs.conversation_id`` names the chat that started the job, so
the job's notice and its Background-tab row go there. It is NULL when the
artifact's frame starts the job, or after the chat that started it is deleted.

Postgres only, like the revision that added the table: the SQLite test schema
comes from the ORM models. The downgrade restores the CASCADE FK but keeps the
column nullable, so it deletes no artifact that lost its chat. It drops the
job column. Code from before this revision expects every artifact to have a chat,
so it can fail on such an artifact; Gilad chose to keep the user's data over
that rollback risk (2026-12-02).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a7c4e2f9b1d3"
down_revision: str | Sequence[str] | None = "f6c1a2b3d4e5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Postgres named the inline FK of ``61661e326293`` with its default pattern.
_FK = "artifacts_conversation_id_fkey"
_JOB_FK = "artifact_jobs_conversation_id_fkey"
_JOB_INDEX = "ix_artifact_jobs_conversation_id"


def _replace_fk(ondelete: str) -> None:
    """Drop the chat FK of ``artifacts`` and create it again.

    Args:
        ondelete: The ``ON DELETE`` action of the new FK.
    """
    op.drop_constraint(_FK, "artifacts", type_="foreignkey", if_exists=True)
    op.create_foreign_key(_FK, "artifacts", "agent_conversations", ["conversation_id"], ["id"], ondelete=ondelete)


def upgrade() -> None:
    """Make the chat link nullable, set it to NULL on a chat delete, and add the job's chat."""
    op.alter_column("artifacts", "conversation_id", nullable=True)
    _replace_fk("SET NULL")
    op.add_column("artifact_jobs", sa.Column("conversation_id", sa.String(36), nullable=True))
    op.create_foreign_key(
        _JOB_FK, "artifact_jobs", "agent_conversations", ["conversation_id"], ["id"], ondelete="SET NULL"
    )
    op.create_index(_JOB_INDEX, "artifact_jobs", ["conversation_id"])


def downgrade() -> None:
    """Drop the job's chat and restore the CASCADE FK; the artifact column stays nullable."""
    op.drop_index(_JOB_INDEX, table_name="artifact_jobs")
    op.drop_constraint(_JOB_FK, "artifact_jobs", type_="foreignkey")
    op.drop_column("artifact_jobs", "conversation_id")
    _replace_fk("CASCADE")
