"""Tests for the CLI model lists that the helper VM reads (SKY-1190)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from ...sandbox.environment import ExecResult
from .. import cli_models
from ..cli_catalog import static_cli_models
from ..cli_login_folders import LoginFolderError, login_change_listeners

SETTINGS: Any = SimpleNamespace()


@pytest.fixture(autouse=True)
def _empty_cache() -> Iterator[None]:
    """Start and end each test with no cached list."""
    cli_models.clear_model_cache()
    yield
    cli_models.clear_model_cache()


def _fake_read(monkeypatch: pytest.MonkeyPatch, result: ExecResult | None) -> list[tuple[str, str]]:
    """Replace ``read_with_login`` with a stub that records each read.

    Args:
        monkeypatch: The pytest monkeypatch.
        result: What each read returns.

    Returns:
        The ``(cli, command)`` of each read, in order.
    """
    calls: list[tuple[str, str]] = []

    def fake(cli: str, _settings: Any, command: str, *, seconds: float) -> ExecResult | None:
        """Record the read and return the fixed result.

        Args:
            cli: The CLI.
            _settings: Not used.
            command: The shell command.
            seconds: The time limit.

        Returns:
            The fixed result.
        """
        assert seconds > 0
        calls.append((cli, command))
        return result

    monkeypatch.setattr(cli_models, "read_with_login", fake)
    return calls


def test_codex_list_comes_from_the_cli_in_the_helper_vm(monkeypatch: pytest.MonkeyPatch) -> None:
    """Codex lists its models with ``codex debug models`` in the helper VM, never on the host."""
    text = json.dumps({"models": [{"slug": "gpt-6.3-astra", "visibility": "list", "display_name": "GPT-6.3-Astra"}]})
    calls = _fake_read(monkeypatch, ExecResult(exit_code=0, stdout=text))

    listed = cli_models.read_cli_models("codex", SETTINGS)

    assert listed == {"source": "cli", "models": [{"id": "gpt-6.3-astra", "label": "GPT-6.3 Astra"}]}
    assert len(calls) == 1
    assert calls[0][0] == "codex"
    assert "codex debug models" in calls[0][1]


def test_antigravity_list_comes_from_agy_models(monkeypatch: pytest.MonkeyPatch) -> None:
    """agy lists its families with ``agy models`` in the helper VM."""
    calls = _fake_read(monkeypatch, ExecResult(exit_code=0, stdout="gemini-4-neon-high\tGemini 4 Neon (High)\n"))

    listed = cli_models.read_cli_models("antigravity", SETTINGS)

    assert listed == {"source": "cli", "models": [{"id": "gemini-4-neon", "label": "Gemini 4 Neon"}]}
    assert "agy models" in calls[0][1]


@pytest.mark.parametrize(
    "result",
    [None, ExecResult(exit_code=1, stdout="{}"), ExecResult(exit_code=0, stdout="not json")],
)
def test_a_failed_read_gives_the_static_list(monkeypatch: pytest.MonkeyPatch, result: ExecResult | None) -> None:
    """A read that does not run, fails or lists nothing gives the versioned list in code.

    Args:
        monkeypatch: The pytest monkeypatch.
        result: What the read returns.
    """
    _fake_read(monkeypatch, result)

    listed = cli_models.read_cli_models("codex", SETTINGS)

    assert listed["source"] == "static"
    assert listed["models"] == [{"id": arg, "label": label} for arg, label in static_cli_models("codex")]


def test_a_missing_claude_token_gives_the_static_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """A read that asks for a new sign-in still gives a list."""

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        """Raise as ``read_with_login`` does with no Claude token.

        Raises:
            LoginFolderError: Always.
        """
        raise LoginFolderError("Sign in again.")

    monkeypatch.setattr(cli_models, "read_with_login", refuse)

    assert cli_models.read_cli_models("antigravity", SETTINGS)["source"] == "static"


def test_claude_list_is_static_and_starts_no_vm(monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude Code has no model-list command, so its list comes from code with no read."""
    calls = _fake_read(monkeypatch, None)

    listed = cli_models.read_cli_models("claude", SETTINGS)

    assert listed["source"] == "static"
    assert listed["models"][0] == {"id": "claude-opus-5-5", "label": "Opus 5.5"}
    assert calls == []


def test_the_list_is_cached_until_a_login_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    """A second request takes the cached list; a sign-in or sign-out reads it again."""
    text = json.dumps({"models": [{"slug": "gpt-6-sol", "visibility": "list", "display_name": "GPT-6-Sol"}]})
    calls = _fake_read(monkeypatch, ExecResult(exit_code=0, stdout=text))

    cli_models.read_cli_models("codex", SETTINGS)
    cli_models.read_cli_models("codex", SETTINGS)
    assert len(calls) == 1

    for listener in login_change_listeners:
        listener()
    cli_models.read_cli_models("codex", SETTINGS)
    assert len(calls) == 2
