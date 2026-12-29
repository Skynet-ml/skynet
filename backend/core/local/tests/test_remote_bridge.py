"""Tests for the bridge to the paired phones, with a relay in memory, a scripted phone and a fake CLI (SKY-1706).

No test starts a real CLI, calls a model or reaches the internet. All keys are test keys.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import json
import logging
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, delete, select
from sqlalchemy import event as db_event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...api.auth import AuthenticatedUser, get_authenticated_user
from ...api.routers import agent_history, turn_events
from ...api.routers import generalist_agent as agent_mod
from ...api.routers.agent_history import create_agent_history_router
from ...api.routers.chat_turns import chat_turns
from ...api.routers.local_remote_control import create_local_remote_control_router
from ...api.tests import test_chat_stream_contract
from ...api.tests import test_remote_control_registry as registry_tests
from ...api.tests import test_remote_control_relay as relay_tests
from ...config import settings
from ...connectors.vault import ConnectorVault
from ...constants import WAKE_MARK
from ...notifications import dispatch
from ...notifications.preferences import configure_notification_preferences
from ...remote_control import registry as server_registry
from ...remote_control.pairing import RemoteControlError, computer_id_for, public_key_bytes, read_base64, to_base64
from ...remote_control.protocol import (
    COMMAND_KEY,
    COMMANDS,
    DEVICE_KEY,
    EVENTS,
    GROUPS,
    MAX_PARTS,
    MAX_PLAINTEXT_BYTES,
    MAX_REPLAY_BYTES,
    MAX_REPLAY_EVENTS,
    MAX_WIRE_BYTES,
    Code,
    Result,
    _check,
    approval_hash,
)
from ...remote_control.relay import MemoryStore
from ...service_gateway.agents import cli_turn, generalist
from ...service_gateway.agents.chat_stop import TurnEnd, turn_runs
from ...service_gateway.tests.test_cli_turn import _FakeFactory, _FakeProvider, _program
from ...storage.models import (
    AgentApprovalModel,
    AgentConversationModel,
    AgentMessageModel,
    Base,
    ChatMediaModel,
    RemoteControlChatModel,
    RemoteControlCommandModel,
    RemoteControlFolderModel,
    RemoteControlLimitsModel,
    RemoteControlPhoneModel,
    RemoteControlQueueModel,
)
from .. import hosted_link
from ..chat_providers import registry
from ..chat_providers.base import (
    ApprovalDecision,
    ApprovalRequested,
    BackgroundEnded,
    InputOption,
    InputQuestion,
    SessionConfig,
    TextDelta,
    ToolFinished,
    ToolStarted,
    TurnCompleted,
    UserInputRequested,
)
from ..remote import bridge as bridge_module
from ..remote import command_log, computer_key, dialog_proof, policy, relay_client, requests, topics
from ..remote import feed as feed_module
from ..remote import relay as relay_module
from ..remote import restart as restart_module
from ..remote import turns as turns_module
from ..remote.approve import approve
from ..remote.bridge import Bridge
from ..remote.feed import Feed
from ..remote.handlers import chats, notify, route
from ..remote.handlers.base import FixedText, GroupHandler
from ..remote.handlers.notify import PushSignals
from ..remote.relay import (
    MAX_ALL_UNSENT_BYTES,
    MAX_UNSENT_BYTES,
    PairingText,
    PhonePresence,
    PhoneText,
    RelayConnection,
    SessionWanted,
)
from ..remote.turns import LiveTurn, LiveTurns, RemoteTurn, TurnSettings, live_turns
from .fake_phone import FakePhone, FakeRelay, base

USER = "local@skynet.local"
TEST_SECRET = "ab" * 32
MARKER = "marker-text-that-no-log-may-have"
UNBUILT = tuple(group for group in GROUPS if group != "chats")
LINK = "link-of-the-phone"
CHAT, OUTSIDE, TAKEN = "chat-in", "chat-outside", "chat-taken"
MODEL = "fake/m1"
_REAL_MODULES = bridge_module._MODULES


async def until(done: Callable[[], Any], seconds: float = 10) -> Any:
    """Wait until a value is true.

    Args:
        done: Gives the value.
        seconds: The longest wait.

    Returns:
        The value.
    """
    async with asyncio.timeout(seconds):
        while not (found := done()):  # noqa: ASYNC110 - the value belongs to code that has no event for a test
            await asyncio.sleep(0.01)
    return found


def replace_part(target: Any, name: str, value: Any) -> None:
    """Replace a method of one object of this test, as a later handler overrides it.

    Args:
        target: The object.
        name: The name of the method.
        value: The new function.
    """
    setattr(target, name, value)


async def on_thread(call: Callable[..., Any], *arguments: Any, **named: Any) -> Any:
    """Run a function in a worker thread, as a route does.

    Args:
        call: The function.
        *arguments: Its arguments.
        **named: Its named arguments.

    Returns:
        Its result.
    """
    return await asyncio.to_thread(call, *arguments, **named)


def stub_module(name: str) -> Any:
    """Make a handler file that is not built, so that no test depends on which files a later issue filled.

    Args:
        name: The group.

    Returns:
        The module.
    """
    return SimpleNamespace(Handler=type("Handler", (GroupHandler,), {"group": name}))


class DeskFollower:
    """The desktop window, which reads the stream of its message and can close."""

    def __init__(self, app: FastAPI, body: dict[str, Any]) -> None:
        """Send a message.

        Args:
            app: The app.
            body: The request.
        """
        self.closed = asyncio.Event()
        self.status = 0
        self.text = ""
        self._sent = False
        self._body = json.dumps(body).encode()
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "path": "/optimizations/generalist-agent",
            "raw_path": b"/optimizations/generalist-agent",
            "query_string": b"",
            "root_path": "",
            "scheme": "http",
            "headers": [(b"content-type", b"application/json")],
            "client": ("127.0.0.1", 1),
            "server": ("127.0.0.1", 8110),
        }
        self.task = asyncio.create_task(app(scope, self._receive, self._take))

    async def _receive(self) -> dict[str, Any]:
        """Give the body, then the disconnect."""
        if not self._sent:
            self._sent = True
            return {"type": "http.request", "body": self._body, "more_body": False}
        await self.closed.wait()
        return {"type": "http.disconnect"}

    async def _take(self, message: Any) -> None:
        """Keep what the server sends."""
        if message["type"] == "http.response.start":
            self.status = message["status"]
        else:
            self.text += message.get("body", b"").decode()

    async def close(self) -> None:
        """Close the window."""
        self.closed.set()
        await asyncio.wait({self.task}, timeout=10)


@dataclass
class World:
    """One computer with its chats, its bridge and its relay."""

    engine: Engine
    store: Any
    relay: FakeRelay
    bridge: Bridge
    app: FastAPI
    project: Path
    # What the fake CLI does. A test replaces it.
    script: Any = None
    factory: Any = None
    prompts: list[str] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)

    def limits(self, **values: Any) -> None:
        """Write the limits past the dialog.

        Args:
            **values: The columns.
        """
        with Session(self.engine) as session, session.begin():
            row = session.get(RemoteControlLimitsModel, USER) or RemoteControlLimitsModel(username=USER)
            for name, value in values.items():
                setattr(row, name, value)
            session.add(row)

    async def change(self, **values: Any) -> None:
        """Change the limits as a route does.

        Args:
            **values: The columns.
        """
        await on_thread(self.limits, **values)
        await on_thread(self.bridge.limits_changed)

    def pair(self, phone: FakePhone) -> None:
        """Store a phone past the pairing.

        Args:
            phone: The phone.
        """
        with Session(self.engine) as session, session.begin():
            session.add(
                RemoteControlPhoneModel(
                    username=USER,
                    phone_id=phone.id,
                    name=phone.name,
                    device_public_key=phone.paired.device_key,
                    command_public_key=phone.paired.command_key,
                    paired_at=datetime.now(UTC),
                )
            )

    async def phone(self, phone: FakePhone | None = None) -> FakePhone:
        """Pair a phone and open its session.

        Args:
            phone: The phone; one with the first test keys by default.

        Returns:
            The phone.
        """
        phone = phone or FakePhone(self.relay)
        self.pair(phone)
        await on_thread(self.bridge.limits_changed)
        await until(lambda: self.bridge.connection == "online")
        return await phone.connect()

    async def restart(self) -> None:
        """Start a new bridge, as the next start of the app does."""
        old = self.bridge
        self.bridge = Bridge(self.engine, self.store, self.relay, first_delay=0.01)
        self.bridge.attach_agent(old._agent_routes())
        await self.bridge.start()

    def desk(
        self, chat: str = CHAT, mode: str = "supervised", text: str = "from the desk", **more: Any
    ) -> DeskFollower:
        """Send a message from the desktop window.

        Args:
            chat: The chat.
            mode: The permission mode.
            text: The message.
            **more: Other fields.

        Returns:
            The window.
        """
        body = {"user_message": text, "conversation_id": chat, "trust_mode": mode, "model": MODEL, "steer_key": "desk"}
        return DeskFollower(self.app, {**body, **more})

    async def turn(self, chat: str = CHAT) -> Any:
        """Wait for a running turn.

        Args:
            chat: The chat.

        Returns:
            The turn.
        """
        return (await until(lambda: live_turns.running(chat)))[0]

    def rows(self, model: Any) -> list[Any]:
        """Read all rows of a table.

        Args:
            model: The table.

        Returns:
            The rows.
        """
        with Session(self.engine, expire_on_commit=False) as session:
            return list(session.scalars(select(model)))

    def messages(self, chat: str = CHAT) -> list[AgentMessageModel]:
        """Read the messages of a chat.

        Args:
            chat: The chat.

        Returns:
            The messages in order.
        """
        found = [row for row in self.rows(AgentMessageModel) if row.conversation_id == chat]
        return sorted(found, key=lambda row: row.id)


async def finish_turn(_config: SessionConfig, _provider: _FakeProvider) -> AsyncIterator[Any]:
    """Answer at once."""
    yield TextDelta("ok")
    yield TurnCompleted(resume_id="s", stop_reason="end_turn")


async def working(world: World) -> Any:
    """Wait for a turn whose CLI works. A stop before that can come too early for the turn.

    Args:
        world: The app and its phones.

    Returns:
        The turn.
    """
    turn = await world.turn()
    await until(lambda: any("working" in text for text in list(turn.texts)))
    return turn


def holding(release: asyncio.Event) -> Any:
    """Build a CLI turn that waits for the test.

    Args:
        release: Lets the turn end.

    Returns:
        The script.
    """

    async def script(_config: SessionConfig, _provider: _FakeProvider) -> AsyncIterator[Any]:
        """Work until the test releases the turn."""
        yield TextDelta("working")
        await release.wait()
        yield TurnCompleted(resume_id="s", stop_reason="end_turn")

    return script


async def asks(_config: SessionConfig, provider: _FakeProvider) -> AsyncIterator[Any]:
    """Ask for one command, and end with the answer."""
    yield ApprovalRequested(
        "r1", "command", "Remove the build", "rm -rf build", {"command": "rm -rf build"}, "clean", session_narrow=True
    )
    await provider.answered.wait()
    yield TextDelta(f"answer: {provider.answers['r1'].value}")
    yield TurnCompleted(resume_id="s", stop_reason="end_turn")


@pytest.fixture
async def world(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[World]:
    """Build a computer with phone control on, one approved folder and three chats.

    Args:
        request: Its ``param`` makes the direct port. Without it, the group ``route`` is not built.
        tmp_path: The folder of the test.
        monkeypatch: Pytest monkeypatch.

    Yields:
        The computer.
    """
    project, other = tmp_path / "project", tmp_path / "other"
    project.mkdir()
    other.mkdir()
    file = tmp_path / "stack-secrets.json"
    file.write_text(json.dumps({dialog_proof.SECRET_KEY: TEST_SECRET}), encoding="utf-8")
    monkeypatch.setenv("APP_SECRETS_FILE", str(file))
    for name, value in {
        "local_mode": True,
        "local_user_email": USER,
        "local_state_dir": str(tmp_path / "state"),
        "byok_vault_key": SecretStr(Fernet.generate_key().decode()),
        "backend_auth_secret": SecretStr("test-secret-of-32-characters-long!"),
    }.items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(agent_mod, "queue_conversation_embed", lambda *_a, **_k: None)
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}", connect_args={"timeout": 30})
    Base.metadata.create_all(engine)
    with Session(engine) as session, session.begin():
        for chat, folder in ((CHAT, project), (OUTSIDE, other), (TAKEN, project)):
            session.add(
                AgentConversationModel(
                    id=chat, username=USER, title=f"{chat} title", repo_provider="local", repo_path=str(folder)
                )
            )
        session.add(RemoteControlChatModel(conversation_id=TAKEN, username=USER, allowed=False))
        session.add(RemoteControlFolderModel(username=USER, path=str(project.resolve()), kind="folder"))
        session.add(RemoteControlLimitsModel(username=USER, enabled=True))
    ConnectorVault(engine).save(
        USER,
        hosted_link.PROVIDER,
        access_token="skyl_at_test",
        auth_method="desktop_link",
        account_label=base.ACCOUNT,
        scopes=f"{hosted_link.SCOPES} remote",
    )
    key = base.COMPUTER_KEY.private_bytes(Encoding.DER, PrivateFormat.PKCS8, NoEncryption())
    computer_key._store(engine, USER, computer_key._SIGNING, key)
    dialog_proof.drop_all(USER)
    make_listener = getattr(request, "param", None)
    built = {"route": route} if make_listener is not None else {}
    modules = (chats, *(built.get(name) or stub_module(name) for name in UNBUILT))
    monkeypatch.setattr(bridge_module, "_MODULES", modules)
    store, relay = SimpleNamespace(engine=engine), FakeRelay()
    bridge = Bridge(engine, store, relay, first_delay=0.01, make_listener=make_listener)
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router(job_store=store, phone_bridge=bridge))
    app.include_router(create_agent_history_router(job_store=store))
    app.include_router(create_local_remote_control_router(job_store=store, bridge=bridge))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(USER, "user", ())
    made = World(engine, store, relay, bridge, app, project)
    made.script = finish_turn

    async def run_agent(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Run the real CLI turn code on the fake CLI, with the real registries of approvals and questions."""
        made.calls.append(kwargs)
        made.factory = _FakeFactory(made.script)
        monkeypatch.setitem(registry.PROVIDERS, "fake", made.factory)
        events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        owner = kwargs["approval_owner"]
        turn = asyncio.create_task(
            cli_turn.run_host_cli_turn(
                _program(),
                model=MODEL,
                cwd=project,
                mode=kwargs["trust_mode"],
                system_prompt="",
                history=[],
                fields={"wizard_state": "{}", "user_message": kwargs["user_message"]},
                state_file=tmp_path / "cli-session.json",
                emit=events.put_nowait,
                approve=partial(
                    generalist._ask_native_approval, generalist.get_approval_registry(), events.put_nowait, owner
                ),
                ask_input=partial(
                    generalist._ask_user_input, generalist.get_user_input_registry(), events.put_nowait, owner
                ),
            )
        )
        if kwargs.get("turn_context") is not None:
            kwargs["turn_context"].task = turn
        try:
            while not turn.done() or not events.empty():
                getter = asyncio.create_task(events.get())
                await asyncio.wait({getter, turn}, return_when=asyncio.FIRST_COMPLETED)
                if getter.done():
                    yield getter.result()
                else:
                    getter.cancel()
            yield {"event": "done", "data": {"assistant_message": turn.result(), "model": MODEL}}
        finally:
            if kwargs.get("turn_context") is not None:
                kwargs["turn_context"].stop()
            else:
                turn.cancel()
            await asyncio.wait({turn})

    async def no_subagents(*_args: Any, **_kwargs: Any) -> None:
        """List no models, because the list reads the catalogs on the internet."""

    monkeypatch.setattr(agent_mod, "_turn_subagent_catalog", no_subagents)
    monkeypatch.setattr(registry, "PROVIDERS", {"fake": _FakeFactory(finish_turn)})
    monkeypatch.setattr(agent_mod, "run_generalist_agent", run_agent)
    # A chat with no message has no model of its own, and the default one is a real model.
    replace_part(
        bridge.handlers["controls"],
        "settings",
        lambda chat: None if bridge._topics.stored_settings(chat).model else TurnSettings(model=MODEL),
    )
    await bridge.start()
    yield made

    def is_idle() -> bool:
        """Stop each turn. A message that starts now has no turn yet, and its turn would stay for the next test."""
        for turn in live_turns.all_running():
            turn.stop()
        return not starts and not live_turns.all_running()

    handler = bridge.handlers["chats"]
    assert isinstance(handler, chats.Handler)
    starts = handler._tasks
    await until(is_idle)
    await bridge.stop()
    engine.dispose()


async def desk_answers(app: FastAPI, path: str, body: Any = None, method: str = "POST") -> tuple[int, Any]:
    """Call a route from the desktop window.

    Args:
        app: The app.
        path: The path.
        body: The JSON body.
        method: The verb.

    Returns:
        The status and the JSON answer.
    """
    sent: list[dict[str, Any]] = []
    data = json.dumps(body).encode() if body is not None else b""

    async def receive() -> dict[str, Any]:
        """Give the body."""
        return {"type": "http.request", "body": data, "more_body": False}

    async def send(message: Any) -> None:
        """Keep the answer."""
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "scheme": "http",
        "headers": [(b"content-type", b"application/json")],
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8110),
    }
    await app(scope, receive, send)
    text = b"".join(message.get("body", b"") for message in sent[1:])
    return sent[0]["status"], json.loads(text) if text else None


async def test_off_opens_no_connection_and_keeps_local_mode(world: World) -> None:
    """With phone control off nothing connects, nothing is kept, and a closed window ends the turn as before."""
    await until(lambda: world.bridge.connection == "online")
    await world.change(enabled=False)
    assert world.bridge.connection == "off"
    before = world.relay.connections
    release = asyncio.Event()
    world.script = holding(release)
    window = world.desk()
    await until(lambda: "working" in window.text)
    assert live_turns.all_running() == ()
    assert "turn_id" not in window.text
    await window.close()
    assert window.task.done()
    # The turn ended with its window: the CLI session was closed, and no turn runs.
    await until(lambda: world.factory.sessions[0].closed)
    [user, *_reply] = world.messages()
    assert user.router_metadata is None or "turn_settings" not in user.router_metadata
    await asyncio.sleep(0.1)
    assert world.relay.connections == before


async def test_a_new_computer_stores_nothing(world: World, tmp_path: Path) -> None:
    """An app that never used phone control has no key and no row of limits after a start."""
    engine = create_engine(f"sqlite:///{tmp_path / 'new.db'}")
    Base.metadata.create_all(engine)
    relay = FakeRelay()
    fresh = Bridge(engine, SimpleNamespace(engine=engine), relay, turns=LiveTurns())
    await fresh.start()
    hosted_link.clear_link(engine, USER)
    await fresh.stop()
    with Session(engine) as session:
        assert session.scalars(select(RemoteControlLimitsModel)).all() == []
    assert ConnectorVault(engine).views(USER) == {}
    assert relay.connections == 0
    assert world.bridge.connection != "off"


async def test_a_hidden_chat_is_not_listed_and_gets_no_command(world: World) -> None:
    """A chat that is taken out, or outside the folders, is not in the list, and each command to it is refused."""
    phone = await world.phone()
    listed = await phone.ask("chats.list")
    assert [chat["chat_id"] for chat in listed["body"]["chats"]] == [CHAT]
    folder = listed["body"]["chats"][0]
    assert (folder["folder_name"], folder["folder_id"]) == ("project", phone.ready["limits"]["folders"][0]["folder_id"])
    hashed = {"request_hash": "A" * 43}
    for chat in (OUTSIDE, TAKEN, "no-such-chat"):
        for command, body, ids in (
            ("chats.open", {}, {}),
            ("chats.follow", {"log_id": "x"}, {}),
            ("chats.send", {"client_turn_id": "t", "text": MARKER}, {}),
            ("chats.stop", {}, {"turn": "t"}),
            ("chats.approve", hashed, {"turn": "t", "call": "c"}),
        ):
            answer = await phone.ask(command, body, chat=chat, **ids)
            assert (answer["code"], answer["body"], answer["reason"]) == ("not_allowed", {}, "")
    assert world.calls == []


async def test_the_phone_learns_where_a_chat_works_in_its_approved_folder(world: World, tmp_path: Path) -> None:
    """The path goes from the approved folder to the folder of the chat, after links. It never leaves the folder."""
    project = tmp_path / "project"
    (project / "apps" / "שלום").mkdir(parents=True)
    (project / "a:b").mkdir()
    (tmp_path / "link").symlink_to(project / "apps", target_is_directory=True)
    phone = await world.phone()
    for folder, path in (
        (project, ""),
        (project / "apps" / "שלום", "apps/שלום"),
        (project / "apps" / ".." / "apps", "apps"),
        (tmp_path / "link" / "שלום", "apps/שלום"),
        # The contract has no form for this name, so the phone offers no paths of this chat.
        (project / "a:b", None),
    ):
        with Session(world.engine) as session, session.begin():
            session.get_one(AgentConversationModel, CHAT).repo_path = str(folder)
        for chat in (
            (await phone.ask("chats.list"))["body"]["chats"][0],
            (await phone.ask("chats.open", chat=CHAT))["body"]["chat"],
        ):
            assert chat["folder_id"] == phone.ready["limits"]["folders"][0]["folder_id"]
            assert chat.get("folder_path") == path, folder


async def test_a_wider_turn_of_the_desk_refuses_work(world: World) -> None:
    """While a desk turn runs in a wider mode, the phone cannot send or steer, but it can stop."""
    release = asyncio.Event()
    world.script = holding(release)
    phone = await world.phone()
    window = world.desk(mode="full_access")
    turn = await world.turn()
    # The look at the files comes first, and a stop during it leaves no call.
    await until(lambda: world.calls)
    text = {"text": MARKER}
    send = {"client_turn_id": "t", **text}
    for command, body, ids in (
        ("chats.send", send, {}),
        ("chats.steer", text, {"turn": turn.id}),
        ("chats.compact", {}, {}),
    ):
        assert (await phone.ask(command, body, chat=CHAT, **ids))["code"] == "not_allowed"
    assert (await phone.ask("chats.stop", chat=CHAT, turn=turn.id))["code"] == "ok"
    await until(lambda: not live_turns.running(CHAT))
    # The chat keeps the wide mode, so a new text would run in it too.
    assert (await phone.ask("chats.send", send, chat=CHAT))["code"] == "not_allowed"
    await window.close()
    assert len(world.calls) == 1


async def test_a_turn_from_before_the_turn_on_has_no_known_mode(world: World) -> None:
    """A turn that began while phone control was off refuses each work command."""
    await world.change(enabled=False)
    release = asyncio.Event()
    world.script = holding(release)
    window = world.desk()
    await until(lambda: "working" in window.text)
    await world.change(enabled=True)
    phone = await world.phone()
    answer = await phone.ask("chats.send", {"client_turn_id": "t", "text": "x"}, chat=CHAT)
    assert answer["code"] == "not_allowed"
    await window.close()


async def test_a_limit_that_falls_before_the_turn_wins(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A limit that goes down after the first check stops the text before the first write."""
    phone = await world.phone()
    find = agent_mod.cli_accounts.subagent_picks

    def lower(folder: Path) -> dict[str, str]:
        """Take the chat out between the check and the start."""
        with Session(world.engine) as session, session.begin():
            session.add(RemoteControlChatModel(conversation_id=CHAT, username=USER, allowed=False))
        return find(folder)

    monkeypatch.setattr(agent_mod.cli_accounts, "subagent_picks", lower)
    answer = await phone.ask("chats.send", {"client_turn_id": "t", "text": MARKER}, chat=CHAT)
    assert answer["code"] == "not_allowed"
    assert world.messages() == []
    assert world.calls == []


async def test_a_change_waits_for_the_effect_that_runs(world: World) -> None:
    """A change of a limit does not return while an effect of an older check runs."""
    phone = await world.phone()
    release = asyncio.Event()
    world.script = holding(release)
    world.desk()
    turn = await world.turn()
    context: Any = SimpleNamespace(
        command=SimpleNamespace(
            type="chats.stop", chat_id=CHAT, spec=COMMANDS["chats.stop"], body={}, turn_id=turn.id, call_id=""
        ),
        phone_id=phone.id,
        settings=TurnSettings(),
    )
    with world.bridge._commit(context):
        change = asyncio.create_task(on_thread(world.bridge.limits_changed))
        await asyncio.sleep(0.1)
        assert not change.done()
    await change
    release.set()


async def test_a_limit_change_reaches_the_phone_and_ends_the_view(world: World) -> None:
    """The phone gets the new limits, and a chat that is taken out sends no more events."""
    phone = await world.phone()
    opened = await phone.ask("chats.open", chat=CHAT)
    follow = {"log_id": opened["body"]["log_id"], "after": opened["body"]["last_event_id"]}
    assert (await phone.ask("chats.follow", follow, chat=CHAT))["body"] == {}
    listed = await phone.ask("chats.list")
    await phone.ask("chats.follow_list", {"after": listed["body"]["last_event_id"]})
    assert world.bridge.connected()[0]["conversation_id"] == CHAT
    status, _ = await desk_answers(world.app, f"/local/remote-control/chats/{CHAT}", {"on": False}, "PUT")
    assert status == 200
    assert (await phone.event("limits.changed"))["limits"]["highest_mode"] == "supervised"
    assert (await phone.event("list.removed"))["chat_id"] == CHAT
    assert world.bridge.connected()[0]["conversation_id"] is None
    world.desk()
    await until(lambda: world.messages() and not live_turns.running(CHAT))
    await asyncio.sleep(0.1)
    await phone.ask("limits.read")
    assert [event for event in phone.events if event["type"].startswith("chat.")] == []


async def test_the_limits_show_names_and_what_is_built(world: World) -> None:
    """The phone gets folder names without paths, and each group that has no handler is ``not_built``."""
    phone = await world.phone()
    limits = phone.ready["limits"]
    assert [folder["name"] for folder in limits["folders"]] == ["project"]
    assert str(world.project) not in json.dumps(limits)
    states = {group["group"]: group["state"] for group in limits["groups"]}
    assert states.pop("chats") == "allowed"
    assert set(states.values()) == {"not_built"}
    status, body = await desk_answers(world.app, "/local/remote-control", method="GET")
    assert status == 200
    assert (body["supported_groups"], body["connection"], body["turn_running"]) == ([], "online", False)
    assert body["connected"] == [
        {"phone_id": phone.id, "name": phone.name, "conversation_id": None, "since": body["connected"][0]["since"]}
    ]


async def test_each_unbuilt_group_answers_not_supported(world: World) -> None:
    """A command of a group with no handler gets ``not_supported``, also while its switch is off."""
    phone = await world.phone()
    from_groups = {
        name.split(".")[0]: name for name, spec in COMMANDS.items() if not spec.ids and spec.group != "chats"
    }
    # ``command.status`` asks about the log, and works always.
    del from_groups["command"]
    asked = {"new_chat": "new_chat.capabilities", "attachments": "attachments.cancel", "route": "route.addresses"}
    for group, name in {**from_groups, **asked}.items():
        answer = await phone.ask(name, sample(COMMANDS[name].body, "x"))
        assert (group, answer["code"]) == (group, "not_supported")
    for name in ("controls.fast", "changes.list", "tasks.list"):
        answer = await phone.ask(name, {"fast": True} if name == "controls.fast" else {}, chat=CHAT)
        assert answer["code"] == "not_supported"


def test_each_group_of_the_contract_has_one_file() -> None:
    """The bridge has one handler for each group of the message list."""
    assert all(issubclass(module.Handler, GroupHandler) for module in _REAL_MODULES)
    assert sorted(module.Handler.group for module in _REAL_MODULES) == sorted(GROUPS)


async def test_a_text_keeps_the_model_and_the_mode_of_the_chat(world: World) -> None:
    """A text of the phone runs with the settings of the last desk message, and it is marked with the phone."""
    await world.change(max_mode="auto")
    phone = await world.phone()
    window = world.desk(mode="auto_accept_edits", reasoning_effort="high", interaction_mode="plan")
    await window.task
    assert window.text.rstrip().endswith("}")
    answer = await phone.ask("chats.send", {"client_turn_id": "t", "text": "from the phone"}, chat=CHAT)
    assert answer["code"] == "ok"
    await until(lambda: len(world.messages()) == 4)
    desk, remote = world.calls
    for name in ("trust_mode", "model_config"):
        assert desk[name] == remote[name]
    assert (remote["trust_mode"], remote["model_config"].name) == ("auto_accept_edits", MODEL)
    assert remote["cli_settings"].interaction_mode == "plan"
    stored = world.messages()[2]
    assert (stored.content, (stored.router_metadata or {}).get("from_device")) == ("from the phone", phone.name)
    await until(lambda: not live_turns.running(CHAT))
    _, detail = await desk_answers(world.app, f"/agent/conversations/{CHAT}", method="GET")
    assert [message["from_device"] for message in detail["messages"]] == [None, None, phone.name, None]


async def test_only_a_turn_of_the_phone_gets_the_balance_rule(world: World) -> None:
    """A paired phone's turn is a phone turn for the agent, and the desktop's turns before and after it are not."""
    phone = await world.phone()
    await world.desk().task
    assert (await phone.ask("chats.send", {"client_turn_id": "t", "text": "x"}, chat=CHAT))["code"] == "ok"
    await until(lambda: len(world.messages()) == 4 and not live_turns.running(CHAT))
    await world.desk().task
    assert [call["phone"] for call in world.calls] == [False, True, False]


@pytest.mark.parametrize("by_cli", [True, False])
@pytest.mark.parametrize("from_phone", [True, False])
async def test_a_turn_that_starts_by_itself_keeps_the_balance_rule_of_the_turn_before_it(
    world: World, monkeypatch: pytest.MonkeyPatch, from_phone: bool, by_cli: bool
) -> None:
    """The phone also shows the reply that background work starts, so that turn is a phone turn too.

    Args:
        world: The computer.
        monkeypatch: Lets background work end after the turn.
        from_phone: Whether the phone or the desktop sent the message.
        by_cli: Whether the kept CLI begins the turn, or Skynet for the result of a late subagent.
    """
    monkeypatch.setattr(agent_mod, "_turn_subagent_catalog", AsyncMock(return_value=[]))
    phone = await world.phone()
    if from_phone:
        assert (await phone.ask("chats.send", {"client_turn_id": "t", "text": "x"}, chat=CHAT))["code"] == "ok"
    else:
        await world.desk().task
    await until(lambda: len(world.messages()) == 2 and not live_turns.running(CHAT))
    if by_cli:
        monkeypatch.setattr(agent_mod, "_cli_began_a_turn", lambda _chat: True)
        await world.calls[0]["cli_settings"].on_wake()
    else:
        end = SimpleNamespace(call_id="c", state="done")
        monkeypatch.setattr(agent_mod, "_chat_helpers", lambda *_, **__: ((), (end,)))
        monkeypatch.setattr(agent_mod, "wake_permit", lambda *_: "allowed")
        order = agent_mod._turn_order_lock(CHAT)
        await order.acquire()
        await world.calls[0]["late"].wake.start(order)
    await until(lambda: len(world.calls) == 2)
    assert [call["phone"] for call in world.calls] == [from_phone, from_phone]


async def test_a_shared_chat_and_a_fork_never_name_the_phone(world: World) -> None:
    """Only the owner sees who sent and who answered. A share link and a copy of the chat do not have it."""
    phone = await world.phone(FakePhone(world.relay, "Phone of Dana"))
    world.script = asks
    await phone.ask("chats.send", {"client_turn_id": "t", "text": "go"}, chat=CHAT)
    turn = await world.turn()
    [approval] = (await until(lambda: turn.approvals)).values()
    good = {"request_hash": approval_hash(approval)}
    assert (await phone.ask("chats.approve", good, **answer_ids(approval)))["code"] == "ok"
    await until(lambda: not live_turns.running(CHAT))
    with Session(world.engine) as session:
        row = session.get_one(AgentConversationModel, CHAT)
        own = agent_history.conversation_detail(session, row, reader=USER, own=True).model_dump_json()
        shared = [
            agent_history.conversation_detail(session, row, reader=reader, own=is_own).model_dump_json()
            for reader, is_own in ((None, False), (None, True), ("other@example.test", False))
        ]
    assert own.count("Phone of Dana") == 2
    assert [text.count("Phone of Dana") for text in shared] == [0, 0, 0]
    status, fork = await desk_answers(world.app, f"/agent/conversations/{CHAT}/fork", {"user_turns": 1})
    assert status == 200
    copies = [message.router_metadata or {} for message in world.messages(fork["id"])]
    assert len(copies) == 2
    assert all(not {"from_device", "answers", "turn_settings"} & meta.keys() for meta in copies)


async def test_an_unknown_mode_is_the_narrowest_one(world: World) -> None:
    """A chat from before phone control runs in supervised mode with the model of its last reply."""
    with Session(world.engine) as session, session.begin():
        now = datetime.now(UTC)
        for role, model in (("user", None), ("assistant", MODEL)):
            session.add(AgentMessageModel(conversation_id=CHAT, role=role, content="x", model=model, created_at=now))
    phone = await world.phone()
    assert (await phone.ask("chats.send", {"client_turn_id": "t", "text": "x"}, chat=CHAT))["code"] == "ok"
    await until(lambda: len(world.messages()) == 4)
    assert (world.calls[0]["trust_mode"], world.calls[0]["model_config"].name) == ("supervised", MODEL)


async def test_a_turn_that_waits_for_the_person_does_not_keep_the_computer_awake(world: World) -> None:
    """Nobody can answer for days, so such a turn counts only until it asks, and again after the answer."""
    release = asyncio.Event()

    async def script(config: SessionConfig, provider: _FakeProvider) -> AsyncIterator[Any]:
        """Ask for one command, and work on after the answer."""
        async for event in asks(config, provider):
            if isinstance(event, TextDelta):
                await release.wait()
            yield event

    world.script = script

    async def runs() -> bool:
        """Read what the desktop app reads for its awake lock."""
        return (await desk_answers(world.app, "/local/remote-control", method="GET"))[1]["turn_running"]

    phone = await world.phone()
    await phone.ask("chats.send", {"client_turn_id": "t", "text": "x"}, chat=CHAT)
    turn = await world.turn()
    await until(lambda: turn.approvals)
    assert await runs() is False
    call_id = next(iter(turn.approvals))
    status, _ = await desk_answers(
        world.app, "/optimizations/generalist-agent/confirm", {"call_id": call_id, "approved": True}
    )
    assert status == 200
    await until(lambda: not turn.approvals)
    assert await runs() is True
    release.set()
    await until(lambda: not live_turns.running(CHAT))
    assert await runs() is False


RM = {"command": "rm -rf build"}
ASKS_RM = ApprovalRequested("r1", "command", "", "rm -rf build", RM)
WHICH = InputQuestion(id="q", question="Which one?")


@pytest.mark.parametrize(
    ("events", "is_working"),
    [
        # The CLI shows the call before it asks for it, so this open call does no work.
        ([ToolStarted("c1", "Bash", "", RM, "command"), ASKS_RM], False),
        # Codex names the call.
        (
            [
                ToolStarted("c1", "commandExecution", "ls", {"command": "ls", "cwd": "/"}, "command"),
                ApprovalRequested("r1", "command", "", "ls", {"itemId": "c1", "command": "ls"}),
            ],
            False,
        ),
        (
            [
                ToolStarted("c1", "AskUserQuestion", "", {"questions": [{"question": "Which one? "}]}, "other"),
                UserInputRequested("r1", (WHICH,)),
            ],
            False,
        ),
        # The subagent waits for the call, and the main agent waits for the subagent.
        (
            [
                ToolStarted("s1", "Agent", "", {}, "subagent"),
                ToolStarted("c1", "Bash", "", RM, "command", "s1"),
                ASKS_RM,
            ],
            False,
        ),
        (
            [
                ToolStarted("s1", "Agent", "", {}, "subagent"),
                ToolStarted("s2", "Agent", "", {}, "subagent"),
                ToolStarted("c1", "Bash", "", RM, "command", "s1"),
                ASKS_RM,
            ],
            True,
        ),
        # The same command two times, and one request.
        (
            [
                ToolStarted("c1", "Bash", "", RM, "command"),
                ToolStarted("c2", "Bash", "", RM, "command"),
                ASKS_RM,
            ],
            True,
        ),
        (
            [
                ToolStarted("b1", "Bash", "", {"command": "npm test"}, "command"),
                ToolFinished("b1", "", background=True),
                ToolStarted("c1", "Bash", "", RM, "command"),
                ASKS_RM,
            ],
            True,
        ),
        (
            [
                ToolStarted("b1", "Bash", "", {"command": "npm test"}, "command"),
                ToolFinished("b1", "", background=True),
                BackgroundEnded("b1", "completed"),
                UserInputRequested("r1", (WHICH,)),
            ],
            False,
        ),
        # Nothing tells which call the request is for.
        (
            [
                ToolStarted("c1", "edit", "", {"path": "a"}, "file_change"),
                ApprovalRequested("r1", "file_change", "edit", "a", {"patterns": ["a"]}),
            ],
            True,
        ),
    ],
)
async def test_a_turn_waits_only_when_nothing_else_in_it_works(
    world: World, events: list[Any], is_working: bool
) -> None:
    """An open request does not end the work of the other parts of the turn, and a doubt counts as work."""

    async def script(_config: SessionConfig, provider: _FakeProvider) -> AsyncIterator[Any]:
        """Send the events, and wait."""
        for event in events:
            yield event
        await asyncio.Event().wait()

    world.script = script
    phone = await world.phone()
    await phone.ask("chats.send", {"client_turn_id": "t", "text": "x"}, chat=CHAT)
    turn = await world.turn()
    await until(lambda: turn.approvals or turn.questions)
    _, state = await desk_answers(world.app, "/local/remote-control", method="GET")
    assert state["turn_running"] is is_working


async def test_a_request_whose_time_ended_does_not_wait(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The CLI works on after the limit, also when no event closes the request."""
    world.script = asks
    phone = await world.phone()
    await phone.ask("chats.send", {"client_turn_id": "t", "text": "x"}, chat=CHAT)
    turn = await world.turn()
    await until(lambda: turn.approvals)
    monkeypatch.setattr(turns_module, "APPROVAL_TIMEOUT_SECONDS", 0.0)
    _, state = await desk_answers(world.app, "/local/remote-control", method="GET")
    assert turn.approvals
    assert state["turn_running"] is True


async def test_a_closed_window_does_not_end_the_turn(world: World) -> None:
    """The window and the phone follow one turn. The turn goes on after the window closes, and is stored one time."""
    release = asyncio.Event()
    world.script = holding(release)
    phone = await world.phone()
    opened = await phone.ask("chats.open", chat=CHAT)
    await phone.ask("chats.follow", {"log_id": opened["body"]["log_id"]}, chat=CHAT)
    window = world.desk()
    await until(lambda: "working" in window.text)
    turn = await world.turn()
    # The window follows the log of the turn, and has the id to follow it again.
    assert f'"turn_id": "{turn.log_id}"' in window.text
    assert turn.id == turn.log_id == str(world.messages()[0].id)
    assert "id: " in window.text
    snapshot = (await phone.event("chat.snapshot"))["snapshot"]
    assert snapshot["turn"]["turn_id"] == turn.id
    assert snapshot["chat"]["state"] == "working"
    assert json.loads(snapshot["messages"][-1]["data"])["content"] == "from the desk"
    seen = json.loads(snapshot["turn"]["data"])["events"]
    while not any(item["event"] == "message_patch" for item in seen):
        seen.append(json.loads((await phone.event("chat.event"))["data"]))
    await window.close()
    assert live_turns.running(CHAT) == (turn,)
    # The computer stays awake for it.
    _, body = await desk_answers(world.app, "/local/remote-control", method="GET")
    assert body["turn_running"] is True
    release.set()
    await until(lambda: not live_turns.running(CHAT))
    while "turn" in (snapshot := (await phone.event("chat.snapshot"))["snapshot"]):
        pass
    assert snapshot["chat"]["state"] == "done"
    assert [json.loads(message["data"])["role"] for message in snapshot["messages"]] == ["user", "assistant"]
    assert len(world.messages()) == 2
    row = next(row for row in world.rows(AgentConversationModel) if row.id == CHAT)
    assert not chat_turns.may_run(row)
    # The window opens again, and gets each event with no gap, the end too.
    again = [event["event"] for event in await _collect(turn)]
    assert (again[0], again[-1]) == ("conversation_meta", "turn_end")
    assert "done" in again


async def test_stop_at_the_desk_ends_a_followed_turn(world: World) -> None:
    """The window's Stop still ends the turn, and the stream of the window gets a normal end."""
    world.script = holding(asyncio.Event())
    await until(lambda: world.bridge.connection == "online")
    window = world.desk()
    await until(lambda: "working" in window.text)
    status, _ = await desk_answers(world.app, "/optimizations/generalist-agent/stop", {"steer_key": "desk"})
    assert status == 204
    await asyncio.wait_for(window.task, 10)
    assert live_turns.running(CHAT) == ()


async def test_a_text_waits_for_the_running_turn(world: World) -> None:
    """During a turn a text is refused or goes into the queue. The next one starts after the turn."""
    release = asyncio.Event()
    world.script = holding(release)
    phone = await world.phone()
    # Without a turn, the queue starts the message at once.
    first = await phone.ask("chats.queue", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    assert list(first["body"]) == ["turn_id"]
    refused = await phone.ask("chats.send", {"client_turn_id": "x", "text": "x"}, chat=CHAT)
    assert (refused["code"], refused["reason"]) == ("failed", "turn_running")
    ids = [await put(phone, f"text {number}") for number in (2, 3)]
    queue = (await phone.ask("chats.open", chat=CHAT))["body"]["queue"]
    assert (queue["held"], [item["text"] for item in queue["messages"]]) == (False, ["text 2", "text 3"])
    taken = await phone.ask("chats.take_back", {"queued_message_id": ids[0]}, chat=CHAT)
    assert taken["body"] == {"text": "text 2"}
    again = await phone.ask("chats.take_back", {"queued_message_id": ids[0]}, chat=CHAT)
    assert (again["code"], again["reason"]) == ("failed", "already_started")
    world.script = finish_turn
    release.set()
    await until(lambda: len(world.messages()) == 4)
    assert [row.content for row in world.messages() if row.role == "user"] == ["one", "text 3"]
    late = await phone.ask("chats.edit_queued", {"queued_message_id": ids[1], "text": "x"}, chat=CHAT)
    assert (late["code"], late["reason"]) == ("failed", "already_started")
    assert world.rows(RemoteControlQueueModel) == []


NEW_CHAT = {
    "client_turn_id": "t",
    "text": "a new chat",
    "model": MODEL,
    "fast": False,
    "plan_mode": False,
    "permission_mode": "supervised",
    "language": "en",
    "time_zone": "UTC",
    "repository": {"repository_id": "r", "branch": "main"},
}


def build_new_chat(bridge: Bridge, project: Path, chat_id: str, turn_id: str) -> list[str]:
    """Give a bridge a handler that starts a chat as the later one does.

    Args:
        bridge: The bridge.
        project: The folder of the chat.
        chat_id: The id of each chat that it starts.
        turn_id: The id of its turn.

    Returns:
        The folder that the handler names for the limits. A test changes it.
    """
    handler = bridge.handlers["new_chat"]
    place = [str(project)]

    async def start(context: Any) -> Result:
        """Start the chat as the later handler does."""
        fields = {
            "user_message": context.body["text"],
            "model": MODEL,
            "trust_mode": context.body["permission_mode"],
            "workspace": {"repo_provider": "local", "repo_path": str(project)},
        }
        turn = await handler.services.agent().start(
            RemoteTurn(
                phone_id=context.phone_id,
                device=context.device,
                username=context.username,
                conversation_id=chat_id,
                turn_id=turn_id,
                new_chat=fields,
                commit=partial(context.commit, context.body["permission_mode"]),
            )
        )
        return Result(Code.OK, {"chat_id": turn.chat_id, "turn_id": turn.id})

    replace_part(handler, "policy_folder", lambda _command, _limits: place[0])
    replace_part(handler, "limit_refused", lambda error, _command: Result(Code.NOT_ALLOWED, reason=error.reason))
    bridge._commands["new_chat.start"] = start
    return place


async def test_a_handler_can_start_a_new_chat(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The start takes a chat that does not exist yet with its ids, and the handler gives the folder and the reason."""
    monkeypatch.setattr(agent_history, "local_folder", Path)
    chat_id, turn_id = str(uuid4()), str(uuid4())
    place = build_new_chat(world.bridge, world.project, chat_id, turn_id)
    phone = await world.phone()
    wide = await phone.ask("new_chat.start", {**NEW_CHAT, "permission_mode": "auto"})
    assert (wide["code"], wide["reason"]) == ("not_allowed", "mode")
    place[0] = str(world.project.parent / "other")
    assert (await phone.ask("new_chat.start", NEW_CHAT))["reason"] == "folder"
    place[0] = str(world.project)
    seen: list[Any] = []
    real = world.bridge._topics.turn_event
    replace_part(world.bridge._topics, "turn_event", lambda *found: (seen.append(json.loads(found[2])), real(*found)))
    assert (await phone.ask("new_chat.start", NEW_CHAT))["body"] == {"chat_id": chat_id, "turn_id": turn_id}
    # A phone sees the id that it knows, although the log has another one.
    await until(lambda: seen)
    assert (seen[0]["event"], seen[0]["data"]["turn_id"]) == ("conversation_meta", turn_id)
    await until(lambda: len(world.messages(chat_id)) == 2)
    row = next(row for row in world.rows(AgentConversationModel) if row.id == chat_id)
    assert (row.username, row.repo_path, row.title) == (USER, str(world.project), "a new chat")
    # A second start with the same id stores nothing and runs no turn.
    assert (await phone.ask("new_chat.start", NEW_CHAT))["code"] == "failed"
    assert (len(world.messages(chat_id)), len(world.calls)) == (2, 1)


async def test_a_phone_sees_the_chat_that_it_started_while_all_chats_is_off(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The new chat is on the phone at once and after a restart, and the person can take it out for good."""
    monkeypatch.setattr(agent_history, "local_folder", Path)
    world.limits(all_chats=False)
    chat_id = str(uuid4())
    build_new_chat(world.bridge, world.project, chat_id, str(uuid4()))
    phone = await world.phone()
    assert (await phone.ask("chats.open", {}, chat=CHAT))["code"] == "not_allowed"
    assert (await phone.ask("new_chat.start", NEW_CHAT))["code"] == "ok"
    # No wait: the memory of the bridge knows it too, not only the database.
    assert world.bridge._limits is not None
    assert world.bridge._limits.chats[chat_id]
    assert (await phone.ask("chats.open", {}, chat=chat_id))["code"] == "ok"
    listed = (await phone.ask("chats.list"))["body"]["chats"]
    assert [chat["chat_id"] for chat in listed] == [chat_id]
    await until(lambda: len(world.messages(chat_id)) == 2)

    await world.bridge.stop()
    again = Bridge(world.engine, world.store, world.relay, first_delay=0.01)
    again.attach_agent(world.bridge._agent_routes())
    build_new_chat(again, world.project, chat_id, str(uuid4()))
    await again.start()
    try:
        await until(lambda: again.connection == "online")
        phone = await FakePhone(world.relay).connect()
        assert (await phone.ask("chats.open", {}, chat=chat_id))["code"] == "ok"
        await on_thread(policy.set_chat, world.engine, USER, chat_id, False)
        await on_thread(again.limits_changed)
        assert (await phone.ask("new_chat.start", NEW_CHAT))["code"] == "failed"
        assert (await phone.ask("chats.open", {}, chat=chat_id))["code"] == "not_allowed"
    finally:
        await again.stop()
    assert {row.conversation_id: row.allowed for row in world.rows(RemoteControlChatModel)}[chat_id] is False
    assert len(world.messages(chat_id)) == 2


async def test_a_repeated_send_of_the_desk_starts_one_turn_and_gives_no_chat_to_a_phone(world: World) -> None:
    """The chat has an id from the send. Only a chat that a phone starts goes on the phone while "all chats" is off."""
    await world.change(all_chats=False)
    phone = await world.phone()
    release = asyncio.Event()
    world.script = holding(release)
    send: dict[str, Any] = {"conversation_id": None, "client_turn_id": "one-send-of-the-desk"}
    window = world.desk(**send)
    await until(lambda: "working" in window.text)
    [message] = world.rows(AgentMessageModel)
    chat = message.conversation_id
    known = {"conversation_id": chat, "turn_id": str(message.id)}
    repeated = world.desk(**send)
    await asyncio.wait_for(repeated.task, 10)
    assert json.loads(repeated.text) == {**known, "state": "running"}
    assert [row.conversation_id for row in world.rows(RemoteControlChatModel) if row.allowed] == []
    assert (await phone.ask("chats.open", chat=chat))["code"] == "not_allowed"
    release.set()
    await asyncio.wait_for(window.task, 10)
    await until(lambda: not live_turns.running(chat))
    late = world.desk(**send)
    await asyncio.wait_for(late.task, 10)
    assert json.loads(late.text) == {**known, "state": "finished"}
    assert (len(world.calls), len(world.rows(AgentMessageModel))) == (1, 2)


def test_only_a_new_chat_goes_on_the_phone_with_no_question(world: World) -> None:
    """A stored chat, a changed one, and a new row with the id of a chat that was taken out all fail."""
    with Session(world.engine) as session:
        row = session.get_one(AgentConversationModel, TAKEN)
        with pytest.raises(ValueError, match="new chat"):
            policy.allow_started_chat(session, row)
        row.title = "changed"
        with pytest.raises(ValueError, match="new chat"):
            policy.allow_started_chat(session, row)
    with Session(world.engine) as session:
        copy = AgentConversationModel(id=TAKEN, username=USER, title="copy")
        with pytest.raises(ValueError, match="new chat"):
            policy.allow_started_chat(session, copy)
        session.add(copy)
        policy.allow_started_chat(session, copy)
        with pytest.raises(IntegrityError):
            session.commit()
    assert [(row.conversation_id, row.allowed) for row in world.rows(RemoteControlChatModel)] == [(TAKEN, False)]


PRIVATE_MODELS = (
    "openai//home/person/private-weights.gguf",
    "openai/home/person/private-weights.gguf",
    "custom::openai/C:\\private-weights",
    "ollama/private-weights latest",
    "openrouter/a/b/private-weights",
    "~/private-weights",
    "openrouter::openrouter/org/private-weights",
    "openai::openai/private-weights",
)
# No real keys: each one only has the form of a key.
KEY_FORMS = (
    "openai/sk-test-abcdef1234567890",
    "gsk_testtesttest1234567890testtest",
    "xai-testtesttest1234567890test",
    "0123456789abcdef0123456789abcdef",
    "openai/00000000-0000-4000-8000-000000000000",
)


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("claude/opus-5", ("claude/opus-5", "opus-5")),
        ("gpt-5.5", ("gpt-5.5", "gpt-5.5")),
        ("openrouter/org/model:free", ("openrouter/org/model:free", "model:free")),
        ("claude/claude-sonnet-4-5-20250929", ("claude/claude-sonnet-4-5-20250929", "claude-sonnet-4-5-20250929")),
        ("", None),
        *((value, None) for value in (*PRIVATE_MODELS, *KEY_FORMS)),
    ],
)
def test_only_a_plain_model_name_is_shown(value: str, shown: tuple[str, str] | None) -> None:
    """Without the handler of the new chats, a value that can be a path or a private name stays on the computer."""
    handler = stub_module("new_chat").Handler(None)
    assert handler.shown_model(value) == shown


@pytest.mark.parametrize("value", PRIVATE_MODELS)
async def test_a_private_model_never_reaches_the_phone(world: World, value: str) -> None:
    """Not in the chat, a stored message, its tags, stats and calls, the running turn, or a live event."""
    call = {"id": "c", "tool": "subagent", "payload": {"arguments": {"model": value, "task": "look"}}}
    meta = {
        "turn_settings": TurnSettings(model=value).stored(),
        "model_tags": [{"value": value, "label": "private-weights"}, {"value": MODEL, "label": "M1"}],
        "media": [{"id": "secret-file-id", "name": "a.png", "kind": "image", "card": "secret-file-id"}],
    }
    with Session(world.engine) as session, session.begin():
        session.add(AgentMessageModel(conversation_id=CHAT, role="user", content="hi", router_metadata=meta))
        session.add(
            AgentMessageModel(
                conversation_id=CHAT,
                role="assistant",
                content="ok",
                model=value,
                tool_calls=[call],
                router_metadata={"served_model": value, "stats": {"model": value, "seconds": 1}},
            )
        )
    go, end = asyncio.Event(), asyncio.Event()

    async def source() -> AsyncIterator[dict[str, Any]]:
        """Send one event before and one after the phone opens the chat."""
        yield {"event": "tool_start", "data": {"id": "c", "arguments": {"model": value, "task": "early"}}}
        await go.wait()
        yield {"event": "done", "data": {"assistant_message": "late", "model": value, "served_model": MODEL}}
        await end.wait()

    phone = await world.phone()
    settings_now = TurnSettings(model=value)
    turn = LiveTurn(CHAT, USER, settings_now, TurnEnd())
    live_turns._turns[CHAT] = [turn]
    try:
        events = source()
        first = await anext(events)
        world.bridge._topics.turn_event(turn, first, turn.add(first))
        opened = (await phone.ask("chats.open", {}, chat=CHAT))["body"]
        await phone.ask("chats.follow", {"log_id": opened["log_id"]}, chat=CHAT)
        go.set()
        last = await anext(events)
        world.bridge._topics.turn_event(turn, last, turn.add(last))
        event = await phone.event("chat.event")
    finally:
        live_turns._turns.pop(CHAT)
    text = json.dumps([opened, event], ensure_ascii=False)
    assert "private-weights" not in text
    assert "secret-file-id" not in text
    assert "early" in text
    assert "model" not in opened["chat"]
    messages = [json.loads(message["data"]) for message in opened["messages"]]
    assert messages[0]["media"] == [{"name": "a.png", "kind": "image"}]
    assert messages[0]["model_tags"] == [{"value": MODEL, "label": "m1"}]
    assert "model" not in messages[1]
    assert json.loads(event["data"])["data"] == {"assistant_message": "late", "served_model": MODEL}


async def test_a_handler_names_the_models(world: World) -> None:
    """The hook of the handler gives the id and the label for a private value."""
    value = PRIVATE_MODELS[0]
    world.bridge._topics.shown_model = lambda _value: ("m-123", "My model")
    with Session(world.engine) as session, session.begin():
        session.add(AgentMessageModel(conversation_id=CHAT, role="assistant", content="ok", model=value))
    phone = await world.phone()
    opened = (await phone.ask("chats.open", {}, chat=CHAT))["body"]
    assert (opened["chat"]["model"], opened["chat"]["model_label"]) == ("m-123", "My model")
    assert json.loads(opened["messages"][0]["data"])["model"] == "m-123"


async def take_out(world: World, chat: str = CHAT) -> None:
    """Take a chat out as the route does.

    Args:
        world: The computer.
        chat: The chat.
    """
    await on_thread(policy.set_chat, world.engine, USER, chat, False)
    await on_thread(world.bridge.limits_changed)


def other_phone(relay: FakeRelay) -> FakePhone:
    """Make a second phone.

    Args:
        relay: The way to the computer.

    Returns:
        The phone with its own test keys.
    """
    return FakePhone(relay, "Second phone", ec.generate_private_key(ec.SECP256R1()), base.COMMAND_KEY)


@pytest.mark.parametrize("is_taken_out", [True, False])
async def test_a_new_phone_gets_no_event_from_before_its_pairing(world: World, is_taken_out: bool) -> None:
    """Neither the start of the list feed nor the one of a chat feed gives it an old title or an old event."""
    first = await world.phone()
    after = (await first.ask("chats.list"))["body"]["last_event_id"]
    assert (await first.ask("chats.follow_list", {"after": after}))["code"] == "ok"
    opened = (await first.ask("chats.open", chat=CHAT))["body"]
    world.bridge._topics.add(CHAT, {"type": "chat.event", "data": json.dumps(MARKER)})
    with Session(world.engine) as session, session.begin():
        session.get_one(AgentConversationModel, CHAT).title = MARKER
    world.bridge._topics.refresh_list()
    assert (await first.event("list.changed"))["chat"]["title"] == MARKER
    with Session(world.engine) as session, session.begin():
        session.get_one(AgentConversationModel, CHAT).title = "new title"
    world.bridge._topics.refresh_list()
    assert (await first.event("list.changed"))["chat"]["title"] == "new title"
    if is_taken_out:
        await take_out(world)
        # Nothing of the chat stays, also for a phone that could read it before.
        assert CHAT not in world.bridge._topics.kept_chats()
    second = await world.phone(other_phone(world.relay))
    log_id = after.partition(":")[0]
    followed = await second.ask("chats.follow_list", {"after": f"{log_id}:0"})
    shown = await second.ask("chats.follow", {"log_id": opened["log_id"]}, chat=CHAT)
    assert shown["code"] == ("not_allowed" if is_taken_out else "ok")
    # A place that the phone may not continue from gives it a new picture.
    assert (list(followed["body"]), list(shown["body"])) == (["snapshot"], [] if is_taken_out else ["snapshot"])
    await second.ask("limits.read")
    assert MARKER not in json.dumps([followed, shown, second.events, second.results])


async def test_a_phone_that_was_away_gets_no_old_card_of_a_hidden_chat(world: World) -> None:
    """The events of the other chats keep their numbers, and the phone hears only that the chat is gone."""
    phone = await world.phone()
    after = (await phone.ask("chats.list"))["body"]["last_event_id"]
    with Session(world.engine) as session, session.begin():
        session.get_one(AgentConversationModel, CHAT).title = MARKER
    await phone.ask("chats.list")
    await take_out(world)
    await phone.ask("chats.list")
    assert (await phone.ask("chats.follow_list", {"after": after}))["code"] == "ok"
    assert (await phone.event("list.removed"))["chat_id"] == CHAT
    assert MARKER not in json.dumps(phone.events)


@pytest.mark.parametrize("command", ["chats.send", "chats.steer", "new_chat.start"])
async def test_a_phone_names_only_files_that_it_sent(
    world: World, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    """Without the store of the files each id is refused. With it, only the files of this phone reach the handler."""
    ran: list[str] = []
    phone = await world.phone()
    world.bridge._commands[command] = lambda context: ran.append(context.phone_id) or Result(Code.FAILED, reason="ran")
    ids: dict[str, str] = {"chat": CHAT, "turn": "t"} if command == "chats.steer" else {"chat": CHAT}
    body: dict[str, Any] = {"text": "look", "client_turn_id": "t"}
    if command == "chats.steer":
        del body["client_turn_id"]
    elif command == "new_chat.start":
        ids = {}
        body = {**NEW_CHAT}
        monkeypatch.setattr(world.bridge.handlers["new_chat"], "policy_folder", lambda *_: str(world.project))
    refused = await phone.ask(command, {**body, "media_ids": ["file-1"]}, **ids)
    assert (refused["code"], refused["reason"], ran) == ("failed", "unknown_file", [])
    files = world.bridge.handlers["attachments"]
    replace_part(files, "is_own_file", lambda phone_id, media_id: (phone_id, media_id) == (phone.id, "file-1"))
    assert (await phone.ask(command, {**body, "media_ids": ["file-1", "file-2"]}, **ids))["reason"] == "unknown_file"
    assert (await phone.ask(command, {**body, "media_ids": ["file-1"]}, **ids))["reason"] == "ran"
    assert ran == [phone.id]


@pytest.mark.parametrize("moment", ["later", "in the post"])
async def test_a_removed_phone_takes_its_unread_steer_along(
    world: World, monkeypatch: pytest.MonkeyPatch, moment: str
) -> None:
    """The turn of the desk goes on, and never reads the text. The text of another phone stays."""
    release = asyncio.Event()
    world.script = holding(release)
    phone = await world.phone()
    second = await world.phone(other_phone(world.relay))
    window = world.desk()
    turn = await world.turn()
    assert (await second.ask("chats.steer", {"text": "stays"}, chat=CHAT, turn=turn.id))["code"] == "ok"
    store = chats.get_steer_store()

    async def remove() -> None:
        """Remove the first phone as the route does."""
        await on_thread(policy.remove_phone, world.engine, USER, phone.id)
        await on_thread(world.bridge.limits_changed)

    if moment == "later":
        assert (await phone.ask("chats.steer", {"text": MARKER}, chat=CHAT, turn=turn.id))["code"] == "ok"
        await remove()
    else:
        real = asyncio.to_thread
        removed = asyncio.Event()

        async def slow(call: Any, *args: Any, **named: Any) -> Any:
            """Remove the phone after the post, before the handler knows the id."""
            found = await real(call, *args, **named)
            if getattr(call, "__name__", "") == "post" and turn.steer_device(MARKER):
                monkeypatch.setattr(asyncio, "to_thread", real)
                await remove()
                removed.set()
            return found

        monkeypatch.setattr(asyncio, "to_thread", slow)
        phone.command("chats.steer", {"text": MARKER}, chat=CHAT, turn=turn.id)
        await asyncio.wait_for(removed.wait(), 10)
    await until(lambda: turn.steer_device(MARKER) is None)
    left, _ = store.withdraw(USER, turn.steer_key, None)
    assert left == list(turn.steer_ids)
    assert [text.text for text in turn.steer_ids.values()] == ["stays"]
    release.set()
    await asyncio.wait_for(window.task, 10)
    assert MARKER not in repr([row.content for row in world.messages()])


@pytest.mark.parametrize("removed_first", [True, False])
async def test_the_same_steer_of_two_phones_keeps_the_right_name(world: World, removed_first: bool) -> None:
    """The text of the phone that stays has its name, whichever phone sent first. A failed one changes no name."""
    release = asyncio.Event()
    world.script = holding(release)
    gone = await world.phone()
    stays = await world.phone(other_phone(world.relay))
    world.desk()
    turn = await world.turn()
    for phone in (gone, stays) if removed_first else (stays, gone):
        assert (await phone.ask("chats.steer", {"text": "ok"}, chat=CHAT, turn=turn.id))["code"] == "ok"
    first = gone if removed_first else stays
    assert turn.steer_device("ok") == first.name
    await on_thread(policy.remove_phone, world.engine, USER, gone.id)
    await on_thread(world.bridge.limits_changed)
    assert turn.steer_device("ok") == stays.name
    assert [text.device for text in turn.steer_ids.values()] == [stays.name]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(chats.get_steer_store(), "post", lambda *_: (_ for _ in ()).throw(chats.SteerLimitError("full")))
        assert (await stays.ask("chats.steer", {"text": "ok"}, chat=CHAT, turn=turn.id))["reason"] == "queue_full"
    assert turn.steers["ok"] == [stays.name]
    release.set()


def test_each_steer_takes_its_own_name() -> None:
    """Two phones sent the same text, and the turn reads one after the other."""
    turn = LiveTurn(CHAT, USER, TurnSettings(), TurnEnd())
    turn.add_steer("ok", "A")
    turn.add_steer("ok", "B")
    applied = {"event": "steer_applied", "data": {"ids": ["1"], "text": "ok"}}
    named = [live_turns._with_device(turn, applied)["data"].get("from_device") for _ in range(3)]
    assert named == ["A", "B", None]


# These say nothing about a chat. A new event needs a ``chat_id``, or a place here after a decision.
EVENTS_WITH_NO_CHAT = {"limits.changed", "terminal.output", "terminal.ended", "new_chat.progress"}
# These only say that a chat is gone.
GONE_EVENTS = {"list.removed", "chat.removed"}


def sample(schema: Any, chat: str) -> Any:
    """Make the smallest value that a schema of the contract allows.

    Args:
        schema: The schema.
        chat: The value of each ``chat_id``.

    Returns:
        The value.
    """
    if schema["type"] == "object":
        names = [*schema["required"], *schema.get("oneOf", [{"required": []}])[0]["required"]]
        # An optional card can hold a chat too.
        names += [name for name in schema["properties"] if name == "snapshot"]
        return {name: chat if name == "chat_id" else sample(schema["properties"][name], chat) for name in names}
    if schema["type"] == "array":
        return [sample(schema["items"], chat) for _ in range(max(schema["minItems"], 1))]
    if schema["type"] == "integer":
        return schema["minimum"]
    if schema["type"] == "boolean":
        return False
    texts = [
        *schema.get("enum", ()),
        "a",
        "a" * 40,
        "A" * 43,
        "UTC",
        "a/b",
        "{}",
        "YQ",
        "",
        "a" * 22,
        "a" * 64,
        "192.168.1.2",
    ]
    for text in texts:
        try:
            _check(text, schema)
        except RemoteControlError:
            continue
        return text
    raise AssertionError(schema)


def test_each_event_names_its_chat() -> None:
    """The one filter for hidden chats reads ``chat_id``, so each event about a chat must have it."""
    for name, schema in EVENTS.items():
        found = topics.chat_ids({"type": name, **sample(schema, CHAT)})
        assert found == (set() if name in EVENTS_WITH_NO_CHAT | GONE_EVENTS else {CHAT}), name


async def test_nothing_of_a_hidden_chat_goes_out_and_nothing_to_a_removed_phone(world: World) -> None:
    """Walk each event, each answer and each command of the contract, so that a later handler opens no hole."""
    ran: list[str] = []
    secret = TAKEN
    phone = await world.phone()

    def answer(name: str) -> Callable[[Any], Result]:
        """Build a handler that answers with a hidden chat wherever the contract has a place for one.

        Args:
            name: The command.

        Returns:
            The handler.
        """

        def run(_context: Any) -> Result:
            """Answer."""
            ran.append(name)
            return Result(Code.OK, sample(COMMANDS[name].result, secret))

        return run

    world.bridge._commands = {name: answer(name) for name in COMMANDS}
    for handler in world.bridge.handlers.values():
        replace_part(handler, "policy_folder", lambda _command, _limits: str(world.project))
    await world.change(terminal=True, files=True, git=True, route=True, session_approval=True)
    with Session(world.engine) as session:
        folder_id = session.scalars(select(RemoteControlFolderModel.id)).one()

    # Each event, as a handler sends it, and as a feed gives it.
    world.bridge.emit(phone.id, [{"type": name, **sample(schema, secret)} for name, schema in EVENTS.items()])
    world.bridge.emit(phone.id, [{"type": name, **sample(schema, CHAT)} for name, schema in EVENTS.items()])
    await until(lambda: not next(iter(world.bridge._phones[phone.id].sessions.values()))._pushed)
    session_now = next(iter(world.bridge._phones[phone.id].sessions.values()))
    world.bridge._topics.chat_feed(secret)
    session_now.follow_chat(secret)
    world.bridge._topics.add(secret, {"type": "chat.event", "data": json.dumps(MARKER)})
    await asyncio.sleep(0.1)
    session_now.follow_chat(None)

    # Each command: about the hidden chat, and about another one with an answer that has the hidden one.
    refused, answered = set(), {}
    for name, spec in COMMANDS.items():
        body = sample(spec.body, secret)
        if "folder_id" in body:
            body["folder_id"] = folder_id
        body.pop("media_ids", None)
        for chat in (secret, CHAT):
            ids = dict.fromkeys(spec.ids, "id-1") | ({"chat": chat} if "chat" in spec.ids else {})
            found = await phone.ask(name, body, **ids)
            if "chat" in spec.ids and chat == secret:
                assert (found["code"], found["body"]) == ("not_allowed", {}), name
                refused.add(name)
            else:
                answered[name] = found
    assert refused == {name for name, spec in COMMANDS.items() if "chat" in spec.ids}
    assert set(ran) == set(COMMANDS) - {"command.status"}
    assert {found["reason"] for found in answered.values()} == {""}
    # The answer of ``chats.list`` loses the row, and an answer that is itself about the chat is refused.
    assert answered["chats.list"]["body"]["chats"] == []
    assert (answered["chats.open"]["code"], answered["new_chat.start"]["code"]) == ("not_allowed", "not_allowed")
    events, phone.events = phone.events, []
    names = [event["type"] for event in events]
    assert {name for name in EVENTS if name not in names} == set()
    hidden = [event for event in events if secret in json.dumps(event) or MARKER in json.dumps(event)]
    assert {event["type"] for event in hidden} == GONE_EVENTS
    assert not any(secret in json.dumps(found) for found in answered.values())

    # After the removal, no source has a way to the phone.
    ran.clear()
    await on_thread(policy.remove_phone, world.engine, USER, phone.id)
    await on_thread(world.bridge.limits_changed)
    waiting = world.relay.posted[phone.id]
    while not waiting.empty():
        waiting.get_nowait()
    world.bridge.emit(phone.id, [{"type": name, **sample(schema, CHAT)} for name, schema in EVENTS.items()])
    world.bridge._topics.chat_feed(CHAT)
    world.bridge._topics.add(CHAT, {"type": "chat.event", "data": json.dumps(MARKER)})
    for name, spec in COMMANDS.items():
        ids: dict[str, Any] = {field: CHAT if field == "chat" else "id-1" for field in spec.ids}
        phone.command(name, sample(spec.body, CHAT), **ids)
    world.relay.frames_in.put_nowait(SessionWanted(phone.id))
    await until(world.relay.frames_in.empty)
    await asyncio.sleep(0.2)
    assert (waiting.empty(), ran) == (True, [])


async def test_a_change_during_the_last_check_wins(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A chat that is taken out while the events wait for their check gives nothing."""
    phone = await world.phone()
    real = world.bridge._allowed_chats

    def late(limits: Any, chat_ids: set[str]) -> set[str]:
        """Take the chat out after the first read."""
        found = real(limits, chat_ids)
        monkeypatch.setattr(world.bridge, "_allowed_chats", real)
        policy.set_chat(world.engine, USER, CHAT, False)
        world.bridge._read_state()
        return found

    monkeypatch.setattr(world.bridge, "_allowed_chats", late)
    event = {"type": "chat.event", "chat_id": CHAT, "event_id": "e", "data": json.dumps(MARKER)}
    world.bridge.emit(phone.id, [event])
    await until(lambda: world.bridge._allowed_chats == real)
    await phone.ask("limits.read")
    assert phone.events == []


async def test_the_facts_for_a_handler(world: World) -> None:
    """The key for opaque ids stays the same, and the id of the computer is the one of the pairing."""
    computer = world.bridge.handlers["new_chat"].services.computer
    first = await on_thread(computer.id_key)
    assert (len(first), await on_thread(computer.id_key)) == (32, first)
    phone = await world.phone()
    assert computer.id() == phone.session._values.computer_id
    assert computer.name()


async def put(phone: FakePhone, text: str, **more: Any) -> str:
    """Put a message into the queue of a chat whose turn runs.

    Args:
        phone: The phone.
        text: The text.
        **more: Other fields of the body.

    Returns:
        The id of the message.
    """
    answer = await phone.ask("chats.queue", {"client_turn_id": "id-1", "text": text, **more}, chat=CHAT)
    assert (answer["code"], list(answer["body"])) == ("ok", ["queued_message_id"]), answer
    return answer["body"]["queued_message_id"]


def queue_of(world: World, chat: str = CHAT) -> Any:
    """Return the queue of a chat.

    Args:
        world: The computer.
        chat: The chat.

    Returns:
        The queue.
    """
    handler = world.bridge.handlers["chats"]
    assert isinstance(handler, chats.Handler)
    return handler.queues.get(chat)


async def test_a_message_that_comes_with_the_end_of_a_turn_still_starts(world: World) -> None:
    """The turn can end while the queue is stored. The message then starts, because nobody else looks at it."""
    phone = await world.phone()
    release = asyncio.Event()
    world.script = holding(release)
    await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    handler = world.bridge.handlers["chats"]
    assert isinstance(handler, chats.Handler)
    store = handler.queues._store

    def slow(*args: Any) -> None:
        """End the turn before the message is in the queue."""
        world.script = finish_turn
        asyncio.run_coroutine_threadsafe(end(), world.bridge._loop or asyncio.new_event_loop()).result(10)
        store(*args)

    async def end() -> None:
        """Let the turn end and wait for it."""
        release.set()
        await until(lambda: not live_turns.running(CHAT))

    replace_part(handler.queues, "_store", slow)
    phone.command("chats.queue", {"client_turn_id": "2", "text": "two"}, chat=CHAT)
    await until(lambda: len(world.messages()) == 4)
    assert world.messages()[2].content == "two"
    await until(lambda: queue_of(world).messages == ())


@pytest.mark.parametrize("way", ["stop", "error", "restart", "off"])
async def test_the_queue_waits_for_the_person(world: World, way: str) -> None:
    """After a stop, an error or a restart nothing starts by itself, and no message is lost. A new text still runs."""
    release = asyncio.Event()
    phone = await world.phone()

    async def breaks(_config: SessionConfig, _provider: _FakeProvider) -> AsyncIterator[Any]:
        """Fail after the message is in the queue."""
        yield TextDelta("working")
        await release.wait()
        raise RuntimeError("broken")

    world.script = breaks if way == "error" else holding(release)
    sent = await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    ids = [await put(phone, text) for text in ("two", "three")]
    await until(lambda: world.calls)
    world.script = finish_turn
    if way == "stop":
        stopped = await phone.ask("chats.stop", chat=CHAT, turn=sent["body"]["turn_id"])
        assert stopped["body"] == {"state": "stopped"}
    elif way == "error":
        release.set()
    else:
        if way == "restart":
            await world.bridge.stop()
        else:
            await world.change(enabled=False)
        release.set()
        await until(lambda: not live_turns.running(CHAT))
        if way == "restart":
            await world.restart()
        else:
            await world.change(enabled=True)
        await until(lambda: world.bridge.connection == "online")
        await phone.connect()
    await until(lambda: not live_turns.running(CHAT) and queue_of(world).held)
    await asyncio.sleep(0.1)
    queue = (await phone.ask("chats.open", chat=CHAT))["body"]["queue"]
    assert (queue["held"], [item["queued_message_id"] for item in queue["messages"]]) == (True, ids)
    count = len(world.messages())
    assert (await phone.ask("chats.send", {"client_turn_id": "4", "text": "new"}, chat=CHAT))["code"] == "ok"
    await until(lambda: len(world.messages()) == count + 2 and not live_turns.running(CHAT))
    await asyncio.sleep(0.1)
    assert (queue_of(world).held, len(queue_of(world).messages)) == (True, 2)
    assert (await phone.ask("chats.resume_queue", chat=CHAT))["code"] == "ok"
    await until(lambda: len(world.messages()) == count + 6 and not live_turns.running(CHAT))
    assert [row.content for row in world.messages() if row.role == "user"][-3:] == ["new", "two", "three"]
    await until(lambda: world.rows(RemoteControlQueueModel) == [])


async def test_a_queued_message_keeps_its_settings(world: World) -> None:
    """The desk changes the chat after the message. The message still runs with what the person saw when it was sent."""
    phone = await world.phone()
    await world.change(max_mode="auto")
    release = asyncio.Event()
    world.script = holding(release)
    window = world.desk(mode="supervised", reasoning_effort="low")
    await until(lambda: "working" in window.text)
    message_id = await put(phone, "two")
    queued = queue_of(world).messages[0]
    assert (queued.settings.mode, queued.settings.effort, queued.settings.model) == ("supervised", "low", MODEL)
    assert (queued.id, queued.device) == (message_id, phone.name)
    # A stop holds the queue, and then the desk works in a wider mode.
    (await world.turn()).stop()
    await until(lambda: queue_of(world).held)
    world.script = finish_turn
    await world.desk(mode="full_access", reasoning_effort="high").task
    await until(lambda: not live_turns.running(CHAT))
    await world.change(full_access=True)
    assert (await phone.ask("chats.resume_queue", chat=CHAT))["code"] == "ok"
    await until(lambda: [row.content for row in world.messages() if row.role == "user"][-1] == "two")
    await until(lambda: len(world.calls) == 3)
    assert (world.calls[-1]["trust_mode"], world.calls[-1]["cli_settings"].effort) == ("supervised", "low")


async def test_the_limits_hold_when_a_queued_message_starts(world: World) -> None:
    """A limit that fell in between keeps the message with its problem, and the queue is held."""
    await world.change(max_mode="auto")
    phone = await world.phone()
    release = asyncio.Event()
    world.script = holding(release)
    window = world.desk(mode="auto")
    await until(lambda: "working" in window.text)
    message_id = await put(phone, "two")
    await world.change(max_mode="supervised")
    world.script = finish_turn
    release.set()
    await until(lambda: queue_of(world).held)
    [shown] = (await phone.ask("chats.open", chat=CHAT))["body"]["queue"]["messages"]
    assert (shown["problem"], shown["permission_mode"]) == ("mode_not_allowed", "auto")
    assert [row.content for row in world.messages() if row.role == "user"] == ["from the desk"]
    # The chat itself is narrow now, but not the message.
    await world.desk(mode="supervised").task
    await until(lambda: not live_turns.running(CHAT))
    named = {"queued_message_id": message_id}
    for command, body in (
        ("chats.resume_queue", {}),
        ("chats.send_queued", named),
        ("chats.edit_queued", {**named, "text": "x"}),
    ):
        assert (await phone.ask(command, body, chat=CHAT))["code"] == "not_allowed", command
    assert (queue_of(world).held, len(queue_of(world).messages)) == (True, 1)
    # To take it back needs no mode.
    assert (await phone.ask("chats.take_back", named, chat=CHAT))["body"] == {"text": "two"}


async def test_a_hidden_chat_starts_no_queued_message(world: World) -> None:
    """A chat that is taken out before the turn ends keeps its message for later, and nothing runs."""
    release = asyncio.Event()
    world.script = holding(release)
    phone = await world.phone()
    await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    await put(phone, "two")
    await on_thread(policy.set_chat, world.engine, USER, CHAT, False)
    release.set()
    await until(lambda: queue_of(world).held)
    assert queue_of(world).messages[0].problem == "not_allowed"
    assert [row.content for row in world.messages() if row.role == "user"] == ["one"]


async def test_one_queued_message_can_go_first_or_into_the_turn(world: World) -> None:
    """``send_queued`` starts one message and leaves the queue held, or steers the turn that it names."""
    phone = await world.phone()
    world.script = holding(asyncio.Event())
    sent = await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    ids = [await put(phone, text) for text in ("two", "three", "four")]
    await phone.ask("chats.stop", chat=CHAT, turn=sent["body"]["turn_id"])
    await until(lambda: queue_of(world).held and not live_turns.running(CHAT))
    started = await phone.ask("chats.send_queued", {"queued_message_id": ids[2]}, chat=CHAT)
    turn = await world.turn()
    assert started["body"] == {"turn_id": turn.id}
    await until(lambda: [message.id for message in queue_of(world).messages] == ids[:2])
    for other in ({}, {"turn": sent["body"]["turn_id"]}):
        wrong = await phone.ask("chats.send_queued", {"queued_message_id": ids[0]}, chat=CHAT, **other)
        assert (wrong["code"], wrong["reason"]) == ("failed", "other_turn")
    into = await phone.ask("chats.send_queued", {"queued_message_id": ids[0]}, chat=CHAT, turn=turn.id)
    assert (into["code"], into["body"]) == ("ok", {"turn_id": turn.id})
    assert turn.steer_device("two") == phone.name
    assert (queue_of(world).held, [message.id for message in queue_of(world).messages]) == (True, [ids[1]])


async def test_two_phones_send_one_queued_message_one_time(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """While a message goes into the turn, another phone cannot send it, edit it or take it back."""
    phone, second = await world.phone(), await world.phone(other_phone(world.relay))
    world.script = holding(asyncio.Event())
    await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    turn = await world.turn()
    named = {"queued_message_id": await put(phone, "two")}
    release, posts = asyncio.Event(), []
    save = live_turns.save_open

    async def slow(ended: Any) -> None:
        """Hold the end of the first command."""
        posts.append(ended.id)
        await release.wait()
        await save(ended)

    monkeypatch.setattr(live_turns, "save_open", slow)
    first = phone.command("chats.send_queued", named, chat=CHAT, turn=turn.id)
    await until(lambda: posts)
    for command, body, ids in (
        ("chats.send_queued", named, {"turn": turn.id}),
        ("chats.edit_queued", {**named, "text": "x"}, {}),
        ("chats.take_back", named, {}),
    ):
        refused = await second.ask(command, body, chat=CHAT, **ids)
        assert (refused["code"], refused["reason"]) == ("failed", "already_started"), command
    release.set()
    assert (await phone.result(first))["code"] == "ok"
    assert (len(turn.steer_ids), queue_of(world).messages) == (1, ())


@pytest.mark.parametrize("command", ["chats.take_back", "chats.edit_queued"])
@pytest.mark.parametrize("start", ["idle chat", "running turn", "turn ends"])
async def test_a_message_never_starts_with_the_text_from_before_a_change(
    world: World, command: str, start: str
) -> None:
    """The store of a take-back or an edit is slow. A start in the meantime waits for it."""
    phone, second = await world.phone(), await world.phone(other_phone(world.relay))
    end = asyncio.Event()
    world.script = holding(end)
    await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    turn = await world.turn()
    named = {"queued_message_id": await put(phone, "two")}
    if start == "idle chat":
        await phone.ask("chats.stop", chat=CHAT, turn=turn.id)
        await until(lambda: not live_turns.running(CHAT) and queue_of(world).held)
    handler = world.bridge.handlers["chats"]
    assert isinstance(handler, chats.Handler)
    store, stores, gate = handler.queues._store, [], threading.Semaphore(0)

    def slow(*values: Any) -> None:
        """Hold each store."""
        stores.append(values)
        gate.acquire(timeout=20)
        store(*values)

    replace_part(handler.queues, "_store", slow)
    body = {**named, "text": "new"} if command == "chats.edit_queued" else named
    if start == "turn ends":
        # The end of the turn waits for this store, and the change waits for the end of the turn.
        phone.command("chats.queue", {"client_turn_id": "id-2", "text": "three"}, chat=CHAT)
        await until(lambda: stores)
        end.set()
        await until(lambda: not live_turns.running(CHAT))
        await asyncio.sleep(0.2)
        changed = second.command(command, body, chat=CHAT)
        await asyncio.sleep(0.2)
        gate.release()
        await until(lambda: len(stores) == 2)
        await asyncio.sleep(0.2)
        gate.release(100)
        await until(lambda: "three" in [row.content for row in world.messages()])
    else:
        changed = second.command(command, body, chat=CHAT)
        await until(lambda: stores)
        sent = phone.command(
            "chats.send_queued", named, chat=CHAT, **({"turn": turn.id} if start == "running turn" else {})
        )
        await asyncio.sleep(0.2)
        gate.release(100)
        assert (await phone.result(sent))["code"] == ("ok" if command == "chats.edit_queued" else "failed")
    assert (await second.result(changed))["code"] == "ok"
    texts = [row.content for row in world.messages() if row.role == "user"]
    texts += [message.text for message in turn.steer_ids.values()]
    assert "two" not in texts
    assert texts.count("new") == (command == "chats.edit_queued")
    end.set()


@pytest.mark.parametrize("cause", ["control off", "turn ends"])
async def test_a_queued_message_that_comes_back_while_it_goes_into_the_turn_stays_one_time(
    world: World, monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    """The turn gives the text back before the command removes it from the queue. The queue keeps one copy."""
    phone = await world.phone()
    end = asyncio.Event()
    world.script = holding(end)
    await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    turn = await world.turn()
    message_id = await put(phone, "two")
    release, posts = asyncio.Event(), []
    save = live_turns.save_open

    async def slow(saved: Any) -> None:
        """Hold the command after the turn has the text."""
        posts.append(saved.id)
        if len(posts) == 1:
            await release.wait()
        await save(saved)

    monkeypatch.setattr(live_turns, "save_open", slow)
    handler = world.bridge.handlers["chats"]
    assert isinstance(handler, chats.Handler)
    phone.command("chats.send_queued", {"queued_message_id": message_id}, chat=CHAT, turn=turn.id)
    await until(lambda: posts)
    if cause == "control off":
        await world.change(enabled=False)
    else:
        await phone.ask("chats.stop", chat=CHAT, turn=turn.id)
        await until(lambda: queue_of(world).held)
    release.set()
    await until(lambda: message_id not in handler._starting)
    assert (queue_of(world).held, [(row.id, row.text) for row in queue_of(world).messages]) == (
        True,
        [(message_id, "two")],
    )


@pytest.mark.parametrize("is_read", [True, False])
async def test_a_message_in_the_turn_does_not_run_again_after_a_store_error(world: World, is_read: bool) -> None:
    """The row stays after the turn took the text. The end of the turn removes it, or puts the unread text there."""
    phone = await world.phone()
    end = asyncio.Event()
    world.script = holding(end)
    await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    turn = await world.turn()
    message_id = await put(phone, "two")
    handler = world.bridge.handlers["chats"]
    assert isinstance(handler, chats.Handler)
    store = handler.queues._store
    replace_part(handler.queues, "_store", Mock(side_effect=RuntimeError("broken")))
    sent = await phone.ask("chats.send_queued", {"queued_message_id": message_id}, chat=CHAT, turn=turn.id)
    assert sent["code"] != "ok"
    replace_part(handler.queues, "_store", store)
    # A turn of another chat took this one. The end of the turn in this chat does not release it.
    handler._taken.add("other")
    if is_read:
        assert turn.steer_key is not None
        taken = chats.get_steer_store().take(turn.username, turn.steer_key)
        chats.get_steer_store().mark_delivered(turn.username, turn.steer_key, taken)
        assert [text for _id, text in taken] == ["two"]
    await phone.ask("chats.stop", chat=CHAT, turn=turn.id)
    await until(lambda: not live_turns.running(CHAT) and not handler.is_starting(CHAT))
    assert [row.id for row in queue_of(world).messages] == ([] if is_read else [message_id])
    assert [row.content for row in world.messages() if row.role == "user"].count("two") <= 1
    assert handler._taken == {"other"}


async def test_a_broken_store_does_not_start_a_message_again_and_again(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The queue cannot be stored, so it cannot be held. The message still starts at most one time."""
    phone = await world.phone()
    release = asyncio.Event()
    world.script = holding(release)
    await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    await put(phone, "two")
    handler = world.bridge.handlers["chats"]
    assert isinstance(handler, chats.Handler)
    starts: list[str] = []

    async def broken(*_: Any) -> Any:
        """Count the starts."""
        starts.append("start")
        raise RuntimeError("broken")

    replace_part(handler.queues, "_store", Mock(side_effect=RuntimeError("broken")))
    monkeypatch.setattr(handler, "_start", broken)
    release.set()
    await until(lambda: starts)
    await asyncio.sleep(0.2)
    assert len(starts) == 1
    # The hold is in the memory, so the end of a later turn does not start it either.
    assert queue_of(world).held
    world.script = finish_turn
    await world.desk().task
    await until(lambda: not live_turns.running(CHAT) and not handler.is_starting(CHAT))
    await asyncio.sleep(0.2)
    assert len(starts) == 1


@pytest.mark.parametrize("end", ["stopped", "failed"])
async def test_a_broken_store_still_holds_the_queue(world: World, end: str) -> None:
    """After a stop or an error nothing starts, also when the queue cannot be stored. The person lets it go on."""
    phone = await world.phone()
    release = asyncio.Event()

    async def script(_config: SessionConfig, _provider: _FakeProvider) -> AsyncIterator[Any]:
        """Work until the test releases the turn, then fail."""
        yield TextDelta("working")
        await release.wait()
        raise RuntimeError("the CLI broke")

    world.script = script
    await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    await put(phone, "two")
    handler = world.bridge.handlers["chats"]
    assert isinstance(handler, chats.Handler)
    store = handler.queues._store
    replace_part(handler.queues, "_store", Mock(side_effect=RuntimeError("broken")))
    [turn] = live_turns.running(CHAT)
    if end == "stopped":
        await phone.ask("chats.stop", chat=CHAT, turn=turn.id)
    else:
        release.set()
    await until(lambda: not live_turns.running(CHAT) and not handler.is_starting(CHAT))
    await asyncio.sleep(0.2)
    assert [row.content for row in world.messages() if row.role == "user"] == ["one"]
    assert (queue_of(world).held, [row.text for row in queue_of(world).messages]) == (True, ["two"])
    replace_part(handler.queues, "_store", store)
    world.script = finish_turn
    assert (await phone.ask("chats.resume_queue", chat=CHAT))["code"] == "ok"
    await until(lambda: [row.content for row in world.messages() if row.role == "user"] == ["one", "two"])


@pytest.mark.parametrize("command", ["chats.send", "chats.queue", "chats.resume_queue", "chats.send_queued"])
async def test_two_phones_start_one_turn(world: World, monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    """The first phone has the chat from its first step, also while the computer still reads its message."""
    phone, second = await world.phone(), await world.phone(other_phone(world.relay))
    handler = world.bridge.handlers["chats"]
    assert isinstance(handler, chats.Handler)
    waiting = chats.QueuedMessage(second.id, second.name, "waits", TurnSettings(model=MODEL))
    if command in ("chats.resume_queue", "chats.send_queued"):
        await handler.queues.change(CHAT, lambda _queue: chats.Queue(True, (waiting,)))
    read, reading, release = handler._message, asyncio.Event(), asyncio.Event()

    async def slow(context: Any) -> Any:
        """Hold the first phone after its check."""
        if context.body["text"] == "first":
            reading.set()
            await release.wait()
        return await read(context)

    monkeypatch.setattr(handler, "_message", slow)
    first = phone.command("chats.send", {"client_turn_id": "1", "text": "first"}, chat=CHAT)
    await asyncio.wait_for(reading.wait(), 10)
    bodies = {"chats.resume_queue": {}, "chats.send_queued": {"queued_message_id": waiting.id}}
    answer = await second.ask(command, bodies.get(command, {"client_turn_id": "2", "text": "waits"}), chat=CHAT)
    shown = {
        "chats.send": ("failed", "turn_running", []),
        "chats.queue": ("ok", "", ["queued_message_id"]),
        "chats.resume_queue": ("ok", "", []),
        "chats.send_queued": ("failed", "other_turn", []),
    }
    assert (answer["code"], answer["reason"], list(answer["body"])) == shown[command]
    await asyncio.sleep(0.05)
    assert world.messages() == []
    release.set()
    assert (await phone.result(first))["code"] == "ok"
    # What waits starts after the turn, if nothing holds it.
    texts = ["first", "waits"] if command in ("chats.queue", "chats.resume_queue") else ["first"]
    await until(lambda: len(world.messages()) == 2 * len(texts) and not live_turns.running(CHAT))
    assert [row.content for row in world.messages() if row.role == "user"] == texts


async def test_a_start_that_fails_lets_the_queue_go_on(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A phone let the queue go on while the text of another one started. That text fails, and the queue starts."""
    phone, second = await world.phone(), await world.phone(other_phone(world.relay))
    handler = world.bridge.handlers["chats"]
    assert isinstance(handler, chats.Handler)
    waiting = chats.QueuedMessage(second.id, second.name, "waits", TurnSettings(model=MODEL))
    await handler.queues.change(CHAT, lambda _queue: chats.Queue(True, (waiting,)))
    reading, release = asyncio.Event(), asyncio.Event()

    async def broken(_context: Any) -> Any:
        """Fail later."""
        reading.set()
        await release.wait()
        raise RuntimeError("broken")

    monkeypatch.setattr(handler, "_message", broken)
    first = phone.command("chats.send", {"client_turn_id": "1", "text": "first"}, chat=CHAT)
    await asyncio.wait_for(reading.wait(), 10)
    assert (await second.ask("chats.resume_queue", chat=CHAT))["code"] == "ok"
    release.set()
    assert (await phone.result(first))["code"] == "failed"
    await until(lambda: len(world.messages()) == 2 and not live_turns.running(CHAT))
    assert world.messages()[0].content == "waits"


async def test_the_files_of_a_message_stay_with_their_phone(world: World) -> None:
    """After an edit by another phone, only the phone that sent the files gets their ids, and they go away with it."""
    phone, second = await world.phone(), await world.phone(other_phone(world.relay))
    world.script = holding(asyncio.Event())
    await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    with Session(world.engine) as session, session.begin():
        session.add(
            ChatMediaModel(
                id="file-1",
                username=USER,
                filename="a.png",
                kind="image",
                mime_type="image/png",
                byte_size=1,
                data=b"x",
            )
        )
    replace_part(world.bridge.handlers["attachments"], "is_own_file", lambda owner, _file: owner == phone.id)
    named = [{"queued_message_id": await put(phone, text, media_ids=["file-1"])} for text in ("a", "b", "c")]
    for each in named:
        assert (await second.ask("chats.edit_queued", {**each, "text": "better"}, chat=CHAT))["code"] == "ok"
    # The second phone cannot send the file, so its take-back would lose it.
    assert (await second.ask("chats.take_back", named[0], chat=CHAT))["reason"] == "other_phone"
    for each in named[:2]:
        taken = await phone.ask("chats.take_back", each, chat=CHAT)
        assert taken["body"] == {"text": "better", "media_ids": ["file-1"]}
    [stored] = queue_of(world).messages
    assert chats.QueuedMessage.read(json.loads(json.dumps(stored.stored()))) == stored
    # The person removes the first phone. The text is from the second one, and the file is not.
    await on_thread(policy.remove_phone, world.engine, USER, phone.id)
    await on_thread(world.bridge.limits_changed)
    await until(lambda: queue_of(world).messages[0].media == ())
    assert queue_of(world).messages[0].text == "better"
    assert (await second.ask("chats.take_back", named[2], chat=CHAT))["body"] == {"text": "better"}


@pytest.mark.parametrize("way", ["end", "off"])
async def test_a_crash_never_loses_an_unread_text(world: World, monkeypatch: pytest.MonkeyPatch, way: str) -> None:
    """The text is in the queue before its turn forgets it. A start after a stop between the two has it one time."""
    phone = await world.phone()
    release = asyncio.Event()
    world.script = holding(release)
    sent = await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    steer = await phone.ask("chats.steer", {"text": "also this"}, chat=CHAT, turn=sent["body"]["turn_id"])
    assert steer["code"] == "ok"
    turn = await world.turn()
    handler = world.bridge.handlers["chats"]
    assert isinstance(handler, chats.Handler)
    store, seen = handler.queues._store, []

    def looks(*args: Any) -> None:
        """Look at the turn before and after the store of the queue."""
        seen.append("unread_steers" in (world.messages()[0].router_metadata or {}))
        store(*args)
        seen.append("unread_steers" in (world.messages()[0].router_metadata or {}))

    replace_part(handler.queues, "_store", looks)
    if way == "end":
        turn.stop()
    else:
        await world.change(enabled=False)
    await until(lambda: queue_of(world).messages and seen)
    await until(lambda: "unread_steers" not in (world.messages()[0].router_metadata or {}))
    assert seen[:2] == [True, True]
    release.set()
    await until(lambda: not live_turns.running(CHAT))


@pytest.mark.parametrize("what", ["delivered", "given back", "never given back"])
async def test_a_text_that_a_turn_holds_at_its_end(world: World, monkeypatch: pytest.MonkeyPatch, what: str) -> None:
    """The agent has the first text, or the turn gives it back late. No text is lost, and none runs two times."""
    monkeypatch.setattr(chats, "CLAIM_SECONDS", 0.3 if what == "never given back" else 10.0)
    release = asyncio.Event()
    world.script = holding(release)
    phone = await world.phone()
    sent = await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    for text in ("first", "second"):
        steer = await phone.ask("chats.steer", {"text": text}, chat=CHAT, turn=sent["body"]["turn_id"])
        assert steer["code"] == "ok"
    turn, store = await world.turn(), chats.get_steer_store()
    # The turn takes the text, and ends before it says so.
    taken = await on_thread(store.take, USER, turn.steer_key, [next(iter(turn.steer_ids))])
    assert [text for _, text in taken] == ["first"]
    if what == "delivered":
        await on_thread(store.mark_delivered, USER, turn.steer_key, taken)
    if what == "never given back":
        # Without a stop the queue goes on by itself, but nobody knows whether the agent has the first text.
        release.set()
    else:
        turn.stop()
    await until(lambda: not live_turns.running(CHAT))
    if what == "given back":
        await asyncio.sleep(0.2)
        assert queue_of(world).messages == ()
        await on_thread(store.return_unread, USER, turn.steer_key, taken)
    handler = world.bridge.handlers["chats"]
    assert isinstance(handler, chats.Handler)
    await until(lambda: not handler.is_starting(CHAT))
    texts = ["second"] if what == "delivered" else ["first", "second"]
    assert (queue_of(world).held, [message.text for message in queue_of(world).messages]) == (True, texts)
    assert "unread_steers" not in (world.messages()[0].router_metadata or {})
    assert turn.steer_ids == {}
    assert [row.content for row in world.messages() if row.role == "user"] == ["one"]


@pytest.mark.parametrize("first_end", ["waits for the first text", "writes the queue", "is over"])
async def test_a_text_that_comes_after_the_end_of_its_turn(
    world: World, monkeypatch: pytest.MonkeyPatch, first_end: str
) -> None:
    """The post of the second text ends after the turn. Both texts go to the queue in their order."""
    monkeypatch.setattr(chats, "CLAIM_SECONDS", 1.0)
    release, is_ended = asyncio.Event(), threading.Event()
    world.script = holding(release)
    phone = await world.phone()
    sent = await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    turn, store, post = await world.turn(), chats.get_steer_store(), chats.get_steer_store().post
    where = {"chat": CHAT, "turn": sent["body"]["turn_id"]}
    assert (await phone.ask("chats.steer", {"text": "first"}, **where))["code"] == "ok"
    if first_end == "waits for the first text":
        taken = await on_thread(store.take, USER, turn.steer_key, list(turn.steer_ids))
        assert [text for _, text in taken] == ["first"]
    handler = world.bridge.handlers["chats"]
    assert isinstance(handler, chats.Handler)
    change, is_writing, may_write = handler.queues.change, asyncio.Event(), asyncio.Event()

    async def slow_change(*args: Any) -> Any:
        """Hold the first write of the queue."""
        if not is_writing.is_set():
            is_writing.set()
            await may_write.wait()
        return await change(*args)

    if first_end == "writes the queue":
        monkeypatch.setattr(handler.queues, "change", slow_change)
    is_posting = asyncio.Event()
    loop = asyncio.get_running_loop()

    def late_post(*args: str) -> str:
        """Store the text only after the turn ended."""
        loop.call_soon_threadsafe(is_posting.set)
        assert is_ended.wait(10)
        return post(*args)

    monkeypatch.setattr(store, "post", late_post)
    second = asyncio.create_task(phone.ask("chats.steer", {"text": "second"}, **where))
    await asyncio.wait_for(is_posting.wait(), 10)
    turn.stop()
    await until(lambda: not live_turns.running(CHAT))
    if first_end == "waits for the first text":
        await asyncio.sleep(0.2)
    elif first_end == "writes the queue":
        await asyncio.wait_for(is_writing.wait(), 10)
    else:
        await until(lambda: [message.text for message in queue_of(world).messages] == ["first"])
        await until(lambda: not handler.is_starting(CHAT))
    is_ended.set()
    assert (await second)["code"] == "ok"
    await asyncio.sleep(0.2)
    may_write.set()
    await until(lambda: not handler.is_starting(CHAT))
    assert [message.text for message in queue_of(world).messages] == ["first", "second"]
    assert turn.steer_ids == {}


@pytest.mark.parametrize("is_queued", [False, True])
async def test_a_start_finds_an_unread_text_of_an_ended_turn(world: World, is_queued: bool) -> None:
    """The app stopped after the reply was stored. The text goes to the queue one time, and the turn is not lost."""
    phone = await world.phone()
    await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    await until(lambda: len(world.messages()) == 2 and not live_turns.running(CHAT))
    text = chats.QueuedMessage(phone.id, phone.name, "also this", TurnSettings(model=MODEL)).stored()
    with Session(world.engine) as session, session.begin():
        first = session.scalars(select(AgentMessageModel).order_by(AgentMessageModel.id)).first()
        assert first is not None
        first.router_metadata = {**(first.router_metadata or {}), "unread_steers": [text]}
        first.created_at = datetime(2026, 1, 1, tzinfo=UTC)
        if is_queued:
            session.add(RemoteControlQueueModel(conversation_id=CHAT, username=USER, held=False, messages=[text]))
    assert restart_module.end_lost_turns(world.engine, USER) == set()
    [row] = world.rows(RemoteControlQueueModel)
    assert (row.held, row.messages) == (True, [text])
    assert not {"unread_steers", "lost"} & (world.messages()[0].router_metadata or {}).keys()


async def test_an_edit_makes_the_message_the_phones_own(world: World) -> None:
    """The text and the device change, the settings and the files stay, and each follower gets the full queue."""
    phone, second = await world.phone(), await world.phone(other_phone(world.relay))
    release = asyncio.Event()
    world.script = holding(release)
    await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    with Session(world.engine) as session, session.begin():
        for file in ("file-1", "file-2"):
            session.add(
                ChatMediaModel(
                    id=file,
                    username=USER,
                    filename=f"{file}.png",
                    kind="image",
                    mime_type="image/png",
                    byte_size=1,
                    data=b"x",
                )
            )
    replace_part(world.bridge.handlers["attachments"], "is_own_file", lambda *_: True)
    message_id = await put(phone, "two", media_ids=["file-1"])
    opened = (await second.ask("chats.open", chat=CHAT))["body"]
    follow = {"log_id": opened["log_id"], "after": opened["last_event_id"]}
    await second.ask("chats.follow", follow, chat=CHAT)
    edit = {"queued_message_id": message_id, "text": "better"}
    assert (await second.ask("chats.edit_queued", edit, chat=CHAT))["code"] == "ok"
    [shown] = (await second.event("chat.queue"))["queue"]["messages"]
    assert (shown["text"], shown["from_device"], shown["media_names"]) == ("better", second.name, ["file-1.png"])
    await second.ask("chats.edit_queued", {**edit, "media_ids": ["file-2"]}, chat=CHAT)
    assert (await second.event("chat.queue"))["queue"]["messages"][0]["media_names"] == ["file-2.png"]
    # The files go back only to the phone that sent them.
    named = {"queued_message_id": message_id}
    assert (await phone.ask("chats.take_back", named, chat=CHAT))["reason"] == "other_phone"
    taken = await second.ask("chats.take_back", named, chat=CHAT)
    assert taken["body"] == {"text": "better", "media_ids": ["file-2"]}
    message_id = await put(phone, "three", media_ids=["file-1"])
    taken = await phone.ask("chats.take_back", {"queued_message_id": message_id}, chat=CHAT)
    assert taken["body"] == {"text": "three", "media_ids": ["file-1"]}


async def test_the_queue_has_a_limit(world: World) -> None:
    """The phone hears that no more messages fit."""
    phone = await world.phone()
    world.script = holding(asyncio.Event())
    await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    for number in range(20):
        await put(phone, str(number))
    full = await phone.ask("chats.queue", {"client_turn_id": "x", "text": "x"}, chat=CHAT)
    assert (full["code"], full["reason"]) == ("failed", "queue_full")


async def test_the_message_keeps_the_account_of_the_cli(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The desk can move the chat to another account before the message starts."""
    # Only for the handler: the running turn reads the real accounts, and would end at once with this one.
    accounts = SimpleNamespace(recorded=lambda provider, _folder: f"account-of-{provider}")
    monkeypatch.setattr(chats, "cli_accounts", accounts)
    monkeypatch.setattr(chats, "is_host_cli_model", lambda _model: True)
    phone = await world.phone()
    world.script = holding(asyncio.Event())
    await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    await put(phone, "two")
    [message] = queue_of(world).messages
    assert message.settings.account == "account-of-fake"
    assert message.settings.request_fields()["cli_account"] == "account-of-fake"


async def test_stop_says_when_the_cli_still_works(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A CLI that ignores the stop gives "stopping", and the chat works until its task ended."""
    monkeypatch.setattr(chats, "STOP_SECONDS", 0.2)
    phone = await world.phone()
    done = asyncio.Event()

    async def stubborn(_config: SessionConfig, _provider: _FakeProvider) -> AsyncIterator[Any]:
        """Work on after the stop."""
        yield TextDelta("working")
        while not done.is_set():
            with contextlib.suppress(asyncio.CancelledError):
                await done.wait()

    world.script = stubborn
    monkeypatch.setattr("core.async_tasks.CANCEL_WAIT_SECONDS", 0.05)
    sent = await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    turn = await world.turn()
    await until(lambda: turn.last_event == "message_patch")
    turn_id = sent["body"]["turn_id"]
    try:
        assert (await phone.ask("chats.stop", chat=CHAT, turn=turn_id))["body"] == {"state": "stopping"}
        await asyncio.sleep(0.3)
        opened = (await phone.ask("chats.open", chat=CHAT))["body"]
        assert (opened["chat"]["state"], opened["turn"]["turn_id"]) == ("working", turn.id)
        refused = await phone.ask("chats.send", {"client_turn_id": "2", "text": "x"}, chat=CHAT)
        assert refused["reason"] == "turn_running"
        # The computer stays awake for the CLI, also after the stream of the turn ended.
        await until(lambda: not turn_runs())
        assert (await desk_answers(world.app, "/local/remote-control", method="GET"))[1]["turn_running"] is True
    finally:
        done.set()
    await until(lambda: not live_turns.running(CHAT))
    assert (await desk_answers(world.app, "/local/remote-control", method="GET"))[1]["turn_running"] is False
    # Nothing lives any more, so the wish of the person is true.
    assert (await phone.ask("chats.stop", chat=CHAT, turn=turn_id))["body"] == {"state": "stopped"}


async def test_a_late_stop_does_not_end_the_next_turn(world: World) -> None:
    """A stop and a steer name their turn."""
    phone = await world.phone()
    world.script = holding(asyncio.Event())
    await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    for command, body in (("chats.stop", {}), ("chats.steer", {"text": "x"})):
        wrong = await phone.ask(command, body, chat=CHAT, turn="old-turn")
        assert (wrong["code"], wrong["reason"]) == ("failed", "other_turn")
    assert len(live_turns.running(CHAT)) == 1


async def test_a_steer_that_nobody_read_is_the_next_message(world: World) -> None:
    """A text for the running turn goes to its key. When the turn ends before it reads it, it starts the next turn."""
    release = asyncio.Event()
    world.script = holding(release)
    phone = await world.phone()
    sent = await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    turn_id = sent["body"]["turn_id"]
    wrong = await phone.ask("chats.steer", {"text": "x"}, chat=CHAT, turn="another-turn")
    assert (wrong["code"], wrong["reason"]) == ("failed", "other_turn")
    assert (await phone.ask("chats.steer", {"text": "also this"}, chat=CHAT, turn=turn_id))["code"] == "ok"
    turn = await world.turn()
    assert turn.steer_device("also this") == phone.name
    world.script = finish_turn
    release.set()
    await until(lambda: len(world.messages()) == 4)
    assert world.messages()[2].content == "also this"


async def test_a_refused_steer_leaves_nothing(world: World) -> None:
    """A text that the running turn cannot take stays nowhere, so the same text of the desk has no phone name."""
    phone = await world.phone()
    world.script = holding(asyncio.Event())
    world.desk()
    turn = await world.turn()
    answer = await phone.ask("chats.steer", {"text": "x" * 30_000}, chat=CHAT, turn=turn.id)
    assert answer["reason"] == "too_long"
    assert (turn.steer_device("x" * 30_000), turn.steer_ids) == (None, {})


async def test_compact_is_only_for_a_waiting_chat_on_a_skynet_model(world: World) -> None:
    """A CLI compacts its own chat, and a chat that works refuses the command."""
    phone = await world.phone()
    await world.desk().task
    await until(lambda: not live_turns.running(CHAT))
    assert (await phone.ask("chats.compact", chat=CHAT))["reason"] == "not_for_cli"
    calls: list[Any] = []

    async def compact(username: str, chat_id: str, chosen: TurnSettings) -> str:
        """Note the call."""
        calls.append((username, chat_id, chosen.model))
        return "" if len(calls) == 1 else "nothing_to_compact"

    routes = world.bridge._agent_routes()
    world.bridge.attach_agent(replace(routes, compact=compact))
    controls = world.bridge.handlers["controls"]
    replace_part(controls, "settings", lambda _chat: TurnSettings(model="skynet-model"))
    assert (await phone.ask("chats.compact", chat=CHAT))["code"] == "ok"
    assert (await phone.ask("chats.compact", chat=CHAT))["reason"] == "nothing_to_compact"
    assert calls[0] == (USER, CHAT, "skynet-model")


async def test_a_compaction_does_not_hold_the_other_commands_of_the_phone(world: World) -> None:
    """A compaction can take two minutes, and the phone still opens its chats and gets its own result."""
    phone = await world.phone()
    await world.desk().task
    await until(lambda: not live_turns.running(CHAT))
    began, go = asyncio.Event(), asyncio.Event()

    async def compact(_username: str, _chat_id: str, _chosen: TurnSettings) -> str:
        """Wait for the test."""
        began.set()
        await go.wait()
        return ""

    world.bridge.attach_agent(replace(world.bridge._agent_routes(), compact=compact))
    controls = world.bridge.handlers["controls"]
    replace_part(controls, "settings", lambda _chat: TurnSettings(model="skynet-model"))
    compaction = phone.command("chats.compact", chat=CHAT)
    await began.wait()
    try:
        assert (await phone.ask("chats.open", chat=CHAT))["code"] == "ok"
        assert (await phone.ask("chats.compact", chat=CHAT))["reason"] == "busy"
    finally:
        go.set()
    assert (await phone.result(compaction))["code"] == "ok"


async def waiting_approval(world: World, phone: FakePhone) -> dict[str, Any]:
    """Start a desk turn that asks, and read the request on the phone.

    Args:
        world: The computer.
        phone: The phone.

    Returns:
        The request.
    """
    world.script = asks
    world.desk()
    turn = await world.turn()
    await until(lambda: turn.approvals)
    opened = await phone.ask("chats.open", chat=CHAT)
    assert opened["body"]["chat"]["state"] == "needs_you"
    [approval] = opened["body"]["approvals"]
    return approval


def answer_ids(approval: dict[str, Any]) -> dict[str, Any]:
    """Name a request in a command.

    Args:
        approval: The request.

    Returns:
        The ids.
    """
    return {"chat": CHAT, "turn": approval["turn_id"], "call": approval["call_id"]}


async def test_settings_from_before_a_pause_of_phone_control_do_not_come_back(world: World) -> None:
    """The desk chose a narrower mode while phone control was off, so the phone does not get the old wide one."""
    await world.change(max_mode="auto", full_access=True)
    await world.desk(mode="full_access", reasoning_effort="high").task
    await until(lambda: not live_turns.running(CHAT))
    await world.change(enabled=False)
    await world.desk(text="narrower").task
    await world.change(enabled=True)
    phone = await world.phone()
    assert (await phone.ask("chats.send", {"client_turn_id": "t", "text": "from the phone"}, chat=CHAT))["code"] == "ok"
    await until(lambda: len(world.calls) == 3)
    assert world.calls[-1]["trust_mode"] == "supervised"


@pytest.mark.parametrize(
    ("content", "metadata"),
    [("more", {"steer": True}), ("daily", {"scheduled": {"id": "s", "title": "Daily"}}), (WAKE_MARK, {})],
)
async def test_a_row_that_no_person_started_keeps_the_settings_of_the_chat(
    world: World, content: str, metadata: dict[str, Any]
) -> None:
    """A steer, a schedule and a wake turn store no settings, and the last ones of the person stay."""
    await world.phone()
    await world.desk(mode="auto").task
    with Session(world.engine) as session, session.begin():
        session.add(AgentMessageModel(conversation_id=CHAT, role="user", content=content, router_metadata=metadata))
    assert world.bridge._topics.stored_settings(CHAT).mode.value == "auto"


@pytest.mark.parametrize("queued", [False, True])
async def test_a_text_that_waits_for_the_chat_does_not_hold_the_other_commands_of_the_phone(
    world: World, monkeypatch: pytest.MonkeyPatch, queued: bool
) -> None:
    """A desk turn can hold the chat before anyone sees it. The phone can still answer its request."""
    phone = await world.phone()
    other = await world.phone(other_phone(world.relay))
    if queued:
        release = asyncio.Event()
        world.script = holding(release)
        window = world.desk()
        await world.turn()
        assert (await phone.ask("chats.queue", {"client_turn_id": "t", "text": "one"}, chat=CHAT))["code"] == "ok"
        [message] = queue_of(world).messages
        assert (await phone.ask("chats.stop", chat=CHAT, turn=(await world.turn()).id))["code"] == "ok"
        await window.task
        # The chat still holds its lock for a moment after the turn ends.
        chat_handler: Any = world.bridge.handlers["chats"]
        await until(lambda: not live_turns.running(CHAT) and not chat_handler._busy.get(CHAT))
    loop, began, go = asyncio.get_running_loop(), asyncio.Event(), threading.Event()

    def left_account(_req: Any) -> None:
        """Hold the lock of the chat until the test goes on."""
        loop.call_soon_threadsafe(began.set)
        go.wait(10)

    monkeypatch.setattr(agent_mod, "_left_account_provider", left_account)
    world.script = asks
    world.desk()
    await began.wait()
    if queued:
        waiting = phone.command("chats.send_queued", {"queued_message_id": message.id}, chat=CHAT)
    else:
        waiting = phone.command("chats.send", {"client_turn_id": "t", "text": "one"}, chat=CHAT)
    handler: Any = world.bridge.handlers["chats"]
    await until(lambda: handler._busy[CHAT])
    go.set()
    turn = await world.turn()
    await until(lambda: turn.approvals)
    [approval] = (await other.ask("chats.open", chat=CHAT))["body"]["approvals"]
    behind = await phone.ask("chats.queue", {"client_turn_id": "u", "text": "two"}, chat=CHAT)
    assert behind["code"] == "ok"
    world.script = finish_turn
    ids = answer_ids(approval)
    answered = await phone.ask("chats.approve", {"request_hash": approval_hash(approval)}, **ids)
    assert answered["code"] == "ok"
    assert (await phone.result(waiting))["code"] == "ok"
    # A queue that a stop holds stays held after one of its messages went.
    texts = ["one"] if queued else ["one", "two"]
    await until(lambda: [row.content for row in world.messages() if row.role == "user"][-len(texts):] == texts)
    await until(lambda: [item.text for item in queue_of(world).messages] == (["two"] if queued else []))


async def test_the_phone_approves_what_it_shows(world: World) -> None:
    """The request has all texts and the folder. A wrong hash does not approve, the right one does one time."""
    phone = await world.phone()
    approval = await waiting_approval(world, phone)
    assert approval["title"] == "Remove the build"
    assert (approval["detail"], approval["reason"], approval["folder_name"]) == ("rm -rf build", "clean", "project")
    assert json.loads(approval["arguments"]) == {"command": "rm -rf build"}
    ids = answer_ids(approval)
    for wrong in ({**approval, "detail": "ls"}, {**approval, "arguments": approval["arguments"] + " "}):
        refused = await phone.ask("chats.approve", {"request_hash": approval_hash(wrong)}, **ids)
        assert refused["code"] == "request_changed"
    assert world.factory.sessions[0].answers == {}
    good = {"request_hash": approval_hash(approval)}
    other_turn = await phone.ask("chats.approve", good, **{**ids, "turn": "t"})
    assert other_turn["code"] == "not_waiting"
    assert (await phone.ask("chats.approve", good, **ids))["code"] == "ok"
    await until(lambda: not live_turns.running(CHAT))
    assert world.factory.sessions[0].answers == {"r1": ApprovalDecision.ACCEPT}
    late = await phone.ask("chats.approve", good, **ids)
    assert (late["code"], late["message"]) == ("not_waiting", "Already answered or expired.")
    assert world.rows(AgentApprovalModel) == []


async def test_a_later_handler_can_approve_for_the_session(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The handler of the controls gets the hooks of the turns, and approves with the same check for the session."""
    monkeypatch.setitem(requests._SESSION_REACH, "fake", "kind")
    seen: list[Any] = []
    controls = world.bridge.handlers["controls"]
    replace_part(controls, "desk_message", lambda chat, request: seen.append((chat, request.trust_mode)))
    replace_part(controls, "turn_ended", lambda turn: seen.append(turn.chat_id))

    def for_session(context: Any) -> Result:
        """Approve for the session, and note the mode in the log."""
        context.detail["mode"] = context.running_mode.value if context.running_mode else ""
        return approve(context, "conversation")

    world.bridge._commands["controls.approve_session"] = for_session
    await world.change(session_approval=True)
    phone = await world.phone()
    approval = await waiting_approval(world, phone)
    ids = answer_ids(approval)
    wrong = await phone.ask("controls.approve_session", {"request_hash": "A" * 43}, **ids)
    assert wrong["code"] == "request_changed"
    good = {"request_hash": approval_hash(approval)}
    assert (await phone.ask("controls.approve_session", good, **ids))["code"] == "ok"
    await until(lambda: not live_turns.running(CHAT))
    assert world.factory.sessions[0].answers == {"r1": ApprovalDecision.ACCEPT_FOR_SESSION}
    assert seen == [(CHAT, "supervised"), CHAT]
    assert (await phone.ask("controls.approve_session", good, **ids))["code"] == "not_waiting"
    details = [row.detail for row in world.rows(RemoteControlCommandModel) if row.command == "controls.approve_session"]
    assert details[0] == {"mode": "supervised"}


async def test_two_phones_answer_and_one_wins(world: World) -> None:
    """Of two answers at one time one is taken, and the other phone and the desk see who answered."""
    phones = [
        await world.phone(),
        await world.phone(
            FakePhone(
                world.relay,
                "Second phone",
                ec.generate_private_key(ec.SECP256R1()),
                ec.generate_private_key(ec.SECP256R1()),
            )
        ),
    ]
    world.script = asks
    for phone in phones:
        opened = await phone.ask("chats.open", chat=CHAT)
        await phone.ask("chats.follow", {"log_id": opened["body"]["log_id"]}, chat=CHAT)
    window = world.desk()
    approvals = [(await phone.event("chat.approval"))["approval"] for phone in phones]
    assert approvals[0] == approvals[1]
    ids = answer_ids(approvals[0])
    sent = [
        phones[0].command("chats.approve", {"request_hash": approval_hash(approvals[0])}, **ids),
        phones[1].command("chats.deny", {}, **ids),
    ]
    codes = [(await phone.result(command))["code"] for phone, command in zip(phones, sent, strict=True)]
    assert sorted(codes) == ["not_waiting", "ok"]
    winner = phones[codes.index("ok")]
    for phone in phones:
        answered = await phone.event("chat.answered")
        assert (answered["device"], answered["expired"]) == (winner.name, False)
    await asyncio.wait_for(window.task, 10)
    assert f'"answered_by": "{winner.name}"' in window.text
    assert test_chat_stream_contract._problems(test_chat_stream_contract._frames(window.text)) == []
    taken = ApprovalDecision.ACCEPT if winner is phones[0] else ApprovalDecision.DECLINE
    assert world.factory.sessions[0].answers == {"r1": taken}
    assert world.rows(AgentApprovalModel) == []


async def _collect(turn: Any) -> list[dict[str, Any]]:
    """Follow a turn to its end, as the window does.

    Args:
        turn: The turn.

    Returns:
        The events.
    """
    found = []
    async with aclosing(await turn_events._join(turn_events.turn_log_store(), turn.log_id, None)) as stream:
        async for text in stream:
            lines = dict(line.split(": ", 1) for line in text.splitlines() if ": " in line[1:])
            if lines:
                found.append({"event": lines["event"], "data": json.loads(lines["data"])})
    return found


async def test_the_desk_answers_first(world: World) -> None:
    """After an answer at the desk, the phone hears that nothing waits and sees the computer as the device."""
    phone = await world.phone()
    approval = await waiting_approval(world, phone)
    opened = await phone.ask("chats.open", chat=CHAT)
    follow = {"log_id": opened["body"]["log_id"], "after": opened["body"]["last_event_id"]}
    await phone.ask("chats.follow", follow, chat=CHAT)
    call_id = approval["call_id"]
    turn = await world.turn()
    window = asyncio.create_task(_collect(turn))
    await asyncio.sleep(0)
    path = "/optimizations/generalist-agent/confirm"
    assert (await desk_answers(world.app, path, {"call_id": call_id, "approved": False}))[0] == 200
    late = await phone.ask("chats.approve", {"request_hash": approval_hash(approval)}, **answer_ids(approval))
    assert late["code"] == "not_waiting"
    assert (await phone.event("chat.answered"))["device"] == "computer"
    # The window and the stored reply name only a phone, because a phone can have the name "computer".
    assert "answered_by" not in json.dumps(await asyncio.wait_for(window, 10))
    _, detail = await desk_answers(world.app, f"/agent/conversations/{CHAT}", method="GET")
    assert detail["messages"][-1]["answers"] is None


async def test_a_phone_that_comes_later_gets_the_request(world: World) -> None:
    """A phone that connects 12 minutes after a request started gets it in the snapshot and can answer it."""
    await until(lambda: world.bridge.connection == "online")
    world.script = asks
    window = world.desk()
    turn = await world.turn()
    await until(lambda: turn.approvals)
    await window.close()
    turn.asked = {call: (at - 12 * 60, title) for call, (at, title) in turn.asked.items()}
    turn.started_at -= 12 * 60 * 1000
    phone = await world.phone()
    [approval] = (await phone.ask("chats.open", chat=CHAT))["body"]["approvals"]
    good = {"request_hash": approval_hash(approval)}
    assert (await phone.ask("chats.approve", good, **answer_ids(approval)))["code"] == "ok"
    await until(lambda: not live_turns.running(CHAT))
    assert turn.answered == {approval["call_id"]: phone.name}
    # A reload of the window shows the answer too.
    _, detail = await desk_answers(world.app, f"/agent/conversations/{CHAT}", method="GET")
    assert detail["messages"][-1]["answers"] == [
        {
            "id": approval["call_id"],
            "kind": "approval",
            "title": "Remove the build",
            "approved": True,
            "answered_by": phone.name,
        }
    ]
    late_desk = {"call_id": approval["call_id"], "approved": False}
    answered = await desk_answers(world.app, "/optimizations/generalist-agent/confirm", late_desk)
    assert answered == (200, {"resolved": False})
    assert world.rows(AgentApprovalModel) == []


async def test_deny_can_stop_the_turn(world: World) -> None:
    """Deny works with the device key, and with ``stop_turn`` the turn ends."""
    phone = await world.phone()
    approval = await waiting_approval(world, phone)
    assert (await phone.ask("chats.deny", {"stop_turn": True}, **answer_ids(approval)))["code"] == "ok"
    await until(lambda: not live_turns.running(CHAT))
    assert world.factory.sessions[0].answers.get("r1") in (None, ApprovalDecision.DECLINE)


async def test_an_approval_in_a_wider_turn_is_refused(world: World) -> None:
    """A phone cannot approve for a turn above the limit, but it can deny."""
    phone = await world.phone()
    world.script = asks
    world.desk(mode="auto")
    turn = await world.turn()
    [approval] = (await until(lambda: turn.approvals)).values()
    ids = answer_ids(approval)
    assert (await phone.ask("chats.approve", {"request_hash": approval_hash(approval)}, **ids))["code"] == "not_allowed"
    assert (await phone.ask("chats.deny", **ids))["code"] == "ok"


async def test_a_request_that_is_too_large_stays_at_the_desk(world: World) -> None:
    """A request above the limit arrives cut and marked, and the computer refuses to approve it."""

    async def asks_much(_config: SessionConfig, provider: _FakeProvider) -> AsyncIterator[Any]:
        """Ask for a long command."""
        yield ApprovalRequested("r1", "command", "Long", "x" * 30_000, {"command": "x"})
        await provider.answered.wait()
        yield TurnCompleted(resume_id="s", stop_reason="end_turn")

    phone = await world.phone()
    world.script = asks_much
    world.desk()
    turn = await world.turn()
    await until(lambda: turn.approvals)
    [shown] = (await phone.ask("chats.open", chat=CHAT))["body"]["approvals"]
    assert (shown["complete"], len(shown["detail"])) == (False, 5_000)
    for value in (shown, turn.approvals[shown["call_id"]]):
        answer = await phone.ask("chats.approve", {"request_hash": approval_hash(value)}, **answer_ids(shown))
        assert answer["code"] == "too_large_to_show"
    assert (await phone.ask("chats.deny", **answer_ids(shown)))["code"] == "ok"


async def one_question(got: list[Any], _config: SessionConfig, provider: Any) -> AsyncIterator[Any]:
    """Ask one question, and keep the answers.

    Args:
        got: Gets the answers.
        _config: The settings of the session.
        provider: The fake CLI.

    Yields:
        The events of the turn.
    """
    answered = asyncio.Event()

    async def respond(_request_id: str, answers: Any) -> None:
        """Keep the answers."""
        got.append(answers)
        answered.set()

    provider.respond_input = respond
    yield UserInputRequested(
        "q1", (InputQuestion("Which one?", "Which one?", options=(InputOption("a"), InputOption("b"))),)
    )
    await answered.wait()
    yield TurnCompleted(resume_id="s", stop_reason="end_turn")


async def test_the_phone_answers_a_question(world: World) -> None:
    """A question of the CLI arrives in the snapshot, and one answer of the phone goes to the CLI."""
    got: list[Any] = []

    phone = await world.phone()
    world.script = partial(one_question, got)
    window = world.desk()
    turn = await world.turn()
    await until(lambda: turn.questions)
    [question] = (await phone.ask("chats.open", chat=CHAT))["body"]["questions"]
    assert question["questions"][0]["options"] == [
        {"label": "a", "description": ""},
        {"label": "b", "description": ""},
    ]
    ids = answer_ids(question)
    wrong: list[tuple[str, list[dict[str, Any]]]] = [
        ("unknown_question", [{"question_id": "Other?", "values": ["a"]}]),
        ("answer_missing", []),
        ("one_answer_only", [{"question_id": "Which one?", "values": ["a", "b"]}]),
    ]
    for reason, answers in wrong:
        refused = await phone.ask("chats.answer", {"answers": answers, "skipped": False}, **ids)
        assert (refused["code"], refused["reason"]) == ("request_changed", reason)
    # Nothing is lost: the question still waits.
    assert (turn.questions.keys(), got) == ({question["call_id"]}, [])
    assert (await phone.ask("chats.answer", {"answers": [], "skipped": True}, **ids))["reason"] == "not_skippable"
    body = {"answers": [{"question_id": "Which one?", "values": ["b"]}], "skipped": False}
    assert (await phone.ask("chats.answer", body, **ids))["code"] == "ok"
    assert (await phone.ask("chats.answer", body, **ids))["code"] == "not_waiting"
    await asyncio.wait_for(window.task, 10)
    assert got == [{"Which one?": ["b"]}]
    # The desk that answers just after gets its own status, so its answer does not become the next message.
    late = {"call_id": question["call_id"], "answers": {"Which one?": ["a"]}}
    path = "/optimizations/generalist-agent/input"
    assert (await desk_answers(world.app, path, late))[0] == 409
    assert (await desk_answers(world.app, path, {**late, "call_id": "nobody"}))[0] == 404
    assert f'"answered_by": "{phone.name}"' in window.text
    assert test_chat_stream_contract._problems(test_chat_stream_contract._frames(window.text)) == []


async def test_a_refused_answer_leaves_the_question_open() -> None:
    """The check of a phone runs under the lock of the registry, and only while the question waits."""
    questions = generalist.UserInputRegistry()
    waits = questions.register("c", USER)
    asked: list[str] = []

    def refuse() -> None:
        """Refuse the answer."""
        asked.append("refuse")
        raise LookupError

    with pytest.raises(LookupError):
        questions.resolve("c", USER, {"q": ["a"]}, refuse)
    assert not waits.done()
    assert questions.resolve("c", USER, {"q": ["a"]}, lambda: asked.append("take")) == "resolved"
    assert await waits == {"q": ["a"]}
    # The desk can repeat its answer after a lost response. A phone has its log for that.
    assert questions.resolve("c", USER, {"q": ["a"]}) == "resolved"
    assert questions.resolve("c", USER, {"q": ["a"]}, refuse) == "unknown"
    assert asked == ["refuse", "take"]


async def test_the_subagent_of_a_request_reaches_the_phone(world: World) -> None:
    """The handler of the tasks can name the subagent, live and in the snapshot."""

    def name_card(_turn: Any, card: dict[str, Any]) -> dict[str, Any]:
        """Name the parent."""
        return {**card, "data": {**card["data"], "subagent": {"id": card["data"]["parent_id"], "name": "Tester"}}}

    replace_part(world.bridge.handlers["tasks"], "name_card", name_card)
    turn = LiveTurn(chat_id=CHAT, username=USER, settings=TurnSettings(), end=TurnEnd(detached=True))
    world.bridge._topics.chat_feed(CHAT)

    async def source() -> AsyncIterator[dict[str, Any]]:
        """Ask for a subagent."""
        yield {"event": "pending_approval", "data": {"id": "c", "tool": "exec_command", "parent_id": "sub-1"}}

    await until(lambda: live_turns.name_card is not None)
    [shown] = [item async for item in live_turns.tap(turn, source())]
    assert shown["data"]["subagent"] == {"id": "sub-1", "name": "Tester"}
    assert "subagent" in test_chat_stream_contract._SCHEMA["$defs"][shown["event"]]["properties"]
    assert turn.approvals["c"]["subagent"] == {"id": "sub-1", "name": "Tester"}
    feed = world.bridge._topics.chat_feed(CHAT)
    events = feed.read(0, 0) or []
    assert events[-1]["approval"]["subagent"]["name"] == "Tester"


async def test_a_repeat_does_not_run_again_after_a_restart(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The first result comes again, a changed text is refused, and after a restart in the middle nothing runs."""
    phone = await world.phone()
    body, command_id = {"client_turn_id": "t", "text": "one"}, b"i" * 16
    first = await phone.ask("chats.send", body, command_id=command_id, chat=CHAT)
    await until(lambda: len(world.messages()) == 2)
    # A restart of the backend: another process id in the log, a new bridge, a new session.
    await world.bridge.stop()
    monkeypatch.setattr(command_log, "_RUN_ID", "after-the-restart")
    second = Bridge(world.engine, world.store, world.relay, first_delay=0.01, make_listener=None)
    second.attach_agent(world.bridge._agent_routes())
    await second.start()
    world.bridge = second
    await until(lambda: second.connection == "online")
    await phone.connect()
    again = await phone.ask("chats.send", body, command_id=command_id, chat=CHAT)
    assert (again["code"], again["repeated"], again["body"]) == ("ok", True, first["body"])
    changed = await phone.ask("chats.send", {**body, "text": "two"}, command_id=command_id, chat=CHAT)
    assert changed["code"] == "command_changed"
    with Session(world.engine) as session, session.begin():
        row = session.scalars(select(RemoteControlCommandModel)).first()
        assert row is not None
        row.finished_at = row.result = None
        row.run_id = "before-the-restart"
    unknown = await phone.ask("chats.send", body, command_id=command_id, chat=CHAT)
    assert unknown["code"] == "result_unknown"
    assert len(world.calls) == 1


async def test_the_answer_of_a_first_run_has_no_limit(world: World) -> None:
    """A repeat and a question about a command get the stored result, also after a limit fell and during other work."""
    phone = await world.phone()
    release = asyncio.Event()
    body, command_id = {"client_turn_id": "t", "text": "one"}, b"i" * 16
    first = await phone.ask("chats.send", body, command_id=command_id, chat=CHAT)
    await until(lambda: len(world.messages()) == 2)
    status = {"command_id": to_base64(command_id)}
    unknown = {"command_id": to_base64(b"x" * 16)}

    async def slow(_context: Any) -> Result:
        """Hold the lane of the chats."""
        await release.wait()
        return Result(Code.OK, {"chats": [], "last_event_id": "x"})

    world.bridge._commands["chats.list"] = slow
    waiting = phone.command("chats.list")
    await until(lambda: any(running.context for running in world.bridge._running))
    await take_out(world)
    again = await phone.ask("chats.send", body, command_id=command_id, chat=CHAT)
    assert (again["code"], again["repeated"], again["body"]) == ("ok", True, first["body"])
    asked = await phone.ask("command.status", status)
    assert asked["body"] == {"state": "done", "code": "ok", "ids": first["body"]}
    assert (await phone.ask("command.status", unknown))["body"] == {"state": "not_known"}
    # A new command about the chat is refused.
    assert (await phone.ask("chats.stop", chat=CHAT, turn="t"))["code"] == "not_allowed"
    release.set()
    assert (await phone.result(waiting))["code"] == "ok"


async def test_a_late_repeat_gets_the_first_result(world: World) -> None:
    """A command whose time is over runs no more, but its repeat still gets the answer of the first run."""
    phone = await world.phone()
    ran: list[str] = []

    def count(context: Any) -> Result:
        """Count the runs."""
        ran.append(context.command.command_id)
        return Result(Code.OK, world.bridge._shown_limits(context.limits))

    world.bridge._commands["limits.read"] = count
    now = bridge_module._now_ms
    first = await phone.ask("limits.read", command_id=b"i" * 16)
    [session] = world.bridge._phones[phone.id].sessions.values()
    replace_part(session.channel, "_clock", lambda: now() + 10 * 60_000)
    assert first["code"] == "ok"
    again = await phone.ask("limits.read", command_id=b"i" * 16)
    assert (again["code"], again["repeated"]) == ("ok", True)
    assert (await phone.ask("limits.read"))["code"] == "expired"
    assert len(ran) == 1


async def test_the_commands_of_one_group_keep_their_order(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The log can be slower for the first command, and the second one still waits. Another group does not."""
    phone = await world.phone()
    ran: list[str] = []
    release = threading.Event()
    real = bridge_module.earlier_result

    def slow(log: Any, phone_id: str, command: Any) -> Any:
        """Hold the first question to the log."""
        if command.body.get("text") == "first":
            release.wait(10)
        return real(log, phone_id, command)

    async def note(context: Any) -> Result:
        """Note the text."""
        ran.append(context.body["text"])
        return Result(Code.OK, {"turn_id": "t"})

    monkeypatch.setattr(bridge_module, "earlier_result", slow)
    world.bridge._commands["chats.send"] = note
    sent = [phone.command("chats.send", {"client_turn_id": "t", "text": text}, chat=CHAT) for text in ("first", "last")]
    await until(lambda: len(world.bridge._running) == 2)
    assert (await phone.ask("controls.read", chat=CHAT))["code"] == "not_supported"
    assert ran == []
    release.set()
    for command_id in sent:
        await phone.result(command_id)
    assert ran == ["first", "last"]


async def test_the_log_keeps_only_a_sentence_without_a_value(world: World) -> None:
    """A fixed sentence comes again with a repeat. One that can have a path or a title does not."""
    phone = await world.phone()
    for number, message in ((1, FixedText("Too much.")), (2, f"No folder {MARKER}")):
        world.bridge._commands["limits.read"] = lambda _context, text=message: Result(Code.FAILED, message=text)
        found = [await phone.ask("limits.read", command_id=bytes([number]) * 16) for _ in range(2)]
        assert [answer["message"] for answer in found] == [message, message if number == 1 else ""]
    assert MARKER not in repr([vars(item) for item in world.rows(RemoteControlCommandModel)])


@pytest.mark.parametrize("asks_what", ["approval", "question"])
async def test_a_restart_gives_each_open_thing_an_end(
    world: World, monkeypatch: pytest.MonkeyPatch, asks_what: str
) -> None:
    """After a restart no turn runs and no request waits. The phone hears why, and an unread text is in the queue."""
    phone = await world.phone()
    world.script = asks if asks_what == "approval" else partial(one_question, [])
    window = world.desk()
    turn = await world.turn()
    await until(lambda: turn.approvals or turn.questions)
    assert (await phone.ask("chats.steer", {"text": "also this"}, chat=CHAT, turn=turn.id))["code"] == "ok"
    names = {"open_requests", "unread_steers"}
    await until(lambda: names <= (world.messages()[0].router_metadata or {}).keys())
    [request] = (await phone.ask("chats.open", chat=CHAT))["body"][f"{asks_what}s"]
    kept = world.messages()[0].router_metadata
    # The end of the process: nothing after this moment is stored.
    await world.bridge.stop()
    turn.stop()
    await window.close()
    await until(lambda: not live_turns.running(CHAT))
    with Session(world.engine) as session, session.begin():
        first, *rest = session.scalars(select(AgentMessageModel).order_by(AgentMessageModel.id)).all()
        first.router_metadata = kept
        for row in rest:
            session.delete(row)
        # A text that the turn read before is a later row of the same turn.
        steer = AgentMessageModel(conversation_id=CHAT, role="user", content="read", router_metadata={"steer": True})
        session.add(steer)
        chat = session.get_one(AgentConversationModel, CHAT)
        chat.activity, chat.activity_at = "running", datetime.now(UTC)
        session.query(RemoteControlQueueModel).delete()
    monkeypatch.setattr(restart_module, "PROCESS_STARTED", datetime.now(UTC))
    await world.restart()
    await until(lambda: world.bridge.connection == "online")
    await phone.connect()
    opened = (await phone.ask("chats.open", chat=CHAT))["body"]
    assert opened["ended"] == {"turn_id": turn.id, "state": "lost", "reason": "app_restarted"}
    assert (opened["approvals"], opened["questions"], "turn" in opened) == ([], [], False)
    assert opened["chat"]["state"] not in ("working", "needs_you")
    assert (opened["queue"]["held"], [item["text"] for item in opened["queue"]["messages"]]) == (True, ["also this"])
    meta = world.messages()[0].router_metadata or {}
    [answer] = meta["answers"]
    assert (answer["outcome"], answer["reason"]) == ("expired", "app_restarted")
    assert not names & meta.keys()
    # A late answer changes nothing.
    ids = answer_ids(request)
    late = [
        ("chats.answer", {"answers": [], "skipped": True})
        if asks_what == "question"
        else ("chats.approve", {"request_hash": approval_hash(request)})
    ]
    for command, body in late:
        assert (await phone.ask(command, body, **ids))["code"] == "not_waiting"
    assert (await phone.ask("chats.stop", chat=CHAT, turn=turn.id))["body"] == {"state": "stopped"}
    # A second start finds nothing more, and the next turn takes the end away.
    assert restart_module.end_lost_turns(world.engine, USER) == set()
    world.script = finish_turn
    assert (await phone.ask("chats.send", {"client_turn_id": "n", "text": "new"}, chat=CHAT))["code"] == "ok"
    await until(lambda: len(world.messages()) == 4 and not live_turns.running(CHAT))
    assert "ended" not in (await phone.ask("chats.open", chat=CHAT))["body"]


async def test_a_missing_approval_of_the_server_shows_in_the_settings(world: World) -> None:
    """A person removed the computer on the web. The next tries keep the reason, and a new approval ends it."""
    await until(lambda: world.bridge.connection == "online")
    real, seen = world.relay.frames, set()

    async def refuses() -> AsyncIterator[Any]:
        """Refuse the connection, as the server does without the scope."""
        world.relay.connections += 1
        seen.add(world.bridge.connection)
        raise relay_module.RelayError("desktop.scope_missing", final=True)
        yield

    vars(world.relay)["frames"] = refuses
    world.relay.frames_in.put_nowait(None)
    before = world.relay.connections
    await until(lambda: world.relay.connections >= before + 3)
    _, state = await desk_answers(world.app, "/local/remote-control", method="GET")
    assert (state["connection"], seen) == ("unapproved", {"connecting", "unapproved"})
    vars(world.relay)["frames"] = real
    await until(lambda: world.bridge.connection == "online")


async def test_a_sign_in_without_the_approval_never_looks_ready(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The settings say it before the server answers, and a new approval connects with no long wait."""
    await until(lambda: world.bridge.connection == "online")

    async def connection() -> str:
        """Read what the settings show."""
        return (await desk_answers(world.app, "/local/remote-control", method="GET"))[1]["connection"]

    def link(scope: str) -> None:
        """Save a link of the same account."""
        pair = {"access_token": "skyl_at_n", "refresh_token": "skyl_rt_n", "expires_in": 3600, "scope": scope}
        hosted_link._save_pair(world.engine, USER, {**pair, "account": {"email": base.ACCOUNT}})

    await on_thread(link, hosted_link.SCOPES)
    world.relay.is_down = True
    monkeypatch.setattr(world.bridge.relay, "_first_delay", 60.0)
    world.relay.frames_in.put_nowait(None)
    await until(lambda: world.bridge.connection == "offline")
    assert await connection() == "unapproved"
    monkeypatch.setattr(hosted_link, "_OTHER_ACCOUNT", {USER})
    assert (await desk_answers(world.app, "/local/remote-control", method="GET"))[1]["other_account"] is True
    await on_thread(link, f"{hosted_link.SCOPES} remote")
    world.relay.is_down = False
    assert await connection() == "offline"
    await on_thread(world.bridge._new_link, USER)
    await until(lambda: world.bridge.connection == "online")
    assert await connection() == "online"
    await world.change(enabled=False)
    await on_thread(link, hosted_link.SCOPES)
    assert await connection() == "off"


async def test_an_early_retry_does_not_skip_a_later_wait(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """An approval that comes during a try is used up when that try connects."""
    await until(lambda: world.bridge.connection == "online")
    relay = world.bridge.relay
    keep = world.bridge.paired_ids

    def approved() -> list[str]:
        """Hear of the approval just before the connection is up."""
        relay.retry()
        return keep()

    monkeypatch.setattr(world.bridge, "paired_ids", approved)
    world.relay.frames_in.put_nowait(None)
    before = world.relay.connections
    await until(lambda: world.relay.connections > before and world.bridge.connection == "online")
    monkeypatch.setattr(relay, "_first_delay", 60.0)
    count = world.relay.connections
    world.relay.frames_in.put_nowait(None)
    await until(lambda: world.bridge.connection == "offline")
    await asyncio.sleep(0.2)
    assert (world.relay.connections, world.bridge.connection) == (count, "offline")


async def test_a_held_queue_does_not_keep_the_computer_awake(world: World) -> None:
    """A message that waits for the person is no work."""
    phone = await world.phone()
    world.script = holding(asyncio.Event())
    await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    turn = await world.turn()
    assert (await phone.ask("chats.queue", {"client_turn_id": "2", "text": "two"}, chat=CHAT))["code"] == "ok"
    assert (await phone.ask("chats.stop", chat=CHAT, turn=turn.id))["code"] == "ok"
    # The bridge holds the queue a moment after the turn leaves the list.
    handler: Any = world.bridge.handlers["chats"]
    await until(lambda: not live_turns.running(CHAT) and not handler._busy.get(CHAT))
    queue = (await phone.ask("chats.open", chat=CHAT))["body"]["queue"]
    assert (queue["held"], len(queue["messages"])) == (True, 1)
    async with asyncio.timeout(10):
        while (await desk_answers(world.app, "/local/remote-control", method="GET"))[1]["turn_running"]:  # noqa: ASYNC110 - no event tells it
            await asyncio.sleep(0.01)


async def test_a_normal_end_leaves_no_open_request(world: World) -> None:
    """What the computer keeps for a restart goes away with the answer and with the end."""
    phone = await world.phone()
    approval = await waiting_approval(world, phone)
    await until(lambda: "open_requests" in (world.messages()[0].router_metadata or {}))
    assert (await phone.ask("chats.deny", **answer_ids(approval)))["code"] == "ok"
    await until(lambda: not live_turns.running(CHAT))
    await until(lambda: "open_requests" not in (world.messages()[0].router_metadata or {}))
    assert restart_module.lost_turn(world.engine, CHAT) is None


async def test_the_log_ends_also_after_an_error(world: World, caplog: pytest.LogCaptureFixture) -> None:
    """An error of a handler gives a failure, ends the row of the log, and writes no text to the logs."""
    phone = await world.phone()

    async def broken(_turn: Any) -> Any:
        """Fail with the text of the chat."""
        raise ValueError(MARKER)

    world.bridge.attach_agent(replace(world.bridge._agent_routes(), start=broken))
    caplog.set_level(logging.DEBUG)
    answer = await phone.ask("chats.send", {"client_turn_id": "t", "text": MARKER}, chat=CHAT)
    assert (answer["code"], answer["reason"], answer["message"]) == ("failed", "error", "")
    [row] = world.rows(RemoteControlCommandModel)
    assert (row.result, row.reason) == ("failed", "error")
    assert MARKER not in caplog.text
    assert MARKER not in repr([vars(item) for item in world.rows(RemoteControlCommandModel)])


async def test_a_removed_phone_loses_everything_at_once(world: World) -> None:
    """A removal ends the session, stops the turn that the phone started, and drops its queued texts."""
    phone = await world.phone()
    world.script = holding(asyncio.Event())
    ended: list[tuple[str, str]] = []
    replace_part(world.bridge.handlers["attachments"], "phone_ended", lambda *found: ended.append(found))
    await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    await put(phone, "two")
    status, body = await desk_answers(world.app, f"/local/remote-control/phones/{phone.id}", method="DELETE")
    assert (status, body["limits"]["phones"], body["limits"]["connected"]) == (200, [], [])
    phone.command("chats.send", {"client_turn_id": "3", "text": "three"}, chat=CHAT)
    world.relay.frames_in.put_nowait(SessionWanted(phone.id))
    await until(lambda: not live_turns.running(CHAT) and ended)
    await asyncio.sleep(0.1)
    assert ended == [(phone.id, "removed")]
    # The server hears it at once, and not only at the next connection.
    assert world.relay.kept[-1] == []
    assert [row.content for row in world.messages() if row.role == "user"] == ["one"]
    assert world.relay.posted[phone.id].empty()


@pytest.mark.parametrize("problem", ["the chat is gone", "the store is broken"])
async def test_a_queue_that_cannot_be_stored_does_not_stop_a_removal(world: World, problem: str) -> None:
    """The desk deleted a chat with waiting texts, or the store fails. A removal and "off" still do their work."""
    db_event.listen(world.engine, "connect", lambda connection, _record: connection.execute("PRAGMA foreign_keys=ON"))
    world.engine.dispose()
    phone, other = await world.phone(), await world.phone(other_phone(world.relay))
    world.script = holding(asyncio.Event())
    await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    handler = world.bridge.handlers["chats"]
    assert isinstance(handler, chats.Handler)
    waiting = tuple(chats.QueuedMessage(one.id, one.name, "waits", TurnSettings(model=MODEL)) for one in (phone, other))
    await handler.queues.change(OUTSIDE, lambda _queue: chats.Queue(True, waiting))
    if problem == "the chat is gone":
        with Session(world.engine) as session, session.begin():
            session.execute(delete(AgentConversationModel).where(AgentConversationModel.id == OUTSIDE))
        assert world.rows(RemoteControlQueueModel) == []
    else:
        replace_part(handler.queues, "_store", Mock(side_effect=RuntimeError("broken")))
    status, _body = await desk_answers(world.app, f"/local/remote-control/phones/{phone.id}", method="DELETE")
    assert status == 200
    await until(lambda: not live_turns.running(CHAT))
    assert (OUTSIDE in handler.queues.all()) == (problem == "the store is broken")
    await world.change(enabled=False)
    await until(lambda: world.bridge._on == [])


@pytest.mark.parametrize("moment", ["before the queue changes", "while the queue is stored"])
async def test_a_removal_at_the_end_of_a_turn_leaves_no_text(world: World, moment: str) -> None:
    """The phone goes away while the unread texts of its turn go back to the queue. No other phone sees them."""
    phone = await world.phone()
    release = asyncio.Event()
    world.script = holding(release)
    sent = await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    await phone.ask("chats.steer", {"text": "secret"}, chat=CHAT, turn=sent["body"]["turn_id"])
    turn = await world.turn()
    handler = world.bridge.handlers["chats"]
    assert isinstance(handler, chats.Handler)
    unread, store = handler._unread, handler.queues._store
    reached, go_on = threading.Event(), threading.Event()

    async def slow_unread(ended: LiveTurn) -> Any:
        """Find the texts, and hold the turn there."""
        found = await unread(ended)
        reached.set()
        await asyncio.to_thread(go_on.wait, 10)
        return found

    def slow_store(*args: Any) -> None:
        """Hold the first change of the queue."""
        reached.set()
        go_on.wait(10)
        store(*args)

    if moment == "before the queue changes":
        replace_part(handler, "_unread", slow_unread)
    else:
        replace_part(handler.queues, "_store", slow_store)
    # The queue would hold after a stop. So the text cannot start, and it would stay there.
    turn.stop()
    await until(reached.is_set)
    removal = asyncio.create_task(desk_answers(world.app, f"/local/remote-control/phones/{phone.id}", method="DELETE"))
    await until(lambda: not handler.services.turns.is_known_phone(phone.id))
    await asyncio.sleep(0.1)
    go_on.set()
    assert (await removal)[0] == 200
    await until(lambda: not live_turns.running(CHAT) and not handler.is_starting(CHAT))
    await until(lambda: queue_of(world).messages == ())
    assert world.rows(RemoteControlQueueModel) == []
    assert turn.steer_ids == {}


async def test_a_stop_before_the_first_step_ends_the_turn(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A phone that is removed between the start of a turn and its first step leaves no running turn."""
    phone = await world.phone()
    world.script = holding(asyncio.Event())
    detach = agent_mod._detach

    def removed(response: Any, turn_id: str) -> Any:
        """Stop the turn before its task runs."""
        log = detach(response, turn_id)
        assert not response.live.stop()
        return log

    monkeypatch.setattr(agent_mod, "_detach", removed)
    answer = await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    assert answer["code"] == "not_allowed"
    await until(lambda: not live_turns.running(CHAT))
    assert world.calls == []
    # No message stays without a reply.
    await until(lambda: world.messages() == [])
    # A turn of the desk has no message to take back, but it does not start either.
    window = world.desk()
    await asyncio.wait_for(window.task, 10)
    assert world.calls == []
    assert live_turns.running(CHAT) == ()


def after_the_commit(world: World, monkeypatch: pytest.MonkeyPatch, change: Callable[[], object]) -> None:
    """Change the limits after the message of a phone is stored and before its turn starts.

    Args:
        world: The computer.
        monkeypatch: Pytest monkeypatch.
        change: Stores the change.
    """
    real = agent_mod.chat_command_tools

    def changed(*args: Any, **named: Any) -> Any:
        """Store the change between the two steps, and let the bridge see it as a route does."""
        assert [row.content for row in world.messages()] == ["one"]
        change()
        world.bridge.limits_changed()
        return real(*args, **named)

    monkeypatch.setattr(agent_mod, "chat_command_tools", changed)


async def test_off_after_the_store_of_a_message_lets_its_turn_run(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The message won against the change, so its turn runs and stores a reply, and the log has the true result."""
    phone = await world.phone()
    after_the_commit(world, monkeypatch, lambda: world.limits(enabled=False))
    phone.command("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    await until(lambda: len(world.messages()) == 2)
    assert [row.role for row in world.messages()] == ["user", "assistant"]
    assert (world.messages()[0].router_metadata or {})["from_device"] == phone.name
    [row] = await until(lambda: [row for row in world.rows(RemoteControlCommandModel) if row.finished_at])
    assert (row.result, list(row.ids)) == ("ok", ["turn_id"])
    assert world.bridge.connection == "off"


async def test_a_chat_that_goes_after_the_store_gets_the_true_answer(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The phone hears that its text runs, although the chat is hidden now."""
    phone = await world.phone()
    after_the_commit(world, monkeypatch, lambda: policy.set_chat(world.engine, USER, CHAT, False))
    answer = await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    assert (answer["code"], list(answer["body"])) == ("ok", ["turn_id"])
    await until(lambda: len(world.messages()) == 2)


async def test_a_removal_after_the_store_takes_the_message_back(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The text of a removed phone does not run, its message goes away, and no phone gets a push."""
    phone = await world.phone()
    ends: list[Any] = []
    listener: Any = SimpleNamespace(
        started=lambda *_: None, answered=lambda *_: None, ended=lambda *found: ends.append(found[-1])
    )
    world.bridge.push = listener
    after_the_commit(world, monkeypatch, lambda: policy.remove_phone(world.engine, USER, phone.id))
    phone.command("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    [row] = await until(lambda: [row for row in world.rows(RemoteControlCommandModel) if row.finished_at])
    assert row.result == "not_allowed"
    await until(lambda: not live_turns.running(CHAT))
    assert (world.messages(), world.calls) == ([], [])
    chat = next(row for row in world.rows(AgentConversationModel) if row.id == CHAT)
    assert not chat_turns.may_run(chat)
    assert ends == [None]


@pytest.mark.parametrize("moment", ["before the handler", "in the handler", "before the answer"])
@pytest.mark.parametrize("command", ["chats.open", "chats.follow", "chats.stop", "chats.take_back", "changes.list"])
async def test_a_change_wins_for_each_command(
    world: World, monkeypatch: pytest.MonkeyPatch, command: str, moment: str
) -> None:
    """A chat that is taken out at any moment gives no content, no view and no effect, also in a later handler."""
    effects: list[str] = []
    phone = await world.phone()
    world.script = holding(asyncio.Event())
    await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    queued = await put(phone, MARKER)
    turn = await world.turn()
    if command == "changes.list":
        world.bridge._commands[command] = lambda _context: Result(Code.OK, {"files": [], "truncated": False})

    def hide() -> None:
        """Take the chat out as the route does. The route returned when this ends."""
        policy.set_chat(world.engine, USER, CHAT, False)
        world.bridge.limits_changed()

    if moment == "before the handler":
        real = world.bridge._context

        def late(*args: Any) -> Any:
            """Change the limits after the first check."""
            context = real(*args)
            hide()
            return context

        monkeypatch.setattr(world.bridge, "_context", late)
        replace_part(turn, "stop", lambda: effects.append("stop"))
    elif moment == "in the handler":
        run = world.bridge._commands[command]

        async def slow(context: Any) -> Any:
            """Change the limits after the work and before the return."""
            found = run(context)
            result = await found if asyncio.iscoroutine(found) else found
            await on_thread(hide)
            await asyncio.sleep(0)
            return result

        world.bridge._commands[command] = slow
    else:
        finish = world.bridge._log.finish

        def stored(*args: Any, **named: Any) -> None:
            """Change the limits while the log stores the result."""
            finish(*args, **named)
            hide()

        monkeypatch.setattr(world.bridge._log, "finish", stored)
    bodies: dict[str, dict[str, Any]] = {
        "chats.follow": {"log_id": "old"},
        "chats.take_back": {"queued_message_id": queued},
    }
    ids = {"turn": turn.id} if command == "chats.stop" else {}
    answer = await phone.ask(command, bodies.get(command, {}), chat=CHAT, **ids)
    # A message that left the queue before the change is gone, so the phone hears that. It does not get the text.
    is_done = command == "chats.take_back" and moment != "before the handler"
    assert (answer["code"], answer["body"]) == ("ok" if is_done else "not_allowed", {})
    if moment == "before the handler":
        del turn.stop
    assert MARKER not in json.dumps(phone.events)
    assert world.bridge.connected()[0]["conversation_id"] is None
    assert effects == []


async def test_a_removal_on_the_web_is_done_and_confirmed(world: World) -> None:
    """The list of removed phones comes before any command, and the computer confirms it."""
    phone = FakePhone(world.relay)
    world.pair(phone)
    world.relay.removed = (phone.id,)
    world.relay.frames_in.put_nowait(None)
    await until(lambda: world.relay.confirmed == [phone.id])
    assert world.rows(RemoteControlPhoneModel) == []
    await until(lambda: world.bridge.connection == "online")
    assert world.relay.kept[-1] == []
    world.relay.frames_in.put_nowait(SessionWanted(phone.id))
    await asyncio.sleep(0.1)
    assert world.relay.posted[phone.id].empty()


@pytest.mark.parametrize("way", ["sign out", "other account"])
async def test_the_phones_belong_to_the_account(world: World, way: str) -> None:
    """A sign-out or another account turns phone control off, closes the connection and removes each phone."""
    phone = await world.phone()
    if way == "sign out":
        await on_thread(hosted_link.clear_link, world.engine, USER)
    else:
        pair = {"access_token": "skyl_at_x", "refresh_token": "skyl_rt_x", "expires_in": 60, "scope": ""}
        same = {**pair, "account": {"email": base.ACCOUNT}}
        await on_thread(hosted_link._save_pair, world.engine, USER, same)
        assert [row.phone_id for row in world.rows(RemoteControlPhoneModel)] == [phone.id]
        other = {**pair, "account": {"email": "other-test-account"}}
        await on_thread(hosted_link._save_pair, world.engine, USER, other)
    assert world.rows(RemoteControlPhoneModel) == []
    assert not world.rows(RemoteControlLimitsModel)[0].enabled
    assert (world.bridge.connection, world.bridge.connected(), world.bridge.paired_phones()) == ("off", [], [])
    # The key names the computer, so it stays.
    assert computer_key.signing_key(world.engine, USER).private_numbers() == base.COMPUTER_KEY.private_numbers()


async def test_off_ends_the_session_and_nothing_goes_out(world: World) -> None:
    """Turning phone control off ends the keys at once, and the phone can send nothing."""
    phone = await world.phone()
    session = world.bridge._phones[phone.id].sessions["relay"]
    await desk_answers(world.app, "/local/remote-control/switches/enabled", {"on": False}, "PUT")
    with pytest.raises(RemoteControlError):
        session.channel.events([])
    assert (world.bridge.connection, session.is_open) == ("off", False)
    assert world.relay.times_off == 1
    # An empty list would remove each phone at the server.
    with pytest.raises(policy.LimitError):
        world.bridge.paired_ids()


async def test_a_quit_leaves_phone_control_on_at_the_server(world: World) -> None:
    """Only the person turns it off. A server that does not answer does not hold the switch."""
    await until(lambda: world.bridge.connection == "online")
    await world.bridge.stop()
    assert world.relay.times_off == 0
    await world.bridge.start()

    async def never() -> None:
        """Do not answer."""
        await asyncio.Event().wait()

    replace_part(world.relay, "turn_off", never)
    replace_part(bridge_module, "_TURN_OFF_SECONDS", 0.05)
    try:
        await asyncio.wait_for(world.change(enabled=False), 5)
    finally:
        replace_part(bridge_module, "_TURN_OFF_SECONDS", 3.0)
    assert world.bridge.connection == "off"


async def test_disconnect_now_holds_the_phone_off(world: World) -> None:
    """ "Disconnect now" closes the session, the phone stays paired, and it cannot come back in the same minute."""
    phone = await world.phone()
    status, _ = await desk_answers(world.app, f"/local/remote-control/phones/{phone.id}/disconnect")
    assert status == 204
    await until(lambda: world.bridge.connected() == [])
    world.relay.frames_in.put_nowait(SessionWanted(phone.id))
    await asyncio.sleep(0.1)
    assert world.relay.posted[phone.id].empty()
    assert len(world.rows(RemoteControlPhoneModel)) == 1


async def test_a_handler_hears_each_change_and_each_end(world: World) -> None:
    """A switch reaches the handler before the route returns, also for a phone with no session, and a quit is no off."""
    heard: list[tuple[Any, ...]] = []
    handler = world.bridge.handlers["terminal"]
    replace_part(handler, "limits_changed", lambda limits: heard.append(("limits", limits.enabled, *limits.groups)))
    replace_part(handler, "phone_ended", lambda *found: heard.append(found))
    away = FakePhone(world.relay)
    world.pair(away)
    await world.change(terminal=True)
    assert heard == [("limits", True, "terminal")]
    await world.change(terminal=False)
    await on_thread(world.bridge.limits_changed)
    assert heard[1:] == [("limits", True)]
    heard.clear()
    # The bridge knows no session of it.
    assert away.id not in world.bridge._phones
    await world.change(enabled=False)
    assert heard == [("limits", False), (away.id, "off")]
    heard.clear()
    await on_thread(policy.remove_phone, world.engine, USER, away.id)
    await on_thread(world.bridge.limits_changed)
    assert (away.id, "removed") in heard
    heard.clear()
    world.pair(away)
    await world.change(enabled=True)
    heard.clear()
    await world.bridge.stop()
    assert heard == [(away.id, "quit")]
    await world.bridge.start()


async def test_a_handler_waits_for_a_slow_phone(world: World) -> None:
    """``has_room`` waits on both routes while much waits, and ends with the session."""
    phone = await world.phone()
    session = world.bridge._phones[phone.id].sessions["relay"]
    await asyncio.wait_for(session.has_room(), 1)
    world.relay.is_down = True
    for _ in range(3):
        session.link.send(["x" * 1024 * 1024])
    waiting = asyncio.create_task(session.has_room())
    await asyncio.sleep(0.1)
    assert not waiting.done()
    session.end()
    await asyncio.wait_for(waiting, 1)
    unsent = [3 * 1024 * 1024]
    wire: Any = SimpleNamespace(unsent_bytes=lambda: unsent[0])
    slow = asyncio.create_task(bridge_module.DirectLink(wire).has_room())
    await asyncio.sleep(0.1)
    assert not slow.done()
    unsent[0] = 0
    await asyncio.wait_for(slow, 1)


async def test_a_short_break_keeps_the_session(world: World) -> None:
    """After a new connection the same session goes on, and no handler hears that the phone is gone."""
    phone = await world.phone()
    ended: list[Any] = []
    replace_part(world.bridge.handlers["attachments"], "phone_ended", lambda *found: ended.append(found))
    before = world.relay.connections
    world.relay.frames_in.put_nowait(PhonePresence(phone.id, False))
    world.relay.frames_in.put_nowait(None)
    await until(lambda: world.relay.connections > before and world.bridge.connection == "online")
    assert (await phone.ask("limits.read"))["code"] == "ok"
    world.bridge._end_old()
    assert ended == []


async def test_a_phone_that_stays_away_ends(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """After the grace time the session ends, and later the handlers hear it one time."""
    phone = await world.phone()
    ended: list[Any] = []
    replace_part(world.bridge.handlers["attachments"], "phone_ended", lambda *found: ended.append(found))
    world.relay.frames_in.put_nowait(PhonePresence(phone.id, False))
    await until(lambda: world.bridge._phones[phone.id].sessions["relay"].lost_at is not None)
    monkeypatch.setattr(bridge_module, "GRACE_SECONDS", 0.0)
    world.bridge._end_old()
    assert ended == []
    world.bridge._end_old()
    await until(lambda: ended == [(phone.id, "ended")])
    assert world.bridge.connected() == []


async def test_hostile_frames_change_nothing(world: World) -> None:
    """Wrong ids, wrong texts and many hellos leave the open session alone and keep the memory small."""
    phone = await world.phone()
    good = phone.session.seal("chats.list", b"not a command")
    for text in ("", "{", "[]", "null", '{"kind":"session.answer"}', "x" * 300_000, "[" * 5_000, good):
        for phone_id in (phone.id, "a" * 32, ""):
            world.relay.frames_in.put_nowait(PhoneText(phone_id, text))
    for number in range(100):
        world.relay.frames_in.put_nowait(SessionWanted(phone.id))
        world.relay.frames_in.put_nowait(SessionWanted(f"{number:032d}"))
        world.relay.frames_in.put_nowait(PairingText(f"p{number}", LINK, "x"))
    assert (await limits_after_hellos(phone))["code"] == "ok"
    assert set(world.bridge._phones) == {phone.id}
    assert len(world.bridge._phones[phone.id].hellos) == bridge_module.HELLOS_PER_MINUTE
    assert world.calls == []


async def limits_after_hellos(phone: FakePhone) -> dict[str, Any]:
    """Ask for the limits, and skip each hello of a flood.

    Args:
        phone: The phone.

    Returns:
        The answer.
    """
    command = phone.command("limits.read")
    while True:
        text = await phone.text()
        if '"session.hello"' not in text[:40]:
            break
    phone.relay.posted[phone.id].put_nowait(text)
    return await phone.result(command)


async def test_one_phone_cannot_fill_the_computer(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Above the limit of running commands, the next one is refused and can come again later."""
    monkeypatch.setattr(bridge_module, "MAX_RUNNING", 2)
    phone = await world.phone()
    release = asyncio.Event()

    async def slow(_context: Any) -> Result:
        """Wait for the test."""
        await release.wait()
        return Result(Code.OK, world.bridge._shown_limits(_context.limits))

    world.bridge._commands["limits.read"] = slow
    sent = [phone.command("limits.read", command_id=bytes([number]) * 16) for number in range(3)]
    refused = await phone.result(sent[2])
    assert (refused["code"], refused["reason"]) == ("not_allowed", "busy")
    release.set()
    assert [(await phone.result(command))["code"] for command in sent[:2]] == ["ok", "ok"]
    # The answer is final for this id, and the code says that no work began. A new id runs.
    again = await phone.ask("limits.read", command_id=bytes([2]) * 16)
    assert (again["code"], again["reason"], again["repeated"]) == ("not_allowed", "busy", True)
    assert (await phone.ask("limits.read"))["code"] == "ok"


async def test_a_flood_of_commands_is_one_line_in_the_log(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The log has one line for each flood, and not one for each command."""
    monkeypatch.setattr(bridge_module, "MAX_RUNNING", 1)
    monkeypatch.setattr(bridge_module, "_MAX_ANSWERING", 2)
    phone = await world.phone()
    known = world.bridge._phones[phone.id]
    begin = world.bridge._log.begin
    for number in (1, 2):
        release = threading.Event()

        def slow(*args: Any, held: threading.Event = release) -> Any:
            """Hold each command at the log."""
            held.wait(10)
            return begin(*args)

        monkeypatch.setattr(world.bridge._log, "begin", slow)
        for _ in range(6):
            phone.command("limits.read")
        await until(lambda: world.relay.frames_in.empty() and known.running == 2)
        await asyncio.sleep(0.05)
        assert caplog.text.count("more commands than this computer answers") == number
        release.set()
        await until(lambda: known.running == 0)


async def test_a_phone_that_does_not_read_loses_its_session(world: World) -> None:
    """The queue of one phone has a limit, and the other work goes on."""
    phone = await world.phone()
    world.relay.is_down = True
    session = world.bridge._phones[phone.id].sessions["relay"]
    part = [{"type": "terminal.ended", "terminal_id": "t", "reason": "x"}]
    session.link.send(["x" * 9 * 1024 * 1024])
    await until(lambda: not session.is_open)
    world.bridge.emit(phone.id, part)
    assert world.bridge.relay._sizes == {}


async def test_the_largest_answer_reaches_the_phone(world: World) -> None:
    """An answer of 64 parts fits, also with other texts before it, and one more large answer ends the session."""
    phone = await world.phone()
    diff = "\x01" * ((MAX_PARTS * (MAX_PLAINTEXT_BYTES - 8) - 200) // 6)
    world.bridge._commands["changes.diff"] = lambda _context: Result(Code.OK, {"diff": diff, "truncated": False})
    [session] = world.bridge._phones[phone.id].sessions.values()
    size = 0
    send = session.link.send

    def count(texts: Any) -> None:
        """Measure what goes to the relay."""
        nonlocal size
        size = max(size, sum(map(len, texts)))
        send(texts)

    replace_part(session.link, "send", count)
    answer = await phone.ask("changes.diff", {"path": "a"}, chat=CHAT)
    assert (answer["code"], answer["body"]["diff"] == diff) == ("ok", True)
    # Near the most that the contract allows, and above the limit of before.
    assert 15 * 1024 * 1024 < size <= MAX_PARTS * MAX_WIRE_BYTES
    assert size + 4 * 1024 * 1024 <= MAX_UNSENT_BYTES
    # Now the relay takes nothing, so the second answer is above the limit.
    world.relay.is_down = True
    for _ in range(3):
        phone.command("changes.diff", {"path": "a"}, chat=CHAT)
    await until(lambda: not session.is_open, 30)
    assert sum(world.bridge.relay._sizes.values()) <= MAX_UNSENT_BYTES


async def test_what_waits_for_all_phones_has_one_limit() -> None:
    """The phone with the most loses its texts, and the others keep theirs."""
    ended: list[str] = []
    host: Any = SimpleNamespace(relay_overflow=ended.append)
    relay = RelayConnection(FakeRelay(), host)
    text = "x" * MAX_WIRE_BYTES
    for number in range(4):
        relay.send("phone", f"phone-{number}", [text] * (79 if number == 1 else 60))
    relay.send("phone", "phone-4", [text])
    assert ended == ["phone-1"]
    assert sum(relay._sizes.values()) <= MAX_ALL_UNSENT_BYTES
    assert ("phone", "phone-1") not in relay._waiting


async def test_a_bad_answer_of_a_handler_is_a_failure(world: World) -> None:
    """A result that the contract does not allow becomes ``failed``, and the session goes on."""
    phone = await world.phone()
    world.bridge._commands["limits.read"] = lambda _context: Result(Code.OK, {"path": MARKER})
    assert (await phone.ask("limits.read"))["reason"] == "bad_answer"
    assert (await phone.ask("chats.list"))["code"] == "ok"


async def test_a_phone_continues_after_an_event(world: World) -> None:
    """After a new session the events continue after the last id. An id of an older start gives a snapshot."""
    phone = await world.phone()
    opened = (await phone.ask("chats.open", chat=CHAT))["body"]
    world.script = finish_turn
    await world.desk().task
    await until(lambda: not live_turns.running(CHAT) and len(world.messages()) == 2)
    await phone.connect()
    follow = {"log_id": opened["log_id"], "after": opened["last_event_id"]}
    assert (await phone.ask("chats.follow", follow, chat=CHAT))["body"] == {}
    # The chat has new messages, so the missed events come as one snapshot.
    snapshot = (await phone.event("chat.snapshot"))["snapshot"]
    assert len(snapshot["messages"]) == 2
    assert int(snapshot["last_event_id"].rpartition(":")[2]) > int(opened["last_event_id"].rpartition(":")[2])
    for old in (
        {"log_id": "old", "after": "old:3"},
        {"log_id": opened["log_id"], "after": f"{opened['log_id']}:999999"},
    ):
        assert "snapshot" in (await phone.ask("chats.follow", old, chat=CHAT))["body"]


async def test_the_list_shows_a_new_title_and_a_new_chat(world: World) -> None:
    """The follower of the list gets each change, also of a chat with no turn, and no hidden chat."""
    phone = await world.phone()
    listed = (await phone.ask("chats.list"))["body"]
    assert (await phone.ask("chats.follow_list", {"after": listed["last_event_id"]}))["body"] == {}
    with Session(world.engine) as session, session.begin():
        session.get_one(AgentConversationModel, CHAT).title = "New title"
        session.get_one(AgentConversationModel, OUTSIDE).title = "Hidden title"
        new = AgentConversationModel(
            id="new", username=USER, title="New chat", repo_provider="local", repo_path=str(world.project)
        )
        session.add(new)
    world.bridge._topics.refresh_list()
    changed = {(await phone.event("list.changed"))["chat"]["title"] for _ in range(2)}
    assert changed == {"New title", "New chat"}
    old = await phone.ask("chats.follow_list", {"after": "old:1"})
    assert len(old["body"]["snapshot"]["chats"]) == 2


async def test_the_list_has_pages(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The pages have each chat one time, and a wrong cursor starts at the top."""
    monkeypatch.setattr(topics, "LIST_PAGE", 2)
    with Session(world.engine) as session, session.begin():
        for number in range(4):
            session.add(
                AgentConversationModel(
                    id=f"more-{number}", username=USER, title="x", repo_provider="local", repo_path=str(world.project)
                )
            )
    phone = await world.phone()
    seen: list[str] = []
    cursor: dict[str, str] = {}
    while True:
        page = (await phone.ask("chats.list", cursor))["body"]
        seen += [chat["chat_id"] for chat in page["chats"]]
        if "next_cursor" not in page:
            break
        cursor = {"cursor": page["next_cursor"]}
    assert sorted(seen) == sorted([CHAT, *(f"more-{number}" for number in range(4))])
    assert len((await phone.ask("chats.list", {"cursor": "9:9:9"}))["body"]["chats"]) <= 2


def test_a_feed_forgets_the_oldest_events(monkeypatch: pytest.MonkeyPatch) -> None:
    """The feed has a limit, a reader behind it must load again, and a new feed has other ids."""
    monkeypatch.setattr(feed_module, "MAX_EVENTS", 3)
    feed = Feed()
    first = feed.event_id()
    for number in range(5):
        feed.add({"type": "x", "number": number})
    assert (feed.find(first), feed.read(1, 0)) == (None, None)
    events = feed.read(2, 0) or []
    assert [event["number"] for event in events] == [2, 3, 4]
    assert feed_module.batch_of(events) == (events, 5)
    assert feed.find(events[0]["event_id"]) == 3
    other = Feed()
    assert other.log_id != feed.log_id
    for wrong in (feed.event_id(), "", ":", f"{other.log_id}:-1", f"{other.log_id}:1", f"{other.log_id}:\u0661"):
        assert other.find(wrong) is None


async def test_no_memory_for_a_chat_that_no_phone_needs(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Turns with no follower make no feed, a feed goes away after a time, and a late phone gets a snapshot."""
    phone = await world.phone()
    await world.desk().task
    await until(lambda: len(world.messages()) == 2)
    assert world.bridge._topics._feeds == {}
    opened = (await phone.ask("chats.open", chat=CHAT))["body"]
    assert set(world.bridge._topics._feeds) == {CHAT}
    follow = {"log_id": opened["log_id"], "after": opened["last_event_id"]}
    assert (await phone.ask("chats.follow", follow, chat=CHAT))["body"] == {}
    monkeypatch.setattr(topics, "FEED_SECONDS", 0.0)
    world.bridge._topics.forget_old()
    assert set(world.bridge._topics._feeds) == {CHAT}
    world.bridge._phones[phone.id].sessions["relay"].follow_chat(None)
    world.bridge._topics.forget_old()
    assert world.bridge._topics._feeds == {}
    assert "snapshot" in (await phone.ask("chats.follow", follow, chat=CHAT))["body"]


async def test_all_feeds_have_one_limit(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The largest feed loses its oldest events first, and the size counts the bytes that Python holds."""
    monkeypatch.setattr(topics, "MAX_FEED_BYTES", 100_000)
    shown = world.bridge._topics
    for chat in ("a", "b"):
        shown.chat_feed(chat)
    shown.add("a", {"type": "chat.event", "data": "small"})
    for _ in range(50):
        text = "\u05d0" * 5_000
        shown.add("b", {"type": "chat.event", "data": text}, text)
    assert sum(feed.size for feed in shown._feeds.values()) <= 100_000
    assert len(shown.chat_feed("a")._events) == 1
    assert 5 <= len(shown.chat_feed("b")._events) <= 9


async def test_running_turns_have_one_limit_and_ended_ones_hold_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """All turns together stay below the limit, and the end of a turn frees its texts."""
    monkeypatch.setattr(turns_module, "MAX_HELD_BYTES", 200_000)
    turns = LiveTurns()
    turns.set_user(USER)
    request = agent_mod.GeneralistAgentRequest(user_message="x")
    small, large = [await turns.open(USER, chat, request, TurnEnd()) for chat in ("small", "large")]
    assert small is not None
    assert large is not None
    small.add({"event": "message_patch", "data": {"chunk": "x"}})

    async def much() -> AsyncIterator[dict[str, Any]]:
        """Write more than the limit."""
        for number in range(100):
            yield {"event": "message_patch", "data": {"chunk": f"{number} " + "x" * 10_000}}

    async for _ in turns.tap(large, much()):
        assert turns.held_bytes() <= 200_000
    assert (len(small.texts), large.dropped > 70) == (1, True)
    assert (len(large.texts), large.events, large.size) == (0, [], 0)
    turns.finish(small)
    assert turns.held_bytes() == 0


def patch_event(chunk: str, **more: Any) -> dict[str, Any]:
    """Make an event that adds text to the reply.

    Args:
        chunk: The text.
        **more: Other fields of the data.

    Returns:
        The event.
    """
    return {"type": "chat.event", "data": json.dumps({"event": "message_patch", "data": {"chunk": chunk, **more}})}


def test_the_text_that_waits_goes_out_as_one_event() -> None:
    """A slow phone gets each text whole, in its order. Only pieces of one text are joined."""
    feed = Feed()
    tool = {"type": "chat.event", "data": json.dumps({"event": "tool_start", "data": {"id": "c"}})}
    for event in (
        patch_event("a"),
        patch_event("b"),
        tool,
        patch_event("c"),
        patch_event("d", replace=1),
        patch_event("e"),
        patch_event("f", parent_id="sub"),
    ):
        feed.add(event)
    events = feed.read(0, 0) or []
    shown = [(event["event_id"].rpartition(":")[2], json.loads(event["data"])["data"]) for event in events]
    assert shown == [
        ("2", {"chunk": "ab"}),
        ("3", {"id": "c"}),
        ("4", {"chunk": "c"}),
        ("6", {"chunk": "de", "replace": 1}),
        ("7", {"chunk": "f", "parent_id": "sub"}),
    ]
    # The feed itself keeps the pieces, for a phone at another place.
    assert json.loads((feed.read(1, 0) or [])[0]["data"])["data"] == {"chunk": "b"}


def test_a_phone_that_is_far_behind_needs_the_state_of_now() -> None:
    """There is a limit for the count and one for the size. Text pieces do not count one by one."""
    feed = Feed()
    for _ in range(MAX_REPLAY_EVENTS + 1):
        feed.add(patch_event("a"))
    assert [json.loads(event["data"])["data"]["chunk"] for event in feed.read(0, 0) or []] == ["a" * 501]
    for number in range(MAX_REPLAY_EVENTS):
        feed.add({"type": "x", "number": number})
    assert feed.read(0, 0) is None
    assert len(feed.read(1 + MAX_REPLAY_EVENTS, 0) or []) == MAX_REPLAY_EVENTS
    large = Feed()
    large.add(patch_event("a" * MAX_REPLAY_BYTES))
    assert large.read(0, 0) is None


async def test_a_slow_phone_gets_a_snapshot(world: World) -> None:
    """While the phone does not read, nothing piles up in the session. It then gets the chat of now."""
    phone = await world.phone()
    opened = (await phone.ask("chats.open", chat=CHAT))["body"]
    await phone.ask("chats.follow", {"log_id": opened["log_id"], "after": opened["last_event_id"]}, chat=CHAT)
    [session] = world.bridge._phones[phone.id].sessions.values()
    room = asyncio.Event()
    replace_part(session.link, "has_room", room.wait)
    event = {"type": "chat.event", "data": json.dumps({"event": "x", "data": {}})}
    world.bridge._topics.add(CHAT, event)
    await phone.event("chat.event")
    for _ in range(MAX_REPLAY_EVENTS + 5):
        world.bridge._topics.add(CHAT, event)
    await asyncio.sleep(0.05)
    assert len(session._pushed) == 0
    room.set()
    snapshot = (await phone.event("chat.snapshot"))["snapshot"]
    assert snapshot["last_event_id"].endswith(f":{world.bridge._topics.chat_feed(CHAT).position}")
    assert phone.events == []


@pytest.mark.parametrize("way", ["taken out", "deleted"])
async def test_a_phone_hears_that_its_chat_is_gone(world: World, way: str) -> None:
    """The phone that follows the chat gets the end of the view, so it can delete the text."""
    phone = await world.phone()
    opened = (await phone.ask("chats.open", chat=CHAT))["body"]
    await phone.ask("chats.follow", {"log_id": opened["log_id"], "after": opened["last_event_id"]}, chat=CHAT)
    if way == "taken out":
        await take_out(world)
    else:
        with Session(world.engine) as session, session.begin():
            session.delete(session.get_one(AgentConversationModel, CHAT))
        world.bridge._topics.add(CHAT, {"type": topics.SNAPSHOT_MARK})
    assert (await phone.event("chat.removed"))["chat_id"] == CHAT
    assert world.bridge.connected()[0]["conversation_id"] is None


@pytest.mark.parametrize("presence_first", [True, False])
async def test_a_new_connection_starts_one_handshake(world: World, presence_first: bool) -> None:
    """The relay names a phone two times, in any order, and the answer to the first hello still opens the session."""
    phone = FakePhone(world.relay)
    world.pair(phone)
    await on_thread(world.bridge.limits_changed)
    await until(lambda: world.bridge.connection == "online")
    frames = [PhonePresence(phone.id, True), SessionWanted(phone.id)]
    for frame in frames if presence_first else reversed(frames):
        world.relay.frames_in.put_nowait(frame)
    hello = await phone.text()
    if presence_first:
        # The relay drops this repeat, or the phone lost the first one with its old stream.
        assert await phone.text() == hello
    await asyncio.sleep(0.05)
    assert world.relay.posted[phone.id].empty()
    handshake = base.PhoneHandshake(
        ec.generate_private_key(ec.SECP256R1()), phone.keys[DEVICE_KEY], phone.keys[COMMAND_KEY]
    )
    phone.push(handshake.answer(hello))
    phone.session = handshake.finish(await phone.text())
    assert await phone.read() == "remote.ready"
    # The next stream of the phone starts a new session.
    world.relay.frames_in.put_nowait(SessionWanted(phone.id))
    assert await phone.text() != hello


async def test_an_old_hello_does_not_come_again(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The time for an answer is short, so a late start of a stream gets a new hello. The limit of hellos holds."""
    phone = FakePhone(world.relay)
    world.pair(phone)
    await on_thread(world.bridge.limits_changed)
    await until(lambda: world.bridge.connection == "online")
    world.relay.frames_in.put_nowait(SessionWanted(phone.id))
    first = await phone.text()
    known = world.bridge._phones[phone.id]
    known.relay_hello = (first, known.relay_hello[1] - 31)
    world.relay.frames_in.put_nowait(SessionWanted(phone.id))
    assert await phone.text() != first
    for _ in range(20):
        world.relay.frames_in.put_nowait(SessionWanted(phone.id))
    await until(world.relay.frames_in.empty)
    await asyncio.sleep(0.1)
    assert world.relay.posted[phone.id].qsize() == bridge_module.HELLOS_PER_MINUTE - 2


async def test_a_phone_whose_stream_goes_on_gets_a_hello(world: World) -> None:
    """The relay says that a phone is here, and the computer has no session. So it asks for one, one time."""
    phone = FakePhone(world.relay)
    world.pair(phone)
    await on_thread(world.bridge.limits_changed)
    await until(lambda: world.bridge.connection == "online")
    for _ in range(2):
        world.relay.frames_in.put_nowait(PhonePresence(phone.id, True))
    assert "session.hello" in await phone.text()
    # Nobody that is not paired gets one.
    world.relay.frames_in.put_nowait(PhonePresence("stranger", True))
    # A phone that left before its answer gets a new hello with its next stream.
    world.relay.frames_in.put_nowait(PhonePresence(phone.id, False))
    world.relay.frames_in.put_nowait(PhonePresence(phone.id, True))
    assert "session.hello" in await phone.text()
    assert (world.relay.posted[phone.id].empty(), "stranger" in world.relay.posted) == (True, False)
    # With a session, the word of the relay only says whether the phone is here.
    await phone.connect()
    [session] = world.bridge._phones[phone.id].sessions.values()
    world.relay.frames_in.put_nowait(PhonePresence(phone.id, False))
    await until(lambda: session.lost_at is not None)
    world.relay.frames_in.put_nowait(PhonePresence(phone.id, True))
    await until(lambda: session.lost_at is None)
    assert world.bridge._phones[phone.id].sessions["relay"] is session


async def test_the_push_listener_learns_each_change(world: World) -> None:
    """One place knows each start, request, answer and end, and a signal has no text."""
    phone = await world.phone()
    seen: list[tuple[Any, ...]] = []
    listener: Any = SimpleNamespace(
        started=lambda *found: seen.append(("started", *found)),
        waiting=lambda *found: seen.append(("waiting", *found)),
        answered=lambda *found: seen.append(("answered", *found)),
        ended=lambda *found: seen.append(("ended", *found)),
    )
    world.bridge.push = listener
    second = await waiting_approval(world, phone)
    assert (await phone.ask("chats.deny", **answer_ids(second)))["code"] == "ok"
    await until(lambda: not live_turns.running(CHAT))
    call_id = second["call_id"]
    started, waiting, answered, ended = seen
    assert started == ("started", CHAT)
    assert (waiting[:3], answered) == (("waiting", CHAT, call_id), ("answered", CHAT, call_id))
    assert (ended[0], ended[1], ended[3]) == ("ended", CHAT, "done")
    assert waiting[3] != ended[2]
    seen.clear()
    world.script = holding(asyncio.Event())
    world.desk()
    (await working(world)).stop()
    await until(lambda: len(seen) > 1)
    assert seen[1][3] is None
    opened = (await phone.ask("chats.open", chat=CHAT))["body"]
    await phone.ask("chats.follow", {"log_id": opened["log_id"]}, chat=CHAT)
    await world.bridge.send_signal("needs_you", CHAT, waiting[3])
    assert world.relay.signals == [
        {"type": "needs_you", "chat_id": CHAT, "event_id": waiting[3], "skip_phone_ids": [phone.id]}
    ]
    # A phone that left does not see its screen, so it gets the push.
    world.relay.frames_in.put_nowait(PhonePresence(phone.id, False))
    await until(lambda: world.bridge._phones[phone.id].sessions["relay"].lost_at is not None)
    await world.bridge.send_signal("needs_you", CHAT, waiting[3])
    assert world.relay.signals[-1].get("skip_phone_ids", []) == []


@pytest.mark.parametrize(
    ("cause", "is_answered", "end"),
    [
        ("app_closed", False, None),
        ("connection_lost", False, None),
        ("app_closed", True, "done"),
        ("connection_lost", True, "done"),
        ("stopped", True, None),
    ],
)
async def test_a_turn_that_was_cut_off_gives_no_push(
    world: World, cause: Any, is_answered: bool, end: str | None
) -> None:
    """No push says that an incomplete answer is ready. An answer that came before the app closed gives its push."""
    ends: list[Any] = []
    listener: Any = SimpleNamespace(
        started=lambda *_: None, answered=lambda *_: None, ended=lambda *found: ends.append(found[-1])
    )
    world.bridge.push = listener
    world.script = holding(asyncio.Event())
    world.desk()
    turn = await working(world)
    if is_answered:
        turn.add({"event": "done", "data": {}})
        turn.add({"event": "thinking_summary", "data": {}})
    turn.end.record(cause)
    turn.stop()
    await until(lambda: ends)
    assert (turn.end.cause, ends) == (cause, [end])


@pytest.mark.parametrize(
    ("output", "end"),
    [([], None), ([TextDelta("The tests pass.")], "done"), ([RuntimeError("broken")], "failed")],
)
async def test_a_turn_that_the_cli_started_gives_a_push_only_for_news(
    world: World, output: list[Any], end: str | None
) -> None:
    """A turn with no reply gives no push, and no such turn takes back the push of the answer before it."""
    seen: list[Any] = []
    listener: Any = SimpleNamespace(
        started=lambda *_: seen.append("started"),
        answered=lambda *_: None,
        ended=lambda *found: seen.append(found[-1]),
    )
    world.bridge.push = listener

    async def script(_config: SessionConfig, _provider: _FakeProvider) -> AsyncIterator[Any]:
        """Send the output and end."""
        for event in output:
            if isinstance(event, Exception):
                raise event
            yield event
        yield TurnCompleted(resume_id="s", stop_reason="end_turn")

    world.script = script
    world.desk(text=WAKE_MARK)
    await until(lambda: seen)
    assert seen == [end]
    assert live_turns.outcome(CHAT) == (end or "done")


async def test_a_request_and_its_answer_reach_the_server(world: World) -> None:
    """A phone that is not in the chat gets a push, and its removal has the same event. Off sends nothing."""
    phone = await world.phone()
    approval = await waiting_approval(world, phone)
    await until(lambda: world.relay.signals)
    event = world.relay.signals[0]["event_id"]
    assert world.relay.signals == [{"type": "needs_you", "chat_id": CHAT, "event_id": event}]
    assert (await phone.ask("chats.deny", **answer_ids(approval)))["code"] == "ok"
    await until(lambda: len(world.relay.signals) == 2)
    assert world.relay.signals[1] == {"type": "answered", "chat_id": CHAT, "event_id": event}
    await until(lambda: not live_turns.running(CHAT))
    await world.change(enabled=False)
    assert world.bridge.push is None


async def test_a_request_waits_while_phone_control_goes_off_and_on(world: World) -> None:
    """The push of a request that still waits stays. The answer removes it, also when it comes while control is off."""
    phone = await world.phone()
    await waiting_approval(world, phone)
    await until(lambda: world.relay.signals)
    event = world.relay.signals[0]["event_id"]
    for _ in range(2):
        await world.change(enabled=False)
        await world.change(enabled=True)
        await until(lambda: world.bridge.connection == "online")
    signals = world.bridge.push
    assert isinstance(signals, PushSignals)
    await signals.send_due()
    assert [signal["type"] for signal in world.relay.signals] == ["needs_you"]
    await world.change(enabled=False)
    (await world.turn()).stop()
    await until(lambda: not live_turns.running(CHAT))
    await world.change(enabled=True)
    await until(lambda: len(world.relay.signals) == 2)
    assert world.relay.signals[1] == {"type": "answered", "chat_id": CHAT, "event_id": event}


async def test_a_signal_before_the_registration_goes_out_after_it(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server refuses a computer that it does not know yet. This refusal is not the end of the signal."""
    monkeypatch.setattr(notify, "RETRY_SECONDS", 0.05)
    await until(lambda: world.bridge.connection == "online")
    world.pair(FakePhone(world.relay))
    for refusal in ("remote.computer_not_found", "remote.phone_control_off"):
        world.relay.refusal, world.relay.signals = refusal, []
        assert world.bridge.push is not None
        world.bridge.push.waiting(CHAT, refusal, refusal)
        await asyncio.sleep(0.2)
        assert world.relay.signals == []
        world.relay.refusal = None
        await until(lambda: world.relay.signals)


async def test_the_bridge_the_client_and_the_real_route_give_one_push_and_its_removal(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Phone control goes off and on in the middle, so the real server also refuses and registers again."""
    database = relay_tests.sqlite_engine(tmp_path / "server.db")
    Base.metadata.create_all(database)
    registry_tests._add_users(database)
    mac, phone_link = registry_tests.Link(database), registry_tests._phone_link(database)
    pushes: list[tuple[str, Any]] = []

    def record(_username: str, event_type: str, _path: str, _thread_id: str, **more: Any) -> str:
        """Keep one push at the door of the Apple sender."""
        assert set(more["link_ids"]) == {phone_link.id}
        pushes.append((event_type, more.get("answered") or more["collapse_id"]))
        return "queued"

    monkeypatch.setattr(dispatch, "send_push", record)
    monkeypatch.setattr(relay_client.hosted_link, "access_token", lambda *_: mac.token)
    monkeypatch.setattr(relay_client, "_mac_name", lambda: "Studio Mac")
    monkeypatch.setattr(relay_client.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(notify, "RETRY_SECONDS", 0.2)
    configure_notification_preferences(database)
    copy = relay_tests.Copy(relay_tests.relay_app(database, MemoryStore()))
    monkeypatch.setattr(settings, "hosted_api_url", copy.url)
    phone = FakePhone(world.relay)
    world.pair(phone)
    await world.bridge.stop()
    world.relay = cast(Any, relay_client.HostedRelay(world.engine, USER))
    await world.restart()
    try:
        await until(lambda: world.bridge.connection == "online")
        with Session(database) as session:
            server_registry.add_phone(
                session,
                registry_tests.ALICE,
                computer_id_for(public_key_bytes(base.COMPUTER_KEY)),
                mac.id,
                phone_link_id=phone_link.id,
                name=phone.name,
                device_public_key=to_base64(phone.paired.device_key),
                command_public_key=to_base64(phone.paired.command_key),
                now=datetime.now(UTC),
            )
        world.script = asks
        world.desk()
        turn = await world.turn()
        await until(lambda: pushes)
        [(event_type, event_id)] = pushes
        assert event_type == "computer_needs_you"
        await world.change(enabled=False)
        await world.change(enabled=True)
        turn.stop()
        await until(lambda: len(pushes) == 2)
        assert pushes[1][1] == event_id
        await until(lambda: not live_turns.running(CHAT))
    finally:
        await world.bridge.stop()
        copy.stop()
        configure_notification_preferences(None)
        database.dispose()


def test_a_card_hides_nothing() -> None:
    """A part of a card with no field of its own is in ``detail``, and only the known choices go out."""
    card = {
        "id": "c",
        "tool": "create_schedule",
        "arguments": {"prompt": "x"},
        "schedule": {"every": "day"},
        "chat_rule": False,
    }
    approval = requests.approval_of("t", ("", ""), card)
    assert approval is not None
    assert "every" in approval["detail"]
    assert (approval["choices"], approval["kind"], approval["complete"]) == (["accept", "decline"], "other", True)
    native = {"id": "c", "tool": "command", "kind": "command", "native": True, "options": ["decline", "new", "accept"]}
    shown = requests.approval_of("t", ("", ""), native)
    assert shown is not None
    assert shown["choices"] == ["decline", "accept"]
    assert requests.approval_of("t", ("", ""), {**card, "id": "a b"}) is None
    huge = {"request_id": "q", "questions": [{"id": "1", "question": "x" * 19_000, "options": []}] * 20}
    assert requests.questions_of("t", huge) is None


@pytest.mark.parametrize("parent", ["bad id", "x" * 201, "a\ud83d", None])
def test_a_strange_subagent_does_not_keep_a_request_from_the_phone(parent: str | None) -> None:
    """Send the card and the question with no name when the contract does not allow the id of the subagent."""
    named = {"subagent": {"id": "script-1/0", "name": "Tests"}}
    strange = {"subagent": {"id": parent, "name": "Tests"}}
    card = {"id": "c", "tool": "exec_command", "kind": "command", "arguments": {"command": "make"}}
    ask = {"request_id": "q", "questions": [{"id": "1", "question": "Go on?", "options": []}]}
    for build, data in ((requests.approval_of, (("", ""), card)), (requests.questions_of, (ask,))):
        *folder, event = data
        plain = build("t", *folder, event)
        assert plain is not None
        assert build("t", *folder, {**event, **named}) == {**plain, **named}
        assert build("t", *folder, {**event, **strange}) == plain


async def start_pairing(world: World) -> tuple[dict[str, Any], str]:
    """Make a code at the desk and wait for the offer.

    Args:
        world: The computer.

    Returns:
        The answer of the route and the offer.
    """
    status, code = await desk_answers(world.app, "/local/remote-control/pairing")
    assert status == 200
    return code, await until(lambda: world.relay.offers.get(code["id"]))


def phone_pairing(code: dict[str, Any]) -> Any:
    """Type the code on a phone.

    Args:
        code: The answer of the route.

    Returns:
        The phone side.
    """
    letters = code["qr_text"].rpartition(":")[2]
    number = 0
    for letter in letters:
        number = number * 32 + "0123456789ABCDEFGHJKMNPQRSTVWXYZ".index(letter)
    return base.PhonePairing((number >> 2).to_bytes(16, "big"), name="New phone")


def prove(change_id: str) -> str:
    """Answer the dialog as the desktop main process does.

    Args:
        change_id: The change.

    Returns:
        The proof.
    """
    data = dialog_proof.canonical(dialog_proof.read(USER, change_id))
    return hmac.new(bytes.fromhex(TEST_SECRET), data, hashlib.sha256).hexdigest()


async def state_of(world: World, pairing_id: str, state: str) -> dict[str, Any]:
    """Wait for a state of a pairing.

    Args:
        world: The computer.
        pairing_id: The pairing.
        state: The state.

    Returns:
        The answer of the route.
    """
    async with asyncio.timeout(10):
        while True:
            _, view = await desk_answers(world.app, f"/local/remote-control/pairing/{pairing_id}", method="GET")
            if view["state"] == state:
                return view
            await asyncio.sleep(0.01)


async def test_a_phone_pairs_after_allow(world: World) -> None:
    """Both sides show the same digits. The phone hears "allowed" only after it is stored, and can then connect."""
    await until(lambda: world.bridge.connection == "online")
    code, offer = await start_pairing(world)
    phone = phone_pairing(code)
    world.relay.frames_in.put_nowait(PairingText(code["id"], LINK, phone.request(offer)))
    asking = await state_of(world, code["id"], "asking")
    posted = world.relay.posted[LINK]
    digits = phone.digits(await asyncio.wait_for(posted.get(), 10))
    assert (asking["phone_name"], asking["code"]) == ("New phone", digits)
    assert (posted.empty(), world.rows(RemoteControlPhoneModel)) == (True, [])
    path = f"/local/remote-control/changes/{asking['change_id']}/confirm"
    assert (await desk_answers(world.app, path, {"proof": "0" * 64}))[0] == 403
    status, body = await desk_answers(world.app, path, {"proof": prove(asking["change_id"])})
    assert (status, [item["name"] for item in body["limits"]["phones"]]) == (200, ["New phone"])
    phone.finish(await asyncio.wait_for(posted.get(), 10), digits_confirmed=True)
    assert (await state_of(world, code["id"], "paired"))["change_id"] == asking["change_id"]
    assert [added.name for added in world.relay.added] == ["New phone"]
    # The server gave the sign-in of the phone with its request, and needs it back.
    assert world.relay.added_links == [LINK]
    await until(lambda: world.relay.closed_offers == [code["id"]])
    assert (await FakePhone(world.relay).connect()).ready["limits"]["all_chats"] is True


async def test_a_phone_pairs_when_a_new_code_opens_right_after_allow(world: World) -> None:
    """The person allows a phone and opens the next code before the computer told the server about the phone."""
    await until(lambda: world.bridge.connection == "online")
    code, offer = await start_pairing(world)
    phone = phone_pairing(code)
    world.relay.frames_in.put_nowait(PairingText(code["id"], LINK, phone.request(offer)))
    change_id = (await state_of(world, code["id"], "asking"))["change_id"]
    posted = world.relay.posted[LINK]
    phone.digits(await asyncio.wait_for(posted.get(), 10))
    path = f"/local/remote-control/changes/{change_id}/confirm"
    async with world.bridge._applying:
        # The answer waits behind another change, after the phone is stored.
        allow = asyncio.create_task(desk_answers(world.app, path, {"proof": prove(change_id)}))
        await until(lambda: world.rows(RemoteControlPhoneModel))
        second, _ = await start_pairing(world)
        assert world.relay.added == []
    assert (await allow)[0] == 200
    phone.finish(await asyncio.wait_for(posted.get(), 10), digits_confirmed=True)
    assert [added.name for added in world.relay.added] == ["New phone"]
    assert (await state_of(world, second["id"], "waiting"))["change_id"] is None


async def test_a_phone_pairs_when_the_limits_are_not_read_after_allow(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One failed read of the database after the phone is stored must not leave the phone without an answer."""
    await until(lambda: world.bridge.connection == "online")
    code, offer = await start_pairing(world)
    phone = phone_pairing(code)
    world.relay.frames_in.put_nowait(PairingText(code["id"], LINK, phone.request(offer)))
    change_id = (await state_of(world, code["id"], "asking"))["change_id"]
    posted = world.relay.posted[LINK]
    phone.digits(await asyncio.wait_for(posted.get(), 10))
    real = bridge_module.hosted_link.link_status

    def fail_once(*arguments: Any) -> Any:
        """Fail the first read only."""
        monkeypatch.setattr(bridge_module.hosted_link, "link_status", real)
        raise OSError("no database")

    monkeypatch.setattr(bridge_module.hosted_link, "link_status", fail_once)
    with pytest.raises(OSError, match="no database"):
        await desk_answers(
            world.app, f"/local/remote-control/changes/{change_id}/confirm", {"proof": prove(change_id)}
        )
    phone.finish(await asyncio.wait_for(posted.get(), 10), digits_confirmed=True)
    assert [added.name for added in world.relay.added] == ["New phone"]
    await until(lambda: world.bridge.connection == "online")


def fail_times(monkeypatch: pytest.MonkeyPatch, owner: Any, name: str, times: int) -> list[int]:
    """Let the first calls of a function fail as a database without an answer does.

    Args:
        monkeypatch: The fixture.
        owner: The module or object of the function.
        name: The name of the function.
        times: The number of calls that fail.

    Returns:
        A list that gets one entry for each call.
    """
    real = getattr(owner, name)
    calls: list[int] = []

    def fail(*arguments: Any, **named: Any) -> Any:
        """Fail, or answer as the real function."""
        calls.append(1)
        if len(calls) <= times:
            raise OSError("no database")
        return real(*arguments, **named)

    monkeypatch.setattr(owner, name, fail)
    return calls


@pytest.mark.parametrize("times", [1, 3])
async def test_the_connection_returns_after_the_limits_were_not_read(
    world: World, monkeypatch: pytest.MonkeyPatch, times: int
) -> None:
    """A failed read ends all connections. The computer comes back alone, without another change by the person."""
    monkeypatch.setattr(bridge_module, "HOUSEKEEPING_SECONDS", 0.05)
    await until(lambda: world.bridge.connection == "online")
    calls = fail_times(monkeypatch, bridge_module.hosted_link, "link_status", times)
    with pytest.raises(OSError, match="no database"):
        await on_thread(world.bridge.limits_changed)
    assert await until(lambda: len(calls) > times and world.bridge.connection == "online")
    assert world.bridge._limits is not None


@pytest.mark.parametrize("reader", ["housekeeping", "new code", "pairing", "removed phones", "two reads"])
async def test_a_phone_connects_again_after_any_read_of_the_limits_failed(
    world: World, monkeypatch: pytest.MonkeyPatch, reader: str
) -> None:
    """A failed read ends all sessions. The connection must end too, or the phone would wait for answers forever."""
    phone = await world.phone()
    keys = [ec.generate_private_key(ec.SECP256R1()) for _ in range(2)]
    other = await world.phone(FakePhone(world.relay, "Other phone", *keys)) if reader == "removed phones" else None
    connections = world.relay.connections
    monkeypatch.setattr(bridge_module, "HOUSEKEEPING_SECONDS", 0.05)
    calls = fail_times(monkeypatch, bridge_module.hosted_link, "link_status", 1)
    if reader == "new code":
        with pytest.raises(OSError, match="no database"):
            await on_thread(world.bridge.start_pairing)
    elif reader == "pairing":
        world.bridge._after_pairing()
    elif other is not None:
        with pytest.raises(OSError, match="no database"):
            await world.bridge.phones_removed([other.id])
    elif reader == "two reads":
        with pytest.raises(OSError, match="no database"):
            world.bridge._read_state()
        # The next read works before the loop can do anything about the failed one.
        world.bridge._read_state()
        assert world.bridge._limits is not None
    await until(lambda: calls and world.relay.connections > connections and world.bridge.connection == "online")
    # What the computer sent in the old session.
    world.relay.posted.clear()
    await phone.connect()
    assert (await phone.ask("chats.list"))["code"] == "ok"


@pytest.mark.parametrize("problem", ["two reads", "no database at the end", "no database at the turn end"])
async def test_an_unread_text_survives_an_end_while_the_connection_opens_again(
    world: World, monkeypatch: pytest.MonkeyPatch, problem: str
) -> None:
    """A turn ends while nobody listens, or while the database gives no answer. Its unread text goes to the queue."""
    phone = await world.phone()
    release = asyncio.Event()
    world.script = holding(release)
    sent = await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    await phone.ask("chats.steer", {"text": "also this"}, chat=CHAT, turn=sent["body"]["turn_id"])
    turn = await world.turn()
    world.script = finish_turn
    monkeypatch.setattr(bridge_module, "HOUSEKEEPING_SECONDS", 0.05)
    handler = world.bridge.handlers["chats"]
    assert isinstance(handler, chats.Handler)
    store = chats.get_steer_store()
    if problem == "no database at the turn end":
        calls = fail_times(monkeypatch, store, "withdraw", 1)
        release.set()
        await until(lambda: calls and not live_turns.running(CHAT) and not handler.is_starting(CHAT))
        assert turn.steer_ids
    elif problem == "no database at the end":
        fail_times(monkeypatch, store, "withdraw", 1)
    fail_times(monkeypatch, bridge_module.hosted_link, "link_status", 1)
    real_load = chats.ChatQueues.load

    async def load(queues: chats.ChatQueues) -> None:
        """End the turn while the connection opens again."""
        release.set()
        await until(lambda: not live_turns.running(CHAT))
        await real_load(queues)

    monkeypatch.setattr(chats.ChatQueues, "load", load)
    with pytest.raises(OSError, match="no database"):
        world.bridge._read_state()
    if problem == "two reads":
        world.bridge._read_state()
    else:
        world.bridge._apply_later()
    await until(lambda: [message.text for message in queue_of(world).messages] == ["also this"])
    # The person decides when it goes on, because the turn ended some time ago.
    assert queue_of(world).held
    await until(lambda: turn.steer_ids == {})
    await until(lambda: len(world.messages()) == 2)


@pytest.mark.parametrize("then", ["the turn ends", "the limits change again"])
async def test_a_text_that_no_queue_could_store_is_not_lost(
    world: World, monkeypatch: pytest.MonkeyPatch, then: str
) -> None:
    """The text left the turn, but the store of the queue failed. A later try still puts it into the queue."""
    monkeypatch.setattr(chats, "CLAIM_SECONDS", 0.2)
    phone = await world.phone()
    release = asyncio.Event()
    world.script = holding(release)
    sent = await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT)
    await phone.ask("chats.steer", {"text": "also this"}, chat=CHAT, turn=sent["body"]["turn_id"])
    turn = await world.turn()
    handler = world.bridge.handlers["chats"]
    assert isinstance(handler, chats.Handler)
    store = handler.queues._store
    failing = Mock(side_effect=RuntimeError("broken"))
    replace_part(handler.queues, "_store", failing)
    await world.change(enabled=False)
    await until(lambda: world.bridge._on == [])
    assert failing.called
    assert turn.steer_device("also this") is None
    replace_part(handler.queues, "_store", store)
    if then == "the turn ends":
        release.set()
        await until(lambda: not live_turns.running(CHAT))
        await world.change(enabled=True)
    else:
        await handler.drop_unpaired()
    await until(lambda: [message.text for message in queue_of(world).messages] == ["also this"])
    assert queue_of(world).held
    await until(lambda: turn.steer_ids == {})
    release.set()


async def test_a_queue_that_changes_while_phone_control_starts_again_keeps_the_change(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The start reads a queue while a message leaves it. The message does not come back, so it cannot run twice."""
    phone = await world.phone()
    handler = world.bridge.handlers["chats"]
    assert isinstance(handler, chats.Handler)
    queues = handler.queues
    first, second = (chats.QueuedMessage(phone.id, phone.name, text, TurnSettings(model=MODEL)) for text in "ab")
    await queues.change(CHAT, lambda _queue: chats.Queue(True, (first, second)))
    read, changed = threading.Event(), threading.Event()
    real_read = chats.QueuedMessage.read

    def slow_read(stored: dict[str, Any]) -> Any:
        """Give the change time after the rows were read."""
        read.set()
        changed.wait(0.5)
        return real_read(stored)

    monkeypatch.setattr(chats.QueuedMessage, "read", staticmethod(slow_read))
    loading = asyncio.create_task(queues.load())
    await until(read.is_set)
    change = asyncio.create_task(queues.change(CHAT, lambda queue: queue.without(first.id)))
    change.add_done_callback(lambda _task: changed.set())
    await asyncio.gather(loading, change)
    assert queue_of(world).messages == (second,)


async def test_phone_control_goes_on_after_a_start_without_the_database(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first read of a new process fails. Phone control still goes on, without the person."""
    monkeypatch.setattr(bridge_module, "HOUSEKEEPING_SECONDS", 0.05)
    await until(lambda: world.bridge.connection == "online")
    await world.bridge.stop()
    fail_times(monkeypatch, bridge_module.hosted_link, "link_status", 1)
    await world.restart()
    assert world.bridge.connection != "online"
    await until(lambda: world.bridge.connection == "online")


async def test_phone_control_goes_on_after_an_error_while_it_turns_on(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The limits are read, but the next work with the database fails. The computer tries it again."""
    monkeypatch.setattr(bridge_module, "HOUSEKEEPING_SECONDS", 0.05)
    await until(lambda: world.bridge.connection == "online")
    await world.bridge.stop()
    calls = fail_times(monkeypatch, bridge_module, "end_lost_turns", 2)
    await world.restart()
    await until(lambda: world.bridge.connection == "online")
    assert len(calls) == 3


async def test_nothing_is_read_again_after_the_app_stops(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stop during the time without the database ends the new tries, and nothing goes on later."""
    monkeypatch.setattr(bridge_module, "HOUSEKEEPING_SECONDS", 0.05)
    await until(lambda: world.bridge.connection == "online")
    calls = fail_times(monkeypatch, bridge_module.hosted_link, "link_status", 1000)
    with pytest.raises(OSError, match="no database"):
        await on_thread(world.bridge.limits_changed)
    await until(lambda: len(calls) >= 3)
    await world.bridge.stop()
    count = len(calls)
    await asyncio.sleep(0.3)
    assert len(calls) == count
    assert world.bridge._on == []


async def test_a_read_that_ends_after_the_stop_allows_nothing(world: World) -> None:
    """A worker thread can still read the limits while the app stops."""
    await until(lambda: world.bridge.connection == "online")
    await world.bridge.stop()
    await asyncio.to_thread(world.bridge._read_state)
    assert world.bridge._limits is None


@pytest.mark.parametrize("is_kept", [False, True])
async def test_a_pairing_ends_after_any_error_of_the_server_call(
    world: World, monkeypatch: pytest.MonkeyPatch, is_kept: bool
) -> None:
    """The token comes from the database, so the call can fail with another error than one of the relay.

    The phone leaves the list again. When that fails too, the person still sees the end and can remove the phone.
    """
    await until(lambda: world.bridge.connection == "online")
    code, offer = await start_pairing(world)
    phone = phone_pairing(code)
    world.relay.frames_in.put_nowait(PairingText(code["id"], LINK, phone.request(offer)))
    change_id = (await state_of(world, code["id"], "asking"))["change_id"]
    phone.digits(await asyncio.wait_for(world.relay.posted[LINK].get(), 10))
    monkeypatch.setattr(world.relay, "add_phone", AsyncMock(side_effect=OSError("no database")))
    if is_kept:
        monkeypatch.setattr(policy, "remove_phone", Mock(side_effect=OSError("no database")))
    path = f"/local/remote-control/changes/{change_id}/confirm"
    status, _ = await desk_answers(world.app, path, {"proof": prove(change_id)})
    assert status == 200
    await state_of(world, code["id"], "failed")
    assert len(world.rows(RemoteControlPhoneModel)) == is_kept


async def test_an_offer_goes_out_after_an_error_of_the_database(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The first call for a code fails before it reaches the server. The next one gives the offer."""
    await until(lambda: world.bridge.connection == "online")
    opened = AsyncMock(side_effect=[OSError("no database"), None])
    monkeypatch.setattr(world.relay, "open_offer", opened)
    status, code = await desk_answers(world.app, "/local/remote-control/pairing")
    assert status == 200
    await until(lambda: opened.await_count == 2)
    assert (await state_of(world, code["id"], "waiting"))["state"] == "waiting"


async def test_an_offer_comes_again_after_a_new_connection(world: World) -> None:
    """The server can lose an offer with the connection, so the same one goes out again, until a phone answered."""
    await until(lambda: world.bridge.connection == "online")
    code, offer = await start_pairing(world)
    world.relay.offers.clear()
    world.relay.frames_in.put_nowait(None)
    assert await until(lambda: world.relay.offers.get(code["id"])) == offer
    world.relay.frames_in.put_nowait(PairingText("another-offer", LINK, phone_pairing(code).request(offer)))
    world.relay.frames_in.put_nowait(PairingText(code["id"], LINK, phone_pairing(code).request(offer)))
    await state_of(world, code["id"], "asking")
    assert world.bridge.pairings._now is not None
    assert world.bridge.pairings._now.messages == 1


async def test_a_full_mailbox_delays_only_its_phone(monkeypatch: pytest.MonkeyPatch) -> None:
    """The texts go out later in their order, and the other phones do not wait. A phone that never reads ends."""
    monkeypatch.setattr(relay_module, "_FULL_RETRY_SECONDS", 0.05)
    ended: list[str] = []
    host: Any = SimpleNamespace(
        relay_overflow=ended.append, phones_removed=AsyncMock(), paired_ids=list, relay_changed=Mock()
    )
    server = FakeRelay()
    relay = RelayConnection(server, host, first_delay=0.01)
    server.full = {"slow": 3, "never": 10_000}
    task = asyncio.create_task(relay.run())
    try:
        await until(lambda: relay.state == "online")
        relay.send("phone", "slow", ["1", "2"])
        relay.send("phone", "never", ["x"])
        relay.send("phone", "quick", ["a"])
        assert await asyncio.wait_for(server.posted["quick"].get(), 5) == "a"
        assert server.full["slow"] > 0
        relay.send("phone", "slow", ["3"])
        assert [await asyncio.wait_for(server.posted["slow"].get(), 5) for _ in range(3)] == ["1", "2", "3"]
        assert relay._sizes == {("phone", "never"): 1}
        assert ended == []
        monkeypatch.setattr(relay_module, "_FULL_SECONDS", 0.1)
        await until(lambda: ended == ["never"])
        assert (relay._waiting, relay._sizes, relay._full) == ({}, {}, {})
    finally:
        task.cancel()


async def test_a_phone_that_the_server_does_not_know_loses_its_session(world: World) -> None:
    """The mailbox of a phone that is away for long is gone, so its session cannot go on."""
    phone = await world.phone()
    session = world.bridge._phones[phone.id].sessions["relay"]
    world.relay.gone.add(phone.id)
    session.push([{"type": "limits.changed", "limits": session.shown_limits(world.bridge._limits_or_refuse())}])
    await until(lambda: not session.is_open)


async def test_refuse_stores_nothing_and_tells_the_phone(world: World) -> None:
    """After a refusal in the dialog the phone hears it, and no phone is stored."""
    await until(lambda: world.bridge.connection == "online")
    code, offer = await start_pairing(world)
    phone = phone_pairing(code)
    world.relay.frames_in.put_nowait(PairingText(code["id"], LINK, phone.request(offer)))
    change_id = (await state_of(world, code["id"], "asking"))["change_id"]
    posted = world.relay.posted[LINK]
    phone.digits(await asyncio.wait_for(posted.get(), 10))
    status, _ = await desk_answers(world.app, f"/local/remote-control/changes/{change_id}", method="DELETE")
    assert status == 204
    with pytest.raises(RemoteControlError, match="refused"):
        phone.finish(await asyncio.wait_for(posted.get(), 10), digits_confirmed=True)
    await state_of(world, code["id"], "refused")
    assert (world.rows(RemoteControlPhoneModel), world.relay.added) == ([], [])


async def test_the_server_refuses_the_phone(world: World) -> None:
    """When the server takes no more phones, the phone is not stored and never hears "allowed"."""
    await until(lambda: world.bridge.connection == "online")
    world.relay.refuses_phones = True
    code, offer = await start_pairing(world)
    phone = phone_pairing(code)
    world.relay.frames_in.put_nowait(PairingText(code["id"], LINK, phone.request(offer)))
    change_id = (await state_of(world, code["id"], "asking"))["change_id"]
    await desk_answers(world.app, f"/local/remote-control/changes/{change_id}/confirm", {"proof": prove(change_id)})
    await state_of(world, code["id"], "failed")
    assert world.rows(RemoteControlPhoneModel) == []
    assert world.relay.posted[LINK].qsize() == 1


async def test_guesses_and_floods_end_the_pairing(world: World) -> None:
    """Five wrong codes end a pairing, and so do many texts that are no request."""
    await until(lambda: world.bridge.connection == "online")
    code, offer = await start_pairing(world)
    wrong = phone_pairing(code)
    request = wrong.request(offer)
    for _ in range(5):
        text = json.dumps({**json.loads(request), "mac": "A" * 43})
        world.relay.frames_in.put_nowait(PairingText(code["id"], LINK, text))
    await state_of(world, code["id"], "failed")
    world.relay.frames_in.put_nowait(PairingText(code["id"], LINK, request))
    second, _ = await start_pairing(world)
    for _ in range(40):
        world.relay.frames_in.put_nowait(PairingText(second["id"], LINK, "{}"))
    await state_of(world, second["id"], "failed")
    assert (await desk_answers(world.app, "/local/remote-control/pairing/unknown", method="GET"))[1][
        "state"
    ] == "expired"


@pytest.mark.parametrize("has_new_code", [False, True])
async def test_a_request_for_an_older_offer_does_not_end_the_new_code(world: World, has_new_code: bool) -> None:
    """A phone that answers the offer of an earlier code changes nothing, and is no guess. A flood of it still ends."""
    await until(lambda: world.bridge.connection == "online")
    code, offer = await start_pairing(world)
    late = phone_pairing(code).request(offer)
    _, second = await desk_answers(world.app, "/local/remote-control/pairing")
    new_offer = await until(lambda: world.relay.offers.get(second["id"]))
    if has_new_code:
        # The right MAC of the new code around the commitment of the older offer.
        phone = phone_pairing(second)
        phone.request(new_offer)
        values = replace(phone.values, commitment=read_base64(json.loads(offer)["commitment"]))
        late = base.encode_request(values, phone.secret)
    for _ in range(6):
        world.relay.frames_in.put_nowait(PairingText(second["id"], LINK, late))
    await until(lambda: world.bridge.pairings._now is not None and world.bridge.pairings._now.messages == 6)
    assert world.bridge.pairings.view(second["id"])["state"] == "waiting"
    assert world.bridge.pairings._now is not None
    assert world.bridge.pairings._now.guesses == 0
    world.relay.frames_in.put_nowait(PairingText(second["id"], LINK, phone_pairing(second).request(new_offer)))
    await state_of(world, second["id"], "asking")
    third, _ = await start_pairing(world)
    for _ in range(30):
        world.relay.frames_in.put_nowait(PairingText(third["id"], LINK, late))
    await state_of(world, third["id"], "failed")


async def test_a_pairing_needs_phone_control(world: World) -> None:
    """With phone control off no code exists, and turning it off ends an open question."""
    await until(lambda: world.bridge.connection == "online")
    code, offer = await start_pairing(world)
    request = phone_pairing(code).request(offer)
    world.relay.frames_in.put_nowait(PairingText(code["id"], LINK, request))
    change_id = (await state_of(world, code["id"], "asking"))["change_id"]
    await on_thread(policy.set_switch, world.engine, USER, "enabled", False)
    await on_thread(world.bridge.limits_changed)
    with pytest.raises(dialog_proof.ChangeEndedError):
        dialog_proof.read(USER, change_id)
    with pytest.raises(policy.LimitError):
        await on_thread(world.bridge.start_pairing)
    assert world.rows(RemoteControlPhoneModel) == []


async def test_no_code_is_made_when_phone_control_goes_off_first(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The screen asks for a code while phone control is on, and it is off when the code would be made."""
    await until(lambda: world.bridge.connection == "online")
    on_loop = world.bridge.on_loop

    def off_first(call: Callable[..., Any], *arguments: Any) -> Any:
        """Turn phone control off in the gap."""
        world.limits(enabled=False)
        world.bridge.limits_changed()
        return on_loop(call, *arguments)

    monkeypatch.setattr(world.bridge, "on_loop", off_first)
    with pytest.raises(policy.LimitError):
        await on_thread(world.bridge.start_pairing)
    # No offer went to the relay either, so no phone finds this computer.
    assert (world.bridge.pairings.open_id, world.relay.offers) == ("", {})


@pytest.mark.parametrize(
    "way", ["off", "off while a change is applied", "off and on at once", "sign out", "other account"]
)
async def test_an_open_code_is_dead_after_phone_control_was_off(world: World, way: str) -> None:
    """Off and a sign-out end the open code, and it does not work again after phone control goes on."""
    await until(lambda: world.bridge.connection == "online")
    code, offer = await start_pairing(world)
    request = phone_pairing(code).request(offer)
    if way == "off":
        await desk_answers(world.app, "/local/remote-control/switches/enabled", {"on": False}, "PUT")
    elif way == "off while a change is applied":
        async with world.bridge._applying:
            # The off waits behind another change, and phone control is on again before its turn comes.
            off = asyncio.create_task(world.change(enabled=False))
            await until(lambda: world.bridge._limits is not None and not world.bridge._limits.enabled)
            await asyncio.sleep(0.05)
            on = asyncio.create_task(world.change(enabled=True))
            await until(lambda: world.bridge._limits is not None and world.bridge._limits.enabled)
        await asyncio.gather(off, on)
    elif way == "off and on at once":
        # Both changes are read before the event loop has a turn for the first one.
        for enabled in (False, True):
            world.limits(enabled=enabled)
            world.bridge.limits_changed()
        assert world.bridge._limits is not None
        assert world.bridge._limits.enabled
    elif way == "sign out":
        await on_thread(hosted_link.clear_link, world.engine, USER)
    else:
        pair = {"access_token": "skyl_at_x", "refresh_token": "skyl_rt_x", "expires_in": 60, "scope": ""}
        other = {**pair, "account": {"email": "other-test-account"}}
        await on_thread(hosted_link._save_pair, world.engine, USER, other)
    await world.change(enabled=True)
    status, view = await desk_answers(world.app, f"/local/remote-control/pairing/{code['id']}", method="GET")
    assert (status, view["state"]) == (200, "failed")
    # The relay forgets the offer, so a phone that asks for it later gets none, also after a new connection.
    await until(lambda: world.relay.closed_offers == [code["id"]])
    world.relay.offers.clear()
    world.bridge.pairings.reopen()
    world.relay.frames_in.put_nowait(PairingText(code["id"], LINK, request))
    await asyncio.sleep(0.1)
    assert world.relay.offers == {}
    assert world.bridge.pairings.view(code["id"])["state"] == "failed"
    assert world.relay.posted[LINK].empty()
    assert world.rows(RemoteControlPhoneModel) == []


class FakeConnection:
    """The part of ``DirectConnection`` that the bridge uses."""

    def __init__(self, phone: FakePhone) -> None:
        """Bind it to a phone that proved its key.

        Args:
            phone: The phone.
        """
        self.phone = phone.paired
        self.incoming: asyncio.Queue[str | None] = asyncio.Queue()
        self.is_closed = False
        self._out = phone.relay.posted[phone.id]

    def send(self, text: str) -> None:
        """Give a text to the phone."""
        self._out.put_nowait(text)

    def close(self) -> None:
        """End the connection."""
        self.is_closed = True
        self.incoming.put_nowait(None)

    def unsent_bytes(self) -> int:
        """Say that nothing waits."""
        return 0

    async def receive(self) -> str | None:
        """Wait for a text of the phone."""
        return await self.incoming.get()


async def direct(world: World, phone: FakePhone) -> tuple[FakeConnection, Awaitable[None]]:
    """Connect a phone straight to the computer.

    Args:
        world: The computer.
        phone: The phone.

    Returns:
        The connection and the running ``serve``.
    """
    connection = FakeConnection(phone)
    replace_part(phone, "push", connection.incoming.put_nowait)
    serving = asyncio.create_task(world.bridge.serve(cast(Any, connection)))
    handshake = base.PhoneHandshake(ec.generate_private_key(ec.SECP256R1()))
    phone.push(handshake.answer(await phone.text()))
    phone.session = handshake.finish(await phone.text())
    phone.counter = phone.sequence = 0
    await phone.read()
    return connection, serving


async def test_one_command_id_over_both_routes_runs_one_time(world: World) -> None:
    """The direct connection uses the same session, limits and log, and a removal closes its socket."""
    phone = await world.phone()
    first = await phone.ask("limits.read", command_id=b"d" * 16)
    fresh, world.bridge._list_deadline = world.bridge._list_deadline, None
    connection, serving = await direct(world, phone)
    # With an old list of removed phones, not even the names of the folders go out on this route.
    assert phone.ready["limits"]["folders"] == []
    world.bridge._list_deadline = fresh
    again = await phone.ask("limits.read", command_id=b"d" * 16)
    assert (first["repeated"], again["code"], again["repeated"]) == (False, "ok", True)
    # No command runs then either.
    world.bridge._list_deadline = None
    old = await phone.ask("limits.read", command_id=b"e" * 16)
    assert old["code"] == "server_needed"
    world.bridge._list_deadline = fresh
    assert (await phone.ask("limits.read", command_id=b"e" * 16))["code"] == "ok"
    await on_thread(policy.remove_phone, world.engine, USER, phone.id)
    await on_thread(world.bridge.limits_changed)
    assert connection.is_closed
    await asyncio.wait_for(serving, 10)


async def test_when_a_direct_connection_may_exist(world: World) -> None:
    """It needs the switch, a phone and a sign-in. An old list of removed phones does not end it."""
    phone = await world.phone()
    assert not world.bridge.is_allowed()
    await world.change(route=True)
    assert world.bridge.is_allowed()
    assert [paired.phone_id for paired in world.bridge.paired_phones()] == [phone.id]
    assert world.bridge.computer_id() == phone.session._values.computer_id
    world.bridge._list_deadline = None
    assert world.bridge.is_allowed()
    assert world.bridge.load_tls_key() is None
    world.bridge.store_tls_key(b"test key")
    assert world.bridge.load_tls_key() == b"test key"


async def test_an_unknown_error_of_the_relay_does_not_end_the_sender(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One task sends for all phones. After an error that nobody expected it tries again."""
    phone = await world.phone()
    post, errors = world.relay.post, [RuntimeError("broken")]

    async def broken(*args: Any) -> None:
        """Fail one time."""
        if errors:
            raise errors.pop()
        await post(*args)

    monkeypatch.setattr(world.relay, "post", broken)
    assert (await phone.ask("chats.send", {"client_turn_id": "1", "text": "one"}, chat=CHAT))["code"] == "ok"
    assert errors == []


async def test_the_app_starts_when_phone_control_cannot_go_on(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A database error stops only phone control. The person turns it off and on again."""
    await world.phone()
    await world.bridge.stop()
    end_lost_turns, errors = bridge_module.end_lost_turns, [RuntimeError("broken")]

    def broken(engine: Engine, username: str) -> set[str]:
        """Fail one time."""
        if errors:
            raise errors.pop()
        return end_lost_turns(engine, username)

    monkeypatch.setattr(bridge_module, "end_lost_turns", broken)
    await world.restart()
    assert (errors, world.bridge._on) == ([], [])
    await world.change(enabled=False)
    await world.change(enabled=True)
    await until(lambda: world.bridge.connection == "online")
