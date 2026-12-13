"""Tests for the server-side held-out split."""

from __future__ import annotations

import pytest

from core.models.common import SplitFractions
from core.models.unified import MIN_PAIRS_FOR_HELD_OUT, UnifiedCase
from core.service_gateway.optimization.unified.split import (
    report_cases,
    selection_cases,
    split_cases,
)


def _cases(n: int) -> list[UnifiedCase]:
    """Build ``n`` numbered cases.

    Args:
        n: How many cases.

    Returns:
        Cases whose input carries their index.
    """
    return [UnifiedCase(input={"i": i}, expected={"answer": str(i)}) for i in range(n)]


def _ids(cases: list[UnifiedCase]) -> list[int]:
    """Read the case indices.

    Args:
        cases: Cases built by :func:`_cases`.

    Returns:
        Their ``input["i"]`` values.
    """
    return [case.input["i"] for case in cases]


def test_pairs_split_sizes_follow_the_fractions() -> None:
    """Twenty cases at 0.7/0.15/0.15 split 14/3/3 with test held out."""
    splits = split_cases(_cases(20), "pairs", SplitFractions(), shuffle=True, seed=3)
    assert (len(splits.train), len(splits.val), len(splits.test)) == (14, 3, 3)
    assert splits.counts.held_out is True
    assert splits.counts.selection_split == "val"
    assert splits.counts.report_split == "test"
    assert sorted(_ids(splits.train + splits.val + splits.test)) == list(range(20))


def test_split_is_deterministic_for_a_seed() -> None:
    """The same seed gives the same split; a different seed shuffles differently."""
    first = split_cases(_cases(20), "pairs", SplitFractions(), shuffle=True, seed=7)
    again = split_cases(_cases(20), "pairs", SplitFractions(), shuffle=True, seed=7)
    other = split_cases(_cases(20), "pairs", SplitFractions(), shuffle=True, seed=8)
    assert _ids(first.test) == _ids(again.test)
    assert _ids(first.train) == _ids(again.train)
    assert _ids(first.train + first.val + first.test) != _ids(other.train + other.val + other.test)


def test_no_shuffle_keeps_submitted_order() -> None:
    """Without shuffling the slices follow the submitted order."""
    splits = split_cases(_cases(20), "pairs", SplitFractions(), shuffle=False, seed=1)
    assert _ids(splits.train) == list(range(14))
    assert _ids(splits.test) == [17, 18, 19]


@pytest.mark.parametrize("n", list(range(2, MIN_PAIRS_FOR_HELD_OUT)))
def test_too_few_pairs_hold_nothing_out(n: int) -> None:
    """Below the held-out minimum, test is empty and reporting falls back to validation.

    Args:
        n: Case count below the minimum.
    """
    splits = split_cases(_cases(n), "pairs", SplitFractions(), shuffle=True, seed=1)
    assert splits.test == []
    assert splits.counts.held_out is False
    assert len(splits.train) + len(splits.val) == n
    assert splits.counts.report_split in {"val", "all"}
    assert report_cases(splits) == (splits.val or splits.train)


def test_single_mode_uses_the_one_case_everywhere() -> None:
    """Single mode trains, selects and reports on its one case."""
    splits = split_cases(_cases(1), "single", SplitFractions(), shuffle=True, seed=1)
    assert _ids(splits.train) == _ids(splits.val) == _ids(splits.test) == [0]
    assert splits.counts.selection_split == "all"
    assert splits.counts.report_split == "all"
    assert splits.counts.held_out is False


def test_empty_val_selects_on_train() -> None:
    """With no validation fraction, selection falls back to the train cases."""
    splits = split_cases(_cases(10), "pairs", SplitFractions(train=0.8, val=0.0, test=0.2), shuffle=False, seed=0)
    assert splits.val == []
    assert splits.counts.selection_split == "train"
    assert selection_cases(splits) == splits.train


@pytest.mark.parametrize("n", [3, 20])
@pytest.mark.parametrize(
    ("fractions", "expected"),
    [
        (SplitFractions(train=1.0, val=0.0, test=0.0), "train"),
        (SplitFractions(train=0.0, val=1.0, test=0.0), "val"),
        (SplitFractions(train=0.0, val=0.0, test=1.0), "test"),
    ],
)
def test_one_split_fraction_searches_on_every_case(n: int, fractions: SplitFractions, expected: str) -> None:
    """A split that puts every case in one part is valid, and train is never empty (SKY-1196).

    Args:
        n: Case count, below and above the held-out minimum.
        fractions: A split with one part at 1.0.
        expected: The part that holds every case.
    """
    splits = split_cases(_cases(n), "pairs", fractions, shuffle=True, seed=1)
    assert sorted(_ids(splits.train)) == list(range(n)), expected
    assert splits.val == []
    assert splits.test == []
    assert splits.counts.held_out is False
    assert splits.counts.selection_split == "train"
    assert splits.counts.report_split == "all"
    assert report_cases(splits) == splits.train


def test_custom_split_follows_the_fractions() -> None:
    """A custom 50/30/20 split of twenty cases gives 10/6/4."""
    splits = split_cases(_cases(20), "pairs", SplitFractions(train=0.5, val=0.3, test=0.2), shuffle=True, seed=1)
    assert (len(splits.train), len(splits.val), len(splits.test)) == (10, 6, 4)
    assert splits.counts.held_out is True


def test_no_train_fraction_searches_on_validation_and_keeps_test() -> None:
    """A 0/50/50 split searches on its validation cases and still holds test out."""
    splits = split_cases(_cases(20), "pairs", SplitFractions(train=0.0, val=0.5, test=0.5), shuffle=False, seed=0)
    assert _ids(splits.train) == list(range(10))
    assert splits.val == []
    assert _ids(splits.test) == list(range(10, 20))
    assert splits.counts.held_out is True
