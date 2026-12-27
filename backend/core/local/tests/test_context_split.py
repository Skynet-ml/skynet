"""Tests for the file paths that the context split shows."""

from pathlib import Path

import pytest

from core.local.chat_providers.context_split import shown_path


@pytest.mark.parametrize(
    ("cwd", "path", "shown"),
    [
        ("", "someone/.claude/CLAUDE.md", "~/.claude/CLAUDE.md"),
        ("", "other/notes/CLAUDE.md", "CLAUDE.md"),
        ("someone", "someone/CLAUDE.md", "CLAUDE.md"),
        ("someone/app", "someone/app/docs/CLAUDE.md", "docs/CLAUDE.md"),
    ],
)
def test_a_shown_path_never_holds_a_home_folder_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cwd: str, path: str, shown: str
) -> None:
    """Keep home folder names out, also when the chat folder is above the home folder."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "someone")
    assert shown_path(str(tmp_path / path), tmp_path / cwd) == shown
