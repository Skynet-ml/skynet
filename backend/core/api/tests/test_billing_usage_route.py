"""Tests for ``GET /billing/usage``: the token split, hour buckets and time zone (SKY-1360)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from core.api.auth import AuthenticatedUser, get_authenticated_user
from core.api.routers.billing import create_billing_router
from core.config import settings
from core.storage.models import Base, WalletLedgerModel

_USER = "u@x.com"
_SPLIT = {
    "cache_read_tokens": 600,
    "cache_write_tokens": 100,
    "reasoning_tokens": 20,
    "input_cost_micro_usd": 50_000,
    "cache_read_cost_micro_usd": 10_000,
    "cache_write_cost_micro_usd": 20_000,
    "output_cost_micro_usd": 120_000,
    "cache_savings_micro_usd": 30_000,
}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, Engine]]:
    """Serve the billing router for one signed-in user over an in-memory database.

    Args:
        monkeypatch: Builds the hosted route set.

    Yields:
        The test client and the database engine.
    """
    monkeypatch.setattr(settings, "local_mode", False)
    # TestClient serves on another thread, so the in-memory database must share one connection.
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    app = FastAPI()
    app.include_router(create_billing_router(job_store=SimpleNamespace(engine=engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(_USER, "user", ())
    with TestClient(app) as test_client:
        yield test_client, engine
    Base.metadata.drop_all(engine)


def _add_run(engine: Engine, when: datetime, delta: int, *, split: bool = True) -> None:
    """Insert one run row, with or without the token split.

    Args:
        engine: Test database engine.
        when: ``created_at`` of the row.
        delta: Signed delta in cents.
        split: Whether the row carries the split columns (a legacy row does not).
    """
    with Session(engine) as session:
        session.add(
            WalletLedgerModel(
                username=_USER,
                delta_cents=delta,
                kind="run",
                description="run",
                model="m",
                created_at=when,
                input_tokens=1000,
                output_tokens=200,
                **(_SPLIT if split else {}),
            )
        )
        session.commit()


def test_usage_route_returns_the_split_per_day_and_model(client: tuple[TestClient, Engine]) -> None:
    """A daily window returns the split on every row, keeps the old fields, and sums legacy rows as zero.

    Args:
        client: Test client and engine.
    """
    test_client, engine = client
    now = datetime.now(UTC)
    _add_run(engine, now - timedelta(days=2), -30)
    _add_run(engine, now - timedelta(days=2), -10, split=False)
    body = test_client.get(
        "/billing/usage",
        params={"start": (now - timedelta(days=7)).isoformat(), "end": now.isoformat()},
    ).json()
    assert body["resolution"] == "day"
    assert body["by_hour"] == []
    assert body["billed_cents"] == 40
    (day,) = body["by_day"]
    (model,) = body["by_model"]
    assert (day["billed_cents"], day["runs"], day["input_tokens"]) == (40, 2, 2000)
    assert (model["cents"], model["runs"], model["output_tokens"]) == (40, 2, 400)
    for row in (day, model):
        assert {name: row[name] for name in _SPLIT} == _SPLIT


def test_usage_route_returns_hour_buckets_for_one_day(client: tuple[TestClient, Engine]) -> None:
    """A 24-hour window answers with hour buckets keyed like JavaScript's toISOString.

    Args:
        client: Test client and engine.
    """
    test_client, engine = client
    start = datetime(2026, 12, 1, 10, 30, tzinfo=UTC)
    _add_run(engine, start + timedelta(hours=5, minutes=1), -25)
    body = test_client.get(
        "/billing/usage",
        params={"start": "2026-12-01T10:30:00.000Z", "end": "2026-12-02T10:30:00.000Z"},
    ).json()
    assert body["resolution"] == "hour"
    (hour,) = body["by_hour"]
    assert hour["hour_start"] == "2026-12-01T15:30:00.000Z"
    assert (hour["billed_cents"], hour["cache_read_tokens"]) == (25, 600)
    assert body["by_day"][0]["date"] == "2026-12-01"


def test_usage_route_cuts_days_in_the_requested_zone(client: tuple[TestClient, Engine]) -> None:
    """``tz`` picks the calendar days; an unknown zone falls back to UTC instead of failing.

    Args:
        client: Test client and engine.
    """
    test_client, engine = client
    _add_run(engine, datetime(2026, 12, 1, 23, 0, tzinfo=UTC), -30)
    window = {"start": "2026-11-28T00:00:00Z", "end": "2026-12-03T00:00:00Z"}

    def days(tz: str) -> list[str]:
        """Return the per-day dates for one ``tz`` value.

        Args:
            tz: The zone to send.

        Returns:
            The dates of the per-day rows.
        """
        response = test_client.get("/billing/usage", params={**window, "tz": tz})
        assert response.status_code == 200
        return [row["date"] for row in response.json()["by_day"]]

    assert days("Asia/Jerusalem") == ["2026-12-02"]
    assert days("Not/AZone") == ["2026-12-01"]
    assert days("../etc") == ["2026-12-01"]
