"""Tests for the /optimizations response models."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from core.models.common import ColumnMapping, OptimizationStatus
from core.models.optimizations import (
    OptimizationStatusResponse,
    OptimizationSummaryResponse,
)


def _required_base_fields() -> dict:
    """Return the minimum fields _JobResponseBase subclasses require.

    Returns:
        Dict containing the required ``optimization_id``, ``optimization_type``,
        ``status``, and ``created_at`` fields used by every job response.
    """
    return {
        "optimization_id": "abc123",
        "optimization_type": "blackbox",
        "status": OptimizationStatus.success,
        "created_at": datetime.now(tz=UTC),
    }


def test_optimization_status_response_minimal() -> None:
    """Verify OptimizationStatusResponse validates the minimum required base fields."""
    resp = OptimizationStatusResponse.model_validate(_required_base_fields())

    assert resp.optimization_id == "abc123"
    assert resp.optimization_type == "blackbox"
    assert resp.status is OptimizationStatus.success
    assert resp.progress_events == []
    assert resp.logs == []
    assert resp.blackbox_result is None


def test_optimization_status_response_persists_column_mapping() -> None:
    """Verify OptimizationStatusResponse persists a ColumnMapping value."""
    payload = _required_base_fields()
    payload["column_mapping"] = ColumnMapping(inputs={"q": "q"}, outputs={"a": "a"})
    resp = OptimizationStatusResponse.model_validate(payload)

    assert resp.column_mapping is not None
    assert resp.column_mapping.inputs == {"q": "q"}


def test_summary_response_coerces_legacy_list_column_mapping() -> None:
    """A legacy list-shaped column_mapping coerces to identity dicts, not a failure.

    Regression: older optimizations persisted ``inputs``/``outputs`` as bare
    lists of column names, which failed dict validation and took down the
    entire ``list_jobs`` listing — one malformed row 500'd the whole response.
    """
    payload = _required_base_fields()
    payload["column_mapping"] = {"inputs": ["ticket_text"], "outputs": ["category"]}

    resp = OptimizationSummaryResponse.model_validate(payload)

    assert resp.column_mapping is not None
    assert resp.column_mapping.inputs == {"ticket_text": "ticket_text"}
    assert resp.column_mapping.outputs == {"category": "category"}


def test_summary_response_keeps_dict_column_mapping_untouched() -> None:
    """A well-formed dict column_mapping is passed through unchanged by the coercion."""
    payload = _required_base_fields()
    payload["column_mapping"] = {"inputs": {"question": "q"}, "outputs": {"answer": "a"}}

    resp = OptimizationSummaryResponse.model_validate(payload)

    assert resp.column_mapping is not None
    assert resp.column_mapping.inputs == {"question": "q"}
    assert resp.column_mapping.outputs == {"answer": "a"}


@pytest.mark.parametrize("legacy_state", ["waiting_for_usage", "resuming"])
def test_summary_response_normalizes_internal_recovery_phases(legacy_state: str) -> None:
    """Expose one stable recovering state while retaining the internal phase.

    Args:
        legacy_state: Previously persisted internal state discriminator.
    """
    payload = _required_base_fields()
    payload["recovery"] = {"state": legacy_state, "reason": "continuing"}

    response = OptimizationSummaryResponse.model_validate(payload)

    assert response.recovery == {"state": "recovering", "phase": legacy_state, "reason": "continuing"}


def test_summary_response_handles_unknown_recovery_state_defensively() -> None:
    """Render unknown persisted states as unavailable rather than breaking clients."""
    payload = _required_base_fields()
    payload["recovery"] = {"state": "future_phase"}

    response = OptimizationSummaryResponse.model_validate(payload)

    assert response.recovery == {
        "state": "unavailable",
        "phase": "future_phase",
        "reason": "This run has an unsupported recovery state.",
    }


def test_summary_response_exposes_an_interrupted_stop_as_supported() -> None:
    """Show a run the orphan sweep stopped as interrupted, with a reason that says how to continue."""
    payload = _required_base_fields()
    payload["recovery"] = {"state": "interrupted", "interrupted_budget_generation": 2}

    response = OptimizationSummaryResponse.model_validate(payload)

    assert response.recovery == {
        "state": "interrupted",
        "interrupted_budget_generation": 2,
        "reason": "The run stopped because its worker went away. Resume it to continue in its own budget.",
    }


def test_optimization_summary_response_metric_fields_default_none() -> None:
    """Verify OptimizationSummaryResponse defaults metric fields to None."""
    resp = OptimizationSummaryResponse.model_validate(_required_base_fields())

    assert resp.baseline_test_metric is None
    assert resp.optimized_test_metric is None
    assert resp.metric_improvement is None
    assert resp.progress_count == 0
    assert resp.log_count == 0
