"""Tests for HealthResponse and QueueStatusResponse infra models."""

from __future__ import annotations

from core.models.constants import HEALTH_STATUS_OK
from core.models.infra import HealthResponse


def test_health_response_default_status_is_ok() -> None:
    """Verify HealthResponse defaults its status to HEALTH_STATUS_OK."""
    resp = HealthResponse(registered_assets={"modules": [], "metrics": [], "optimizers": []})

    assert resp.status == HEALTH_STATUS_OK
