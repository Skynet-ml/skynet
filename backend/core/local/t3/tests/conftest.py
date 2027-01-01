"""Shared set-up for the tests of the local chat engine."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from ....config import settings
from .. import engine as engine_mod
from .. import tools as tools_mod


@pytest.fixture(autouse=True)
def no_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    """Forget the chat database of an earlier test, and the chats that this test gives to the engine.

    Args:
        monkeypatch: Pytest's patcher.
    """
    monkeypatch.setattr(tools_mod._Backend, "engine", None)
    monkeypatch.setattr(tools_mod._Backend, "authorization", None)
    monkeypatch.setattr(tools_mod._Shared, "servers", None)


@pytest.fixture
def engine_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the settings at the fake engine.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Pytest's patcher.

    Returns:
        The data folder of the engine.
    """
    data = tmp_path / "engine"
    data.mkdir()
    entry = str(Path(__file__).with_name("fake_engine.py"))
    monkeypatch.setattr(settings, "engine_node", sys.executable)
    monkeypatch.setattr(settings, "engine_entry", entry)
    monkeypatch.setattr(settings, "engine_t3_entry", entry)
    monkeypatch.setattr(settings, "engine_data_dir", str(data))
    monkeypatch.setattr(engine_mod, "cli_env", lambda: {"PATH": os.environ["PATH"]})
    # The real one looks for the CLIs of this computer.
    monkeypatch.setattr(engine_mod.accounts, "sync", AsyncMock())
    # Its own test covers it; here it would add a request to the ones that a test counts.
    monkeypatch.setattr(engine_mod.keep_awake, "sync", AsyncMock())
    monkeypatch.setattr(engine_mod.model_lists, "sync", AsyncMock())
    monkeypatch.setattr(engine_mod, "_FIRST_WAIT_SECONDS", 0.05)
    return data


@pytest.fixture
def noted(engine_data: Path) -> Callable[[str], list[dict[str, Any]]]:
    """Read what the fake engine wrote.

    Args:
        engine_data: The data folder of the engine.

    Returns:
        A function from a file's name to its lines.
    """

    def read(name: str) -> list[dict[str, Any]]:
        """Read one file.

        Args:
            name: The file's name.

        Returns:
            The lines; empty when the file does not exist.
        """
        file = engine_data / name
        return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []

    return read
