"""Tests for the label-to-run rate query (SKY-1051).

The query runs on in-memory SQLite with the full schema and foreign keys on,
as on PostgreSQL. No test touches a shared database.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...billing.service import check_account_email
from ...constants import PAYLOAD_OVERVIEW_SOURCE_DATASET_ID
from .. import artifacts_metrics
from ..artifacts_metrics import LabelToRunRate, label_to_run_rate
from ..models import AgentConversationModel, ArtifactModel, Base, JobModel, UserModel

_OWNER = "owner@example.test"
_SINCE = datetime(2026, 12, 1, tzinfo=UTC)
_WRITE = datetime(2026, 12, 2, 12, tzinfo=UTC)


def _foreign_keys_on(dbapi_connection: object, _record: object) -> None:
    """Turn on SQLite foreign keys, so a row without its parent fails as in PostgreSQL.

    Args:
        dbapi_connection: The new DB-API connection.
        _record: The pool record (unused).
    """
    dbapi_connection.execute("PRAGMA foreign_keys=ON")  # type: ignore[attr-defined]


@pytest.fixture
def engine() -> Iterator[Engine]:
    """Yield an in-memory SQLite engine with the full schema and one owner.

    Yields:
        The engine.
    """
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    event.listen(engine, "connect", _foreign_keys_on)
    Base.metadata.create_all(engine)
    _add_user(engine, _OWNER)
    yield engine
    engine.dispose()


def _chat_id(email: str) -> str:
    """Return the id of the one chat an account owns.

    Args:
        email: The account email.

    Returns:
        A stable UUID, so the id fits the 36-character ``conversation_id`` column.
    """
    return str(uuid5(NAMESPACE_URL, email))


def _add_user(engine: Engine, email: str, *, is_internal: bool = False) -> None:
    """Add one account and one chat it owns.

    Args:
        engine: The test engine.
        email: The account email, which is also the username.
        is_internal: Whether the account is flagged internal.
    """
    with Session(engine) as session:
        session.add(UserModel(email=email, name="n", password_hash="", is_internal=is_internal))
        session.commit()
    _add_chat(engine, email)


def _add_chat(engine: Engine, email: str) -> None:
    """Add the one chat an account owns.

    Args:
        engine: The test engine.
        email: The owner's email.
    """
    with Session(engine) as session:
        session.add(AgentConversationModel(id=_chat_id(email), username=email, title="t"))
        session.commit()


def _add_artifact(
    engine: Engine, dataset_id: str | None, written_at: datetime | None, *, username: str = _OWNER
) -> None:
    """Add one artifact bound to a dataset.

    Args:
        engine: The test engine.
        dataset_id: The dataset the artifact binds to, or ``None`` for no dataset.
        written_at: The first label write, or ``None`` for no write.
        username: The owner.
    """
    with Session(engine) as session:
        session.add(
            ArtifactModel(
                username=username,
                conversation_id=_chat_id(username),
                kind="html",
                title="t",
                dataset_id=dataset_id,
                first_label_write_at=written_at,
            )
        )
        session.commit()


def _add_run(engine: Engine, dataset_id: str, created_at: datetime) -> None:
    """Add one run whose payload names a dataset.

    Args:
        engine: The test engine.
        dataset_id: The dataset the run used.
        created_at: When the run was created.
    """
    with Session(engine) as session:
        session.add(
            JobModel(
                optimization_id=str(uuid4()),
                created_at=created_at,
                username=_OWNER,
                payload_overview={PAYLOAD_OVERVIEW_SOURCE_DATASET_ID: dataset_id},
            )
        )
        session.commit()


def _rate(engine: Engine, until: datetime | None = None) -> LabelToRunRate:
    """Compute the rate from ``_SINCE``.

    Args:
        engine: The test engine.
        until: End of the range, exclusive.

    Returns:
        The rate.
    """
    with Session(engine) as session:
        return label_to_run_rate(session, _SINCE, until)


def test_no_writes_gives_a_null_rate(engine: Engine) -> None:
    """With no label write the rate is null, not zero."""
    _add_artifact(engine, "ds-1", None)

    assert _rate(engine) == LabelToRunRate(labeled_datasets=0, used_datasets=0, rate=None)


def test_a_run_inside_7_days_counts(engine: Engine) -> None:
    """A run 6 days after the write uses the dataset."""
    _add_artifact(engine, "ds-1", _WRITE)
    _add_run(engine, "ds-1", _WRITE + timedelta(days=6))

    assert _rate(engine) == LabelToRunRate(labeled_datasets=1, used_datasets=1, rate=1.0)


def test_a_run_after_7_days_does_not_count(engine: Engine) -> None:
    """A run 8 days after the write does not use the dataset in time."""
    _add_artifact(engine, "ds-1", _WRITE)
    _add_run(engine, "ds-1", _WRITE + timedelta(days=8))

    assert _rate(engine) == LabelToRunRate(labeled_datasets=1, used_datasets=0, rate=0.0)


def test_a_run_at_exactly_7_days_counts(engine: Engine) -> None:
    """The window includes its end: a run at write time plus 7 days counts."""
    _add_artifact(engine, "ds-1", _WRITE)
    _add_run(engine, "ds-1", _WRITE + timedelta(days=7))

    assert _rate(engine).used_datasets == 1


def test_a_run_at_exactly_the_write_time_does_not_count(engine: Engine) -> None:
    """The window excludes its start: a run must come after the write."""
    _add_artifact(engine, "ds-1", _WRITE)
    _add_run(engine, "ds-1", _WRITE)

    assert _rate(engine).used_datasets == 0


def test_a_run_before_the_write_does_not_count(engine: Engine) -> None:
    """A run created before the write did not use the labels."""
    _add_artifact(engine, "ds-1", _WRITE)
    _add_run(engine, "ds-1", _WRITE - timedelta(hours=1))
    _add_run(engine, "ds-other", _WRITE + timedelta(days=1))

    assert _rate(engine).used_datasets == 0


def test_a_run_before_its_own_dataset_write_does_not_count(engine: Engine) -> None:
    """Each dataset uses its own write time, not the earliest write of all datasets."""
    later_write = _WRITE + timedelta(days=3)
    _add_artifact(engine, "ds-early", _WRITE)
    _add_artifact(engine, "ds-late", later_write)
    _add_run(engine, "ds-late", _WRITE + timedelta(days=1))
    _add_run(engine, "ds-late", later_write)

    assert _rate(engine) == LabelToRunRate(labeled_datasets=2, used_datasets=0, rate=0.0)


def test_two_artifacts_on_one_dataset_count_once_at_the_first_write(engine: Engine) -> None:
    """The dataset counts once, and the window starts at the earliest write."""
    _add_artifact(engine, "ds-1", _WRITE)
    _add_artifact(engine, "ds-1", _WRITE + timedelta(days=5))
    # Inside 7 days of the second write, but not of the first.
    _add_run(engine, "ds-1", _WRITE + timedelta(days=9))

    assert _rate(engine) == LabelToRunRate(labeled_datasets=1, used_datasets=0, rate=0.0)


def test_rate_mixes_used_and_unused_datasets(engine: Engine) -> None:
    """Two labeled datasets with one run give a rate of one half."""
    _add_artifact(engine, "ds-1", _WRITE)
    _add_artifact(engine, "ds-2", _WRITE)
    _add_run(engine, "ds-1", _WRITE + timedelta(days=1))
    _add_run(engine, "ds-1", _WRITE + timedelta(days=2))

    assert _rate(engine) == LabelToRunRate(labeled_datasets=2, used_datasets=1, rate=0.5)


def test_the_range_uses_the_first_write(engine: Engine) -> None:
    """A dataset first written before the range stays out, also after a later write in it."""
    _add_artifact(engine, "ds-old", _SINCE - timedelta(days=1))
    _add_artifact(engine, "ds-old", _WRITE)
    _add_artifact(engine, "ds-late", _WRITE + timedelta(days=10))

    assert _rate(engine, until=_WRITE + timedelta(days=1)).labeled_datasets == 0
    assert _rate(engine).labeled_datasets == 1


def test_the_range_includes_since_and_excludes_until(engine: Engine) -> None:
    """A first write at ``since`` counts, and a first write at ``until`` does not."""
    until = _SINCE + timedelta(days=7)
    _add_artifact(engine, "ds-at-since", _SINCE)
    _add_artifact(engine, "ds-at-until", until)

    assert _rate(engine, until=until).labeled_datasets == 1


def test_an_artifact_without_a_dataset_does_not_count(engine: Engine) -> None:
    """A label write from an artifact with no bound dataset names no dataset."""
    _add_artifact(engine, None, _WRITE)

    assert _rate(engine) == LabelToRunRate(labeled_datasets=0, used_datasets=0, rate=None)


def test_check_internal_and_deleted_accounts_do_not_count(engine: Engine) -> None:
    """Artifacts of check, internal and deleted accounts are left out."""
    check = check_account_email("staging-sky-1051-a1b2c3")
    _add_user(engine, check)
    _add_user(engine, "admin@example.test", is_internal=True)
    _add_artifact(engine, "ds-check", _WRITE, username=check)
    _add_artifact(engine, "ds-internal", _WRITE, username="admin@example.test")
    # The chat stays, so the artifact row is valid, but the users row is gone:
    # the account deletion removes it.
    _add_chat(engine, "gone@example.test")
    _add_artifact(engine, "ds-deleted", _WRITE, username="gone@example.test")

    assert _rate(engine).labeled_datasets == 0


def test_command_prints_the_three_numbers(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The command prints both counts and the rate."""
    _add_artifact(engine, "ds-1", _WRITE)
    _add_artifact(engine, "ds-2", _WRITE)
    _add_run(engine, "ds-1", _WRITE + timedelta(days=1))
    monkeypatch.setattr(artifacts_metrics, "_engine", lambda: engine)

    assert artifacts_metrics.main(["--since", "2026-12-01"]) == 0

    assert capsys.readouterr().out.splitlines() == [
        "Labeled datasets: 2",
        "Used by a run within 7 days: 1",
        "Label-to-run rate: 50.0%",
    ]


def _no_engine() -> Engine:
    """Fail the test, so an argument error never opens the deployment database.

    Raises:
        AssertionError: Always.
    """
    raise AssertionError("the command opened a database")


def test_command_rejects_a_bad_date_with_the_expected_format(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A date that does not parse names the expected format, not a function."""
    monkeypatch.setattr(artifacts_metrics, "_engine", _no_engine)

    with pytest.raises(SystemExit):
        artifacts_metrics.main(["--since", "2026-13-01"])

    error = capsys.readouterr().err
    assert "expected YYYY-MM-DD" in error
    assert "_day" not in error


@pytest.mark.parametrize("until", ["2026-12-01", "2026-11-30"])
def test_command_rejects_an_empty_or_reversed_range(
    until: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An ``--until`` on or before ``--since`` is an error, not a silent empty result."""
    monkeypatch.setattr(artifacts_metrics, "_engine", _no_engine)

    with pytest.raises(SystemExit) as exit_info:
        artifacts_metrics.main(["--since", "2026-12-01", "--until", until])

    assert exit_info.value.code == 2
    assert "--until must be after --since" in capsys.readouterr().err
