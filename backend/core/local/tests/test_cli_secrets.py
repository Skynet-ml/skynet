"""The value of a variable in the password manager, in each CLI that Skynet starts itself. The engine is a fake."""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import sys
import textwrap
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.config import Settings, settings
from core.local import (
    claude_chrome,
    claude_code,
    cli_accounts,
    cli_commands,
    cli_quota,
    cli_secrets,
    cli_session,
    cli_settings,
    cli_sign_out,
    cli_turn_runner,
    host_login,
    provider_usage,
)
from core.local.chat_providers import file_rewind, kept_clis, registry
from core.local.chat_providers.file_rewind import RewindPoint
from core.platform_compat import IS_WINDOWS

_PLACE = {"provider": "work", "reference": "op://Work/api/key"}
_VALUE = "made-up-value-7731"
_NAME = "OPENAI_API_KEY"


class _Engine:
    """The engine's answers, and what Skynet asked."""

    def __init__(self) -> None:
        """Hold the one value."""
        self.value: str | None = _VALUE
        self.down = False
        self.asked: list[bool] = []

    def read(self, references: Sequence[Mapping[str, str]], fresh: bool) -> list[str | None]:
        """Answer for each reference, as the engine does.

        Args:
            references: The references.
            fresh: Whether to ask the password manager again.

        Returns:
            The values.

        Raises:
            OSError: The engine is down.
        """
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        self.asked.append(fresh)
        if self.down:
            raise OSError("down")
        return [self.value if dict(one) == _PLACE else None for one in references]


@pytest.fixture
def engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Engine]:
    """Connect a fake engine, and use a temp state folder.

    Args:
        tmp_path: The folder.
        monkeypatch: The patcher.

    Yields:
        The engine.
    """
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    fake = _Engine()
    cli_secrets.connect(fake.read)
    yield fake
    cli_secrets.connect(None)


def _save(provider_id: str, name: str = _NAME) -> None:
    """Save a variable whose value is in the password manager.

    Args:
        provider_id: The CLI.
        name: The variable.
    """
    cli_settings.save_settings(provider_id, {"env": {"PLAIN": "1", name: _PLACE}})


def test_a_thread_gets_the_value_and_an_old_one_never_stays(engine: _Engine, caplog: pytest.LogCaptureFixture) -> None:
    """The engine answers each read. A value that it cannot read, or no answer, stops the start."""
    caplog.set_level(logging.DEBUG)
    _save("codex-cli")
    assert cli_settings.known_env("codex-cli") == {"PLAIN": "1"}
    assert cli_settings.user_env("codex-cli") == {"PLAIN": "1", _NAME: _VALUE}
    assert cli_settings.known_env("codex-cli") == {"PLAIN": "1", _NAME: _VALUE}
    for field, state in (("value", None), ("value", ""), ("down", True)):
        cli_settings.user_env("codex-cli")
        setattr(engine, field, state)
        with pytest.raises(cli_secrets.UnreadableSecretError) as refused:
            cli_settings.user_env("codex-cli")
        assert refused.value.name == _NAME
        assert cli_settings.known_env("codex-cli") == {"PLAIN": "1"}
        engine.value, engine.down = _VALUE, False
    assert _VALUE not in caplog.text
    path = cli_settings._path()
    assert path is not None
    assert _VALUE not in path.read_text()


def test_no_engine_means_no_start(engine: _Engine) -> None:
    """An engine that stops takes its values with it."""
    _save("codex-cli")
    cli_settings.user_env("codex-cli")
    cli_secrets.connect(None)
    with pytest.raises(cli_secrets.UnreadableSecretError):
        cli_settings.user_env("codex-cli")


async def test_an_event_loop_never_waits_for_the_engine(engine: _Engine) -> None:
    """A caller on the loop gets the value of the read before it, and without one it does not start."""
    _save("codex-cli")
    with pytest.raises(cli_secrets.UnreadableSecretError):
        cli_settings.user_env("codex-cli")
    assert engine.asked == []
    await asyncio.to_thread(cli_accounts.check_env_secrets, "codex-cli")
    assert cli_settings.user_env("codex-cli")[_NAME] == _VALUE
    assert engine.asked == [False]


def test_only_a_start_of_the_user_asks_the_password_manager_again(engine: _Engine) -> None:
    """The engine keeps a failed read, so a start after an unlock must ask for a new one."""
    _save("codex-cli")
    engine.value = None
    for retry in (False, False, True):
        with pytest.raises(cli_accounts.AccountError) as refused:
            cli_accounts.check_env_secrets("codex-cli", retry=retry)
        assert (refused.value.reason, refused.value.name) == ("env_secret", _NAME)
    assert engine.asked == [False, False, True, False]
    engine.value = _VALUE
    cli_accounts.check_env_secrets("codex-cli", retry=True)
    cli_accounts.check_env_secrets("codex-cli", retry=True)
    assert engine.asked[4:] == [True, False, False]


def test_a_cli_without_such_a_variable_asks_nobody(engine: _Engine) -> None:
    """The engine has no part in the start of other CLIs."""
    cli_settings.save_settings("codex-cli", {"env": {"PLAIN": "1"}})
    cli_accounts.check_env_secrets("codex-cli", retry=True)
    assert cli_settings.user_env("codex-cli") == {"PLAIN": "1"}
    assert engine.asked == []


@pytest.mark.parametrize("readable", [True, False])
async def test_the_model_list_starts_only_with_the_value(
    engine: _Engine, monkeypatch: pytest.MonkeyPatch, readable: bool
) -> None:
    """The CLI that lists the models runs on the event loop, so the read is before it."""
    seen: list[str | None] = []

    class _Provider:
        """A CLI that lists no model and notes its variable."""

        provider_id = "codex-cli"
        label = "Codex"
        capabilities = frozenset()

        def available(self) -> bool:
            """Say that the CLI is there.

            Returns:
                True.
            """
            return True

        async def list_models(self) -> list[Any]:
            """Note the variable that the CLI gets.

            Returns:
                No model.
            """
            seen.append(cli_settings.user_env("codex-cli").get(_NAME))
            return []

    _save("codex-cli")
    engine.value = _VALUE if readable else None
    monkeypatch.setattr(registry, "choose", lambda _id: SimpleNamespace(id=cli_accounts.FIRST))
    provider: Any = _Provider()
    await registry._rows(provider)
    assert seen == ([_VALUE] if readable else [])


@pytest.mark.parametrize("readable", [True, False])
async def test_the_command_list_starts_only_with_the_value(
    engine: _Engine, monkeypatch: pytest.MonkeyPatch, readable: bool
) -> None:
    """The CLI that lists the commands runs on the event loop too."""
    seen: list[str | None] = []

    async def answers(*_args: Any, **_options: Any) -> Any:
        """Note the variable that the CLI gets.

        Yields:
            Nothing.
        """
        seen.append(cli_settings.user_env("codex-cli").get(_NAME))
        for _ in ():
            yield _

    _save("codex-cli")
    engine.value = _VALUE if readable else None
    monkeypatch.setattr(cli_commands, "_answers", answers)
    provider: Any = SimpleNamespace(provider_id="codex-cli", label="Codex")
    monkeypatch.setattr(cli_commands, "version_stamp", lambda *_args: None)
    monkeypatch.setattr(cli_commands, "_failed", {})
    await cli_commands._read(provider, ("codex-cli", "", ""), {}, asyncio.Event())
    assert seen == ([_VALUE] if readable else [])


async def test_a_run_reads_the_value_before_the_default_model_and_the_turn(
    engine: _Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both CLIs of an optimization turn get the value."""
    seen: list[str | None] = []

    class _Factory:
        """A CLI with one default model."""

        provider_id = binary = "codex-cli"
        label = "Codex"

        async def list_models(self) -> list[Any]:
            """Note the variable that the CLI gets.

            Returns:
                The default model.
            """
            seen.append(cli_settings.user_env("codex-cli").get(_NAME))
            return [SimpleNamespace(id="codex-cli/m1", default=True)]

    _save("codex-cli")
    factory: Any = _Factory()
    monkeypatch.setattr(cli_turn_runner, "_defaults", {})
    await cli_turn_runner._default_model(factory, cli_accounts.FIRST)
    assert seen == [_VALUE]
    monkeypatch.setattr(cli_accounts, "folder_env", lambda *_args: {})
    await asyncio.to_thread(cli_turn_runner._account_env, factory, cli_accounts.FIRST)
    assert cli_turn_runner._whole_env("codex-cli", {})[_NAME] == _VALUE
    engine.value = None
    with pytest.raises(cli_accounts.AccountError, match="env_secret"):
        await asyncio.to_thread(cli_turn_runner._account_env, factory, cli_accounts.FIRST)


@pytest.mark.skipif(IS_WINDOWS, reason="needs a Unix shell")
@pytest.mark.parametrize("readable", [True, False])
async def test_the_sign_in_terminal_starts_only_with_the_value(
    engine: _Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, readable: bool
) -> None:
    """The sign-in command gets the variable. Without it the sign-in says why and runs nothing."""
    out = tmp_path / "seen"
    script = tmp_path / "login.py"
    script.write_text(f"import os\nopen({str(out)!r}, 'w').write(os.environ[{_NAME!r}])\n")
    monkeypatch.setitem(host_login.COMMANDS, "muse", (sys.executable, [str(script)]))
    monkeypatch.setattr(host_login, "find_cli", lambda name: name)
    monkeypatch.setitem(registry.PROVIDERS, "muse", object())
    monkeypatch.setenv("SHELL", "/bin/sh")
    _save("muse")
    engine.value = _VALUE if readable else None
    try:
        await host_login.start("muse")
        task = host_login._SESSIONS["muse"].task
        assert task is not None
        await asyncio.wait_for(task, 15)
        state = host_login.state("muse")
    finally:
        host_login.cancel("muse")
    assert state is not None
    assert state["error"] == (None if readable else "env_secret")
    assert (out.read_text() if out.exists() else None) == (_VALUE if readable else None)


@pytest.mark.skipif(IS_WINDOWS, reason="needs a Unix shell")
async def test_an_install_script_gets_no_value(
    engine: _Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An install needs no credential, so a locked password manager does not stop it."""
    out = tmp_path / "seen"
    script = tmp_path / "install.py"
    script.write_text(
        textwrap.dedent(f"""
        import json, os
        open({str(out)!r}, "w").write(json.dumps([os.environ.get("PLAIN"), os.environ.get({_NAME!r})]))
        """)
    )
    monkeypatch.setitem(host_login.provider_choices.INSTALL_COMMANDS, "muse", f"{sys.executable} {script}")
    monkeypatch.setitem(registry.PROVIDERS, "muse", SimpleNamespace(binary="fakecli"))
    monkeypatch.setattr(host_login, "find_cli", lambda name: f"/fake/{name}")
    monkeypatch.setenv("SHELL", "/bin/sh")
    _save("muse")
    engine.value = None
    try:
        await host_login.start("muse", "install")
        task = host_login._SESSIONS["muse"].task
        assert task is not None
        await asyncio.wait_for(task, 15)
    finally:
        host_login.cancel("muse")
    assert json.loads(out.read_text()) == ["1", None]
    assert engine.asked == []


@pytest.mark.parametrize("readable", [True, False])
async def test_a_sign_out_runs_only_with_the_value(
    engine: _Engine, monkeypatch: pytest.MonkeyPatch, readable: bool
) -> None:
    """Without the variable the command could sign out of another account."""
    seen: list[str | None] = []

    def run(argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        """Note the variable that the command gets.

        Args:
            argv: The command.
            options: Its options.

        Returns:
            A good end.
        """
        seen.append(options["env"].get(_NAME))
        return subprocess.CompletedProcess(argv, 0, "", "")

    async def stop(*_args: Any) -> None:
        """Stop nothing."""

    monkeypatch.delenv("META_API_KEY", raising=False)
    monkeypatch.setattr(cli_sign_out, "find_cli", lambda name: f"/fake/{name}")
    monkeypatch.setattr(kept_clis, "stop_provider", stop)
    monkeypatch.setattr(cli_sign_out.subprocess, "run", run)
    _save("muse")
    engine.value = _VALUE if readable else None
    if readable:
        await cli_sign_out.sign_out("muse")
    else:
        with pytest.raises(cli_sign_out.SignOutError, match=_NAME):
            await cli_sign_out.sign_out("muse")
    assert seen == ([_VALUE] if readable else [])


def test_the_limits_are_read_only_with_the_value(engine: _Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """The readers of the limits run in a thread, and get the value there."""
    monkeypatch.setattr(cli_quota, "_cache", {})
    monkeypatch.setattr(cli_quota, "_reads", {})
    monkeypatch.setattr(cli_quota, "_last_good", {})
    seen: list[str] = []

    def read() -> dict[str, Any]:
        """Note the variable.

        Returns:
            A quota.
        """
        seen.append(cli_settings.user_env("codex-cli")[_NAME])
        return cli_quota._quota("ok")

    _save("codex-cli")
    assert cli_quota._read_all({"codex": read}, 5)["codex"]["status"] == "ok"
    assert seen == [_VALUE]
    engine.value = None
    assert cli_quota._read_all({"codex": read}, 5)["codex"]["status"] == "unavailable"
    monkeypatch.setattr(cli_quota, "_use_claude_reset", lambda *_args: pytest.fail("a reset ran"))
    _save("claude-code", "ANTHROPIC_AUTH_TOKEN")
    assert cli_quota.use_cli_reset("claude", Settings()) == {"outcome": "noCredit"}
    _save("opencode")
    assert provider_usage.quota("opencode", {"opencode"})["status"] == "unavailable"


def test_a_sign_in_question_runs_only_with_the_value(engine: _Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kiro and the accounts answer for the sign-in of the variable, or not at all."""
    seen: list[str | None] = []

    def run(argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        """Note the variable that the command gets.

        Args:
            argv: The command.
            options: Its options.

        Returns:
            A good end.
        """
        seen.append(options["env"].get(_NAME))
        return subprocess.CompletedProcess(argv, 0, "{}", "")

    monkeypatch.setattr(cli_session, "find_cli", lambda name: f"/fake/{name}")
    monkeypatch.setattr(cli_session.subprocess, "run", run)
    _save("kiro")
    cli_session._ask_kiro()
    assert seen == [_VALUE]
    engine.value = None
    assert cli_session._ask_kiro() is None
    assert seen == [_VALUE]


def test_claude_is_not_asked_for_its_sign_in_without_the_value(
    engine: _Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the variable, Claude Code would answer for another sign-in."""
    seen: list[str | None] = []

    def read(env: dict[str, str]) -> bool:
        """Note the variable that Claude Code gets.

        Args:
            env: The environment.

        Returns:
            True.
        """
        seen.append(env.get("ANTHROPIC_AUTH_TOKEN"))
        return True

    monkeypatch.setattr(claude_chrome, "find_claude", lambda: "/fake/claude")
    monkeypatch.setattr(claude_chrome, "_read_sign_in", read)
    claude_chrome.forget_sign_ins()
    _save("claude-code", "ANTHROPIC_AUTH_TOKEN")
    engine.value = None
    claude_chrome.mac_signed_in()
    assert seen == []
    engine.value = _VALUE
    assert claude_code.claude_env()["ANTHROPIC_AUTH_TOKEN"] == _VALUE
    claude_chrome.mac_signed_in({"CLAUDE_CONFIG_DIR": "/fake/folder"})
    claude_chrome.forget_sign_ins()
    assert seen == [_VALUE]


async def test_a_file_restore_runs_only_with_the_value(
    engine: _Engine, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The restore reads the value before the CLI starts on the event loop."""
    seen: list[str | None] = []

    async def restore(_point: RewindPoint) -> None:
        """Note the variable that the CLI gets.

        Args:
            _point: The place.
        """
        seen.append(cli_settings.user_env("claude-code").get("ANTHROPIC_AUTH_TOKEN"))

    monkeypatch.setattr(file_rewind, "_restore_claude", restore)
    _save("claude-code", "ANTHROPIC_AUTH_TOKEN")
    point = RewindPoint("claude-code", "s-1", tmp_path, {}, 1)
    await file_rewind.restore_files(point)
    engine.value = None
    with pytest.raises(file_rewind.FileRestoreError, match="ANTHROPIC_AUTH_TOKEN"):
        await file_rewind.restore_files(point)
    assert seen == [_VALUE]
