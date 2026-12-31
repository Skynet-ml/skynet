"""Tests that a value of a wrong type is refused, and does not stop the check itself."""

from __future__ import annotations

from typing import Any

import pytest

from ..client import T3EngineError
from ..source_control import check_source_control
from ..text_rules import check_text_rules


@pytest.mark.parametrize("value", [[], {}, 3])
def test_a_value_that_cannot_be_in_a_set_is_refused(value: Any) -> None:
    """A list has no hash, so a set test without a type test would fail with another error."""
    generator = {"name": "Mine", "kind": value, "url": "https://api.example.com/v1"}
    with pytest.raises(T3EngineError):
        check_text_rules("textGeneration", "saveGenerator", [generator])
    with pytest.raises(T3EngineError):
        check_source_control("sourceControl", "setMergeMethod", [{"method": value}])
    check_text_rules("textGeneration", "saveGenerator", [{**generator, "kind": "anthropic"}])
    check_source_control("sourceControl", "setMergeMethod", [{"method": "squash"}])
