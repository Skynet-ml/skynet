"""Tests for the CLIs that the local engine downloaded into its own folder."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from core.local import claude_code


@pytest.fixture
def tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Give an engine folder on a computer that has no CLI of its own.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Replaces the search of the computer.

    Returns:
        The engine's folder of downloaded tools.
    """

    def no_shell(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        """Answer as a login shell that does not find the program."""
        return subprocess.CompletedProcess([], 1, stdout="", stderr="")

    monkeypatch.setattr(claude_code, "IS_WINDOWS", False)
    monkeypatch.setattr(claude_code, "search_path", lambda: str(tmp_path / "bin"))
    monkeypatch.setattr(claude_code.subprocess, "run", no_shell)
    monkeypatch.setattr(claude_code.settings, "engine_data_dir", str(tmp_path / "engine"))
    return tmp_path / "engine" / "tools"


def _program(path: Path) -> Path:
    """Write a program file that is never started.

    Args:
        path: Where the file goes.

    Returns:
        The same path.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 1\n")
    path.chmod(0o755)
    return path


def test_the_active_download_of_the_engine_is_found(tools: Path) -> None:
    """Only the version that the engine uses now counts."""
    assert claude_code.find_cli("codex") is None
    _program(tools / "codex" / "1.0.0" / "bin" / "codex")
    newest = _program(tools / "codex" / "1.1.0" / "bin" / "codex")
    assert claude_code.find_cli("codex") is None
    (tools / "codex" / "active.json").write_text(json.dumps({"version": "1.1.0"}))
    assert claude_code.find_cli("codex") == str(newest)

    agy = _program(tools / "antigravity-acp" / "mac" / "versions" / "r2" / "antigravity")
    (tools / "antigravity-acp" / "mac" / "active.json").write_text(json.dumps({"releaseId": "r2"}))
    assert claude_code.find_cli("agy") == str(agy)
    assert claude_code.find_cli("claude") is None


def test_a_cli_of_the_computer_wins_over_the_download(tools: Path, tmp_path: Path) -> None:
    """The vendor's own install comes before the engine's copy."""
    _program(tools / "codex" / "1.1.0" / "bin" / "codex")
    (tools / "codex" / "active.json").write_text(json.dumps({"version": "1.1.0"}))
    own = _program(tmp_path / "bin" / "codex")
    assert claude_code.find_cli("codex") == str(own)


@pytest.mark.parametrize("record", ["", "[]", "{}", '{"version": "9.9.9"}'])
def test_a_broken_record_gives_no_program(tools: Path, record: str) -> None:
    """A record that is not readable or names a missing version finds nothing."""
    (tools / "codex").mkdir(parents=True)
    (tools / "codex" / "active.json").write_text(record)
    assert claude_code.find_cli("codex") is None
