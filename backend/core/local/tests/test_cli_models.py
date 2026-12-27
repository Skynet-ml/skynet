"""Tests for the CLI model lists that the helper VM reads (SKY-1190)."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ...sandbox import sync_bridge
from ...sandbox.environment import ExecResult
from .. import cli_login_folders, cli_models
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


def test_the_claude_list_comes_from_the_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    """A model that only the CLI knows is first, and the older models stay after it."""
    answer = {"type": "control_response", "response": {"response": {"models": [{"value": "claude-opus-6-1"}]}}}
    _fake_read(monkeypatch, ExecResult(exit_code=0, stdout=json.dumps(answer)))

    listed = cli_models.read_cli_models("claude", SETTINGS)

    assert listed["source"] == "cli"
    assert listed["models"][0] == {"id": "claude-opus-6-1", "label": "Opus 6.1"}
    assert {"id": "claude-opus-5-5", "label": "Opus 5.5"} in listed["models"]


@pytest.mark.parametrize("answers", [True, False])
def test_the_claude_command_works_in_a_shell(answers: bool, tmp_path: Path) -> None:
    """The command keeps the input open until the answer, and ends when the CLI stops with no answer.

    Args:
        answers: Whether the fake CLI answers the message.
        tmp_path: Holds the fake CLI.
    """
    row = '{"type":"control_response","response":{"response":{"models":[{"value":"claude-opus-6-1"}]}}}'
    fake = tmp_path / "claude"
    # As the real CLI, it stays alive after the answer.
    fake.write_text(f"#!/bin/sh\nread -r line\necho '{row}'\nread -r more\n" if answers else "#!/bin/sh\nexit 1\n")
    fake.chmod(0o755)
    command, parse, seconds = cli_models._READERS["claude"]
    done = subprocess.run(
        ["/bin/sh", "-c", command],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        timeout=seconds,
        check=False,
    )
    listed = parse(done.stdout)
    assert (listed[0] == ("claude-opus-6-1", "Opus 6.1")) if answers else (listed == [])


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


_CODEX_TEXT = json.dumps({"models": [{"slug": "gpt-6-sol", "visibility": "list", "display_name": "GPT-6-Sol"}]})


def test_a_login_change_on_the_bridge_loop_during_a_read_does_not_deadlock(monkeypatch: pytest.MonkeyPatch) -> None:
    """The bridge loop runs the login listeners while a read waits on that loop, and both finish."""
    started = threading.Event()

    async def slow_read() -> ExecResult:
        """Wait on the loop as the helper VM read does.

        Returns:
            A Codex model list.
        """
        started.set()
        await asyncio.sleep(0.5)
        return ExecResult(exit_code=0, stdout=_CODEX_TEXT)

    def fake(_cli: str, _settings: Any, _command: str, *, seconds: float) -> ExecResult:
        """Run the read on the bridge loop, as ``read_with_login`` does.

        Args:
            _cli: Not used.
            _settings: Not used.
            _command: Not used.
            seconds: The time limit.

        Returns:
            The read's result.
        """
        assert seconds > 0
        return sync_bridge.run(slow_read)

    async def change_login() -> None:
        """Tell the listeners about a login change from the bridge loop."""
        cli_login_folders._login_changed()

    monkeypatch.setattr(cli_models, "read_with_login", fake)
    reader = threading.Thread(target=cli_models.read_cli_models, args=("codex", SETTINGS), daemon=True)
    reader.start()
    assert started.wait(5)

    sync_bridge.submit(change_login).result(timeout=5)
    reader.join(5)

    assert not reader.is_alive()


def test_a_list_read_across_a_login_change_is_not_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    """A login change during a read can change the list, so the next request reads it again."""
    calls: list[str] = []

    def fake(cli: str, _settings: Any, _command: str, *, seconds: float) -> ExecResult:
        """Record the read, and change a login during the first one.

        Args:
            cli: The CLI.
            _settings: Not used.
            _command: Not used.
            seconds: The time limit.

        Returns:
            A Codex model list.
        """
        assert seconds > 0
        calls.append(cli)
        if len(calls) == 1:
            cli_models.clear_model_cache()
        return ExecResult(exit_code=0, stdout=_CODEX_TEXT)

    monkeypatch.setattr(cli_models, "read_with_login", fake)

    assert cli_models.read_cli_models("codex", SETTINGS)["source"] == "cli"
    assert cli_models.read_cli_models("codex", SETTINGS)["source"] == "cli"
    assert len(calls) == 2
    cli_models.read_cli_models("codex", SETTINGS)
    assert len(calls) == 2


def test_the_claude_list_does_not_wait_on_a_codex_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each CLI has its own read lock, so the Claude list comes back during a slow Codex read."""
    release = threading.Event()
    started = threading.Event()

    def fake(cli: str, _settings: Any, _command: str, *, seconds: float) -> ExecResult:
        """Block the Codex read until the test releases it.

        Args:
            cli: The CLI.
            _settings: Not used.
            _command: Not used.
            seconds: The time limit.

        Returns:
            A Codex model list.
        """
        assert seconds > 0
        if cli != "codex":
            return ExecResult(exit_code=1)
        started.set()
        release.wait(5)
        return ExecResult(exit_code=0, stdout=_CODEX_TEXT)

    monkeypatch.setattr(cli_models, "read_with_login", fake)
    reader = threading.Thread(target=cli_models.read_cli_models, args=("codex", SETTINGS), daemon=True)
    reader.start()
    assert started.wait(5)
    try:
        claude: dict[str, Any] = {}
        other = threading.Thread(
            target=lambda: claude.update(cli_models.read_cli_models("claude", SETTINGS)), daemon=True
        )
        other.start()
        other.join(2)
        assert claude.get("source") == "static"
    finally:
        release.set()
        reader.join(5)
