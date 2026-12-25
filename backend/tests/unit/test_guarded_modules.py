"""Check the guards of ``fast_test_setup.py`` for modules that load only when a test needs them."""

from __future__ import annotations

import pytest

import fast_test_setup


def test_an_unknown_guarded_module_is_refused() -> None:
    """A guard must name a module that the late-import check knows."""
    with pytest.raises(KeyError):
        fast_test_setup.guarded_module("core.config")
