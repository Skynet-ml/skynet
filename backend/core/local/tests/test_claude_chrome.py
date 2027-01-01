"""Tests for how Skynet finds the Claude in Chrome extension on a Mac and decides to connect to it."""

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


@pytest.mark.parametrize(
    ("saved", "variables", "flags", "expected"),
    [
        (None, {}, [], True),
        ("{}", {}, [], True),
        ('{"claudeInChromeDefaultEnabled": true}', {}, [], True),
        ('{"claudeInChromeDefaultEnabled": false}', {}, [], False),
        ("not json", {}, [], False),
        (None, {"CLAUDE_CODE_ENABLE_CFC": "0"}, [], False),
        (None, {}, ["--no-chrome"], False),
        (None, {}, ["--chrome"], False),
    ],
)
def test_the_users_own_claude_code_choice_decides(
    saved: str | None,
    variables: dict[str, str],
    flags: list[str],
    expected: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The choice in the account's own folder counts, and a variable or flag of the user stays in charge.

    Args:
        saved: The account's ``.claude.json``, or ``None`` for no file.
        variables: The user's environment variables for the CLI.
        flags: The user's launch flags.
        expected: Whether Skynet connects the chat.
        tmp_path: A temp folder.
        monkeypatch: The patcher.
    """
    monkeypatch.setattr(claude_chrome, "extension_installed", lambda: True)
    monkeypatch.setattr(claude_chrome, "claude_env", lambda: {"CLAUDE_CONFIG_DIR": str(tmp_path / "other")})
    monkeypatch.setattr(claude_chrome.cli_settings, "value_for", lambda *_args: None)
    monkeypatch.setattr(claude_chrome.cli_settings, "plain_env", lambda _provider: variables)
    monkeypatch.setattr(claude_chrome.cli_settings, "launch_flags", lambda _provider: flags)
    if saved is not None:
        (tmp_path / ".claude.json").write_text(saved, encoding="utf-8")
    assert claude_chrome.chrome_on({"CLAUDE_CONFIG_DIR": str(tmp_path)}) is expected
