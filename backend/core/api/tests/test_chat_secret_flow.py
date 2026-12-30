"""Tests of ``request_secret`` in a CLI chat on this Mac, from the card to the tool that uses the value.

Each test runs the real approval wrapper, the real answer route and the real
chat persistence, on fakes for the Keychain and the MCP server list's folder.
The value must be only where it belongs: in the owner-only file or the Keychain.
"""

from __future__ import annotations

import asyncio
import json
import logging
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import dspy
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ...config import settings
from ...local import keychain, local_mcp
from ...local.chat_secrets import ChatSecretError, ChatSecrets
from ...local.tests.test_keychain import FakeSecurity
from ...service_gateway.agents import chat_stop
from ...service_gateway.agents.generalist import ApprovalRegistry, _TurnAuthoringFlag, _wrap_tool_with_approval
from ...service_gateway.agents.local_chat_tools import add_mcp_server_tool
from ...service_gateway.agents.local_secret_request import ChatSecretScope, local_secret_request_tool
from ..auth import AuthenticatedUser, get_authenticated_user
from ..routers import local_chat_secrets
from .test_connectors_router import _MemStore
from .test_secret_request_flow import _CONV_ID, _USER, _persist, _stored_rows

_VALUE = "test-SENTINEL-5b20d1"
_ASK = {"label": "Linear key", "reason": "To read your issues"}


class _Chat:
    """One CLI chat with its store, its answer route and its server list."""

    def __init__(self, folder: Path) -> None:
        """Build the chat on a temp folder.

        Args:
            folder: The folder of the app's state.
        """
        self.store = ChatSecrets(folder / "chat-secrets")
        self.scope = ChatSecretScope(self.store, _USER.username, _CONV_ID)
        self.security = FakeSecurity()
        self.manager = local_mcp.LocalMcpManager(
            folder, secrets=keychain.SecretStore(folder, runner=self.security), environ={}
        )
        self.events: list[dict[str, Any]] = []
        self.user = _USER
        app = FastAPI()
        app.include_router(local_chat_secrets.create_local_chat_secrets_router())
        app.dependency_overrides[get_authenticated_user] = lambda: self.user
        self.client = TestClient(app)

    def answer(self, call_id: str, values: dict[str, str] | None = None) -> Any:
        """Send what the user typed, as the card does.

        Args:
            call_id: The card's call.
            values: The values by field.

        Returns:
            The response.
        """
        body = {"call_id": call_id, "values": values or {"value": _VALUE}}
        return self.client.post("/local/chat-secrets/answer", json=body)

    async def run(
        self, tool: dspy.Tool, answer: Callable[[str], bool | None] = lambda _id: None, **arguments: Any
    ) -> Any:
        """Call a tool as the agent does, and answer its card.

        Args:
            tool: The tool.
            answer: Gets the card's call id, and returns the user's answer, or ``None`` for no answer.
            **arguments: The call's arguments.

        Returns:
            What the agent reads.
        """
        registry, flag = ApprovalRegistry(), _TurnAuthoringFlag()
        flag.chat_secrets = self.scope
        seen = len(self.events)
        wrapped = _wrap_tool_with_approval(
            tool,
            trust_mode="full_access",
            registry=registry,
            emit=self.events.append,
            outer_loop=asyncio.get_running_loop(),
            authoring_flag=flag,
        )
        call = asyncio.create_task(cast(Any, wrapped.func)._async_body(**arguments))
        for _ in range(200):
            await asyncio.sleep(0)
            card = next((e for e in self.events[seen:] if e["event"] == "pending_approval"), None)
            if card is not None:
                reply = answer(card["data"]["id"])
                if reply is not None:
                    registry.resolve(card["data"]["id"], reply)
                break
            if call.done():
                break
        return await call

    async def ask(self, answer: Callable[[str], bool | None] | None = None, **arguments: Any) -> Any:
        """Call ``request_secret``; the user types the value unless ``answer`` does something else.

        Args:
            answer: What the user does.
            **arguments: More arguments of the call.

        Returns:
            What the agent reads.
        """
        saves = answer or (lambda call_id: self.answer(call_id).status_code == 204)
        return await self.run(local_secret_request_tool(), saves, **_ASK, **arguments)

    async def add(self, **arguments: Any) -> Any:
        """Call ``add_mcp_server`` and approve its card when it has one.

        Args:
            **arguments: The call's arguments.

        Returns:
            What the agent reads.
        """
        return await self.run(add_mcp_server_tool(self.scope), lambda _id: True, **arguments)


@pytest.fixture
def chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Chat:
    """Return a chat of the Mac app.

    Args:
        tmp_path: The app's state folder.
        monkeypatch: Points the app at the chat's fakes.

    Returns:
        The chat.
    """
    made = _Chat(tmp_path)
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(local_chat_secrets, "get_chat_secrets", lambda: made.store)
    monkeypatch.setattr(local_mcp, "get_manager", lambda: made.manager)
    return made


def _content(path: str) -> str:
    """Read a file and check that only its owner can.

    Args:
        path: The file.

    Returns:
        Its text.
    """
    assert stat.S_IMODE(Path(path).stat().st_mode) == 0o600
    return Path(path).read_text()


def _files_with_value(folder: Path) -> list[Path]:
    """Find the value in clear text on the disk.

    Args:
        folder: Where to look.

    Returns:
        The files that hold it.
    """
    return [path for path in folder.rglob("*") if path.is_file() and _VALUE.encode() in path.read_bytes()]


async def test_a_reference_reaches_a_server_and_the_value_reaches_nothing_else(
    chat: _Chat, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The header lands in the Keychain; the events, the results, the log and the chat's rows hold no value."""
    caplog.set_level(logging.DEBUG)
    result = await chat.ask()
    assert result["status"] == "saved"
    header = {"secretRef": result["secretRef"], "prefix": "Bearer "}
    added = await chat.add(name="linear", url="https://mcp.example.com/mcp", headers={"Authorization": header})
    assert added["added"] == "linear", added

    config = chat.manager.store.read()[0]
    assert config.enabled
    assert config.secret_names == ["Authorization"]
    assert not config.headers
    assert f"Bearer {_VALUE}" in "".join(chat.security.items.values())
    rows = _MemStore()
    await _persist(rows, chat.events, monkeypatch)
    for text in (json.dumps([result, added]), json.dumps(chat.events), _stored_rows(rows), caplog.text):
        assert _VALUE not in text
    assert _VALUE not in json.dumps(chat.manager.list_servers(), default=str)
    assert _files_with_value(tmp_path) == []

    again = await chat.add(name="second", url="https://mcp.example.com/mcp", headers={"Authorization": header})
    assert again == {"error": "The server was not added: ref_unavailable."}
    assert [server.name for server in chat.manager.store.read()] == ["linear"]


async def test_a_reference_works_for_variables_and_for_an_oauth_client(chat: _Chat) -> None:
    """Plain values go to the Keychain too, and the client secret goes with the client."""
    ref = (await chat.ask())["secretRef"]
    env = {"API_KEY": {"secretRef": ref}, "REGION": "eu"}
    assert "added" in await chat.add(name="files", command="npx", args=["-y", "x"], env=env)
    assert _VALUE in "".join(chat.security.items.values())
    ref = (await chat.ask())["secretRef"]
    chat.security.items.clear()
    client = {"clientId": "app-1", "clientSecret": {"secretRef": ref}}
    assert "added" in await chat.add(name="web", url="https://mcp.example.com/mcp", oauth=client)
    assert _VALUE in "".join(chat.security.items.values())
    assert _VALUE not in json.dumps(chat.events)


async def test_another_chat_cannot_use_the_reference(chat: _Chat) -> None:
    """The server of the other chat is not added, and the reference still works in its own chat."""
    ref = (await chat.ask())["secretRef"]
    own = chat.scope
    chat.scope = ChatSecretScope(chat.store, _USER.username, "conv-other")
    env = {"API_KEY": {"secretRef": ref}}
    assert "ref_unavailable" in (await chat.add(name="files", command="npx", env=env))["error"]
    assert chat.manager.store.read() == []
    chat.scope = own
    assert "added" in await chat.add(name="files", command="npx", env=env)


@pytest.mark.parametrize(
    "arguments",
    [
        {"url": "https://mcp.example.com", "env": {"KEY": "REF"}},
        {"command": "npx", "headers": {"X-Key": "REF"}},
        {"command": "npx", "oauth": {"clientId": "a", "clientSecret": "REF"}},
        {"command": "npx", "env": {"bad name": "REF"}},
        {"command": "npx", "env": {"KEY": {"secretRef": "REF", "extra": 1}}},
        {"url": "https://mcp.example.com", "oauth": {"clientSecret": "REF"}},
        {"url": "ftp://mcp.example.com", "headers": {"X-Key": "REF"}},
    ],
)
async def test_a_wrong_call_does_not_use_up_the_reference(chat: _Chat, arguments: dict[str, Any]) -> None:
    """Skynet checks the whole call before it opens the reference."""
    ref = (await chat.ask())["secretRef"]
    filled = json.loads(json.dumps(arguments).replace('"REF"', json.dumps({"secretRef": ref}), 1))
    result = await chat.add(name="srv", **filled)
    assert "error" in result, result
    assert chat.manager.store.read() == []
    assert chat.store.consume(_USER.username, _CONV_ID, [ref]) == [_VALUE]


async def test_a_failed_keychain_leaves_no_server(chat: _Chat, tmp_path: Path) -> None:
    """The value never falls back to a file."""
    ref = (await chat.ask())["secretRef"]
    chat.security.broken = True
    result = await chat.add(name="files", command="npx", env={"KEY": {"secretRef": ref}})
    assert "error" in result
    assert _VALUE not in json.dumps(result)
    assert chat.manager.store.read() == []
    assert _files_with_value(tmp_path) == []


async def test_a_file_reaches_the_agent_as_a_path(
    chat: _Chat, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Only the 0600 file holds the value, and the delete of the chat deletes it."""
    caplog.set_level(logging.DEBUG)
    result = await chat.ask(delivery="file")
    assert _content(result["file"]) == _VALUE
    assert _files_with_value(tmp_path) == [Path(result["file"])]
    rows = _MemStore()
    await _persist(rows, chat.events, monkeypatch)
    for text in (json.dumps(result), json.dumps(chat.events), _stored_rows(rows), caplog.text):
        assert _VALUE not in text
    monkeypatch.setattr(chat_stop, "get_chat_secrets", lambda: chat.store)
    chat_stop.stop_deleted_chat(_CONV_ID)
    assert _files_with_value(tmp_path) == []


async def test_one_card_takes_several_values(chat: _Chat) -> None:
    """Each field gets its own file."""
    fields = [{"name": "user", "label": "User", "secret": False}, {"name": "password", "label": "Password"}]
    values = {"user": "ann", "password": _VALUE}
    result = await chat.ask(
        lambda call_id: chat.answer(call_id, values).status_code == 204, delivery="file", fields=fields
    )
    assert {name: _content(path) for name, path in result["files"].items()} == values


async def test_every_other_end_of_a_card_keeps_nothing(chat: _Chat, tmp_path: Path) -> None:
    """Declined, timed out, and an approval without a value."""

    def types_but_never_confirms(call_id: str) -> None:
        """Give the value and no answer.

        Args:
            call_id: The card's call.
        """
        assert chat.answer(call_id).status_code == 204

    assert (await chat.ask(lambda _id: False))["status"] == "declined"
    assert (await chat.ask(lambda _id: True))["status"] == "declined"
    assert (await chat.ask(types_but_never_confirms, delivery="file", timeoutMs=1000))["status"] == "timed_out"
    assert (chat.store._cards, chat.store._stored, _files_with_value(tmp_path)) == ({}, {}, [])


async def test_a_stopped_turn_ends_the_card(chat: _Chat) -> None:
    """The value goes away, and a retry with the same id learns that the card was cancelled."""
    answered = asyncio.Event()

    def types_only(call_id: str) -> None:
        """Give the value and no answer.

        Args:
            call_id: The card's call.
        """
        assert chat.answer(call_id).status_code == 204
        answered.set()

    call = asyncio.create_task(chat.ask(types_only, clientRequestId="r"))
    async with asyncio.timeout(5):
        await answered.wait()
    # ``run`` waits for the tool's own task, so its cancel reaches the tool as the stop of a turn does.
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert (chat.store._cards, chat.store._stored) == ({}, {})
    assert (await chat.ask(clientRequestId="r"))["status"] == "cancelled"


async def test_a_retry_shows_no_second_card(chat: _Chat) -> None:
    """The same ``clientRequestId`` gives the first result."""
    first = await chat.ask(clientRequestId="r")
    assert await chat.ask(clientRequestId="r") == first
    assert [event["event"] for event in chat.events].count("pending_approval") == 1


async def test_a_value_in_the_call_reaches_no_event(chat: _Chat) -> None:
    """An argument that the tool does not have is dropped before the chat records the call."""
    await chat.ask(value=_VALUE)
    assert _VALUE not in json.dumps(chat.events)


@pytest.mark.parametrize(
    "arguments",
    [{"timeoutMs": 999}, {"delivery": "env"}, {"url": "file:///etc/passwd"}, {"fields": [{"name": "a", "label": "A"}]}],
)
async def test_a_bad_call_shows_no_card(chat: _Chat, arguments: dict[str, Any]) -> None:
    """The agent learns what to fix."""
    assert str(await chat.ask(**arguments)).startswith("Not shown:")
    assert not any(event["event"] == "pending_approval" for event in chat.events)


def test_the_answer_route_refuses_and_names_no_value(chat: _Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another user, an unknown card, wrong fields and a hosted server get nothing."""
    chat.store.open(_USER.username, _CONV_ID, "c", delivery="secretRef")
    chat.user = AuthenticatedUser(username="bob@example.com", role="user", groups=())
    refused = [chat.answer("c")]
    chat.user = _USER
    refused += [chat.answer("unknown"), chat.answer("c", {"other": _VALUE})]
    assert [response.status_code for response in refused] == [404, 404, 422]
    assert chat.answer("c").status_code == 204
    refused.append(chat.answer("c"))
    assert refused[-1].status_code == 409
    monkeypatch.setattr(settings, "local_mode", False)
    refused.append(chat.answer("c"))
    assert refused[-1].status_code == 404
    assert all(_VALUE not in response.text for response in refused)


def test_an_error_of_the_store_holds_only_its_reason() -> None:
    """No caller can log more than the reason code."""
    assert str(ChatSecretError("ref_expired")) == "ref_expired"
