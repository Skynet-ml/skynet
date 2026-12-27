"""Shared fixtures for the Mac app's local tests."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from .. import app_terminal, shell_integration


@pytest.fixture(autouse=True)
def _open_terminals() -> None:
    """Let each test start shells, after a test that closed the app's terminals."""
    app_terminal.reopen()
    app_terminal._ADOPTED.clear()


@pytest.fixture(scope="session", autouse=True)
def _no_hook_files() -> Iterator[None]:
    """Delete the shells' hook files after the last test.

    Yields:
        Nothing.
    """
    yield
    shell_integration.remove_folder()
