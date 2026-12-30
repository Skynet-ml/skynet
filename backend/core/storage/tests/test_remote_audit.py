"""Tests for the purge of the remote access log."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from core.api.observability import StagedDatasetSweeper
from core.storage.models import Base, RemoteAuditModel


def test_the_sweep_deletes_only_audit_rows_older_than_90_days() -> None:
    """The staged-dataset sweep also ends the old audit rows."""
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    now = datetime.now(UTC)
    ages = {"old": timedelta(days=90, minutes=1), "new": timedelta(days=89)}
    with Session(engine) as session, session.begin():
        for row_id, age in ages.items():
            session.add(
                RemoteAuditModel(
                    id=row_id,
                    username="user",
                    actor="web",
                    computer_id="computer",
                    command_type="pair",
                    result="ok",
                    created_at=now - age,
                )
            )

    StagedDatasetSweeper(engine).sweep_once()

    with Session(engine) as session:
        assert session.scalars(select(RemoteAuditModel.id)).all() == ["new"]
