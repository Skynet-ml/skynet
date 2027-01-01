"""Tests for the user's model choices and the rows that they add to a CLI's list."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from core.config import settings
from core.local import cli_settings
from core.local.cli_model_rows import with_added_models


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the settings file in a temporary folder.

    Args:
        tmp_path: The folder.
        monkeypatch: The patcher.
    """
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))


def _row(value: str, label: str) -> dict[str, Any]:
    """Build one menu row.

    Args:
        value: The model id with its provider.
        label: The model's name.

    Returns:
        The row.
    """
    return {
        "value": value,
        "label": label,
        "provider": value.partition("/")[0],
        "provider_label": "CLI",
        "reasoning_efforts": ["high"],
        "capabilities": ["effort", "fast_mode"],
        "modes": ["ask"],
    }


@pytest.mark.parametrize("provider", ["codex-cli", "claude-code", "pi", "acp:goose"])
def test_typed_model_joins_the_list_of_each_cli(provider: str) -> None:
    """A typed id is one more row after the CLI's own, with no effort levels and no fast mode."""
    cli_settings.save_settings(provider, {"values": {"customModels": [" my/model:x ", "listed", "my/model:x"]}})
    rows = with_added_models(provider, [_row(f"{provider}/listed", "Listed")])
    assert [row["value"] for row in rows] == [f"{provider}/listed", f"{provider}/my/model:x"]
    assert rows[1]["label"] == "my/model:x"
    assert rows[1]["reasoning_efforts"] == []
    assert rows[1]["capabilities"] == ["effort"]
    assert rows[1]["modes"] == ["ask"]


def test_a_cli_with_no_list_gets_no_typed_models() -> None:
    """A CLI that is missing or failed cannot run a typed model."""
    cli_settings.save_settings("codex-cli", {"values": {"customModels": ["x"]}})
    assert with_added_models("codex-cli", []) == []


def test_only_the_models_with_a_choice_get_a_1m_row() -> None:
    """Opus 4.6 and Sonnet 4.6 run with 200K or 1M; the other models have one size."""
    rows = with_added_models(
        "claude-code",
        [_row("claude-code/claude-opus-5", "Opus 5"), _row("claude-code/claude-opus-4-6", "Opus 4.6")],
    )
    assert [(row["value"], row["label"]) for row in rows] == [
        ("claude-code/claude-opus-5", "Opus 5"),
        ("claude-code/claude-opus-4-6", "Opus 4.6"),
        ("claude-code/claude-opus-4-6[1m]", "Opus 4.6 1M"),
    ]
    assert len(with_added_models("copilot", [_row("copilot/claude-opus-4-6", "Opus 4.6")])) == 1


def test_model_choices_save_and_clear_apart_from_the_other_settings() -> None:
    """The lists keep their order, and an empty list clears one."""
    cli_settings.save_settings("claude-code", {"values": {"chrome": False, "favoriteModels": ["b", "a"]}})
    cli_settings.save_settings("claude-code", {"values": {"hiddenModels": ["GPT 5 (high)"], "modelOrder": ["a"]}})
    saved = cli_settings.save_settings("claude-code", {"values": {"modelOrder": []}})
    assert saved.values == {"chrome": False, "favoriteModels": ["b", "a"], "hiddenModels": ["GPT 5 (high)"]}


@pytest.mark.parametrize("bad", ["x", ["-c"], ["a b"], [""], ["a\nb"], ["x" * 257], [1]])
def test_a_bad_typed_model_is_refused(bad: Any) -> None:
    """A typed id is one printable word that cannot read as a flag.

    Args:
        bad: The refused value.
    """
    with pytest.raises(cli_settings.CliSettingsError):
        cli_settings.save_settings("codex-cli", {"values": {"customModels": bad}})


def test_antigravity_takes_no_typed_models() -> None:
    """Antigravity's models come only from its own account."""
    with pytest.raises(cli_settings.CliSettingsError):
        cli_settings.save_settings("antigravity", {"values": {"customModels": ["x"]}})


def test_two_windows_change_different_rows_of_the_same_settings() -> None:
    """A window sends only its own change, so a list that it loaded earlier does not undo the other window's."""
    cli_settings.save_settings("claude-code", {"env": {"A": "one", "B": "two"}})
    cli_settings.save_settings("claude-code", {"env": {"OWNER": "three"}})
    saved = cli_settings.save_settings("claude-code", {"env": {"PHONE": "four", "B": None, "GONE": None}})
    assert saved.env == {"A": "one", "OWNER": "three", "PHONE": "four"}
    renamed = cli_settings.save_settings("claude-code", {"env": {"A": None, "FIRST": "five"}})
    # A name that replaces another one in the same change takes its place in the list.
    assert list(renamed.env.items()) == [("FIRST", "five"), ("PHONE", "four"), ("OWNER", "three")]


@pytest.mark.parametrize("key", ["extraFolders", "favoriteModels", "hiddenModels", "customModels"])
def test_two_windows_change_different_rows_of_the_same_list(key: str) -> None:
    """A list takes the rows to add and to remove, and keeps the others.

    Args:
        key: The field with the list.
    """
    cli_settings.save_settings("claude-code", {"values": {key: ["/a", "/b"]}})
    cli_settings.save_settings("claude-code", {"values": {key: {"add": ["/owner"]}}})
    saved = cli_settings.save_settings("claude-code", {"values": {key: {"add": ["/phone", "/a"], "remove": ["/b"]}}})
    assert saved.values[key] == ["/a", "/owner", "/phone"]
    emptied = cli_settings.save_settings("claude-code", {"values": {key: {"remove": ["/a", "/owner", "/phone"]}}})
    assert key not in emptied.values


def test_a_change_of_a_model_list_starts_from_the_list_of_the_engine() -> None:
    """The engine keeps the model lists, so the file's copy can be old."""
    cli_settings.save_settings("codex-cli", {"values": {"favoriteModels": ["old"]}})
    change = {"values": {"favoriteModels": {"add": ["mine"]}}}
    saved = cli_settings.save_settings("codex-cli", change, {"favoriteModels": ["engine"]})
    assert saved.values["favoriteModels"] == ["engine", "mine"]


@pytest.mark.parametrize(
    "bad", [{"add": "x"}, {"add": [1]}, {"remove": "x"}, {"remove": [1]}, {"add": ["-c"]}, {"other": ["x"]}]
)
def test_a_bad_change_of_a_list_is_refused(bad: Any) -> None:
    """A change of a list holds rows to add and rows to remove, and an added row passes the check of its field.

    Args:
        bad: The refused change.
    """
    with pytest.raises(cli_settings.CliSettingsError):
        cli_settings.save_settings("codex-cli", {"values": {"customModels": bad}})


def test_the_limits_count_the_rows_that_are_already_there(monkeypatch: pytest.MonkeyPatch) -> None:
    """A small change cannot make a list longer than the limit.

    Args:
        monkeypatch: The patcher.
    """
    monkeypatch.setattr(cli_settings, "ENV_MAX_COUNT", 1)
    monkeypatch.setattr(cli_settings, "MODELS_MAX_COUNT", 1)
    cli_settings.save_settings("codex-cli", {"env": {"A": "1"}, "values": {"customModels": ["a"]}})
    for change in ({"env": {"B": "1"}}, {"values": {"customModels": {"add": ["b"]}}}):
        with pytest.raises(cli_settings.CliSettingsError):
            cli_settings.save_settings("codex-cli", change)
