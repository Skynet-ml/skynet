"""Tests that no local provider leaves a background failure that nobody reads.

Each test makes one background step fail. The failure must reach the log once,
and asyncio must report no lost task.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.api.tests.turn_ends import quiet_background
from core.local import cli_login_folders
from core.local.chat_providers import acp, claude, codex, fx, kept_clis, muse, opencode, pi
from core.local.chat_providers.base import ChatMode, McpEndpoint, SessionConfig, ToolStarted, TurnCompleted

_FAILED = "A task that nobody waits for any more failed"


def _config(tmp_path: Path) -> SessionConfig:
    """Build a session config.

    Args:
        tmp_path: The turn's folder.

    Returns:
        The config.
    """
    mcp = McpEndpoint(name="skynet", url="http://127.0.0.1:9/mcp", token="tok-123")
    return SessionConfig(model="default", cwd=tmp_path, mode=ChatMode.SUPERVISED, mcp=mcp)


async def _fail(*_args: Any, **_kwargs: Any) -> None:
    """Fail as a background step.

    Args:
        *_args: Unused.
        **_kwargs: Unused.

    Raises:
        RuntimeError: Always.
    """
    raise RuntimeError("the step failed")


async def _nothing(*_args: Any, **_kwargs: Any) -> None:
    """Do nothing.

    Args:
        *_args: Unused.
        **_kwargs: Unused.
    """


async def _no_lines() -> AsyncIterator[bytes]:
    """Give the output of a process that ended.

    Yields:
        Nothing.
    """
    for line in ():
        yield line


@pytest.mark.parametrize(
    ("session", "request_args"),
    [
        (codex.CodexChatSession, ("m", {})),
        (acp.AcpChatProvider, ("m", {})),
        (fx.FxChatSession, ("m", {})),
        (muse.MuseChatSession, ("m", {})),
        (pi.PiChatSession, ({"type": "m"},)),
    ],
)
async def test_a_request_that_the_cli_exit_cuts_off_leaves_no_lost_answer(
    session: Any, request_args: tuple[Any, ...], caplog: pytest.LogCaptureFixture
) -> None:
    """The CLI ends while a request is being sent, so nobody awaits the request's answer.

    Args:
        session: The provider's session class.
        request_args: The arguments of its ``_request``.
        caplog: Records the logs.
    """
    chat = session("cli")
    chat._proc = SimpleNamespace(stdout=_no_lines())

    async def send(_message: dict[str, Any]) -> None:
        """Fail after the reader saw the exit.

        Args:
            _message: Unused.

        Raises:
            BrokenPipeError: Always.
        """
        await chat._read_stdout()
        raise BrokenPipeError

    chat._send = send
    async with quiet_background(caplog):
        with pytest.raises(BrokenPipeError):
            await chat._request(*request_args)


@pytest.mark.parametrize(
    ("session", "close", "lists", "singles"),
    [
        (claude.ClaudeCodeSession, "_stop_process", (), ("_stderr_task", "_reader")),
        (codex.CodexChatSession, "shut", ("_tasks", "_background"), ()),
        (opencode.OpenCodeSession, "close", ("_tasks",), ()),
        (acp.AcpChatProvider, "close", ("_tasks",), ()),
        (fx.FxChatSession, "close", ("_tasks", "_steers"), ()),
        (muse.MuseChatSession, "close", ("_tasks",), ()),
        (pi.PiChatSession, "close", ("_tasks", "_probes", "_subagent_runs"), ()),
    ],
)
async def test_the_end_of_a_cli_waits_for_each_task_that_does_not_end_by_itself(
    session: Any, close: str, lists: tuple[str, ...], singles: tuple[str, ...], caplog: pytest.LogCaptureFixture
) -> None:
    """A child process can hold the CLI's pipes open, so the exit of the CLI does not end the readers.

    Args:
        session: The provider's session class.
        close: The method that ends the CLI.
        lists: The fields that hold many tasks.
        singles: The fields that hold one task.
        caplog: Records the logs.
    """

    async def stuck() -> None:
        """Wait for output that never comes, and need a moment to end."""
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0.05)

    async with quiet_background(caplog):
        chat = session()
        tasks = {name: asyncio.create_task(stuck()) for name in (*lists, *singles)}
        for name, task in tasks.items():
            setattr(chat, name, type(getattr(chat, name))([task]) if name in lists else task)
        await asyncio.sleep(0)
        end = asyncio.create_task(getattr(chat, close)())
        # Without its cancel, the end waits for ever. ``wait_for`` would cancel the stuck tasks itself.
        await asyncio.wait({end}, timeout=2)
        assert end.done()
        await end
        assert {name: task.cancelled() for name, task in tasks.items()} == dict.fromkeys(tasks, True)


@pytest.mark.parametrize(
    ("session", "setup"),
    [
        (
            acp.AcpChatProvider,
            ("_open_session", "apply_mode", "_apply_interaction_mode", "_apply_model", "_apply_effort"),
        ),
        (fx.FxChatSession, ("_ensure_session", "_select_model")),
    ],
)
async def test_a_prompt_that_fails_after_the_end_of_its_turn_is_logged_once(
    session: Any, setup: tuple[str, ...], tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The turn reads only the events, so nobody awaits the prompt's own task.

    Args:
        session: The provider's session class.
        setup: The steps before the prompt.
        tmp_path: The turn's folder.
        caplog: Records the logs.
    """
    chat = session("cli")
    for name in setup:
        setattr(chat, name, _nothing)

    async def prompt(_blocks: Any, _seq: int) -> None:
        """End the turn, then fail.

        Args:
            _blocks: Unused.
            _seq: Unused.

        Raises:
            RuntimeError: Always.
        """
        chat._events.put_nowait(TurnCompleted("s-1", "end_turn"))
        raise RuntimeError("the prompt failed")

    chat._prompt = prompt
    async with quiet_background(caplog) as errors:
        assert [event async for event in chat.run_turn(_config(tmp_path), "hi")] == [TurnCompleted("s-1", "end_turn")]
        errors.append(_FAILED)


async def test_a_failed_codex_answer_is_logged_once(caplog: pytest.LogCaptureFixture) -> None:
    """Codex runs its answers to the app-server in tasks that nobody awaits.

    Args:
        caplog: Records the logs.
    """
    async with quiet_background(caplog) as errors:
        codex.CodexChatSession("cli")._spawn(_fail())
        errors.append(_FAILED)


async def test_a_failed_pi_probe_is_logged_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Nobody awaits the check that Pi is idle.

    Args:
        monkeypatch: Makes the check fail.
        caplog: Records the logs.
    """
    chat = pi.PiChatSession("cli")
    monkeypatch.setattr(chat, "_probe_settle", _fail)
    async with quiet_background(caplog) as errors:
        chat._start_probe()
        errors.append(_FAILED)


async def test_a_failed_pi_subagent_is_logged_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    """Nobody awaits a subagent whose answer Pi does not take.

    Args:
        monkeypatch: Makes the subagent fail.
        caplog: Records the logs.
        tmp_path: The turn's folder.
    """
    chat = pi.PiChatSession("cli")
    chat._in_turn, chat._config = True, _config(tmp_path)
    monkeypatch.setattr(chat, "_catalog", object())
    chat._subagent_calls.add("c1")
    chat._turn_args["c1"] = {"task": "look"}
    monkeypatch.setattr(pi, "resolve_pick", lambda *_args: ("default", None))
    monkeypatch.setattr(chat, "_run_subagent", _fail)
    async with quiet_background(caplog) as errors:
        await chat._start_subagent("d1", "c1")
        errors.append(_FAILED)


async def test_a_failed_end_of_a_kept_claude_is_logged_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Nobody awaits the stop of a kept CLI.

    Args:
        monkeypatch: Makes the stop fail.
        caplog: Records the logs.
    """
    monkeypatch.setattr(kept_clis, "end", _fail)
    entry: Any = SimpleNamespace(loop=asyncio.get_running_loop())
    async with quiet_background(caplog) as errors:
        kept_clis.end_soon(entry)
        errors.append(_FAILED)


async def test_a_failed_watch_of_a_kept_claude_is_logged_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Nobody awaits the watch of a kept CLI whose background work still runs.

    Args:
        monkeypatch: Makes the watch fail.
        caplog: Records the logs.
    """
    monkeypatch.setattr(kept_clis, "kept", OrderedDict())
    monkeypatch.setattr(claude, "_watch_live", _fail)
    chat = claude.ClaudeCodeSession()
    proc: Any = SimpleNamespace(pid=1, returncode=None, stdin=SimpleNamespace(is_closing=lambda: False))
    chat._proc, chat._session_id = proc, "s1"
    monkeypatch.setattr(chat, "_keep_key", ("k",))
    monkeypatch.setattr(chat, "_generation", claude.login_generation())
    monkeypatch.setattr(chat, "_on_wake", lambda: None)
    chat._open_tasks.add("t1")
    async with quiet_background(caplog) as errors:
        assert chat._park()
        errors.append(_FAILED)
        timer = kept_clis.kept["s1"].timer
        assert timer is not None
        timer.cancel()


async def test_a_failed_watch_of_a_kept_codex_is_logged_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Nobody awaits the watch of a kept Codex whose background work still runs.

    Args:
        monkeypatch: Makes the watch fail.
        caplog: Records the logs.
    """
    monkeypatch.setattr(kept_clis, "kept", OrderedDict())
    chat = codex.CodexChatSession()
    proc: Any = SimpleNamespace(pid=1, returncode=None)
    chat._proc, chat._thread_id, chat._handed = proc, "t1", {"c1": True}
    chat._rows["c1"] = ToolStarted("c1", "commandExecution", "npm run dev", {}, "command")
    chat._sign_outs = kept_clis.login_count(codex.PROVIDER_ID)
    monkeypatch.setattr(chat, "_watch", _fail)
    async with quiet_background(caplog) as errors:
        assert chat._park()
        errors.append(_FAILED)
        timer = kept_clis.kept["t1"].timer
        assert timer is not None
        timer.cancel()


async def test_a_failed_wait_for_the_exit_of_a_cli_is_logged_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Nobody awaits the task that removes an ended CLI from the crash record.

    Args:
        monkeypatch: Replaces the crash record.
        caplog: Records the logs.
    """
    monkeypatch.setattr(kept_clis, "remember", lambda _pid: None)
    proc: Any = SimpleNamespace(pid=1, wait=_fail)
    async with quiet_background(caplog) as errors:
        kept_clis.record_cli(proc)
        errors.append(_FAILED)


@pytest.mark.parametrize(
    ("session", "setup"),
    [
        (fx.FxChatSession, ("_ensure_session", "_select_model")),
        (
            acp.AcpChatProvider,
            ("_open_session", "apply_mode", "_apply_interaction_mode", "_apply_model", "_apply_effort"),
        ),
    ],
)
async def test_a_prompt_that_fails_after_the_turn_is_logged_once(
    session: Any,
    setup: tuple[str, ...],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    """The turn ends on its last event, so nobody awaits the prompt's own end.

    Args:
        session: The provider's session class.
        setup: The setup steps that talk to the CLI.
        monkeypatch: Replaces the setup and the prompt.
        caplog: Records the logs.
        tmp_path: The turn's folder.
    """
    chat = session("cli")
    for step in setup:
        monkeypatch.setattr(chat, step, _nothing)

    async def prompt(*_args: Any) -> None:
        """End the turn, then fail.

        Args:
            *_args: Unused.
        """
        chat._events.put_nowait(TurnCompleted("s1"))
        await _fail()

    monkeypatch.setattr(chat, "_prompt", prompt)
    async with quiet_background(caplog) as errors:
        assert [event async for event in chat.run_turn(_config(tmp_path), "hi")] == [TurnCompleted("s1")]
        errors.append(_FAILED)


async def test_a_failed_late_stop_of_a_login_vm_is_logged_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    """Nobody awaits the VM removal that runs after the command's result.

    Args:
        monkeypatch: Installs a fake VM.
        caplog: Records the logs.
        tmp_path: The CLI's home.
    """
    vm = SimpleNamespace(start=_nothing, exec=_nothing, stop=_fail)
    monkeypatch.setattr(cli_login_folders, "_helper", lambda *_args: vm)
    settings: Any = None
    async with quiet_background(caplog) as errors:
        await cli_login_folders._exec_once("codex", settings, tmp_path, (), "true", 1, stop_later=True)
        errors.append(_FAILED)
