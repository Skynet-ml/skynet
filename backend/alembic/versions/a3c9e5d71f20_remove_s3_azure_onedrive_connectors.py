"""remove s3, azure_blob and onedrive connectors

Revision ID: a3c9e5d71f20
Revises: c404c31482c6
Create Date: 2026-12-14 10:00:00.000000

SKY-1228 removes the S3, Azure Blob and OneDrive connectors. Their stored
credentials and artifact grants can no longer be used, so this migration
deletes those rows. The downgrade cannot bring the deleted credentials back.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "a3c9e5d71f20"
down_revision: str | None = "c404c31482c6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Delete the stored links and artifact grants of the removed connectors."""
    op.execute("DELETE FROM user_connectors WHERE provider IN ('s3', 'azure_blob', 'onedrive')")
    op.execute("DELETE FROM artifact_connector_grants WHERE connector IN ('s3', 'azure_blob', 'onedrive')")


def downgrade() -> None:
    """Leave the data as it is: the deleted credentials cannot come back."""
