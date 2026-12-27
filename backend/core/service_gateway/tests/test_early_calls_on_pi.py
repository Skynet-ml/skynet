"""Early tool calls of a script in a chat turn on the real Pi."""

from __future__ import annotations

import asyncio
import json
import shutil
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock

import dspy
import pytest
from anyio.from_thread import run as run_from_thread
from litellm.types.utils import Delta, ModelResponseStream, StreamingChoices

from ...config import settings
from ..agents import pi_bridge, pi_react, repo_browser
from ..agents.code_mode import RUN_CODE_TOOL, CodeMode, SavedMachine, observe_calls
from ..agents.code_mode_text import NOT_STARTED
from ..agents.generalist import _NO_SCRIPT_TOOLS, ApprovalRegistry, _wrap_tool_with_approval
from ..agents.pi_react import run_react_turn_on_pi
from ..agents.repo_browser import LocalFolderBrowser, RepoBrowser, script_reads
from ..agents.speculative_calls import EarlyCalls, early_events, guessing
from .test_code_mode import _READ, _REAL_PI, _REPLY, _WRITE, _needs_pi, _program, _Store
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

    def tools(self, reader: Callable[[str], Any] | None = None) -> list[dspy.Tool]:
        """Build a read tool and a write tool behind the chat's real approval gate and row events.

        Args:
            reader: The function of the read tool, or ``None`` for one that reads ``files``.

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
            for tool in (dspy.Tool(reader or read, name=_READ), dspy.Tool(write, name=_WRITE))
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
    code_mode: bool = True,
    tool: Callable[[str], Any] | None = None,
    **options: Any,
) -> _Run:
    """Run the steps and the final reply.

    Args:
        monkeypatch: Keeps a reference to the turn's early calls.
        *steps: The scripted calls of each reply.
        code_mode: The code mode setting.
        tool: The function of the read tool, or ``None`` for the default one.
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
        _program(turn.tools(tool)),
        {"user_message": "go"},
        cast(Any, lm),
        emit=turn.events.append,
        output_field=_REPLY,
        input_field="user_message",
        binary=str(_REAL_PI),
        pending_skip=frozenset(),
        code_mode=CodeMode(turn.events.append, _NO_SCRIPT_TOOLS, **options) if code_mode else None,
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


async def test_a_partial_script_starts_its_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """A read whose argument comes from an earlier read also starts early, and each runs once.

    Args:
        monkeypatch: Keeps the store.
    """
    code = f"""const next = await tools.{_READ}({{ path: "a" }});
const text = await tools.{_READ}({{ path: next }});{_REST}return text;"""
    turn = await _turn(monkeypatch, _script(code))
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
    turn = await _turn(monkeypatch, _script(code))
    assert sorted(turn.runs) == [("read", "a", True), ("read", "b", True)]
    assert "b+text b" in turn.read_by_model[-1]
    assert turn.early is not None
    assert (turn.early.hits, turn.early.wasted) == (2, 0)


async def test_a_partial_script_never_writes_or_leaves_a_trace(monkeypatch: pytest.MonkeyPatch) -> None:
    """A write runs once, in the real script; the read after it is new; the variable counts once.

    Args:
        monkeypatch: Keeps the store.
    """
    code = f"""globalThis.n = (globalThis.n ?? 0) + 1;
const old = await tools.{_READ}({{ path: "b" }});
await tools.{_WRITE}({{ path: "b" }});
const now = await tools.{_READ}({{ path: "b" }});{_REST}return [n, old, now].join("|");"""
    turn = await _turn(monkeypatch, _script(code))
    assert "1|text b|changed" in turn.read_by_model[-1]
    assert turn.runs == [("read", "b", True), ("write", "b", False), ("read", "b", False)]
    assert turn.early is not None
    assert (turn.early.hits, turn.early.wasted) == (1, 0)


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
    turn = await _turn(monkeypatch, _script(code))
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
    turn = await _turn(monkeypatch, _script(first), _script(second))
    assert sorted(turn.runs) == [("read", "a", True), ("read", "b", True)]
    assert "2|b|text b" in turn.read_by_model[-1]
    assert turn.early is not None
    assert (turn.early.hits, turn.early.wasted) == (2, 0)


async def test_a_plain_tool_name_starts_early_as_a_script_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """The early read knows that a script asked for it, so it gives the same result as the real call.

    Args:
        monkeypatch: Keeps the store.
    """
    turn = await _turn(monkeypatch, _script(f'const text = await {_READ}({{ path: "b" }});{_REST}text'))
    assert turn.runs == [("read", "b", True)]
    assert turn.in_script == [True]
    assert turn.early is not None
    assert (turn.early.hits, turn.early.wasted) == (1, 0)


async def test_without_code_mode_nothing_starts_early(monkeypatch: pytest.MonkeyPatch) -> None:
    """Normal calls run as before, one after the other and never early.

    Args:
        monkeypatch: Keeps the store.
    """
    turn = await _turn(monkeypatch, [(_READ, {"path": "a"}), (_READ, {"path": "b"})], code_mode=False)
    assert turn.runs == [("read", "a", False), ("read", "b", False)]
    assert turn.in_script == [False, False]
    assert turn.rows() == ["a", "b"]
    assert turn.early is not None
    assert turn.early.started == 0


async def test_a_reply_that_falls_back_to_the_normal_tools_starts_nothing_early(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The store cannot be read: a script that the model still writes starts no read and no machine.

    Args:
        monkeypatch: Breaks the store, and notes the steps of the extension.
    """
    store = _Store(SavedMachine("k", b"x"))
    monkeypatch.setattr(store, "begin", Mock(side_effect=RuntimeError("no connection")))
    steps: list[str] = []
    real = pi_react.ReactOnPi.code_step

    async def code_step(self: Any, body: dict[str, Any]) -> dict[str, Any]:
        """Note a step of the extension.

        Args:
            self: The turn's handlers.
            body: The request.

        Returns:
            The reply.
        """
        steps.append(body["step"])
        return await real(self, body)

    monkeypatch.setattr(pi_react.ReactOnPi, "code_step", code_step)
    code = f'const text = await {_READ}({{ path: "b" }});{_REST}text'
    turn = await _turn(monkeypatch, _script(code), (_READ, {"path": "a"}), store=store)
    # Both machines need a good first step: the one of the scripts opens before "ready", the trial one after it.
    assert steps == ["tools", "failed"]
    assert turn.runs == [("read", "a", False)]
    assert turn.rows() == ["a"]
    assert turn.early is not None
    assert turn.early.started == 0


async def test_a_direct_write_in_the_reply_makes_the_early_read_old(monkeypatch: pytest.MonkeyPatch) -> None:
    """The script reads what a tool call before it in the same reply left.

    Args:
        monkeypatch: Keeps the store, and keeps the write tool out of scripts.
    """
    monkeypatch.setitem(globals(), "_NO_SCRIPT_TOOLS", _NO_SCRIPT_TOOLS | {_WRITE})
    code = f'const text = await {_READ}({{ path: "b" }});{_REST}text'
    turn = await _turn(monkeypatch, [(_WRITE, {"path": "b"}), _script(code)])
    assert turn.runs == [("read", "b", True), ("write", "b", False), ("read", "b", False)]
    assert "changed" in turn.read_by_model[-1]
    assert turn.early is not None
    assert (turn.early.hits, turn.early.wasted) == (0, 1)


# Each line breaks one part of the early path in a copy of the extensions.
_BREAKS = {
    "no-module": ("early-calls.mjs", None, None),
    "at-the-start": ("early-calls.mjs", "const names = new Set(early.keys());", 'throw new Error("boom");'),
    "in-an-event": ("early-calls.mjs", "const added = code.slice(read);", 'throw new Error("boom");'),
    "no-thread": ("early-trial.mjs", "const thread = this.#startThread();", 'throw new Error("boom");'),
    "the-thread-dies": ("early-trial.mjs", "thread.unref();", "void thread.terminate();"),
}


@pytest.mark.parametrize("broken", _BREAKS)
async def test_a_broken_early_path_leaves_the_script_as_it_was(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, broken: str
) -> None:
    """Code mode stays on, and the script makes its normal calls, each once.

    Args:
        monkeypatch: Loads the extensions from the copy.
        tmp_path: Holds the copy.
        broken: What fails.
    """
    copy = tmp_path / "pi_extensions"
    shutil.copytree(pi_bridge._EXTENSION_DIR, copy)
    name, old, new = _BREAKS[broken]
    if old is None or new is None:
        (copy / name).unlink()
    else:
        text = (copy / name).read_text(encoding="utf-8")
        assert text.count(old) == 1
        (copy / name).write_text(text.replace(old, new), encoding="utf-8")
    allowed = {key: copy / path.name for key, path in pi_bridge.ALLOWED_EXTENSIONS.items()}
    monkeypatch.setattr(pi_bridge, "ALLOWED_EXTENSIONS", allowed)
    code = f"""const next = await tools.{_READ}({{ path: "a" }});
const text = await tools.{_READ}({{ path: next }});{_REST}return text;"""
    turn = await _turn(monkeypatch, _script(code))
    assert turn.runs == [("read", "a", False), ("read", "b", False)]
    assert "text b" in turn.read_by_model[-1]
    assert turn.rows() == ["a", "b"]
    assert turn.early is not None
    assert turn.early.hits == 0
    # The chat must not say that code mode is not available.
    assert not [event for event in turn.events if event["event"] == "provider_notice"]


@pytest.mark.parametrize("mac_app", [True, False], ids=["mac-app", "hosted"])
async def test_the_real_file_tool_starts_early_on_both_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mac_app: bool
) -> None:
    """The Mac app reads the folder on disk and the hosted worker reads GitHub; each file is read once, early.

    Args:
        monkeypatch: Sets the mode and replaces GitHub.
        tmp_path: The folder of the Mac app.
        mac_app: The path.
    """
    monkeypatch.setattr(settings, "local_mode", mac_app)
    fetched: list[str] = []

    def fetch(_token: str, _repo: str, _ref: str, path: str, _max_bytes: int) -> tuple[str, bool]:
        """Give a file as GitHub does.

        Args:
            _token: Unused.
            _repo: Unused.
            _ref: Unused.
            path: The file.
            _max_bytes: Unused.

        Returns:
            Its text, not cut.
        """
        fetched.append(path)
        return f"text of {path}\n", False

    monkeypatch.setattr(repo_browser.github, "read_text_file", fetch)
    if mac_app:
        for name in ("a.txt", "b.txt"):
            (tmp_path / name).write_text(f"text of {name}\n", encoding="utf-8")
        browser: RepoBrowser = LocalFolderBrowser(tmp_path)
    else:
        entries = [{"path": name, "type": "file"} for name in ("a.txt", "b.txt")]
        browser = RepoBrowser(
            token="t",
            repository="acme/shop",
            branch="main",
            editable_paths=["."],
            entries=entries,
            truncated=False,
        )
    early: list[bool] = []

    async def read(path: str) -> Any:
        """Read a file of the repository.

        Args:
            path: The file.

        Returns:
            Its numbered lines.
        """
        early.append(guessing())
        return await asyncio.to_thread(browser.read_repo_file, path)

    code = (
        f"""const all = await Promise.all(["a.txt", "b.txt"].map((path) => {_READ}({{ path }})));{_REST}all.join("+")"""
    )
    turn = await _turn(monkeypatch, _script(code), tool=read, local=mac_app)
    assert early == [True, True]
    assert sorted(fetched) == ([] if mac_app else ["a.txt", "b.txt"])
    assert "1 text of a.txt+   1 text of b.txt" in turn.read_by_model[-1]
    assert sorted(turn.rows()) == ["a.txt", "b.txt"]
    assert turn.early is not None
    assert (turn.early.hits, turn.early.wasted) == (2, 0)


async def test_an_early_read_leaves_the_stored_variables_to_the_script(monkeypatch: pytest.MonkeyPatch) -> None:
    """The early read runs before the script, so only the start of the script may mark the stored variables.

    Args:
        monkeypatch: Keeps the store of the early calls.
    """
    old = SavedMachine("k", b"x")
    store = _Store(old)
    seen: list[tuple[bool, SavedMachine | None, bool]] = []

    async def read(path: str) -> str:
        """Note what the store holds.

        Args:
            path: The file.

        Returns:
            A text.
        """
        seen.append((guessing(), store.machine, store.unsaved))
        return path

    code = f"""const early = await {_READ}({{ path: "a" }});{_REST}
const late = await {_READ}({{ path: [early, "b"].join("") + Date.now() }});
early"""
    turn = await _turn(monkeypatch, _script(code), tool=read, store=store)
    assert turn.early is not None
    assert turn.early.hits == 1
    assert seen[0] == (True, old, False)
    assert seen[-1] == (False, old, True)
    assert store.machine is not None
    assert store.machine.data not in (None, b"x")
    assert not store.unsaved


async def test_an_early_read_of_a_script_that_cannot_start_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The store fails at the start of the script: its variables stay, and nobody hears of the early read.

    Args:
        monkeypatch: Keeps the store of the early calls.
    """
    old = SavedMachine("k", b"x")
    store = _Store(old)

    def fail(turn: str) -> bool:
        """Lose the database.

        Args:
            turn: The turn's id.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("no connection")

    monkeypatch.setattr(store, "mark_unsaved", fail)
    code = f'const text = await {_READ}({{ path: "b" }});{_REST}text'
    turn = await _turn(monkeypatch, _script(code), store=store)
    assert turn.runs == [("read", "b", True)]
    assert NOT_STARTED in turn.read_by_model[-1]
    assert _READ not in turn.read_by_model[-1]
    assert "text b" not in turn.read_by_model[-1]
    assert turn.rows() == []
    assert (store.machine, store.outputs) == (old, {})
    assert turn.early is not None
    assert (turn.early.hits, turn.early.wasted) == (0, 1)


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
    turn = await _turn(monkeypatch, _script(code), review=refuse)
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
    turn = await _turn(monkeypatch, _script(code))
    assert turn.runs == [("read", "c", True)]
    assert turn.rows() == []
    assert "text c" not in json.dumps([turn.events, turn.read_by_model])
    assert turn.early is not None
    assert (turn.early.hits, turn.early.wasted) == (0, 1)
