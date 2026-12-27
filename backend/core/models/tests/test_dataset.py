"""Tests for dataset profile, plan, and request/response models."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from core.models.common import ColumnMapping, SplitCounts, SplitFractions
from core.models.dataset import (
    DatasetProfile,
    ProfileDatasetRequest,
    SplitPlan,
    TargetColumnProfile,
)


def test_target_column_profile_unique_values_must_be_non_negative() -> None:
    """Verify TargetColumnProfile rejects a negative unique_values count."""
    with pytest.raises(ValidationError):
        TargetColumnProfile(name="answer", kind="numeric", unique_values=-1)


def test_dataset_profile_rejects_negative_counts() -> None:
    """Verify DatasetProfile rejects negative row_count or column_count."""
    with pytest.raises(ValidationError):
        DatasetProfile(row_count=-1, column_count=2)
    with pytest.raises(ValidationError):
        DatasetProfile(row_count=10, column_count=-1)


def test_split_plan_rejects_negative_seed() -> None:
    """Verify SplitPlan rejects a negative seed."""
    with pytest.raises(ValidationError):
        SplitPlan(
            fractions=SplitFractions(),
            shuffle=True,
            seed=-1,
            counts=SplitCounts(train=70, val=15, test=15),
        )


def test_profile_dataset_request_seed_defaults_none() -> None:
    """Verify ProfileDatasetRequest defaults seed to None."""
    req = ProfileDatasetRequest(
        dataset=[{"q": "a", "a": "b"}],
        column_mapping=ColumnMapping(inputs={"q": "q"}, outputs={"a": "a"}),
    )

    assert req.seed is None
