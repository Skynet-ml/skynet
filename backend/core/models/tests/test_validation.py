"""Tests for ValidateCodeRequest and ValidateCodeResponse models."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from core.models.validation import ValidateCodeRequest


def _column_mapping() -> dict[str, Any]:
    """Return a minimal valid column mapping payload for validation tests.

    Returns:
        A column mapping dict with one input and one output binding.
    """
    return {"inputs": {"q": "q"}, "outputs": {"a": "a"}}


def test_validate_code_request_accepts_signature_only() -> None:
    """Verify ValidateCodeRequest accepts signature_code without metric_code."""
    req = ValidateCodeRequest.model_validate({"signature_code": "class S: pass", "column_mapping": _column_mapping()})

    assert req.signature_code == "class S: pass"
    assert req.metric_code is None


def test_validate_code_request_accepts_metric_only() -> None:
    """Verify ValidateCodeRequest accepts metric_code without signature_code."""
    req = ValidateCodeRequest.model_validate(
        {"metric_code": "def m(e, p): return 1.0", "column_mapping": _column_mapping()}
    )

    assert req.metric_code == "def m(e, p): return 1.0"
    assert req.signature_code is None


def test_validate_code_request_accepts_both_blocks() -> None:
    """Verify ValidateCodeRequest accepts both signature_code and metric_code together."""
    req = ValidateCodeRequest.model_validate(
        {
            "signature_code": "class S: pass",
            "metric_code": "def m(e, p): return 1.0",
            "column_mapping": _column_mapping(),
        }
    )

    assert req.signature_code is not None
    assert req.metric_code is not None


def test_validate_code_request_rejects_invalid_column_mapping() -> None:
    """Verify ValidateCodeRequest rejects a column mapping with no inputs."""
    with pytest.raises(ValidationError, match="At least one input"):
        ValidateCodeRequest.model_validate(
            {"signature_code": "class S: pass", "column_mapping": {"inputs": {}, "outputs": {"a": "a"}}}
        )


def test_validate_code_request_accepts_missing_code_blocks() -> None:
    """Verify route-level validation can report missing code as a normal response."""
    req = ValidateCodeRequest.model_validate({"column_mapping": _column_mapping()})

    assert req.signature_code is None
    assert req.metric_code is None
