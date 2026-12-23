"""Early tool calls: what may start early, when a guess is old, the limits, and one row in the chat."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from typing import Any

import dspy
import pytest

from ..agents import speculative_calls as module
from ..agents.generalist import ApprovalRegistry, _wrap_tool_with_approval
from ..agents.pi_bridge import turn_stopped
from ..agents.read_only_tools import READ_ONLY_TOOLS
from ..agents.speculative_calls import (
    EARLY_TOOLS,
    EarlyCalls,
    StreamedCalls,
    complete_arguments,
    early_events,
    guessing,
    on_use,
)

_READ = "read_repo_file"
_WRITE = "write_workspace_file"
_ALL = [_READ, "read_scratch_file", _WRITE, "bash", "subagent", "get_wallet_wallet_get"]


class _Files:
    """One file that reads and writes share, with each run recorded."""

    def __init__(self, seconds: float = 0.02) -> None:
        """Start with the first text.

        Args:
            seconds: How long a read takes.
        """
        self.seconds = seconds
        self.text = "old"
        self.runs: list[tuple[str, dict[str, Any], bool]] = []
        self.now = 0
        self.most = 0

    async def run(self, name: str, args: dict[str, Any]) -> Any:
        """Run one tool.

        Args:
            name: The tool.
            args: Its arguments.

        Returns:
            The text for a read.
        """
        self.runs.append((name, args, guessing()))
        if name == _WRITE:
            self.text = "new"
            return "ok"
        text = self.text
        self.now += 1
        self.most = max(self.most, self.now)
        try:
            await asyncio.sleep(self.seconds)
        finally:
            self.now -= 1
        return text

    def real(self, name: str, args: dict[str, Any]) -> Callable[[], Any]:
        """Return the real call for :meth:`EarlyCalls.run`.

        Args:
            name: The tool.
            args: Its arguments.

        Returns:
            A function that runs the tool.
        """
        return lambda: self.run(name, args)


def test_only_checked_free_reads_may_start_early() -> None:
    """No write, command, paid, private or question tool is on the list."""
    assert EARLY_TOOLS < READ_ONLY_TOOLS
    assert len(EARLY_TOOLS) == 11
    # A branch, a tag or a release can move on GitHub with no sign in the turn.
    assert not EARLY_TOOLS & {
        "get_commit",
        "get_file_contents",
        "get_latest_release",
        "get_release_by_tag",
        "get_tag",
        "list_branches",
        "list_commits",
        "list_releases",
        "list_tags",
    }
    assert not [name for name in EARLY_TOOLS if any(w in name for w in ("write", "bash", "wallet", "secret", "run_"))]


async def test_a_call_takes_the_guess_with_the_same_arguments() -> None:
    """The order of the arguments does not matter, and the tool runs once."""
    files = _Files()
    calls = EarlyCalls(files.run, _ALL)
    calls.guess("reply", _READ, {"path": "a", "start_line": 1})
    args = {"start_line": 1, "path": "a"}
    assert await calls.run("reply", _READ, args, files.real(_READ, args)) == "old"
    assert len(files.runs) == 1
    assert (calls.started, calls.hits, calls.wasted) == (1, 1, 0)


async def test_two_equal_calls_do_not_share_one_guess() -> None:
    """One guess serves one call; the second call runs by itself."""
    files = _Files()
    calls = EarlyCalls(files.run, _ALL)
    calls.guess("reply", _READ, {"path": "a"})
    for _ in range(2):
        await calls.run("reply", _READ, {"path": "a"}, files.real(_READ, {"path": "a"}))
    assert [early for _, _, early in files.runs] == [True, False]


@pytest.mark.parametrize("name", [_WRITE, "bash", "subagent", "get_wallet_wallet_get", "a_tool_nobody_checked"])
async def test_an_unlisted_tool_never_starts_early(name: str) -> None:
    """Unknown means no.

    Args:
        name: The tool.
    """
    files = _Files()
    calls = EarlyCalls(files.run, [*_ALL, "a_tool_nobody_checked"])
    assert calls.guess("reply", name, {}) is None
    await asyncio.sleep(0)
    assert files.runs == []


async def test_a_write_makes_the_guess_old() -> None:
    """A read that began before a write is not used after it."""
    files = _Files()
    calls = EarlyCalls(files.run, _ALL)
    calls.guess("reply", _READ, {"path": "a"})
    await asyncio.sleep(0.05)
    await calls.run("reply", _WRITE, {"path": "a"}, files.real(_WRITE, {"path": "a"}))
    assert await calls.run("reply", _READ, {"path": "a"}, files.real(_READ, {"path": "a"})) == "new"
    assert (calls.hits, calls.wasted) == (0, 1)


async def test_a_write_that_begins_while_the_call_waits_makes_the_guess_old() -> None:
    """The real call already holds the guess when the write begins."""
    files = _Files(seconds=0.1)
    calls = EarlyCalls(files.run, _ALL)
    calls.guess("reply", _READ, {"path": "a"})
    read = asyncio.create_task(calls.run("reply", _READ, {"path": "a"}, files.real(_READ, {"path": "a"})))
    await asyncio.sleep(0.02)
    await calls.run("reply", _WRITE, {}, files.real(_WRITE, {}))
    assert await read == "new"
    assert calls.hits == 0


async def test_a_failed_write_also_makes_the_guess_old() -> None:
    """A call that raises can have changed something first."""
    files = _Files()
    calls = EarlyCalls(files.run, _ALL)
    calls.guess("reply", _READ, {"path": "a"})

    async def broken() -> None:
        """Write, then fail."""
        files.text = "new"
        raise RuntimeError("no")

    with pytest.raises(RuntimeError):
        await calls.run("reply", _WRITE, {}, broken)
    assert await calls.run("reply", _READ, {"path": "a"}, files.real(_READ, {"path": "a"})) == "new"


async def test_no_guess_starts_while_a_write_runs() -> None:
    """A read beside an open write could see half of it."""
    calls = EarlyCalls(_Files().run, _ALL)
    with calls.write():
        assert calls.guess("reply", _READ, {"path": "a"}) is None
    assert calls.guess("reply", _READ, {"path": "a"}) is not None
    await calls.close()


async def test_an_old_guess_is_not_used(monkeypatch: pytest.MonkeyPatch) -> None:
    """The age limit covers changes that the turn cannot see.

    Args:
        monkeypatch: Lowers the limit.
    """
    monkeypatch.setattr(module, "MAX_AGE_SECONDS", 0.03)
    files = _Files(seconds=0)
    calls = EarlyCalls(files.run, _ALL)
    calls.guess("reply", _READ, {"path": "a"})
    await asyncio.sleep(0.06)
    files.text = "new"
    assert await calls.run("reply", _READ, {"path": "a"}, files.real(_READ, {"path": "a"})) == "new"


async def test_a_failed_guess_runs_again() -> None:
    """The model reads the error of the real call, or its result when that call works."""
    seen: list[bool] = []

    async def run(name: str, args: dict[str, Any]) -> Any:
        """Fail only for the guess.

        Args:
            name: The tool.
            args: Its arguments.

        Returns:
            An error, then the text.
        """
        seen.append(guessing())
        return {"error": "busy"} if guessing() else "text"

    calls = EarlyCalls(run, _ALL)
    calls.guess("reply", _READ, {})
    assert await calls.run("reply", _READ, {}, lambda: run(_READ, {})) == "text"
    assert seen == [True, False]


async def test_the_limits_hold(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only some guesses run at the same time, and a turn starts only so many.

    Args:
        monkeypatch: Lowers the limits.
    """
    monkeypatch.setattr(module, "MAX_RUNNING", 2)
    monkeypatch.setattr(module, "MAX_PER_TURN", 5)
    files = _Files()
    calls = EarlyCalls(files.run, _ALL)
    guesses = [calls.guess("reply", _READ, {"path": str(n)}) for n in range(9)]
    assert [guess is not None for guess in guesses] == [True] * 5 + [False] * 4
    await asyncio.wait({guess.task for guess in guesses if guess})
    assert files.most == 2
    assert calls.started == 5


async def test_the_end_of_the_turn_stops_unused_guesses() -> None:
    """A thread that waits on the turn stop ends, no task stays, and nothing starts later."""
    ended = threading.Event()

    def block() -> None:
        """Wait as a slow tool does, until the stop."""
        until = time.monotonic() + 5
        while time.monotonic() < until:
            if turn_stopped():
                ended.set()
                return
            time.sleep(0.01)

    async def run(name: str, args: dict[str, Any]) -> None:
        """Run the slow tool in a thread.

        Args:
            name: The tool.
            args: Its arguments.
        """
        await asyncio.to_thread(block)

    before = asyncio.all_tasks()
    calls = EarlyCalls(run, _ALL)
    calls.guess("reply", _READ, {})
    await asyncio.sleep(0.05)
    began = time.monotonic()
    await calls.close()
    assert await asyncio.to_thread(ended.wait, 1)
    assert time.monotonic() - began < 2
    assert asyncio.all_tasks() == before
    assert calls.guess("reply", _READ, {}) is None
    assert calls.wasted == 1


async def test_the_events_and_effects_of_a_guess_wait_for_the_real_call() -> None:
    """A used guess shows one row; an unused guess shows nothing and counts nothing."""
    sent: list[dict[str, Any]] = []
    counted: list[str] = []
    emit = early_events(sent.append)

    async def run(name: str, args: dict[str, Any]) -> str:
        """Send the events of a normal tool row.

        Args:
            name: The tool.
            args: Its arguments.

        Returns:
            The text.
        """

        def count() -> bool:
            """Count the read.

            Returns:
                True.
            """
            counted.append(args["path"])
            return True

        emit({"event": "tool_start", "data": {"path": args["path"]}})
        if not on_use(count):
            count()
        emit({"event": "tool_end", "data": {"path": args["path"], "status": "ok"}})
        return "text"

    calls = EarlyCalls(run, _ALL)
    calls.guess("reply", _READ, {"path": "used"})
    calls.guess("reply", _READ, {"path": "unused"})
    await asyncio.sleep(0.01)
    assert sent == []
    assert counted == []
    await calls.run("reply", _READ, {"path": "used"}, lambda: run(_READ, {"path": "used"}))
    await calls.close()
    assert [(event["event"], event["data"]["path"]) for event in sent] == [("tool_start", "used"), ("tool_end", "used")]
    assert counted == ["used"]


async def test_a_streamed_call_starts_when_its_arguments_are_complete() -> None:
    """Half of the JSON starts nothing, also when it ends with a brace inside a text."""
    files = _Files()
    calls = EarlyCalls(files.run, _ALL)
    stream = StreamedCalls(calls, "reply")
    stream.feed(0, _READ, '{"path": "a}')
    assert calls.started == 0
    stream.feed(0, None, '.py"}')
    assert calls.started == 1
    stream.feed(0, None, "\n")
    assert calls.started == 1
    await calls.close()


async def test_a_streamed_read_after_a_write_does_not_start_early() -> None:
    """The read must see the write that stands before it in the same reply."""
    calls = EarlyCalls(_Files().run, _ALL)
    stream = StreamedCalls(calls, "reply")
    stream.feed(0, _WRITE, '{"path": "a"}')
    stream.feed(1, _READ, '{"path": "a"}')
    assert calls.started == 0


@pytest.mark.parametrize(
    ("text", "expected"),
    [("", None), ('{"a": 1', None), ('{"a": {}', None), ("[1]", None), ('{"a": {}}', {"a": {}}), ("{}", {})],
)
def test_complete_arguments(text: str, expected: dict[str, Any] | None) -> None:
    """Only a closed object counts.

    Args:
        text: The JSON so far.
        expected: The arguments.
    """
    assert complete_arguments(text) == expected


async def test_a_guess_that_needs_the_user_shows_no_card() -> None:
    """The guess stops at the approval gate; the tool does not run and the chat shows nothing."""
    ran: list[str] = []
    sent: list[dict[str, Any]] = []

    async def read(path: str) -> str:
        """Record the read.

        Args:
            path: The file.

        Returns:
            A text.
        """
        ran.append(path)
        return "text"

    tool = _wrap_tool_with_approval(
        dspy.Tool(read, name=_READ),
        trust_mode="supervised",
        registry=ApprovalRegistry(),
        emit=early_events(sent.append),
        outer_loop=asyncio.get_running_loop(),
        needs_approval=lambda _name, _mode: True,
        approval_owner="user",
    )
    calls = EarlyCalls(lambda _name, args: asyncio.to_thread(tool, **args), [_READ])
    guess = calls.guess("reply", _READ, {"path": "a"})
    assert guess is not None
    with pytest.raises(LookupError):
        await calls.value(guess)
    assert isinstance(guess.task.exception(), PermissionError)
    assert ran == []
    assert sent == []
