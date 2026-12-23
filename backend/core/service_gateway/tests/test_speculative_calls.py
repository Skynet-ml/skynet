"""Early tool calls: what may start early, when a guess is old, the limits, and one row in the chat."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from typing import Any

import dspy
import pytest

from ..agents import code_mode as code_mode_module
from ..agents import code_mode_text as code_mode_text_module
from ..agents import speculative_calls as module
from ..agents.code_mode import observe_calls
from ..agents.generalist import ApprovalRegistry, _wrap_tool_with_approval, approval_key
from ..agents.pi_bridge import turn_stopped
from ..agents.read_only_tools import READ_ONLY_TOOLS
from ..agents.speculative_calls import (
    EARLY_TOOLS,
    EarlyCalls,
    check_on_use,
    early_events,
    guessing,
)
from .test_code_mode import _Driver, _until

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
    calls.guess(_READ, {"path": "a", "start_line": 1})
    args = {"start_line": 1, "path": "a"}
    assert await calls.run(_READ, args, files.real(_READ, args)) == "old"
    assert len(files.runs) == 1
    assert (calls.started, calls.hits, calls.wasted) == (1, 1, 0)


async def test_two_equal_calls_do_not_share_one_guess() -> None:
    """One guess serves one call; the second call runs by itself."""
    files = _Files()
    calls = EarlyCalls(files.run, _ALL)
    calls.guess(_READ, {"path": "a"})
    for _ in range(2):
        await calls.run(_READ, {"path": "a"}, files.real(_READ, {"path": "a"}))
    assert [early for _, _, early in files.runs] == [True, False]


@pytest.mark.parametrize("name", [_WRITE, "bash", "subagent", "get_wallet_wallet_get", "a_tool_nobody_checked"])
async def test_an_unlisted_tool_never_starts_early(name: str) -> None:
    """Unknown means no.

    Args:
        name: The tool.
    """
    files = _Files()
    calls = EarlyCalls(files.run, [*_ALL, "a_tool_nobody_checked"])
    assert calls.guess(name, {}) is None
    await asyncio.sleep(0)
    assert files.runs == []


async def test_a_write_makes_the_guess_old() -> None:
    """A read that began before a write is not used after it."""
    files = _Files()
    calls = EarlyCalls(files.run, _ALL)
    calls.guess(_READ, {"path": "a"})
    await asyncio.sleep(0.05)
    await calls.run(_WRITE, {"path": "a"}, files.real(_WRITE, {"path": "a"}))
    assert await calls.run(_READ, {"path": "a"}, files.real(_READ, {"path": "a"})) == "new"
    assert (calls.hits, calls.wasted) == (0, 1)


async def test_a_write_that_begins_while_the_call_waits_makes_the_guess_old() -> None:
    """The real call already holds the guess when the write begins."""
    files = _Files(seconds=0.1)
    calls = EarlyCalls(files.run, _ALL)
    calls.guess(_READ, {"path": "a"})
    read = asyncio.create_task(calls.run(_READ, {"path": "a"}, files.real(_READ, {"path": "a"})))
    await asyncio.sleep(0.02)
    await calls.run(_WRITE, {}, files.real(_WRITE, {}))
    assert await read == "new"
    assert calls.hits == 0


async def test_a_failed_write_also_makes_the_guess_old() -> None:
    """A call that raises can have changed something first."""
    files = _Files()
    calls = EarlyCalls(files.run, _ALL)
    calls.guess(_READ, {"path": "a"})

    async def broken() -> None:
        """Write, then fail."""
        files.text = "new"
        raise RuntimeError("no")

    with pytest.raises(RuntimeError):
        await calls.run(_WRITE, {}, broken)
    assert await calls.run(_READ, {"path": "a"}, files.real(_READ, {"path": "a"})) == "new"


async def test_no_guess_starts_while_a_write_runs() -> None:
    """A read beside an open write could see half of it."""
    calls = EarlyCalls(_Files().run, _ALL)
    with calls.write(_WRITE):
        assert calls.guess(_READ, {"path": "a"}) is None
    assert calls.guess(_READ, {"path": "a"}) is not None
    await calls.close()


async def test_an_old_guess_is_not_used(monkeypatch: pytest.MonkeyPatch) -> None:
    """The age limit covers changes that the turn cannot see.

    Args:
        monkeypatch: Lowers the limit.
    """
    monkeypatch.setattr(module, "MAX_AGE_SECONDS", 0.03)
    files = _Files(seconds=0)
    calls = EarlyCalls(files.run, _ALL)
    calls.guess(_READ, {"path": "a"})
    await asyncio.sleep(0.06)
    files.text = "new"
    assert await calls.run(_READ, {"path": "a"}, files.real(_READ, {"path": "a"})) == "new"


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
    calls.guess(_READ, {})
    assert await calls.run(_READ, {}, lambda: run(_READ, {})) == "text"
    assert seen == [True, False]


class _BrokenError(Exception):
    """What the early path raises in the tests."""


def _broken(*_args: Any) -> Any:
    """Fail as a bug in the early path does.

    Args:
        *_args: Unused.

    Raises:
        _BrokenError: Always.
    """
    raise _BrokenError


@pytest.mark.parametrize("part", ["_take", "_fits", "check"])
async def test_an_error_of_the_early_path_runs_the_normal_call(monkeypatch: pytest.MonkeyPatch, part: str) -> None:
    """The script gets the result of the normal call, which runs once, and later calls work too.

    Args:
        monkeypatch: Breaks one part.
        part: What raises when the real call asks for its early result.
    """
    files = _Files()

    async def run(name: str, args: dict[str, Any]) -> Any:
        """Run the tool, with a check that can raise.

        Args:
            name: The tool.
            args: Its arguments.

        Returns:
            Its value.
        """
        if part == "check":
            check_on_use(_broken)
        return await files.run(name, args)

    calls = EarlyCalls(run, _ALL)
    calls.guess(_READ, {"path": "a"})
    await asyncio.sleep(0.05)
    if part != "check":
        monkeypatch.setattr(calls, part, _broken)
    for path in ("a", "b"):
        assert await calls.run(_READ, {"path": path}, files.real(_READ, {"path": path})) == "old"
    assert [(args["path"], early) for _, args, early in files.runs] == [("a", True), ("a", False), ("b", False)]
    assert calls.hits == 0


async def test_an_error_at_the_start_of_an_early_read_does_not_reach_the_script(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The script's own call runs normally and has one row.

    Args:
        monkeypatch: Breaks the start of a guess.
    """
    script = _Script(lambda path: path)
    monkeypatch.setattr(script.early, "guess", _broken)
    await script.driver.start()
    with pytest.raises(_BrokenError):
        # The bridge answers this with ``ok: false``, and the trial run gets no value.
        await script.guess("a")
    assert (await script.driver.call(0, _READ, "a"))["ok"]
    await script.driver.end(value=1)
    assert script.rows() == [("a", "ok")]


async def test_the_limits_hold(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only some guesses run at the same time, and a turn starts only so many.

    Args:
        monkeypatch: Lowers the limits.
    """
    monkeypatch.setattr(module, "MAX_RUNNING", 2)
    monkeypatch.setattr(module, "MAX_PER_TURN", 5)
    files = _Files()
    calls = EarlyCalls(files.run, _ALL)
    guesses = [calls.guess(_READ, {"path": str(n)}) for n in range(9)]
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
    calls.guess(_READ, {})
    await asyncio.sleep(0.05)
    began = time.monotonic()
    await calls.close()
    assert await asyncio.to_thread(ended.wait, 1)
    assert time.monotonic() - began < 2
    assert asyncio.all_tasks() == before
    assert calls.guess(_READ, {}) is None
    assert calls.wasted == 1


async def test_the_events_of_a_guess_wait_for_the_real_call() -> None:
    """A used guess shows one row; an unused guess shows nothing."""
    sent: list[dict[str, Any]] = []
    emit = early_events(sent.append)

    async def run(name: str, args: dict[str, Any]) -> str:
        """Send the events of a normal tool row.

        Args:
            name: The tool.
            args: Its arguments.

        Returns:
            The text.
        """
        emit({"event": "tool_start", "data": {"path": args["path"]}})
        emit({"event": "tool_end", "data": {"path": args["path"], "status": "ok"}})
        return "text"

    calls = EarlyCalls(run, _ALL)
    calls.guess(_READ, {"path": "used"})
    calls.guess(_READ, {"path": "unused"})
    await asyncio.sleep(0.01)
    assert sent == []
    await calls.run(_READ, {"path": "used"}, lambda: run(_READ, {"path": "used"}))
    await calls.close()
    assert [(event["event"], event["data"]["path"]) for event in sent] == [("tool_start", "used"), ("tool_end", "used")]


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
    guess = calls.guess(_READ, {"path": "a"})
    assert guess is not None
    with pytest.raises(LookupError):
        await calls.value(guess)
    assert isinstance(guess.task.exception(), PermissionError)
    assert ran == []
    assert sent == []


class _Script:
    """A script whose reads can start early, with the rows that the chat gets."""

    def __init__(self, read: Callable[[str], Any], *, asks: bool = False) -> None:
        """Bind code mode and the early calls to one gated read tool.

        Args:
            read: The tool's function.
            asks: Whether each read waits for the user.
        """
        self.events: list[dict[str, Any]] = []
        self.registry = ApprovalRegistry()

        async def run(path: str) -> Any:
            """Run the read in a thread.

            Args:
                path: The file.

            Returns:
                What the read returns.
            """
            return await asyncio.to_thread(read, path)

        tool = _wrap_tool_with_approval(
            dspy.Tool(run, name=_READ),
            trust_mode="supervised",
            registry=self.registry,
            emit=early_events(observe_calls(self.events.append)),
            outer_loop=asyncio.get_running_loop(),
            needs_approval=lambda _name, _mode: asks,
            approval_owner="user",
        )
        self.driver = _Driver([tool], self.events)
        self.early = self.driver.handlers.early

    async def guess(self, path: str) -> dict[str, Any]:
        """Start a read early, as the trial run of the partial script does.

        Args:
            path: The file.

        Returns:
            The reply for the trial run.
        """
        return await self.driver.handlers.code_step({"step": "guess", "name": _READ, "args": {"path": path}, "nth": 0})

    def rows(self) -> list[tuple[str, str]]:
        """Check the events of the script's rows and list the rows.

        Returns:
            The path and the end status of each row, in the order of the chat.
        """
        kinds: dict[str, list[str]] = {}
        rows: dict[str, list[str]] = {}
        for event in self.events:
            data = event["data"]
            if data.get("parent_id") != "code-1":
                continue
            kinds.setdefault(data["id"], []).append(event["event"])
            if event["event"] == "tool_start":
                rows[data["id"]] = [data["arguments"]["path"]]
            elif event["event"] == "tool_end":
                rows[data["id"]].append(data["status"])
        assert all(kind == ["tool_start", "tool_end"] for kind in kinds.values()), kinds
        return [(path, status) for path, status in rows.values()]


@pytest.mark.parametrize("fails", ["never", "early", "always"])
@pytest.mark.parametrize("last", [1, 20], ids=["some-stay-hidden", "all-shown-at-the-end"])
async def test_an_early_read_of_a_script_has_the_row_and_the_count_of_a_normal_one(
    monkeypatch: pytest.MonkeyPatch, fails: str, last: int
) -> None:
    """Past the limit of rows too, the chat is the same with and without early reads, and an unused one adds nothing.

    Args:
        monkeypatch: Lowers the limits.
        fails: Which reads fail.
        last: How many hidden rows the script's end shows.
    """
    monkeypatch.setattr(code_mode_module, "SHOWN_CALLS", 2)
    monkeypatch.setattr(code_mode_module, "LAST_CALLS", last)

    def read(path: str) -> dict[str, str]:
        """Read a file, or give the error that some tools return as a value.

        Args:
            path: The file.

        Returns:
            Its text or an error.
        """
        if fails == "always" or (fails == "early" and guessing()):
            return {"error": f"no {path}"}
        return {"text": path}

    seen = []
    for on in (False, True):
        script = _Script(read)
        await script.driver.start()
        for seq in range(6):
            if on:
                await script.guess(f"unused-{seq}")
                assert (await script.guess(f"r{seq}"))["ok"] is (fails == "never")
            await script.driver.call(seq, _READ, f"r{seq}")
        await script.driver.end(value=1)
        outcome = script.events[-1]["data"]["outcome"]
        assert outcome["calls"] == len(script.rows()) + sum(outcome.get("more", {}).values()) == 6
        seen.append((script.rows(), outcome))
        if on:
            assert (script.early.started, script.early.hits) == (12, 6 if fails == "never" else 0)
    assert seen[0] == seen[1]


async def test_an_early_read_that_needs_the_user_has_one_row_with_its_card(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the real call asks, also when it is past the limit of rows.

    Args:
        monkeypatch: Lowers the limit.
    """
    monkeypatch.setattr(code_mode_module, "SHOWN_CALLS", 0)
    ran: list[str] = []
    script = _Script(ran.append, asks=True)
    await script.driver.start()
    assert await script.guess("a") == {"ok": False}
    assert ran == []
    call = asyncio.create_task(script.driver.call(0, _READ, "a"))
    await _until(lambda: any(event["event"] == "pending_approval" for event in script.events))
    cards = [event["data"]["id"] for event in script.events if event["event"] == "pending_approval"]
    assert script.registry.resolve(approval_key(cards[0], "user"), True)
    assert (await call)["ok"]
    await script.driver.end(value=1)
    kinds = [event["event"] for event in script.events if event["data"].get("id") == cards[0]]
    assert kinds == ["tool_start", "pending_approval", "approval_resolved", "tool_end"]
    assert ran == ["a"]
    assert len(cards) == 1
    outcome = script.events[-1]["data"]["outcome"]
    assert outcome["calls"] == 1
    assert "more" not in outcome


def _report_one_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the report of a failed script list one call, so that it names the total.

    Args:
        monkeypatch: Changes the limit.
    """
    for module_ in (code_mode_module, code_mode_text_module):
        monkeypatch.setattr(module_, "REPORTED_CALLS", 1)


async def test_the_report_counts_the_calls_of_the_script_and_not_the_early_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A used read, a thrown away one and one that the script never makes give the total of the script's own calls.

    Args:
        monkeypatch: Shortens the list.
    """
    _report_one_call(monkeypatch)
    ran: list[str] = []

    def read(path: str) -> str:
        """Note the read.

        Args:
            path: The file.

        Returns:
            The path.
        """
        ran.append(path)
        return path

    script = _Script(read)
    await script.driver.start()
    await script.guess("old")
    with script.early.write(_WRITE):
        pass
    await script.guess("used")
    await script.guess("never")
    assert script.driver.code_mode._scripts["code-1"].made == 0
    for seq, path in enumerate(["used", "old", "late"]):
        assert (await script.driver.call(seq, _READ, path))["ok"]
    error = (await script.driver.end(error="boom"))["error"]
    assert "The last 1 of 3 calls" in error
    assert "never" not in error
    assert ran == ["old", "used", "never", "old", "late"]
    assert script.early.hits == 1
    assert script.rows() == [("used", "ok"), ("old", "ok"), ("late", "ok")]
    assert script.events[-1]["data"]["outcome"]["calls"] == 3


@pytest.mark.parametrize("stop", ["halt", "close"])
async def test_an_early_read_that_the_end_of_the_script_cancels_has_no_row(
    monkeypatch: pytest.MonkeyPatch, stop: str
) -> None:
    """The real call never took the result, so the chat gets no row for it, also not after the end.

    A stopped script does not wait for the slow read, and its report counts that call once.

    Args:
        monkeypatch: Shortens the list, so the report always names the total.
        stop: What ends the script.
    """
    _report_one_call(monkeypatch)
    begun, go_on, ended = threading.Event(), threading.Event(), threading.Event()

    def read(path: str) -> str:
        """Read a slow file.

        Args:
            path: The file.

        Returns:
            Its text.
        """
        if path == "slow":
            begun.set()
            go_on.wait(10)
            ended.set()
        return path

    script = _Script(read)
    await script.driver.start()
    assert (await script.guess("quick"))["ok"]
    await script.driver.call(0, _READ, "quick")
    trial = asyncio.create_task(script.guess("slow"))
    await _until(begun.is_set)
    call = asyncio.create_task(script.driver.call(1, _READ, "slow"))
    await _until(lambda: any(c.state == "running" for c in script.driver.code_mode._scripts["code-1"].calls.values()))
    stopped_at = time.monotonic()
    if stop == "halt":
        script.driver.code_mode._scripts["code-1"].halt("Stopped.", "stopped")
        assert "The last 1 of 2 calls" in (await script.driver.end(stopped="stopped"))["error"]
    else:
        await script.driver.code_mode.close()
    assert not (await call)["ok"]
    assert time.monotonic() - stopped_at < 5
    sent = len(script.events)
    go_on.set()
    await _until(ended.is_set)
    await trial
    await asyncio.sleep(0.05)
    assert len(script.events) == sent
    assert script.rows() == [("quick", "ok")]
    assert script.events[-1]["data"]["outcome"]["calls"] == 1
