"""Tests for the optimizer SDK call journal: answers for finished call ids (SKY-1295)."""

from __future__ import annotations

import pytest

from ..sdk_journal import SdkCallDivergedError, SdkJournal, request_digest


def test_finished_call_is_answered_without_work() -> None:
    """Answer a finished call id from the journal, and do the work only once."""
    journal = SdkJournal()
    calls: list[int] = []

    def work() -> list[int]:
        """Count one real call."""
        calls.append(1)
        return [len(calls)]

    first = journal.call("1-eval-ab", "eval", [{"run": "r1"}], work)
    again = journal.call("1-eval-ab", "eval", [{"run": "r1"}], work)
    assert first == again == [1]
    assert calls == [1]
    assert journal.finished == 1


@pytest.mark.parametrize(("step", "items"), [("eval", [{"run": "r2"}]), ("run", [{"run": "r1"}])])
def test_same_id_with_other_items_or_step_diverges(step: str, items: list[dict[str, str]]) -> None:
    """Refuse a finished call id that comes with other items or another step."""
    journal = SdkJournal()
    journal.call("1-eval-ab", "eval", [{"run": "r1"}], lambda: [1])
    with pytest.raises(SdkCallDivergedError):
        journal.call("1-eval-ab", step, items, lambda: [2])


def test_failed_work_keeps_no_answer() -> None:
    """Keep no answer for a call whose work raised, so the next call with that id does the work."""
    journal = SdkJournal()

    def fail() -> list[int]:
        """Fail like a stopped run."""
        raise RuntimeError("stopped")

    with pytest.raises(RuntimeError):
        journal.call("1-edit-ab", "edit", [], fail)
    assert journal.call("1-edit-ab", "edit", [], lambda: [3]) == [3]


def test_digest_ignores_key_order() -> None:
    """Hash a request as canonical JSON, so key order does not change it."""
    assert request_digest("eval", {"a": 1, "b": 2}) == request_digest("eval", {"b": 2, "a": 1})
    assert request_digest("eval", {"a": 1}) != request_digest("edit", {"a": 1})
