"""Tests for how Skynet finds the Claude in Chrome extension on a Mac."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.local import claude_chrome


@pytest.mark.parametrize(
    "profile", ["Google/Chrome/Default", "Google/Chrome/Profile 7", "Arc/User Data/Default", "com.operasoftware.Opera"]
)
def test_the_extension_is_found_in_a_folder_that_cannot_be_listed(
    profile: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """macOS refuses to list the Chrome folder to another app, and that read as no extension."""

    def refuse(path: Path) -> None:
        """Refuse to list a folder, as macOS does.

        Args:
            path: The folder.
        """
        raise PermissionError(1, "Operation not permitted", str(path))

    monkeypatch.setattr(claude_chrome, "IS_WINDOWS", False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(Path, "iterdir", refuse)
    folder = tmp_path / "Library" / "Application Support" / profile / "Extensions"
    folder.mkdir(parents=True)
    assert not claude_chrome.extension_installed()
    (folder / claude_chrome._EXTENSION_ID).mkdir()
    assert claude_chrome.extension_installed()
