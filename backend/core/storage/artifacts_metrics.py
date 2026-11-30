"""The label-to-run rate: the one number that says artifacts work (SKY-1051).

Of the datasets that got label columns through an artifact, it is the share
that a run used within 7 days of the first label write. Skynet has no
analytics event system, so the number comes from the database, and the query
only reads.

A dataset counts once, at the earliest ``artifacts.first_label_write_at`` of
its artifacts. A run uses the dataset when its ``jobs.payload_overview`` names
it under ``source_dataset_id`` and its ``created_at`` is after that write.
Artifacts of check accounts and internal accounts do not count. Artifacts of
deleted accounts do not count either: an artifact counts only when its owner
still has a ``users`` row.

A write less than 7 days old counts as labeled before its window closes, so a
range that ends less than 7 days ago gives a low rate. Use a range that ended
at least 7 days ago for a final number.

Usage:
    python -m core.storage.artifacts_metrics --since 2026-12-01 [--until 2026-12-08]
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import Engine, create_engine, func, select
from sqlalchemy.orm import Session

from ..billing.service import TEST_ACCOUNT_INBOX
from ..config import settings
from ..constants import PAYLOAD_OVERVIEW_SOURCE_DATASET_ID
from .models import ArtifactModel, JobModel, UserModel

RUN_WINDOW = timedelta(days=7)


@dataclass(frozen=True)
class LabelToRunRate:
    """The label-to-run rate for one date range.

    Attributes:
        labeled_datasets: Datasets whose first label write is in the range.
        used_datasets: Those of them that a run used within 7 days of the write.
        rate: ``used_datasets / labeled_datasets``, or ``None`` with no writes.
    """

    labeled_datasets: int
    used_datasets: int
    rate: float | None


def _utc(value: datetime) -> datetime:
    """Return ``value`` as an aware UTC time.

    Args:
        value: A time; SQLite gives it back without a zone.

    Returns:
        The time in UTC.
    """
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def label_to_run_rate(session: Session, since: datetime, until: datetime | None = None) -> LabelToRunRate:
    """Compute the label-to-run rate for first label writes in ``[since, until)``.

    Args:
        session: An open session. The function only reads.
        since: Start of the range, inclusive.
        until: End of the range, exclusive; ``None`` means no end.

    Returns:
        The two counts and the rate.
    """
    # The earliest write over all counted artifacts of a dataset, before the
    # range filter, so a dataset counts only at its first write.
    first_write = func.min(ArtifactModel.first_label_write_at)
    query = (
        select(ArtifactModel.dataset_id, first_write)
        .join(UserModel, UserModel.email == ArtifactModel.username)
        .where(
            ArtifactModel.dataset_id.is_not(None),
            ArtifactModel.first_label_write_at.is_not(None),
            UserModel.is_internal.is_(False),
            ~func.lower(UserModel.email).like(f"%@{TEST_ACCOUNT_INBOX}"),
        )
        .group_by(ArtifactModel.dataset_id)
        .having(first_write >= since)
    )
    if until is not None:
        query = query.having(first_write < until)
    writes = {dataset_id: _utc(written_at) for dataset_id, written_at in session.execute(query)}
    if not writes:
        return LabelToRunRate(labeled_datasets=0, used_datasets=0, rate=None)

    run_dataset = JobModel.payload_overview[PAYLOAD_OVERVIEW_SOURCE_DATASET_ID].as_string()
    runs = session.execute(
        select(run_dataset, JobModel.created_at).where(
            run_dataset.in_(list(writes)), JobModel.created_at > min(writes.values())
        )
    )
    used = {
        dataset_id
        for dataset_id, created_at in runs
        if writes[dataset_id] < _utc(created_at) <= writes[dataset_id] + RUN_WINDOW
    }
    return LabelToRunRate(labeled_datasets=len(writes), used_datasets=len(used), rate=len(used) / len(writes))


def _engine() -> Engine:
    """Build the engine for the deployment database.

    Returns:
        An engine on ``REMOTE_DB_URL``.

    Raises:
        SystemExit: ``REMOTE_DB_URL`` is not set.
    """
    if not settings.remote_db_url:
        raise SystemExit("REMOTE_DB_URL is not set")
    return create_engine(settings.remote_db_url.get_secret_value(), pool_pre_ping=True)


def _day(text: str) -> datetime:
    """Parse a ``YYYY-MM-DD`` date as UTC midnight.

    Args:
        text: The date text.

    Returns:
        The start of that day in UTC.

    Raises:
        argparse.ArgumentTypeError: ``text`` is not a date, so argparse names
            the expected format and not this function.
    """
    try:
        day = date.fromisoformat(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"expected YYYY-MM-DD, got {text!r}") from error
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def main(argv: Sequence[str] | None = None) -> int:
    """Print the label-to-run rate for the range on the command line.

    Args:
        argv: Arguments without the program name; ``None`` reads ``sys.argv``.

    Returns:
        ``0``.
    """
    parser = argparse.ArgumentParser(
        prog="python -m core.storage.artifacts_metrics",
        description=(
            "Print the label-to-run rate. The command only reads. A range that ends"
            " less than 7 days ago gives a low rate, because its last windows are still open."
        ),
    )
    parser.add_argument("--since", required=True, type=_day, help="First day, YYYY-MM-DD (UTC), inclusive.")
    parser.add_argument(
        "--until", type=_day, help="End day, YYYY-MM-DD (UTC), exclusive: the first day after the range."
    )
    args = parser.parse_args(argv)
    if args.until is not None and args.until <= args.since:
        parser.error("--until must be after --since")
    engine = _engine()
    # The Postgres drivers open the transaction READ ONLY, so the database
    # itself refuses a write; other dialects ignore the option.
    with engine.connect().execution_options(postgresql_readonly=True) as connection, Session(connection) as session:
        result = label_to_run_rate(session, args.since, args.until)
    engine.dispose()
    rate = "n/a" if result.rate is None else f"{result.rate:.1%}"
    print(f"Labeled datasets: {result.labeled_datasets}")
    print(f"Used by a run within 7 days: {result.used_datasets}")
    print(f"Label-to-run rate: {rate}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
