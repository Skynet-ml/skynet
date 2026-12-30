"""Deletes old rows of the remote access log.

Nothing writes these rows now. The purge keeps the promise that a row lives
for 90 days at most.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import Engine, delete

from .models import RemoteAuditModel

AUDIT_RETENTION = timedelta(days=90)


def purge_old_audit(engine: Engine) -> int:
    """Delete the audit rows that are older than 90 days.

    Args:
        engine: The database engine.

    Returns:
        The number of deleted rows.
    """
    with engine.begin() as connection:
        return connection.execute(
            delete(RemoteAuditModel).where(RemoteAuditModel.created_at < datetime.now(UTC) - AUDIT_RETENTION)
        ).rowcount
