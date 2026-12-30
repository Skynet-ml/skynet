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
