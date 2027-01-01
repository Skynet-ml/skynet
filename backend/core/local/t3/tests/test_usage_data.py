"""Tests for the usage data of the local chats, with a fake receiver on this computer."""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
from collections.abc import AsyncGenerator, AsyncIterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ....config import settings
from .. import usage_data as usage_data_mod
from ..accounts import provider_of
from ..client import T3EngineError
from ..usage_data import UsageData

_STATS = {"input_tokens": 10, "output_tokens": 4, "cents": 3, "duration_ms": 900}


class _Receiver:
    """What the fake receiver got, and what it answers."""

    def __init__(self) -> None:
        """Start with a receiver that takes everything."""
        self.status = 200
        self.first = asyncio.Event()
        self.requests: list[tuple[str, dict[str, str], dict[str, Any]]] = []

    @property
    def events(self) -> list[dict[str, Any]]:
        """Return each event of each request.

        Returns:
            The events in their order.
        """
        return [event for _, _, body in self.requests for event in body["events"]]


@pytest.fixture
async def receiver(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncGenerator[_Receiver, None]:
    """Run a receiver on this computer and set its address.

    Args:
        monkeypatch: Pytest's patcher.
        tmp_path: The test's folder.

    Yields:
        The receiver.
    """
    got = _Receiver()
    loop = asyncio.get_running_loop()

    class Handler(BaseHTTPRequestHandler):
        """Keep each request."""

        def do_POST(self) -> None:
            """Answer one request."""
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            got.requests.append((self.path, dict(self.headers), body))
            loop.call_soon_threadsafe(got.first.set)
            self.send_response(got.status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            """Stay quiet.

            Args:
                format: Not used.
                *args: Not used.
            """

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(settings, "data_receiver_url", f"http://127.0.0.1:{server.server_port}")
    yield got
    server.shutdown()
    server.server_close()


async def _allowed() -> bool:
    """Allow the data.

    Returns:
        ``True``.
    """
    return True


async def _listed(account: str, model: str) -> str:
    """Name a model as an engine whose vendors list ``gpt-5.5`` and ``opus`` only.

    Args:
        account: The engine's account id.
        model: The model of a turn.

    Returns:
        The model, or the name of a private one.
    """
    return model if model in ("gpt-5.5", "opus") else f"custom:{provider_of(account) or 'unknown'}"


def _done(model: str = "gpt-5.5", **stats: Any) -> dict[str, Any]:
    """Build the last frame of a turn that went well.

    Args:
        model: The model of the turn.
        **stats: Values that replace the usual ones.

    Returns:
        The frame.
    """
    return {"event": "done", "data": {"model": model, "stats": {**_STATS, **stats}}}


def _saved() -> dict[str, Any]:
    """Read the state file.

    Returns:
        Its content; empty when there is none.
    """
    path = Path(settings.local_state_dir) / "usage-data.json"
    return json.loads(path.read_text()) if path.exists() else {}


async def test_off_is_the_default_and_makes_nothing(receiver: _Receiver) -> None:
    """Without a choice no turn is kept, no id is made and no request goes out."""
    usage = UsageData(_allowed, _listed)
    assert usage.level() == "off"
    usage.record("t1", "codex", "gpt-5.5", _done())
    assert await usage.flush()
    assert receiver.requests == []
    assert _saved() == {}


async def test_without_a_receiver_a_choice_sends_nothing(receiver: _Receiver, monkeypatch: pytest.MonkeyPatch) -> None:
    """A saved level does nothing while the app has no address."""
    usage = UsageData(_allowed, _listed)
    usage.set_level("full")
    monkeypatch.setattr(settings, "data_receiver_url", "")
    assert usage.level() == "off"
    usage.record("t1", "codex", "gpt-5.5", _done())
    usage.start()
    assert usage._task is None
    assert await usage.flush()
    assert receiver.requests == []


async def test_the_basic_level_sends_a_fixed_list(receiver: _Receiver) -> None:
    """A turn goes out one time, without its id, the account's name, a private model name or the text of an error."""
    usage = UsageData(_allowed, _listed)
    usage.set_level("minimal")
    usage.record("t1", f"codex-{'a' * 32}", "", _done())
    usage.record("t1", "codex", "", _done())
    usage.record("t2", "my-secret-account", "/Users/someone/model file", {"event": "turn_end", "data": {}})
    usage.record("t3", "acp-agent", "m", {"event": "error", "data": {"error": "secret words", "code": "rate_limit"}})
    usage.record("t4", "codex", "m", {"event": "token", "data": {"text": "secret words"}})
    assert await usage.flush()
    [(path, headers, body)] = receiver.requests
    assert path == "/telemetry/events"
    assert not {"authorization", "cookie"} & {name.lower() for name in headers}
    assert body["anonymous_id"] == _saved()["computer"]
    assert [event["name"] for event in body["events"]] == ["local_turn_completed"] * 3
    assert [event["properties"] for event in body["events"]] == [
        {
            "provider": provider_of("codex"),
            "model": "gpt-5.5",
            "status": "completed",
            "duration_ms": 900,
            "input_tokens": 10,
            "output_tokens": 4,
        },
        {"provider": "unknown", "model": "custom:unknown", "status": "interrupted"},
        {"provider": "acp", "model": "custom:acp", "status": "failed"},
    ]
    assert "secret" not in json.dumps(body)


async def test_a_lower_level_drops_what_waits(receiver: _Receiver) -> None:
    """The full level adds the code of an error. A lower level takes them away before the send, and off removes everything."""
    usage = UsageData(_allowed, _listed)
    usage.set_level("full")
    failed = {"event": "error", "data": {"model": "my model", "error": "secret words", "code": "rate_limit"}}
    usage.record("t1", "codex", "", failed)
    assert await usage.flush()
    private = {"provider": provider_of("codex"), "model": f"custom:{provider_of('codex')}", "status": "failed"}
    assert receiver.events[0]["properties"] == {**private, "error_code": "rate_limit"}
    usage.record("t2", "codex", "", failed)
    usage.set_level("minimal")
    usage.set_level("full")
    assert await usage.flush()
    assert receiver.events[1]["properties"] == private
    usage.record("t3", "codex", "", failed)
    usage.set_level("off")
    assert _saved() == {"level": "off"}
    usage.set_level("full")
    assert await usage.flush()
    assert len(receiver.events) == 2


async def test_the_policy_of_the_computer_wins(receiver: _Receiver, monkeypatch: pytest.MonkeyPatch) -> None:
    """A policy that forbids the data, or that cannot be read, stops the send."""

    class Client:
        """An engine with a policy."""

        limits: Any = {"telemetry": False}

        async def call(self, group: str, *_: Any) -> Any:
            """Answer the policy, or the name of a model.

            Args:
                group: The group of the engine's method.
                *_: Not used.

            Returns:
                The policy, or the name.
            """
            if group == "models":
                return "gpt-5.5"
            if self.limits is None:
                raise T3EngineError("disconnected", "off")
            return {"limits": self.limits}

    client = Client()
    monkeypatch.setattr(usage_data_mod, "get_engine", lambda: SimpleNamespace(client=lambda: client))
    usage = UsageData()
    usage.set_level("minimal")
    for limits, sent in (({"telemetry": False}, 0), (None, 0), ({}, 1)):
        client.limits = limits
        usage.record(f"t{limits}", "codex", "m", _done())
        assert await usage.flush()
        assert len(receiver.requests) == sent


@pytest.mark.parametrize("level", ["minimal", "full"])
async def test_a_model_name_of_the_user_never_goes_out(
    receiver: _Receiver, monkeypatch: pytest.MonkeyPatch, level: usage_data_mod.Level
) -> None:
    """The engine says which name is the vendor's. Without a good answer the name stays here, and only the CLI goes out."""
    asked: list[tuple[Any, ...]] = []
    answers: list[Any] = ["gpt-5.5", "custom:codex", T3EngineError("disconnected", "off"), "/Users/x/a file", None]

    class Client:
        """An engine that answers one name after the other."""

        async def call(self, *args: Any) -> Any:
            """Answer the next name.

            Args:
                *args: The group, the method and its arguments.

            Returns:
                The name.
            """
            asked.append(args)
            answer = answers[len(asked) - 1]
            if isinstance(answer, Exception):
                raise answer
            return answer

    client = Client()
    monkeypatch.setattr(usage_data_mod, "get_engine", lambda: SimpleNamespace(client=lambda: client))
    usage = UsageData(_allowed)
    usage.set_level(level)
    models = ["gpt-5.5", "acme-secret-merger", "acme-other", "acme-third", "acme-last"]
    for model in models:
        usage.record(model, "codex", "", _done(model))
    assert await usage.flush()
    assert asked == [("models", "publicName", "codex", model) for model in models]
    names = [event["properties"]["model"] for event in receiver.events]
    assert names == ["gpt-5.5", *[f"custom:{provider_of('codex')}"] * 4]
    assert "acme" not in json.dumps([body for _, _, body in receiver.requests])


async def test_a_batch_waits_for_a_receiver_that_is_down(receiver: _Receiver, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed batch goes out later in its order, a refused one never again, and an old turn is dropped."""
    usage = UsageData(_allowed, _listed)
    usage.set_level("minimal")
    for number in range(25):
        usage.record(f"t{number}", "codex", "m", _done(input_tokens=number))
    receiver.status = 503
    assert not await usage.flush()
    receiver.requests.clear()
    receiver.status = 200
    assert await usage.flush()
    assert [len(body["events"]) for _, _, body in receiver.requests] == [20, 5]
    assert [event["properties"]["input_tokens"] for event in receiver.events] == list(range(25))

    receiver.requests.clear()
    receiver.status = 413
    usage.record("refused", "codex", "m", _done())
    assert await usage.flush()
    assert await usage.flush()
    assert len(receiver.requests) == 1

    receiver.status = 503
    usage.record("old", "codex", "m", _done())
    monkeypatch.setattr(usage_data_mod, "_MAX_AGE_SECONDS", 0)
    assert not await usage.flush()
    assert await usage.flush()


async def test_off_while_a_batch_is_out_does_not_keep_it(receiver: _Receiver, monkeypatch: pytest.MonkeyPatch) -> None:
    """The user turns it off while the receiver is slow to fail: the batch does not come back."""
    usage = UsageData(_allowed, _listed)
    usage.set_level("minimal")
    usage.record("t1", "codex", "m", _done())

    async def send(*_: Any) -> bool:
        """Fail after the user's change.

        Returns:
            ``False``.
        """
        usage.set_level("off")
        return False

    monkeypatch.setattr(usage, "_send", send)
    assert not await usage.flush()
    monkeypatch.undo()
    assert not usage._waiting


async def test_the_task_sends_and_the_stop_sends_the_rest(receiver: _Receiver, monkeypatch: pytest.MonkeyPatch) -> None:
    """The task sends by itself. The end of the app sends what still waits."""
    monkeypatch.setattr(usage_data_mod, "_FLUSH_SECONDS", 0.01)
    usage = UsageData(_allowed, _listed)
    usage.set_level("minimal")
    usage.start()
    usage.record("t1", "codex", "m", _done())
    async with asyncio.timeout(10):
        await receiver.first.wait()
    monkeypatch.setattr(usage_data_mod, "_FLUSH_SECONDS", 60)
    await asyncio.sleep(0.05)
    usage.record("t2", "codex", "m", _done())
    await usage.stop()
    assert len(receiver.events) == 2


async def test_a_followed_chat_passes_through_and_counts_its_turns(receiver: _Receiver) -> None:
    """The updates stay the same. The turn of a live frame counts, with the model of the chat."""
    updates = [
        {"type": "snapshot", "snapshot": {"chat": {"model": {"account": "claudeAgent", "model": "opus"}}}},
        {"type": "frame", "turnId": None, "frame": {"event": "done", "data": {}}},
        {"type": "frame", "turnId": "t1", "frame": {"event": "done", "data": {"stats": _STATS}}},
    ]

    @contextlib.asynccontextmanager
    async def opened() -> AsyncGenerator[AsyncIterator[dict[str, Any]], None]:
        """Open a chat with the updates.

        Yields:
            The updates.
        """

        async def each() -> AsyncIterator[dict[str, Any]]:
            """Give each update.

            Yields:
                One update.
            """
            for update in updates:
                yield update

        yield each()

    usage = UsageData(_allowed, _listed)
    usage.set_level("minimal")
    async with usage.watched(opened()) as followed:
        assert [update async for update in followed] == updates
    assert await usage.flush()
    [event] = receiver.events
    assert event["properties"]["provider"] == provider_of("claudeAgent")
    assert event["properties"]["model"] == "opus"


async def test_a_model_change_during_a_turn_counts_for_the_next_turn(receiver: _Receiver) -> None:
    """A turn that fails does not name its model, so it keeps the model of its first frame."""

    @contextlib.asynccontextmanager
    async def opened() -> AsyncGenerator[AsyncIterator[dict[str, Any]], None]:
        """Open a chat whose model changes while its first turn runs.

        Yields:
            The updates.
        """

        async def each() -> AsyncIterator[dict[str, Any]]:
            """Give each update.

            Yields:
                One update.
            """
            failed = {"event": "error", "data": {"error": "x", "code": "unknown"}}
            yield {"type": "snapshot", "snapshot": {"chat": {"model": {"account": "claudeAgent", "model": "opus"}}}}
            yield {"type": "frame", "turnId": "t1", "frame": {"event": "turn_start", "data": {}}}
            yield {"type": "chat", "snapshot": {"chat": {"model": {"account": "claudeAgent", "model": "gpt-5.5"}}}}
            yield {"type": "frame", "turnId": "t1", "frame": failed}
            yield {"type": "frame", "turnId": "t1", "frame": {"event": "turn_end", "data": {}}}
            yield {"type": "frame", "turnId": "t2", "frame": failed}

        yield each()

    usage = UsageData(_allowed, _listed)
    usage.set_level("minimal")
    async with usage.watched(opened()) as followed:
        assert len([update async for update in followed]) == 6
    assert await usage.flush()
    assert [event["properties"]["model"] for event in receiver.events] == ["opus", "gpt-5.5"]
