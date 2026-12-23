"""Early tool calls in a chat turn on the real Pi, with code mode off and on."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, cast

import dspy
import pytest
from anyio.from_thread import run as run_from_thread
from litellm.types.utils import Delta, ModelResponseStream, StreamingChoices

from ..agents import pi_react
from ..agents.code_mode import RUN_CODE_TOOL, CodeMode, observe_calls
from ..agents.generalist import _NO_SCRIPT_TOOLS, ApprovalRegistry, _wrap_tool_with_approval
from ..agents.pi_react import run_react_turn_on_pi
from ..agents.repo_browser import script_reads
from ..agents.speculative_calls import EarlyCalls, early_events, guessing
from .test_code_mode import _READ, _REAL_PI, _REPLY, _WRITE, _needs_pi, _program
from .test_pi_react import _ScriptedLM

pytestmark = _needs_pi


class _StreamingLM(_ScriptedLM):
    """Streams each call's arguments in small pieces, as a provider does."""

    piece = 12
    seconds = 0.02

    def forward(self, prompt=None, messages=None, **kwargs):
        """Stream the next scripted calls, then return the whole reply.

        Args:
            prompt: Unused legacy prompt.
            messages: The rendered chat messages.
            **kwargs: Provider kwargs.

        Returns:
            An OpenAI-shaped response.
        """
        step = self._script[0]
        send = dspy.settings.send_stream
        for index, (name, args) in enumerate(step if isinstance(step, list) else [step]):
            text = json.dumps(args)
            for at in range(0, len(text), self.piece):
                head = {"id": f"s{index}", "type": "function"} if at == 0 else {}
                function = {"name": name if at == 0 else None, "arguments": text[at : at + self.piece]}
                delta = Delta(tool_calls=[{"index": index, **head, "function": function}])
                run_from_thread(send.send, ModelResponseStream(choices=[StreamingChoices(delta=delta)]))
                time.sleep(self.seconds)
        end = StreamingChoices(delta=Delta(), finish_reason="tool_calls")
        run_from_thread(send.send, ModelResponseStream(choices=[end]))
        return super().forward(prompt=prompt, messages=messages, **kwargs)


class _Run:
    """One turn: what ran, what the chat showed, and what the model read."""

    def __init__(self) -> None:
        """Start with one file."""
        self.files = {"a": "b", "b": "text b", "c": "text c"}
        self.runs: list[tuple[str, str, bool]] = []
        self.in_script: list[bool] = []
        self.events: list[dict[str, Any]] = []
        self.read_by_model: list[str] = []
        self.early: EarlyCalls | None = None

    def tools(self) -> list[dspy.Tool]:
        """Build a read tool and a write tool behind the chat's real approval gate and row events.

        Returns:
            The tools.
        """

        async def read(path: str) -> str:
            """Read a file.

            Args:
                path: The file.

            Returns:
                Its text.
            """
            self.runs.append(("read", path, guessing()))
            self.in_script.append(script_reads.get())
            text = self.files[path]
            await asyncio.sleep(0.05)
            return text

        async def write(path: str) -> str:
            """Change a file.

            Args:
                path: The file.

            Returns:
                A short note.
            """
            self.runs.append(("write", path, guessing()))
            self.files[path] = "changed"
            return "ok"

        return [
            _wrap_tool_with_approval(
                tool,
                trust_mode="supervised",
                registry=ApprovalRegistry(),
                emit=early_events(observe_calls(self.events.append)),
                outer_loop=asyncio.get_running_loop(),
                needs_approval=lambda _name, _mode: False,
                approval_owner="user",
            )
            for tool in (dspy.Tool(read, name=_READ), dspy.Tool(write, name=_WRITE))
        ]

    def rows(self) -> list[str]:
        """List the rows of the chat.

        Returns:
            The path of each started read or write row.
        """
        return [
            event["data"]["arguments"]["path"]
            for event in self.events
            if event["event"] == "tool_start" and "path" in (event["data"].get("arguments") or {})
        ]


async def _turn(
    monkeypatch: pytest.MonkeyPatch,
    *steps: Any,
    speculative_calls: bool = True,
    code_mode: bool = False,
    **options: Any,
) -> _Run:
    """Run the steps and the final reply.

    Args:
        monkeypatch: Keeps a reference to the turn's early calls.
        *steps: The scripted calls of each reply.
        speculative_calls: The setting.
        code_mode: The code mode setting.
        **options: More options of code mode.

    Returns:
        The record of the turn.
    """
    turn = _Run()
    lm = _StreamingLM([*steps, ("submit", {_REPLY: "done"})])

    class Kept(EarlyCalls):
        """The turn's store, kept for the test."""

        def __init__(self, *args: Any) -> None:
            """Build the store.

            Args:
                *args: As for the base class.
            """
            super().__init__(*args)
            turn.early = self

    monkeypatch.setattr(pi_react, "EarlyCalls", Kept)
    reply = await run_react_turn_on_pi(
        _program(turn.tools()),
        {"user_message": "go"},
        cast(Any, lm),
        emit=turn.events.append,
        output_field=_REPLY,
        input_field="user_message",
        binary=str(_REAL_PI),
        pending_skip=frozenset(),
        code_mode=CodeMode(turn.events.append, _NO_SCRIPT_TOOLS, **options) if code_mode else None,
        speculative_calls=speculative_calls,
    )
    assert reply == "done"
    turn.read_by_model = [message["content"] for message in lm.requests[-1]["messages"] if message["role"] == "tool"]
    return turn


def _script(code: str) -> tuple[str, dict[str, Any]]:
    """Build a call of the script tool.

    Args:
        code: The script.

    Returns:
        The scripted step.
    """
    return (RUN_CODE_TOOL, {"description": "t", "code": code})


# The model still writes this while the early calls run.
_REST = "\n// " + "x" * 200 + "\n"


async def test_a_normal_call_starts_while_the_reply_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    """With code mode off, each read runs once, early, and the model and the chat see the same as before.

    Args:
        monkeypatch: Keeps the store.
    """
    step = [(_READ, {"path": "a"}), (_READ, {"path": "b"}), (_READ, {"path": "c"})]
    off = await _turn(monkeypatch, step, speculative_calls=False)
    assert off.early is None
    on = await _turn(monkeypatch, step)
    assert [early for *_, early in off.runs] == [False] * 3
    assert [early for *_, early in on.runs] == [True] * 3
    assert on.read_by_model == off.read_by_model
    assert sorted(on.rows()) == sorted(off.rows()) == ["a", "b", "c"]
    assert on.early is not None
    assert (on.early.started, on.early.hits, on.early.wasted) == (3, 3, 0)


async def test_a_normal_read_after_a_write_is_not_guessed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The model reads what its own write left.

    Args:
        monkeypatch: Keeps the store.
    """
    turn = await _turn(monkeypatch, [(_WRITE, {"path": "b"}), (_READ, {"path": "b"})])
    assert ("read", "b", True) not in turn.runs
    assert "changed" in turn.read_by_model[-1]


async def test_a_partial_script_starts_its_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """A read whose argument comes from an earlier read also starts early, and each runs once.

    Args:
        monkeypatch: Keeps the store.
    """
    code = f"""const next = await tools.{_READ}({{ path: "a" }});
const text = await tools.{_READ}({{ path: next }});{_REST}return text;"""
    turn = await _turn(monkeypatch, _script(code), code_mode=True)
    assert turn.runs == [("read", "a", True), ("read", "b", True)]
    assert "text b" in turn.read_by_model[-1]
    assert turn.rows() == ["a", "b"]
    assert turn.early is not None
    assert (turn.early.hits, turn.early.wasted) == (2, 0)


async def test_reads_of_an_open_statement_start(monkeypatch: pytest.MonkeyPatch) -> None:
    """The calls in an unfinished ``Promise.all`` start as soon as each one is complete.

    Args:
        monkeypatch: Keeps the store.
    """
    code = f"""const all = await Promise.all([
  tools.{_READ}({{ path: "a" }}),
  tools.{_READ}({{ path: "b" }}),{_REST}]);
return all.join("+");"""
    turn = await _turn(monkeypatch, _script(code), code_mode=True)
    assert sorted(turn.runs) == [("read", "a", True), ("read", "b", True)]
    assert "b+text b" in turn.read_by_model[-1]


async def test_a_partial_script_never_writes_or_leaves_a_trace(monkeypatch: pytest.MonkeyPatch) -> None:
    """A write runs once, in the real script; the read after it is new; the variable counts once.

    Args:
        monkeypatch: Keeps the store.
    """
    code = f"""globalThis.n = (globalThis.n ?? 0) + 1;
const old = await tools.{_READ}({{ path: "b" }});
await tools.{_WRITE}({{ path: "b" }});
const now = await tools.{_READ}({{ path: "b" }});{_REST}return [n, old, now].join("|");"""
    turn = await _turn(monkeypatch, _script(code), code_mode=True)
    assert "1|text b|changed" in turn.read_by_model[-1]
    assert turn.runs == [("read", "b", True), ("write", "b", False), ("read", "b", False)]


@pytest.mark.parametrize(
    "code",
    [
        # The write and the read stand in one open statement.
        f"""const all = await Promise.all([
  tools.{_WRITE}({{ path: "b" }}),
  tools.{_READ}({{ path: "b" }}),{_REST}]);
return all.join("|");""",
        # Both statements are complete, and nothing waits for the write.
        f"""const wrote = tools.{_WRITE}({{ path: "b" }});
const now = await tools.{_READ}({{ path: "b" }});{_REST}return [await wrote, now].join("|");""",
    ],
    ids=["open-statement", "no-await"],
)
async def test_a_partial_script_reads_nothing_after_a_write(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    """A read that stands after a write never starts early.

    Args:
        monkeypatch: Keeps the store.
        code: The script.
    """
    turn = await _turn(monkeypatch, _script(code), code_mode=True)
    assert [run for run in turn.runs if run[2]] == []
    assert turn.early is not None
    assert turn.early.started == 0
    assert "ok|" in turn.read_by_model[-1]


async def test_a_partial_script_starts_from_the_variables_of_earlier_scripts(monkeypatch: pytest.MonkeyPatch) -> None:
    """The trial sees what an earlier script left, and what it changes there does not stay.

    Args:
        monkeypatch: Keeps the store.
    """
    first = 'const names = ["a", "b"];\nlet count = 1;\ncount'
    second = f"""count += 1;
const texts = await Promise.all(names.map((path) => {_READ}({{ path }})));{_REST}[count, ...texts].join("|")"""
    turn = await _turn(monkeypatch, _script(first), _script(second), code_mode=True)
    assert sorted(turn.runs) == [("read", "a", True), ("read", "b", True)]
    assert "2|b|text b" in turn.read_by_model[-1]


async def test_a_plain_tool_name_starts_early_as_a_script_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """The early read knows that a script asked for it, so it gives the same result as the real call.

    Args:
        monkeypatch: Keeps the store.
    """
    turn = await _turn(monkeypatch, _script(f'const text = await {_READ}({{ path: "b" }});{_REST}text'), code_mode=True)
    assert turn.runs == [("read", "b", True)]
    assert turn.in_script == [True]
    normal = await _turn(monkeypatch, [(_READ, {"path": "a"}), (_READ, {"path": "b"})])
    assert normal.in_script == [False, False]


async def test_a_refused_script_takes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The early reads of a script that Auto or the user refused stay out of the chat and the history.

    Args:
        monkeypatch: Keeps the store.
    """

    async def refuse(_run: str, _description: str, _code: str) -> str:
        """Refuse each script, after its early calls ended.

        Args:
            _run: The script's id.
            _description: What it does.
            _code: Its code.

        Returns:
            The reason.
        """
        await asyncio.sleep(0.1)
        return "Not this script."

    code = f'const text = await {_READ}({{ path: "c" }});{_REST}text'
    turn = await _turn(monkeypatch, _script(code), code_mode=True, review=refuse)
    assert turn.runs == [("read", "c", True)]
    assert turn.rows() == []
    assert "Not this script." in turn.read_by_model[-1]
    assert "text c" not in json.dumps([turn.events, turn.read_by_model])
    assert turn.early is not None
    assert (turn.early.hits, turn.early.wasted) == (0, 1)


async def test_an_unused_guess_stays_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    """A read in a branch that the real script does not take shows no row and no text.

    Args:
        monkeypatch: Keeps the store.
    """
    code = f"""return false && [tools.{_READ}({{ path: "c" }}),{_REST}] || "none";"""
    turn = await _turn(monkeypatch, _script(code), code_mode=True)
    assert turn.runs == [("read", "c", True)]
    assert turn.rows() == []
    assert "text c" not in json.dumps([turn.events, turn.read_by_model])
    assert turn.early is not None
    assert (turn.early.hits, turn.early.wasted) == (0, 1)
