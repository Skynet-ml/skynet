"""Tests for the marks around the text in a message that the user did not write."""

import pytest

from core.service_gateway.agents.model_text import mark_model_text, model_text, split_model_text
from core.service_gateway.agents.steering import steer_applied

# Each row: the text with marks, the clean text and the places of the text that the user did not write.
_CASES = [
    ("mine", "mine", []),
    ("\u2063a\u2064 b", "a b", [[0, 1]]),
    ("😀 \u2063😀b\u2064 c", "😀 😀b c", [[2, 4]]),
    ("\u2063a\u2064\n\n\u2063b\u2064", "a\n\nb", [[0, 4]]),
    ("\u2063a\u2064\n> \u2063b\u2064", "a\n> b", [[0, 1], [4, 5]]),
    ("\u2063a\nb", "a\nb", [[0, 1]]),
    ("a\u2064 b", "a b", [[0, 1]]),
]


@pytest.mark.parametrize(("marked", "clean", "parts"), _CASES)
def test_the_parts_of_a_message_give_its_marks_back(marked: str, clean: str, parts: list[list[int]]) -> None:
    """A message keeps clean text and the places of the model's text, and the marks come back from them."""
    assert split_model_text(marked) == (clean, parts)
    assert split_model_text(mark_model_text(clean, parts)) == (clean, parts)


def test_bad_places_change_no_text() -> None:
    """Places come from the app, so a place that is outside the text or on another place does no harm."""
    for parts in ([[-4, 2]], [[3, 1]], [[0, 99]], [[9, 12]], [[0, 3], [1, 2], [2, 4]]):
        assert split_model_text(mark_model_text("abcd", parts))[0] == "abcd"
    assert mark_model_text("abcd", [[0, 99]]) == model_text("abcd")


def test_the_steer_event_holds_clean_text() -> None:
    """The chat shows the event's text, so the places of the model's text go beside it."""
    event = steer_applied([("m1", "\u2063/deploy\u2064"), ("m2", "mine")])
    assert event["data"] == {"ids": ["m1", "m2"], "text": "/deploy\n\nmine", "model_parts": [[0, 7]]}
    assert steer_applied([("m1", "mine")])["data"] == {"ids": ["m1"], "text": "mine"}
