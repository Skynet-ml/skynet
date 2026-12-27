"""Tests for the text of a remote server's error that the agent reads."""

from __future__ import annotations

import pytest

from core.billing.credential_safety import safe_server_words


@pytest.mark.parametrize(
    "sentence",
    [
        "Your Basic subscription does not allow this",
        "Bearer authentication failed",
        "Bearer Authentication failed.",
        "basic: required field title",
        "The Basic workspace, with bearer (opaque) tokens",
        "Use a bearer credential.",
        "basic basic features only",
    ],
)
def test_normal_words_after_a_scheme_name_stay(sentence: str) -> None:
    """A sentence that only names a scheme or a plan reaches the agent unchanged."""
    assert safe_server_words(sentence, ()) == sentence


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("Authorization: Bearer abcdef123456", "abcdef123456"),
        ("bad Bearer eyJmYWtl.eyJmYWtl.eyJmYWtl token", "eyJmYWtl.eyJmYWtl.eyJmYWtl"),
        ("Basic dXNlcjpwYXNz is wrong", "dXNlcjpwYXNz"),
        ("Basic ZmFrZTpmYWtl==", "ZmFrZTpmYWtl"),
        ("bearer: sk-fake-value-here", "sk-fake-value-here"),
        ("Bearer fake_value_here.", "fake_value_here"),
        ("bearer FAKEVALUE", "FAKEVALUE"),
        ("bearer fakeValue", "fakeValue"),
        ("Bearer abcdefghijklmnopqrstuvwxyz", "abcdefghijklmnopqrstuvwxyz"),
        ("basic bearer abcdef123456", "abcdef123456"),
        # In a header nothing but a credential follows the scheme, so its shape does not count.
        ("sent Authorization: Bearer fakevalue", "fakevalue"),
        ("sent 'authorization': 'Basic fakevalue'", "fakevalue"),
        ("authorization=Bearer abc", "abc"),
    ],
)
def test_a_value_with_the_shape_of_a_credential_goes(text: str, value: str) -> None:
    """A credential after a scheme name is removed, also when only its shape gives it away."""
    words = safe_server_words(text, ())

    assert value not in words
    assert "[REDACTED]" in words
