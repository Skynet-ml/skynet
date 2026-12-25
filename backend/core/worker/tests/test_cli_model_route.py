"""Tests for the model route that answers a box with the user's own CLI: a fake turn, no real CLI."""

from __future__ import annotations

import json
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from core.billing.runtime import CallerGoneError
from core.exceptions import ServiceError
from core.local import cli_model_route
from core.local.cli_model_route import CHAT_PATH, CliModelRoute, cli_reflection_lm
from core.local.cli_turn_runner import CliTurnReply

_ASK: dict[str, Any] = {"messages": [{"role": "user", "content": "hi"}]}
_JSON_ASK = {**_ASK, "response_format": {"type": "json_object"}}


class _Turn:
    """A fake ``run_turn`` that gives prepared replies and keeps what each turn got."""

    def __init__(self, *replies: CliTurnReply) -> None:
        """Set the replies.

        Args:
            *replies: One reply for each turn.
        """
        self.replies = list(replies)
        self.prompts: list[str] = []
        self.options: list[dict[str, Any]] = []
        self.files: list[list[str]] = []

    def __call__(self, cli: str, model: str | None, prompt: str, **options: Any) -> CliTurnReply:
        """Give the next reply.

        Args:
            cli: The CLI.
            model: The CLI's model.
            prompt: The prompt.
            **options: The other arguments of the turn.

        Returns:
            The reply.
        """
        self.prompts.append(prompt)
        self.options.append(options)
        self.files.append([str(path) for path in Path(options["workdir"]).iterdir()])
        return self.replies.pop(0)


@pytest.fixture(autouse=True)
def _own_slots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the slot locks away from a Skynet app that runs on this computer.

    Args:
        tmp_path: Pytest's temporary folder.
        monkeypatch: The test's patcher.
    """
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))


def _route(turn: Callable[..., CliTurnReply]) -> CliModelRoute:
    """Make a route for one CLI.

    Args:
        turn: Runs one turn.

    Returns:
        The route.
    """
    return CliModelRoute(cli="codex-cli", model="gpt", turn=turn, timeout_seconds=30, runtime=None)


def _ask(route: CliModelRoute, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
    """Send one chat request.

    Args:
        route: The route.
        body: The request without its model.

    Returns:
        The status and the document.
    """
    result = route.dispatch(CHAT_PATH, {"model": route.model, **body})
    return result.status, json.loads(result.body)


def test_a_call_is_one_turn_with_no_tools_in_an_empty_folder_that_goes_away() -> None:
    """The box's text cannot make the CLI act on this computer."""
    turn = _Turn(CliTurnReply(text="hello", usage={"prompt_tokens": 2, "completion_tokens": 1}))
    status, document = _ask(_route(turn), {**_ASK, "temperature": 0.7})
    assert (status, document["choices"][0]["message"]["content"]) == (200, "hello")
    assert document["usage"]["total_tokens"] == 3
    assert turn.options[0]["tools"] is False
    assert turn.files == [[]]
    assert not Path(turn.options[0]["workdir"]).exists()


@pytest.mark.parametrize(
    ("body", "param"),
    [
        ({**_ASK, "tools": [{"type": "function"}]}, "tools"),
        ({**_ASK, "n": 2}, "n"),
        ({**_ASK, "seed": 1}, "seed"),
        ({**_ASK, "model": "other-model"}, "model"),
    ],
    ids=["tools", "n", "seed", "model"],
)
def test_a_request_that_a_cli_cannot_honour_is_refused_by_name_with_no_turn(body: dict[str, Any], param: str) -> None:
    """A setting that changes the answer is never dropped in silence.

    Args:
        body: The request.
        param: The refused setting.
    """
    turn = _Turn()
    status, document = _ask(_route(turn), body)
    assert (status, document["error"]["param"]) == (400, param)
    assert turn.prompts == []


@pytest.mark.parametrize(("second", "status"), [('{"a": 1}', 200), ("still text", 422)], ids=["repaired", "refused"])
def test_wrong_json_gets_one_more_turn(second: str, status: int) -> None:
    """A metric never gets text that is not the JSON it asked for.

    Args:
        second: The second answer.
        status: The expected status.
    """
    turn = _Turn(CliTurnReply(text="text"), CliTurnReply(text=second))
    assert _ask(_route(turn), _JSON_ASK)[0] == status
    assert len(turn.prompts) == 2


def test_a_schema_that_takes_too_long_to_check_does_not_hold_the_server() -> None:
    """A few lines of schema can ask for 2**40 checks, and the box writes the schema (CB2-1)."""
    parts: dict[str, Any] = {f"d{n}": {"allOf": [{"$ref": f"#/$defs/d{n + 1}"}] * 2} for n in range(40)}
    schema = {"$defs": {**parts, "d40": {}}, "$ref": "#/$defs/d0"}
    shape = {"type": "json_schema", "json_schema": {"name": "s", "schema": schema}}
    turn = _Turn(CliTurnReply(text="{}"), CliTurnReply(text="{}"))
    status, document = _ask(_route(turn), {**_ASK, "response_format": shape})
    assert status == 422
    assert "too long to check" in document["error"]["message"]


def test_a_schema_that_is_itself_slow_to_check_is_refused_before_a_turn() -> None:
    """The check that a schema is valid compares each ``type`` entry with all others (CY1-2)."""
    schema = {"type": [{"a": n} for n in range(20_000)]}
    turn = _Turn(CliTurnReply(text="{}"))
    started = time.monotonic()
    shape = {"type": "json_schema", "json_schema": {"name": "s", "schema": schema}}
    status, document = _ask(_route(turn), {**_ASK, "response_format": shape})
    assert status == 400
    assert "too long to check" in document["error"]["message"]
    assert time.monotonic() - started < 35
    assert turn.prompts == []


def test_a_turn_with_no_answer_is_an_error_and_not_an_empty_answer() -> None:
    """A usage limit must not become a score."""
    with pytest.raises(ServiceError, match="usage limit"):
        _ask(_route(_Turn(CliTurnReply(error="usage limit"))), _ASK)


def test_a_closed_route_ends_the_running_turn_and_starts_no_other() -> None:
    """Stop reaches the running turn through its cancel event, and a waiting call gets no turn."""
    seen: list[bool] = []

    def turn(*_: Any, cancel: threading.Event, **__: Any) -> CliTurnReply:
        """Close the route, then report whether the turn was told to end.

        Args:
            *_: The CLI, model and prompt.
            cancel: The turn's stop event.
            **__: The other arguments.

        Returns:
            The reply of a stopped turn.
        """
        route.stop_batch()
        seen.append(cancel.is_set())
        return CliTurnReply(error="stopped", cancelled=True)

    route = _route(turn)
    for _ in range(2):
        with pytest.raises(CallerGoneError):
            _ask(route, _ASK)
    assert seen == [True]


def test_two_calls_of_one_cli_run_one_after_the_other() -> None:
    """The user's plan gets no more turns at a time than the CLI's limit."""
    running = threading.Semaphore(cli_model_route.SUBSCRIPTION_MAX_PARALLEL_SESSIONS.get("codex-cli", 1))
    overlaps: list[bool] = []

    def turn(*_: Any, **__: Any) -> CliTurnReply:
        """Hold a slot for a short time.

        Args:
            *_: The CLI, model and prompt.
            **__: The other arguments.

        Returns:
            A good reply.
        """
        free = running.acquire(blocking=False)
        overlaps.append(not free)
        threading.Event().wait(0.2)
        if free:
            running.release()
        return CliTurnReply(text="ok")

    # Two routes, as the worker and the engine process have.
    with ThreadPoolExecutor(2) as pool:
        answers = [pool.submit(_ask, _route(turn), _ASK) for _ in range(2)]
        assert [answer.result(20)[0] for answer in answers] == [200, 200]
    assert overlaps == [False, False]


def test_the_optimizer_model_costs_nothing_and_keeps_its_last_failure() -> None:
    """The run reads ``failure`` when an engine hid the error of its last call."""
    turn = _Turn(CliTurnReply(error="signed out"), CliTurnReply(text="idea"))
    caller, durations = cli_reflection_lm(cli="codex-cli", model=None, effort="high", turn=turn, timeout_seconds=30)
    with pytest.raises(ServiceError, match="signed out"):
        caller("think")
    assert caller.failure is not None
    assert caller("think") == "idea"
    assert caller.failure is None
    assert (caller.total_cost, len(durations)) == (0.0, 2)
    assert turn.options[1]["tools"] is False
