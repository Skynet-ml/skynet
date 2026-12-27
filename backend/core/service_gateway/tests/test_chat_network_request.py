"""Check that only the user's approval opens a host, and only the host of the card (SKY-1408)."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

from core.config import app_env
from core.sandbox.environment import NetworkPolicy
from core.service_gateway.agents import chat_network_request
from core.service_gateway.agents.chat_environment import ALLOWED_HOSTS_MAX, default_environment_id, new_default
from core.service_gateway.agents.chat_network_request import (
    ALLOW_HOST_TOOL,
    HostRefusedError,
    HostRequest,
    allow_host_tool,
    approved_host,
    prepare_host,
)
from core.service_gateway.agents.generalist import (
    SUBAGENT_EXCLUDED_TOOLS,
    ApprovalRegistry,
    _TurnAuthoringFlag,
    _wrap_tool_with_approval,
    approval_key,
)
from core.service_gateway.tests.test_chat_environment_setup import Rig, run
from core.storage.models import AgentConversationModel, Base, ChatEnvironmentModel

HOST = "blocked.example.net"
MODES = ["supervised", "auto_accept_edits", "auto", "full_access"]
TEST_DB_URL = app_env("APP_BUDGET_TEST_DB_URL") or ""


def limited(tmp_path: Path, **values: Any) -> Rig:
    """Store alice's chat, with an environment that lists no host.

    Args:
        tmp_path: The test's folder.
        **values: Other columns of the environment.

    Returns:
        The rig.
    """
    rig = Rig(tmp_path, script="")
    rig.edit(**{"network_level": "limited", **values})
    with Session(rig.engine) as session:
        if session.get(AgentConversationModel, "chat-1") is None:
            session.add(AgentConversationModel(id="chat-1", username="alice", title="t"))
            session.commit()
    return rig


class Turn:
    """One turn of a chat with the tool behind the real approval gate."""

    def __init__(self, engine: Engine, mode: str = "full_access", username: str = "alice") -> None:
        """Wrap the tool as the turn does.

        Args:
            engine: The database.
            mode: The chat mode.
            username: The user of the turn.
        """
        self.events: list[dict[str, Any]] = []
        self.registry = ApprovalRegistry()
        self.username = username
        flag = _TurnAuthoringFlag()
        flag.prepare_host = partial(prepare_host, engine, username, "chat-1")
        self.tool = _wrap_tool_with_approval(
            allow_host_tool(engine, username),
            trust_mode=cast(Any, mode),
            registry=self.registry,
            emit=self.events.append,
            outer_loop=asyncio.get_running_loop(),
            authoring_flag=flag,
            approval_owner=username,
        )

    async def ask(self, host: str = HOST) -> tuple[asyncio.Task[Any], dict[str, Any]]:
        """Call the tool and wait for its card.

        Args:
            host: The agent's host.

        Returns:
            The running call and the card.
        """
        call = asyncio.create_task(cast(Any, self.tool.func)._async_body(host=host, reason="To read\nthe data."))
        for _ in range(500):
            if cards := [event["data"] for event in self.events if event["event"] == "pending_approval"]:
                return call, cards[-1]
            assert not call.done(), call.result()
            await asyncio.sleep(0.01)
        raise AssertionError("no card")

    def answer(self, card: dict[str, Any], approved: bool) -> None:
        """Answer a card as the browser does.

        Args:
            card: The card.
            approved: The answer.
        """
        self.registry.resolve(approval_key(card["id"], self.username), approved)


@pytest.mark.parametrize("mode", MODES)
async def test_only_an_approval_opens_the_host_and_the_same_box_gets_it(tmp_path: Path, mode: str) -> None:
    """Each mode asks. A declined host stays blocked, and an approved one works with the next command of the box."""
    rig = limited(tmp_path)
    runner = rig.runner()
    await asyncio.to_thread(run, runner, "true")
    turn = Turn(rig.engine, mode)

    call, card = await turn.ask(" Blocked.Example.NET. ")
    assert card["arguments"] == {"host": HOST, "environment": "Default", "reason": "To read the data."}
    assert card["chat_rule"] is False
    assert rig.row().allowed_hosts == []
    turn.answer(card, False)
    assert await call == "User declined"
    await asyncio.to_thread(run, runner, "true")
    assert rig.row().allowed_hosts == []
    assert cast(NetworkPolicy, rig.boxes[0].network_policy).disabled

    turn.events.clear()
    call, card = await turn.ask()
    turn.answer(card, True)
    assert (await call)["allowed"] == HOST
    assert turn.events[-1]["data"]["status"] == "ok"
    await asyncio.to_thread(run, runner, "true")
    assert len(rig.boxes) == 1
    assert cast(NetworkPolicy, rig.boxes[0].network_policy).allowed_hosts == (HOST,)
    assert approved_host.get() is None
    await asyncio.to_thread(runner.close)


@pytest.mark.parametrize(
    ("host", "values", "said"),
    [
        ("10.0.0.1", {}, "not a public host"),
        ("metadata.google.internal", {}, "not a public host"),
        ("example.net:8443", {}, "not a public host"),
        ("https://example.net/x", {}, "not a public host"),
        ("re:.*", {}, "not a public host"),
        ("", {}, "not a public host"),
        ("*.example.net", {}, "one exact host"),
        ("API.example.com.", {"allowed_hosts": ["api.example.com"]}, "already allowed"),
        ("a.b.example.com", {"allowed_hosts": ["*.example.com"]}, "already allowed"),
        ("pypi.org", {"allow_package_managers": True}, "already allowed"),
        (HOST, {"network_level": "none"}, "network of this environment is off"),
        (HOST, {"network_level": "a level of a newer server"}, "network of this environment is off"),
        (HOST, {"network_level": "full"}, "already reaches every public host"),
        (HOST, {"allowed_hosts": [f"h{n}.example.com" for n in range(ALLOWED_HOSTS_MAX)]}, "the limit"),
    ],
)
async def test_a_host_that_a_card_cannot_open_gets_no_card(
    tmp_path: Path, host: str, values: dict[str, Any], said: str
) -> None:
    """The agent gets the reason, and nothing changes."""
    rig = limited(tmp_path, **values)
    turn = Turn(rig.engine)
    result = await cast(Any, turn.tool.func)._async_body(host=host, reason="r")
    assert said in result["error"]
    assert [event["event"] for event in turn.events] == ["tool_start", "tool_end"]
    assert turn.events[-1]["data"]["status"] == "error"
    assert rig.row().allowed_hosts == values.get("allowed_hosts", [])


async def test_a_chat_of_another_user_gets_no_card(tmp_path: Path) -> None:
    """Mallory's turn cannot name alice's chat, and an approval never reaches alice's environment."""
    rig = limited(tmp_path)
    turn = Turn(rig.engine, username="mallory")
    assert "This chat is gone" in (await cast(Any, turn.tool.func)._async_body(host=HOST, reason="r"))["error"]
    stolen = HostRequest(rig.id, "Default", HOST, "r")
    assert "error" in chat_network_request._allow(rig.engine, "mallory", stolen)
    assert rig.row().allowed_hosts == []


async def test_the_tool_alone_allows_nothing(tmp_path: Path) -> None:
    """A call that did not pass the gate changes nothing."""
    rig = limited(tmp_path)
    result = await cast(Any, allow_host_tool(rig.engine, "alice").func)(host=HOST, reason="r")
    assert "did not approve" in result["error"]
    assert rig.row().allowed_hosts == []
    assert ALLOW_HOST_TOOL in SUBAGENT_EXCLUDED_TOOLS


async def test_the_level_that_the_user_changes_during_the_card_wins(tmp_path: Path) -> None:
    """An approval after a change to None opens nothing."""
    rig = limited(tmp_path)
    turn = Turn(rig.engine)
    call, card = await turn.ask()
    rig.edit(network_level="none")
    turn.answer(card, True)
    assert "is off" in (await call)["error"]
    assert turn.events[-1]["data"]["status"] == "error"
    assert rig.row().allowed_hosts == []


async def test_the_environment_of_the_card_changes_when_the_chat_moves(tmp_path: Path) -> None:
    """A chat that takes another environment during the card does not open the other one."""
    rig = limited(tmp_path)
    turn = Turn(rig.engine)
    call, card = await turn.ask()
    with Session(rig.engine) as session:
        other = new_default("alice")
        other.id, other.name = "other", "Other"
        session.add(other)
        session.get_one(AgentConversationModel, "chat-1").environment_id = "other"
        session.commit()
    turn.answer(card, True)
    assert (await call)["environment"] == card["arguments"]["environment"] == "Default"
    assert rig.row().allowed_hosts == [HOST]
    with Session(rig.engine) as session:
        assert session.get_one(ChatEnvironmentModel, "other").allowed_hosts == []


def test_an_approval_ends_the_saved_copy_of_the_old_list(tmp_path: Path) -> None:
    """The next new sandbox runs the setup with the new host, so the old copy costs nothing more."""
    copy = {"key": "k", "created_at": datetime.now(UTC).isoformat()}
    rig = limited(tmp_path, saved_copy=copy)
    request = prepare_host(rig.engine, "alice", "chat-1", {"host": HOST, "reason": "r"})
    chat_network_request._allow(rig.engine, "alice", request)
    assert "ended" in (rig.row().saved_copy or {})


def test_a_user_with_no_stored_environment_can_approve(tmp_path: Path) -> None:
    """The first approval stores the default environment."""
    rig = limited(tmp_path)
    with Session(rig.engine) as session:
        session.delete(session.get_one(ChatEnvironmentModel, rig.id))
        session.commit()
    request = prepare_host(rig.engine, "alice", "chat-1", {"host": HOST, "reason": "r"})
    assert chat_network_request._allow(rig.engine, "alice", request)["allowed"] == HOST
    assert rig.row().allowed_hosts == [HOST]


async def test_two_tabs_that_approve_the_same_host_store_it_once(tmp_path: Path) -> None:
    """Both calls succeed."""
    rig = limited(tmp_path)
    turns = [Turn(rig.engine), Turn(rig.engine)]
    asked = [await turn.ask() for turn in turns]
    for turn, (_, card) in zip(turns, asked, strict=True):
        turn.answer(card, True)
    assert [(await call)["allowed"] for call, _ in asked] == [HOST, HOST]
    assert rig.row().allowed_hosts == [HOST]


def test_an_unknown_failure_shows_no_detail(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The text of a database error stays out of the chat and the log."""

    def broken(_arguments: dict[str, Any]) -> HostRequest:
        """Fail as a database does.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("password=hunter2")

    said = asyncio.run(chat_network_request.prepare_host_for_approval(broken, {}))
    assert isinstance(said, str)
    assert "hunter2" not in said + caplog.text
    assert issubclass(HostRefusedError, RuntimeError)


@pytest.fixture
def postgres() -> Iterator[Engine]:
    """Make the tables in a schema of their own.

    Yields:
        The engine.
    """
    schema = f"network_request_{uuid4().hex}"
    admin = create_engine(TEST_DB_URL)
    with admin.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA {schema}"))
    engine = create_engine(TEST_DB_URL, connect_args={"options": f"-csearch_path={schema},public"}, pool_size=10)
    try:
        Base.metadata.create_all(engine, checkfirst=False)
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        admin.dispose()


@pytest.mark.skipif(
    not TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)
def test_approvals_at_the_same_time_lose_no_host(postgres: Engine) -> None:
    """Eight cards of a user with no stored environment add every host, on real row locks."""
    environment = default_environment_id("alice")
    together = threading.Barrier(8)

    def approve(number: int) -> dict[str, Any]:
        """Approve one host with the others.

        Args:
            number: The card; two cards name each host.

        Returns:
            The tool's result.
        """
        request = HostRequest(environment, "Default", f"h{number // 2}.example.com", "r")
        together.wait(10)
        return chat_network_request._allow(postgres, "alice", request)

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(approve, range(8)))
    assert all("allowed" in result for result in results), results
    with Session(postgres) as session:
        hosts = session.get_one(ChatEnvironmentModel, environment).allowed_hosts
    assert sorted(hosts) == [f"h{n}.example.com" for n in range(4)]
