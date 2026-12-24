"""Guards for every backend test."""

from __future__ import annotations

import pytest

import fast_test_setup
from core.local import git_access

fast_test_setup.install()


@pytest.fixture(autouse=True)
def _no_mac_sign_in_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop any test from probing the developer's own gh, git or SSH sign-in, which calls github.com.

    On the Mac, every GitHub read runs these checks (SKY-1272). A test of the
    checks or of the Mac's default method sets its own.

    Args:
        monkeypatch: Pytest monkeypatch.
    """

    def refuse() -> bool:
        """Fail the test that reaches the real sign-in probe.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError("A test must not probe this Mac's real git sign-in.")

    monkeypatch.setattr(git_access, "_DETECTED", [])
    monkeypatch.setattr(git_access, "gh_signed_in", refuse)
    monkeypatch.setattr(git_access, "ssh_signed_in", refuse)
