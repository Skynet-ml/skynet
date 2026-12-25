"""Tests for the command sandbox setting that the Mac app keeps for turns without a window."""

from __future__ import annotations

from pathlib import Path

import pytest

from .. import command_sandbox
from ..command_sandbox import SETTING_FILE, remember, remembered


@pytest.mark.parametrize("stored", ['{"on": fal', '{"on": "false"}'])
def test_a_broken_setting_file_does_not_turn_the_sandbox_off(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stored: str
) -> None:
    """The setting is then unknown, which keeps the sandbox on, and the next message repairs the file.

    Args:
        monkeypatch: Sets the app's state folder.
        tmp_path: The app's state folder.
        stored: The content of the file.
    """
    monkeypatch.setattr(command_sandbox.settings, "local_state_dir", str(tmp_path))
    (tmp_path / SETTING_FILE).write_text(stored, encoding="utf-8")
    assert remembered() is None
    remember(False)
    assert remembered() is False


def test_without_a_state_folder_the_process_keeps_the_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    """A development backend has no state folder, and its scheduled turns still follow the last message.

    Args:
        monkeypatch: Removes the state folder and what an earlier test sent.
    """
    monkeypatch.setattr(command_sandbox.settings, "local_state_dir", "")
    monkeypatch.setattr(command_sandbox, "_without_folder", None)
    assert remembered() is None
    remember(False)
    assert remembered() is False
