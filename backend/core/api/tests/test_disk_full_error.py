"""Tests for the Mac app's disk-full error (SKY-1187).

The Mac app has no storage budget, so a full disk is its one storage limit.
The real ``create_app()`` error handler must turn it into a coded 507, and
leave every other unhandled error, and hosted mode, as a generic 500.
"""

from __future__ import annotations

import errno
from collections.abc import Iterator
from typing import cast
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg2 import errors as pg_errors
from sqlalchemy.exc import OperationalError

from ...config import settings
from ...registry.core import ServiceRegistry
from ..app import create_app

DiskFull = pg_errors.lookup("53100")


@pytest.fixture
def client() -> Iterator[TestClient]:
    """Build a client around the real app with the worker and store stubbed.

    Yields:
        A ``TestClient`` that returns server errors as responses.
    """
    with (
        patch("core.api.app.get_job_store", return_value=MagicMock()),
        patch("core.api.app.get_worker", return_value=MagicMock()),
        TestClient(create_app(registry=ServiceRegistry()), raise_server_exceptions=False) as test_client,
    ):
        yield test_client


def _raise_on_probe(client: TestClient, exc: Exception) -> None:
    """Add a ``/__disk_probe`` route that raises ``exc``.

    Args:
        client: The test client whose app gets the route.
        exc: The exception the route raises.
    """

    async def _probe() -> None:
        """Raise the configured exception.

        Raises:
            Exception: Always, the configured one.
        """
        raise exc

    cast(FastAPI, client.app).add_api_route("/__disk_probe", _probe)


def _wrapped_enospc() -> RuntimeError:
    """Build an error whose cause is an ``ENOSPC`` ``OSError``.

    Returns:
        A ``RuntimeError`` that chains the disk error.
    """
    try:
        raise OSError(errno.ENOSPC, "No space left on device")
    except OSError as cause:
        error = RuntimeError("write failed")
        error.__cause__ = cause
        return error


@pytest.mark.parametrize(
    "exc",
    [
        OperationalError("INSERT INTO jobs", {}, DiskFull("could not extend file")),
        _wrapped_enospc(),
    ],
    ids=["postgres-disk-full", "enospc-cause"],
)
def test_local_mode_disk_full_returns_coded_507(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    """A full disk in the Mac app returns the ``local.disk_full`` code, not a crash."""
    monkeypatch.setattr(settings, "local_mode", True)
    _raise_on_probe(client, exc)

    response = client.get("/__disk_probe")

    assert response.status_code == 507
    assert response.json()["code"] == "local.disk_full"


def test_hosted_disk_full_stays_a_generic_500(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Hosted mode keeps the generic error: the "free up space on your Mac" text does not fit there."""
    monkeypatch.setattr(settings, "local_mode", False)
    _raise_on_probe(client, OperationalError("INSERT INTO jobs", {}, DiskFull("could not extend file")))

    response = client.get("/__disk_probe")

    assert response.status_code == 500
    assert "code" not in response.json()


def test_local_mode_other_errors_stay_a_generic_500(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a full disk gets the special error in the Mac app."""
    monkeypatch.setattr(settings, "local_mode", True)
    _raise_on_probe(client, OSError(errno.EACCES, "Permission denied"))

    response = client.get("/__disk_probe")

    assert response.status_code == 500
