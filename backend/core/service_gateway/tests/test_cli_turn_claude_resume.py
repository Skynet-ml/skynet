"""Tests for a chat turn on the real Claude Code adapter that fails, or that leaves code mode.

A fake ``claude`` logs each start and each prompt. Like the real one, it
refuses to resume a session that started with code mode when code mode is off.
A failed turn must start one CLI, send its message once and show the error,
whatever the Code mode switch is. Only a session that started with code mode
moves to a new session, and only before a CLI starts.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from collections.abc import AsyncIterator, Callable
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import dspy
import pytest

from core.exceptions import ServiceError
from core.local.chat_providers import claude, kept_clis, registry
from core.local.chat_providers.base import ChatMode
from core.service_gateway.agents import cli_turn
from core.service_gateway.agents.agent_program import SUBMIT_TOOL

_FAKE_CLAUDE = r"""
import json, os, sys, threading, time

args, kind = sys.argv[1:], os.environ["FAKE_KIND"]
settings = json.loads(args[args.index("--settings") + 1]) if "--settings" in args else {}
code_mode = "CLAUDE_CODE_EXPERIMENTAL_CODE_MODE" in settings.get("env", {})
resumed = args[args.index("--resume") + 1] if "--resume" in args else None


def log(name, value):
    with open(os.environ["FAKE_LOG"], "a") as file:
        file.write(json.dumps([name, value]) + "\n")


def out(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def say(text):
    delta = {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}}
    out({"type": "stream_event", "session_id": session, "event": delta})
    record = {"id": "m1", "role": "assistant", "content": [{"type": "text", "text": text}]}
    out({"type": "assistant", "session_id": session, "message": record})


def end():
    out({"type": "result", "subtype": "success", "is_error": False, "result": "", "session_id": session})


def own_turn():
    while not os.path.exists("task-ends"):
        time.sleep(0.01)
    done = {"task_id": "t1", "status": "completed", "summary": "done"}
    out({"type": "system", "subtype": "task_notification", "session_id": session, **done})
    out({"type": "system", "subtype": "init", "session_id": session})
    say("own reply")
    end()


with open(os.environ["FAKE_LOG"], "a+") as file:
    file.seek(0)
    starts = sum(json.loads(line)[0] == "start" for line in file)
log("start", resumed)
if kind == "refused":
    sys.stderr.write("cannot resume\n")
    sys.exit(1)
if resumed and os.path.exists(f"code-{resumed}") and not code_mode:
    sys.stderr.write("code mode session\n")
    sys.exit(1)
session = resumed if resumed and "--fork-session" not in args else f"new-{starts}"
if (code_mode and not resumed) or (resumed and os.path.exists(f"code-{resumed}")):
    open(f"code-{session}", "w").close()
way = kind
for line in sys.stdin:
    message = json.loads(line)
    if message.get("type") == "control_request":
        reply = {"subtype": "success", "request_id": message["request_id"], "response": {}}
        out({"type": "control_response", "response": reply})
        if way == "pause" and message["request"]["subtype"] == "interrupt":
            failed = {"subtype": "error_during_execution", "is_error": True, "result": ""}
            out({"type": "result", "session_id": session, **failed})
    elif message.get("type") == "user":
        out({"type": "system", "subtype": "init", "session_id": session})
        text = json.dumps(message["message"]["content"])
        log("prompt", message["message"]["content"])
        ways = {"FAIL": "before", "HALF": "after", "HANG": "stop", "TALK": "talk", "PAUSE": "pause"}
        way = next((way for word, way in ways.items() if word in text), kind)
        if "TASK" in text:
            task = {"task_id": "t1", "task_type": "local_bash", "tool_use_id": "tu1"}
            out({"type": "system", "subtype": "task_started", "session_id": session, **task})
        if way in ("after", "answer", "talk", "pause"):
            say("model answer")
        if way == "answer":
            end()
        elif way in ("before", "after"):
            failed = {"subtype": "error_during_execution", "is_error": True, "result": "It failed."}
            out({"type": "result", "session_id": session, **failed})
        if "TASK" in text:
            threading.Thread(target=own_turn, daemon=True).start()
"""

_HISTORY = [{"role": "user", "content": "earlier question"}, {"role": "assistant", "content": "earlier answer"}]
_FILES = (cli_turn.AttachedFile("notes.txt", "text/plain", b"file text"),)


@pytest.fixture
async def chat(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Path]:
    """Install the fake ``claude`` and a saved session, and stop the CLIs that the test leaves.

    Args:
        monkeypatch: Replaces the CLI, its environment and the provider list.
        tmp_path: The chat's folder.

    Yields:
        The chat's folder.
    """
    script = tmp_path / "fake_claude.py"
    script.write_text(_FAKE_CLAUDE)
    binary = tmp_path / "claude"
    binary.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
    binary.chmod(0o755)
    config = tmp_path / "cfg"
    for session in ("old-sess", *(f"new-{start}" for start in range(5))):
        transcript = config / "projects" / claude.project_folder_name(tmp_path) / f"{session}.jsonl"
        transcript.parent.mkdir(parents=True, exist_ok=True)
        transcript.write_text("{}\n")
    env = {"PATH": os.environ["PATH"], "FAKE_LOG": str(tmp_path / "log.jsonl"), "CLAUDE_CONFIG_DIR": str(config)}
    monkeypatch.setattr(claude, "find_claude", lambda: str(binary))
    monkeypatch.setattr(claude, "claude_env", lambda: {**env, "FAKE_KIND": os.environ["FAKE_KIND"]})
    monkeypatch.setattr(claude, "_context_silenced", lambda _binary: True)
    # The fake CLI sends no suggestion, so each turn waits this long at its end.
    monkeypatch.setattr(claude, "_LIVE_SUGGESTION_SECONDS", 0.1)
    monkeypatch.setattr(cli_turn, "claude_login_token", lambda _settings: None)
    monkeypatch.setattr(registry, "PROVIDERS", {claude.PROVIDER.provider_id: claude.PROVIDER})
    kept_clis.kept.clear()
    yield tmp_path
    while kept_clis.kept:
        await kept_clis.end(kept_clis.kept.popitem()[1])
    await asyncio.gather(*kept_clis.closing)


def _save_state(chat: Path, **more: Any) -> dict[str, Any]:
    """Write the session file of a chat that has a session.

    Args:
        chat: The chat's folder.
        **more: More fields of the file.

    Returns:
        The file's content.
    """
    state = {**cli_turn.cli_session_key(claude.PROVIDER.provider_id, chat), "resume_id": "old-sess", **more}
    (chat / "cli-session.json").write_text(json.dumps(state))
    return state


def _state(chat: Path) -> dict[str, Any] | None:
    """Read the chat's session file.

    Args:
        chat: The chat's folder.

    Returns:
        The content, or ``None`` when there is no file.
    """
    path = chat / "cli-session.json"
    return json.loads(path.read_text()) if path.exists() else None


def _log(chat: Path, name: str) -> list[Any]:
    """Read what the fake ``claude`` logged.

    Args:
        chat: The chat's folder.
        name: ``start`` for the resumed id of each start, ``prompt`` for each message.

    Returns:
        The values, oldest first.
    """
    path = chat / "log.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
    return [value for key, value in rows if key == name]


async def _turn(
    chat: Path,
    message: str,
    *,
    code_mode: bool,
    mode: ChatMode = ChatMode.SUPERVISED,
    history: list[dict] | None = None,
    files: tuple[cli_turn.AttachedFile, ...] = (),
    model: str = "claude-opus-5-5",
    emit: Callable[[dict[str, Any]], None] = lambda _event: None,
    helper: bool = False,
    **settings: Any,
) -> str:
    """Run one turn of the chat.

    Args:
        chat: The chat's folder.
        message: The user's message.
        code_mode: The switch.
        mode: The runtime mode.
        history: The chat's earlier turns.
        files: The attached files.
        model: The CLI's model.
        emit: Gets the stream events.
        helper: Whether it is a turn of a background helper, which also resumes after a stop or an error.
        **settings: More settings of the turn.

    Returns:
        The reply.
    """

    async def no_approval(_pending: dict[str, Any]) -> tuple[bool, str]:
        """Fail like an approval that must not happen.

        Args:
            _pending: Unused.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError("no approval expected")

    # The base of the switch has no such setting, so the off rows also run on its code.
    switch: dict[str, Any] = {"code_mode": True} if code_mode else {}
    submit = dspy.Tool(func=lambda: "done", name=SUBMIT_TOOL, desc="end", args={}, arg_types={}, arg_desc={})
    program: Any = SimpleNamespace(tools={SUBMIT_TOOL: submit}, owed=None)
    return await cli_turn.run_host_cli_turn(
        program,
        model=f"{claude.PROVIDER.provider_id}/{model}",
        cwd=chat,
        mode=mode,
        system_prompt="",
        history=history or [],
        fields={"user_message": message},
        state_file=chat / "cli-session.json",
        conversation_id="c-1",
        emit=emit,
        approve=no_approval,
        ask_input=None,
        steer_inbox=None,
        turn_settings=cli_turn.CliTurnSettings(files=files, **switch, **settings),
        keep_session=helper,
        keep_alive=not helper,
    )


@pytest.mark.parametrize("failure", ["refused", "before", "after", "stop"])
@pytest.mark.parametrize(
    ("message", "files"), [("hello", ()), ("/deploy now", ()), ("hello", _FILES)], ids=["text", "slash", "attachment"]
)
@pytest.mark.parametrize("resumed", [False, True], ids=["new", "resumed"])
@pytest.mark.parametrize("code_mode", [False, True], ids=["off", "on"])
async def test_a_failed_turn_runs_once_and_shows_its_error(
    monkeypatch: pytest.MonkeyPatch,
    chat: Path,
    code_mode: bool,
    resumed: bool,
    message: str,
    files: tuple[cli_turn.AttachedFile, ...],
    failure: str,
) -> None:
    """A turn that failed after its CLI started never runs again, as before the switch existed.

    Args:
        monkeypatch: Picks how the CLI fails.
        chat: The chat's folder.
        code_mode: The switch.
        resumed: Whether the chat has a session.
        message: The user's message.
        files: The attached files.
        failure: A refused start, an error before or after a model record, or the user's Stop.
    """
    monkeypatch.setenv("FAKE_KIND", failure)
    state = _save_state(chat) if resumed else None
    turn = asyncio.create_task(
        _turn(chat, message, code_mode=code_mode, history=_HISTORY if resumed else None, files=files)
    )
    if failure == "stop":
        # The fake CLI does not answer the interrupt, so the stop always waits this long.
        monkeypatch.setattr(cli_turn, "_INTERRUPT_GRACE_SECONDS", 0.05)
        async with asyncio.timeout(20):
            await asyncio.to_thread(_wait_for_prompt, chat)
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn
        # A stopped turn keeps the session that it resumed, and what started it.
        assert _state(chat) == state
    else:
        error = "cannot resume" if failure == "refused" else "It failed."
        with pytest.raises(ServiceError, match=error):
            await asyncio.wait_for(turn, 20)
        # T3 keeps the thread of a failed run. A session that the CLI refuses would fail each later turn too.
        assert _ran(chat)[0] == (None if failure == "refused" else "old-sess" if resumed else "new-0")
    assert _log(chat, "start") == ["old-sess" if resumed else None]
    prompts = [json.dumps(prompt) for prompt in _log(chat, "prompt")]
    assert len(prompts) == (0 if failure == "refused" else 1)
    assert all(message in prompt and "earlier question" not in prompt for prompt in prompts)


def _wait_for_prompt(chat: Path) -> None:
    """Wait until the fake ``claude`` got the message.

    Args:
        chat: The chat's folder.

    Raises:
        AssertionError: When no message came.
    """
    for _ in range(1000):
        if _log(chat, "prompt"):
            return
        time.sleep(0.01)
    raise AssertionError("no prompt")


@pytest.mark.parametrize(
    ("code_mode", "mode"), [(False, ChatMode.SUPERVISED), (True, ChatMode.AUTO)], ids=["off", "auto"]
)
@pytest.mark.parametrize("forked", [False, True], ids=["own", "forked"])
async def test_a_code_mode_session_goes_on_in_a_new_session_with_code_mode_off(
    monkeypatch: pytest.MonkeyPatch, chat: Path, code_mode: bool, mode: ChatMode, forked: bool
) -> None:
    """The message goes once, with the history, to the only CLI that starts.

    Args:
        monkeypatch: Makes the CLI answer.
        chat: The chat's folder.
        code_mode: The switch.
        mode: The runtime mode; Auto mode has no code mode.
        forked: Whether the chat is a fork that ran no turn.
    """
    monkeypatch.setenv("FAKE_KIND", "answer")
    state = _save_state(chat, session="k", turns=1, code_mode=True)
    if forked:
        source = chat / "source" / "cli-session.json"
        source.parent.mkdir()
        source.write_text(json.dumps(state))
        marker = {"resume_id": "old-sess", "session": "k", "keep_turns": 1, "source": str(source)}
        (chat / cli_turn.CLI_FORK_FILE).write_text(json.dumps(marker))
    reply = await asyncio.wait_for(_turn(chat, "hello", code_mode=code_mode, mode=mode, history=_HISTORY), 20)
    assert reply == "model answer"
    assert _log(chat, "start") == [None]
    [prompt] = map(json.dumps, _log(chat, "prompt"))
    assert "earlier question" in prompt
    assert prompt.count("hello") == 1
    stored = _state(chat)
    assert stored is not None
    assert stored["resume_id"] == "new-0"
    assert "code_mode" not in stored


async def test_a_plan_turn_of_an_auto_chat_keeps_the_session(monkeypatch: pytest.MonkeyPatch, chat: Path) -> None:
    """The plan turn is Supervised, but it starts no code mode: the chat's next Auto turn could not resume it.

    Args:
        monkeypatch: Makes the CLI answer.
        chat: The chat's folder.
    """
    monkeypatch.setenv("FAKE_KIND", "answer")
    for interaction_mode in ("plan", "default"):
        turn = _turn(chat, "hello", code_mode=True, mode=ChatMode.AUTO, interaction_mode=interaction_mode)
        await asyncio.wait_for(turn, 20)
    assert _log(chat, "start") == [None, "new-0"]
    assert _ran(chat) == ("new-0", False)


async def _end_kept() -> None:
    """End the kept CLIs, as an app restart does."""
    while kept_clis.kept:
        await kept_clis.end(kept_clis.kept.popitem()[1])


def _ran(chat: Path) -> tuple[Any, Any]:
    """Read which session the chat goes on in.

    Args:
        chat: The chat's folder.

    Returns:
        The session id and its code mode mark, or ``None`` twice when the chat has no session.
    """
    state = _state(chat)
    return (None, None) if state is None else (state["resume_id"], state.get("code_mode", False))


_KEPT = pytest.mark.parametrize("kept", [False, True], ids=["cold", "kept"])
_STARTED = pytest.mark.parametrize("started", [False, True], ids=["unmarked", "marked"])
_NOW = pytest.mark.parametrize(
    ("switch", "mode"),
    [(False, ChatMode.SUPERVISED), (True, ChatMode.SUPERVISED), (True, ChatMode.AUTO), (False, ChatMode.AUTO)],
    ids=["off", "on", "auto-on", "auto-off"],
)


@_KEPT
@_STARTED
@_NOW
@pytest.mark.parametrize("message", ["hello", "/tmp/notes.txt is my file"], ids=["text", "path"])
async def test_a_message_leaves_only_a_session_that_started_with_code_mode(
    monkeypatch: pytest.MonkeyPatch,
    chat: Path,
    started: bool,
    switch: bool,
    mode: ChatMode,
    kept: bool,
    message: str,
) -> None:
    """Each other session goes on, with its own mark; the new session gets the history.

    Args:
        monkeypatch: Makes the CLI answer.
        chat: The chat's folder.
        started: The switch at the session's start.
        switch: The switch now.
        mode: The runtime mode now; Auto mode has no code mode.
        kept: Whether the session's CLI is still open.
        message: The user's message.
    """
    monkeypatch.setenv("FAKE_KIND", "answer")
    await asyncio.wait_for(_turn(chat, "one", code_mode=started), 20)
    assert _ran(chat) == ("new-0", started)
    if not kept:
        await _end_kept()
    on = switch and mode is not ChatMode.AUTO
    reply = await asyncio.wait_for(_turn(chat, message, code_mode=switch, mode=mode, history=_HISTORY), 20)
    assert reply == "model answer"
    leaves = started and not on
    prompts = [json.dumps(prompt) for prompt in _log(chat, "prompt")]
    assert len(prompts) == 2
    assert message in prompts[1]
    assert ("earlier question" in prompts[1]) is leaves
    assert _ran(chat) == (("new-1", False) if leaves else ("new-0", started))
    reuses = kept and started == on and mode is not ChatMode.AUTO
    assert _log(chat, "start") == [None, *([None] if leaves else [] if reuses else ["new-0"])]


@pytest.mark.parametrize(
    ("message", "leaves"),
    [
        ("hello", True),
        ("/ review", True),
        ("/tmp/notes.txt is my file", True),
        ("/compact", False),
        ("/git/commit now", False),
        ("/tmp:commit", False),
    ],
)
def test_a_command_never_leaves_a_code_mode_session(message: str, leaves: bool) -> None:
    """A nested command stays too: a new session would run it without the chat's history.

    Args:
        message: The user's message.
        leaves: Whether the message goes to a new session.
    """
    start = cli_turn.SessionStart("s", code_mode=True)
    if leaves:
        assert cli_turn._leaves_session(start, False, message, True)
    else:
        with pytest.raises(ServiceError) as caught:
            cli_turn._leaves_session(start, False, message, True)
        assert caught.value.code == "agent.cli.command_needs_code_mode"


@_KEPT
@_STARTED
@_NOW
async def test_a_command_runs_in_its_session_or_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, chat: Path, started: bool, switch: bool, mode: ChatMode, kept: bool
) -> None:
    """A refused command and its repeat reach no CLI, and the command runs once the switch is on again.

    Args:
        monkeypatch: Makes the CLI answer.
        chat: The chat's folder.
        started: The switch at the session's start.
        switch: The switch now.
        mode: The runtime mode now.
        kept: Whether the session's CLI is still open.
    """
    monkeypatch.setenv("FAKE_KIND", "answer")
    await asyncio.wait_for(_turn(chat, "one", code_mode=started), 20)
    if not kept:
        await _end_kept()
    before, open_clis = _state(chat), dict(kept_clis.kept)
    leaves = started and (not switch or mode is ChatMode.AUTO)
    command = partial(_turn, chat, "/compact", history=_HISTORY)
    for _ in range(2):
        if leaves:
            with pytest.raises(ServiceError) as caught:
                await asyncio.wait_for(command(code_mode=switch, mode=mode), 20)
            assert caught.value.code == "agent.cli.command_needs_code_mode"
            assert _state(chat) == before
            assert kept_clis.kept == open_clis
            assert len(_log(chat, "prompt")) == len(_log(chat, "start")) == 1
        else:
            await asyncio.wait_for(command(code_mode=switch, mode=mode), 20)
    if leaves:
        await asyncio.wait_for(command(code_mode=True), 20)
        assert _log(chat, "start") == [None, *([] if kept else ["new-0"])]
    assert _ran(chat) == ("new-0", started)
    assert all("/compact" in json.dumps(prompt) for prompt in _log(chat, "prompt")[1:])
    assert "earlier question" not in json.dumps(_log(chat, "prompt"))


@_KEPT
@_STARTED
@_NOW
async def test_a_failed_message_keeps_the_session_that_it_leaves(
    monkeypatch: pytest.MonkeyPatch, chat: Path, started: bool, switch: bool, mode: ChatMode, kept: bool
) -> None:
    """The old session stays until a new one answers; a failure in a resumed session keeps it, as T3 does.

    Args:
        monkeypatch: Makes the CLI answer.
        chat: The chat's folder.
        started: The switch at the session's start.
        switch: The switch now.
        mode: The runtime mode now.
        kept: Whether the session's CLI is still open.
    """
    monkeypatch.setenv("FAKE_KIND", "answer")
    await asyncio.wait_for(_turn(chat, "one", code_mode=started), 20)
    if not kept:
        await _end_kept()
    on = switch and mode is not ChatMode.AUTO
    leaves = started and not on
    again = partial(_turn, chat, code_mode=switch, mode=mode, history=_HISTORY)
    for _ in range(2 if leaves else 1):
        with pytest.raises(ServiceError, match="It failed"):
            await asyncio.wait_for(again("FAIL"), 20)
        assert _ran(chat) == ("new-0", started)
    assert await asyncio.wait_for(again("hello"), 20) == "model answer"
    assert (_log(chat, "start")[-1] is None) is (leaves or len(_log(chat, "start")) == 1)
    assert ("earlier question" in json.dumps(_log(chat, "prompt")[-1])) is leaves
    session, mark = _ran(chat)
    assert (session == "new-0") is not leaves
    assert mark is (False if leaves else started)


def _on_reply(shown: asyncio.Event) -> Callable[[dict[str, Any]], None]:
    """Make an emitter that waits for the CLI's own output.

    Args:
        shown: Set at the first event of the CLI.

    Returns:
        The emitter.
    """

    def emit(event: dict[str, Any]) -> None:
        """Skip the notice that a new session starts, which comes before the CLI runs.

        Args:
            event: The stream event.
        """
        if event["event"] != "provider_notice":
            shown.set()

    return emit


@pytest.mark.parametrize(
    ("message", "session"), [("HANG", "new-0"), ("TALK", None), ("HALF", "new-0")], ids=["silent", "talked", "failed"]
)
async def test_the_left_session_goes_when_the_new_one_answers(
    monkeypatch: pytest.MonkeyPatch, chat: Path, message: str, session: str | None
) -> None:
    """After text of the new session, the old one misses a part of the chat, so the chat never goes back to it.

    The log starts again before the second turn, so the new session is ``new-0`` too, with no code mode.

    Args:
        monkeypatch: Makes the CLI answer.
        chat: The chat's folder.
        message: How the new session's turn goes.
        session: The session that the chat goes on in.
    """
    monkeypatch.setenv("FAKE_KIND", "answer")
    await asyncio.wait_for(_turn(chat, "one", code_mode=True), 20)
    (chat / "log.jsonl").unlink()
    shown = asyncio.Event()
    turn = asyncio.create_task(_turn(chat, message, code_mode=False, history=_HISTORY, emit=_on_reply(shown)))
    if message == "HALF":
        with pytest.raises(ServiceError, match="It failed"):
            await asyncio.wait_for(turn, 20)
    else:
        async with asyncio.timeout(20):
            await asyncio.to_thread(_wait_for_prompt, chat)
            if message == "TALK":
                await shown.wait()
        # The fake CLI does not answer the interrupt, so the stop always waits this long.
        monkeypatch.setattr(cli_turn, "_INTERRUPT_GRACE_SECONDS", 0.05)
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn
    assert _ran(chat) == (session, message == "HANG" if session else None)


@pytest.mark.parametrize("message", ["HALF", "PAUSE"], ids=["failed", "stopped"])
@pytest.mark.parametrize(
    ("started", "switch"), [(True, True), (True, False), (False, True), (None, True), (None, False)]
)
async def test_a_helper_resumes_a_task_that_ended_early_under_the_same_rule(
    monkeypatch: pytest.MonkeyPatch, chat: Path, message: str, started: bool | None, switch: bool
) -> None:
    """The kept session has the mark of its own start, so a helper's next task resumes or leaves it as a chat does.

    Args:
        monkeypatch: Makes the CLI answer.
        chat: The helper's folder.
        message: How the task goes.
        started: The switch at the start of the helper's session, or ``None`` when this is its first task.
        switch: The switch now.
    """
    monkeypatch.setenv("FAKE_KIND", "answer")
    if started is not None:
        await asyncio.wait_for(_turn(chat, "one", code_mode=started, helper=True), 20)
    shown = asyncio.Event()
    task = asyncio.create_task(
        _turn(chat, message, code_mode=switch, helper=True, history=_HISTORY, emit=_on_reply(shown))
    )
    if message == "HALF":
        with pytest.raises(ServiceError, match="It failed"):
            await asyncio.wait_for(task, 20)
    else:
        await asyncio.wait_for(shown.wait(), 20)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    leaves = started is True and not switch
    session, mark = "new-1" if leaves else "new-0", switch if started is None or leaves else started
    assert _ran(chat) == (session, mark)
    assert await asyncio.wait_for(_turn(chat, "go on", code_mode=False, helper=True, history=_HISTORY), 20)
    assert _log(chat, "start")[-1] == (None if mark else session)
    assert _ran(chat)[1] is False


async def test_the_switch_never_marks_a_session_that_started_without_it(
    monkeypatch: pytest.MonkeyPatch, chat: Path
) -> None:
    """A session keeps its native context through each change of the switch, the model and the account.

    Args:
        monkeypatch: Makes the CLI answer, and changes the account.
        chat: The chat's folder.
    """
    monkeypatch.setenv("FAKE_KIND", "answer")
    account = "a"
    monkeypatch.setattr(cli_turn, "claude_login_token", lambda _settings: account)
    for switch in (False, True, False, True):
        await asyncio.wait_for(_turn(chat, "hello", code_mode=switch, history=_HISTORY if _state(chat) else []), 20)
    await asyncio.wait_for(_turn(chat, "hello", code_mode=True, history=_HISTORY, model="claude-sonnet-5-5"), 20)
    account = "b"
    await asyncio.wait_for(_turn(chat, "hello", code_mode=False, history=_HISTORY), 20)
    assert _log(chat, "start") == [None, *["new-0"] * 4]
    assert _ran(chat) == ("new-0", False)


@pytest.mark.parametrize("change", ["model", "account"])
async def test_a_changed_model_or_account_keeps_a_code_mode_session(
    monkeypatch: pytest.MonkeyPatch, chat: Path, change: str
) -> None:
    """A new CLI resumes the session with code mode on, and the session keeps its mark.

    Args:
        monkeypatch: Makes the CLI answer, and changes the account.
        chat: The chat's folder.
        change: What the user changed.
    """
    monkeypatch.setenv("FAKE_KIND", "answer")
    account = "a"
    monkeypatch.setattr(cli_turn, "claude_login_token", lambda _settings: account)
    await asyncio.wait_for(_turn(chat, "one", code_mode=True), 20)
    account = "b" if change == "account" else "a"
    model = "claude-sonnet-5-5" if change == "model" else "claude-opus-5-5"
    await asyncio.wait_for(_turn(chat, "two", code_mode=True, history=_HISTORY, model=model), 20)
    # A changed model reaches the CLI that is up; a changed account needs a new one.
    starts = [None, "new-0"] if change == "account" else [None]
    assert _log(chat, "start") == starts
    assert _ran(chat) == ("new-0", True)
    await asyncio.wait_for(_turn(chat, "three", code_mode=False, history=_HISTORY, model=model), 20)
    assert _log(chat, "start") == [*starts, None]
    assert _ran(chat) == (f"new-{len(starts)}", False)


async def _start_task(chat: Path) -> None:
    """Start a code mode session whose CLI begins a turn of its own after the user's turn.

    Args:
        chat: The chat's folder.
    """
    woke = asyncio.Event()
    await asyncio.wait_for(
        _turn(chat, "TASK", code_mode=True, on_wake=woke.set, on_background_end=lambda _ended: None), 20
    )
    await asyncio.to_thread((chat / "task-ends").write_text, "")
    await asyncio.wait_for(woke.wait(), 20)


@pytest.mark.parametrize("message", ["two", "FAIL two"], ids=["answers", "fails"])
async def test_the_message_after_a_reply_of_the_left_cli_reaches_the_new_session(
    monkeypatch: pytest.MonkeyPatch, chat: Path, message: str
) -> None:
    """The chat shows the reply that the old CLI owed, and the new session knows it.

    Args:
        monkeypatch: Makes the CLI answer.
        chat: The chat's folder.
        message: The user's message.
    """
    monkeypatch.setenv("FAKE_KIND", "answer")
    await _start_task(chat)
    turn = _turn(chat, message, code_mode=False, history=_HISTORY)
    if message == "two":
        assert await asyncio.wait_for(turn, 20) == "own reply\n\nmodel answer"
        assert _ran(chat) == ("new-1", False)
    else:
        with pytest.raises(ServiceError, match="It failed"):
            await asyncio.wait_for(turn, 20)
        assert _state(chat) == {
            "provider": claude.PROVIDER.provider_id,
            "account": "default",
            "cwd": str(chat),
            "resume_id": "new-0",
            "code_mode": True,
        }
    assert _log(chat, "start") == [None, None]
    prompts = [json.dumps(prompt) for prompt in _log(chat, "prompt")]
    assert len(prompts) == 2
    assert prompts[1].index("earlier question") < prompts[1].index("own reply") < prompts[1].index(message)


async def test_a_wake_turn_never_leaves_its_session(monkeypatch: pytest.MonkeyPatch, chat: Path) -> None:
    """The kept CLI's own reply streams with the switch off, and only the next message leaves the session.

    Args:
        monkeypatch: Makes the CLI answer.
        chat: The chat's folder.
    """
    monkeypatch.setenv("FAKE_KIND", "answer")
    await _start_task(chat)
    assert await asyncio.wait_for(_turn(chat, "", code_mode=False, history=_HISTORY, wake=True), 20) == "own reply"
    assert _ran(chat) == ("new-0", True)
    assert await asyncio.wait_for(_turn(chat, "two", code_mode=False, history=_HISTORY), 20) == "model answer"
    assert _log(chat, "start") == [None, None]
    assert _ran(chat) == ("new-1", False)


def _fork(chat: Path, marked: bool) -> tuple[Path, dict[str, Any]]:
    """Make the chat a fork that ran no turn yet.

    Args:
        chat: The chat's folder.
        marked: Whether the source session started with code mode.

    Returns:
        The fork's marker file and its content.
    """
    state = _save_state(chat, session="k", turns=1, **({"code_mode": True} if marked else {}))
    if marked:
        (chat / "code-old-sess").write_text("")
    source = chat / "source" / "cli-session.json"
    source.parent.mkdir()
    source.write_text(json.dumps(state))
    marker = {"resume_id": "old-sess", "session": "k", "keep_turns": 1, "source": str(source)}
    path = chat / cli_turn.CLI_FORK_FILE
    path.write_text(json.dumps(marker))
    return path, marker


@_STARTED
async def test_a_fork_takes_the_mark_of_its_source(monkeypatch: pytest.MonkeyPatch, chat: Path, started: bool) -> None:
    """A fork copies the session, so it copies how the session started.

    Args:
        monkeypatch: Makes the CLI answer.
        chat: The chat's folder.
        started: Whether the source session started with code mode.
    """
    monkeypatch.setenv("FAKE_KIND", "answer")
    _fork(chat, started)
    await asyncio.wait_for(_turn(chat, "hello", code_mode=True, history=_HISTORY), 20)
    assert _log(chat, "start") == ["old-sess"]
    assert _ran(chat) == ("new-0", started)


@pytest.mark.parametrize("message", ["/compact", "FAIL"], ids=["command", "failed"])
async def test_a_pending_fork_stays_pending(monkeypatch: pytest.MonkeyPatch, chat: Path, message: str) -> None:
    """A message that no new session answered changes neither the fork nor its session file.

    Args:
        monkeypatch: Makes the CLI answer.
        chat: The chat's folder.
        message: The user's message.
    """
    monkeypatch.setenv("FAKE_KIND", "answer")
    path, marker = _fork(chat, True)
    before = _state(chat)
    with pytest.raises(ServiceError):
        await asyncio.wait_for(_turn(chat, message, code_mode=False, history=_HISTORY), 20)
    assert _state(chat) == before
    assert json.loads(await asyncio.to_thread(path.read_text)) == marker
    await asyncio.wait_for(_turn(chat, "hello", code_mode=True, history=_HISTORY), 20)
    assert _log(chat, "start")[-1] == "old-sess"
    assert _ran(chat)[1] is True


@pytest.mark.parametrize("message", ["/compact", "FAIL"], ids=["command", "failed"])
async def test_an_edit_forgets_the_session_that_holds_the_old_turns(
    monkeypatch: pytest.MonkeyPatch, chat: Path, message: str
) -> None:
    """The chat no longer has the turns that the edit took back, so no later turn may resume them.

    Args:
        monkeypatch: Makes the CLI answer.
        chat: The chat's folder.
        message: The edited message.
    """
    monkeypatch.setenv("FAKE_KIND", "answer")
    _save_state(chat, session="k", turns=2, code_mode=True)
    with pytest.raises(ServiceError):
        await asyncio.wait_for(_turn(chat, message, code_mode=False, history=_HISTORY, rewind=True, keep=("k", 1)), 20)
    assert _state(chat) is None
