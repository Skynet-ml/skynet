"""Tests for a chat that changes its CLI account while the old account still owes a reply.

Claude Code replies by itself after a background task ends. That reply belongs to the account that ran the
task. The route, the locks, the stored rows and the processes are real; only the ``claude`` binary is a fake.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ...exceptions import ServiceError
from ...local import cli_accounts, cli_busy, cli_quota
from ...local.chat_providers import kept_clis, registry
from ...local.chat_providers.base import ChatMode, ProviderModel
from ...local.chat_providers.registry import host_cli_models, tagged_rows
from ...local.tests.test_chat_provider_claude import (  # noqa: F401
    _INIT,
    _RESULT,
    _SUGGESTION,
    _Fed,
    _gone,
    _log,
    _said,
    _task_line,
    _until,
    fake_cli,
    fed,
    no_live,
)
from ...service_gateway.agents import cli_turn
from ...service_gateway.agents.cli_turn import CLI_SESSION_FILE
from ...service_gateway.agents.subagents import SubagentPickError, resolve_pick
from ...service_gateway.tests.test_cli_turn import _never, _program
from ...storage.models import AgentConversationModel, AgentMessageModel
from ..model_catalog import CatalogModel
from ..routers import generalist_agent as agent_mod
from ..routers.agent_history import create_agent_history_router
from .test_claude_code_turn_route import _CODEX_PICK, _PICK, _Store, _WakingChat, client  # noqa: F401

_CLAUDE = "claude-code"
_KNOWN = [{"role": "user", "content": "one"}, {"role": "assistant", "content": "first"}]
_LIMIT = {"status": "rejected", "rateLimitType": "five_hour", "resetsAt": int(time.time()) + 3600}
_FAILED = {**_RESULT, "subtype": "error_during_execution", "is_error": True, "errors": ["API Error: 500"]}
_DUE_REPLIES: dict[str, list[dict[str, Any]]] = {
    "arrives": [_RESULT],
    "fails": [_FAILED],
    "limit": [{"type": "rate_limit_event", "rate_limit_info": _LIMIT}, _FAILED],
    "never": [],
    "stop": [_RESULT],
}


class _SwitchingChat(_WakingChat):
    """A stored chat on the added account "Work", whose CLI owes a reply."""

    def __init__(self, app: Any, engine: Engine, fed: _Fed, folder: Path) -> None:  # noqa: F811
        """Start with no chat.

        Args:
            app: The app that serves the chat routes.
            engine: The chat's database.
            fed: The fake CLI.
            folder: The turns' working folder.
        """
        super().__init__(app, "", engine)
        self.fed = fed
        self.folder = folder
        self.work = cli_accounts.add(_CLAUDE).id
        self.home = cli_accounts.add(_CLAUDE).id
        cli_accounts.keep_email(_CLAUDE, self.work, "work@example.com")
        cli_accounts.keep_email(_CLAUDE, self.home, "home@example.com")
        self.routed: list[dict[str, str]] = []

    async def turn(self, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Run a turn on the real provider, as the agent does.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        events: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self.routed.append(dict(kwargs["subagents"].accounts) if kwargs.get("subagents") else {})
        cid = kwargs["feedback_target"].conversation_id
        task = asyncio.create_task(
            cli_turn.run_host_cli_turn(
                _program(),
                model=_PICK,
                cwd=self.folder,
                mode=ChatMode.FULL_ACCESS,
                system_prompt="s",
                history=kwargs["chat_history"],
                fields={"wizard_state": "{}", "user_message": kwargs["user_message"]},
                state_file=agent_mod.local_workspace(cid) / CLI_SESSION_FILE,
                conversation_id=cid,
                emit=events.put_nowait,
                approve=_never,
                turn_settings=kwargs["cli_settings"],
            )
        )
        task.add_done_callback(lambda _task: events.put_nowait(None))
        try:
            while (event := await events.get()) is not None:
                yield event
            try:
                yield {"event": "done", "data": {"assistant_message": task.result(), "model": _PICK}}
            except ServiceError as error:
                yield {"event": "error", "data": {"error": str(error)}}
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def owe(self, **fields: Any) -> kept_clis.KeptCli:
        """Run the first turn on "Work" and end its background task.

        Args:
            **fields: More request fields.

        Returns:
            The kept CLI, which owes a reply.
        """
        first = asyncio.create_task(self.send("one", conversation_id=None, cli_account=self.work, **fields))
        await _until(lambda: self.fed.prompts() == 1)
        self.fed.feed(_INIT, _task_line("task_started"), _said("first"), _RESULT, _SUGGESTION)
        stream = await asyncio.wait_for(first, 10)
        self.conversation_id = json.loads(stream.split("data: ", 1)[1].split("\n", 1)[0])["conversation_id"]
        entry = kept_clis.kept["sess-1"]
        self.fed.feed(_task_line("task_notification"))
        await _until(lambda: entry.reply_until > 0)
        return entry

    async def switch(self, **extra: Any) -> asyncio.Task[Any]:
        """Send "two" on the first account, and wait until it waits for the due reply.

        Args:
            **extra: More arguments of ``send_until``.

        Returns:
            The request.
        """
        fields = {"left": asyncio.Event(), "cli_account": cli_accounts.FIRST, "chat_history": _KNOWN, **extra}
        request = asyncio.create_task(self.send_until("two", self.conversation_id, **fields))
        await _until(agent_mod._turn_order_lock(self.conversation_id).locked)
        return request

    async def begin_reply(self) -> None:
        """Let the old CLI begin its due reply, and wait until a turn on "Work" streams it."""
        self.fed.feed(_INIT, _said("own"), cli=0)
        await _until(lambda: "sess-1" not in kept_clis.kept)

    async def answer(self, *requests: asyncio.Task[Any]) -> None:
        """Answer each prompt of a new session until the requests end.

        Args:
            *requests: The requests.
        """
        ended = asyncio.gather(*requests)
        answered = 1
        async with asyncio.timeout(15):
            while not ended.done():
                if self.fed.prompts() > answered:
                    answered += 1
                    session = {"session_id": f"sess-{answered}"}
                    self.fed.feed({**_INIT, **session}, _said("answer"), {**_RESULT, **session}, _SUGGESTION)
                await asyncio.sleep(0.02)
        await ended
        await self.settle()

    def given(self) -> list[str]:
        """Read the earlier chat text that each new session got.

        Returns:
            The text of each prompt after the first one.
        """
        prompts = [m["message"]["content"][0]["text"] for m in _log(self.fed.log, "stdin") if m["type"] == "user"]
        return [p.split("<conversation>\n")[1].split("\n</conversation>")[0] for p in prompts[1:]]

    def notices(self) -> list[tuple[str, str, str]]:
        """Read the stored notices.

        Returns:
            For each notice the reply that shows it, its kind and its message.
        """
        with Session(self.engine) as session:
            rows = session.query(AgentMessageModel).order_by(AgentMessageModel.id).all()
            return [
                (row.content, notice["kind"], notice["message"])
                for row in rows
                for notice in (row.router_metadata or {}).get("notices") or []
            ]

    def account(self) -> str | None:
        """Read the account that the chat runs on.

        Returns:
            The account id.
        """
        return cli_accounts.recorded(_CLAUDE, agent_mod.local_workspace(self.conversation_id))


@pytest.fixture
def switching(
    client: TestClient,  # noqa: F811
    fed: _Fed,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> _SwitchingChat:
    """Build the chat with a sign-out that touches no real account.

    Args:
        client: The test client.
        fed: The fake CLI.
        tmp_path: Holds the state and the chat folders.
        monkeypatch: Replaces the agent and the vendor's account commands.

    Returns:
        The chat.
    """
    monkeypatch.setattr(agent_mod.settings, "local_mode", True)
    monkeypatch.setattr(agent_mod.settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(cli_turn, "claude_login_token", lambda _settings: "")
    signed_out: list[str] = []
    monkeypatch.setattr(cli_accounts, "signed_in", lambda _provider, account: account not in signed_out)
    monkeypatch.setattr(cli_accounts, "_command", lambda _provider, account, *_args: signed_out.append(account))
    # A turn asks for the quota of its account; no test may start a CLI to read it.
    monkeypatch.setattr(cli_quota, "used_up_accounts", lambda _settings, asked: {row.id: None for row in asked})
    engine = create_engine(f"sqlite:///{tmp_path / 'chat.db'}", connect_args={"check_same_thread": False})
    cast(FastAPI, client.app).include_router(create_agent_history_router(job_store=_Store(engine)))
    chat = _SwitchingChat(client.app, engine, fed, tmp_path)
    monkeypatch.setattr(agent_mod, "run_generalist_agent", chat.turn)
    return chat


@pytest.mark.parametrize("action", ["none", "sign_out", "second_switch", "delete"])
@pytest.mark.parametrize("due", list(_DUE_REPLIES))
async def test_a_due_reply_ends_on_its_own_account_before_the_switch(
    switching: _SwitchingChat, monkeypatch: pytest.MonkeyPatch, due: str, action: str
) -> None:
    """The reply has its own row, limit, error and account lock, and the new session starts after it.

    Args:
        switching: The chat.
        monkeypatch: Makes the wait for a reply that never comes short.
        due: What the due reply does; ``stop`` is the user's Stop of the new message during the reply.
        action: What the user does at the same time.
    """
    chat = switching
    begins = due != "never"
    if not begins:
        monkeypatch.setattr(kept_clis, "BEGIN_SECONDS", 0.5)
    old = await chat.owe()
    left = asyncio.Event()
    requests = [await chat.switch(left=left)]
    if begins:
        await chat.begin_reply()

    if action == "sign_out":
        await cli_accounts.sign_out(_CLAUDE, chat.work)
    elif action == "second_switch":
        second = chat.send_until(
            "three", chat.conversation_id, asyncio.Event(), cli_account=chat.home, chat_history=_KNOWN
        )
        requests.append(asyncio.create_task(second))
        await asyncio.sleep(0.1)
    elif action == "delete":
        async with AsyncClient(transport=ASGITransport(app=chat.app), base_url="http://test") as http:
            assert (await http.delete(f"/agent/conversations/{chat.conversation_id}")).status_code == 204
    if due == "stop":
        left.set()
    if action != "delete":
        assert chat.fed.prompts() == 1
        chat.fed.feed(*_DUE_REPLIES[due], cli=0)
    await chat.answer(*requests)

    if action == "delete":
        with Session(chat.engine) as session:
            assert session.query(AgentConversationModel).count() == 0
        assert chat.fed.prompts() == 1
        # The stop of a turn that streams can take longer than one wait.
        assert await _gone(old.proc.pid) or await _gone(old.proc.pid)
        assert not kept_clis.kept
        return
    own = ["<wake>", "own"] if begins else []
    two = ["two"] if due == "stop" else ["two", "answer"]
    three = ["three", "answer"] if action == "second_switch" else []
    assert chat.rows() == ["one", "first", *own, *two, *three]
    text = "user: one\n\nassistant: first" + ("\n\nassistant: own" if begins else "")
    sessions = (due != "stop") + (action == "second_switch")
    assert chat.given() == [text] * sessions

    lost = "The account was signed out." if action == "sign_out" else "The settings changed."
    expected = {
        "fails": [("own", "other", agent_mod._WAKE_FAILED)],
        # The CLI's error says it. A reply that the CLI began by itself moves to no other account.
        "limit": [("own", "other", agent_mod._WAKE_FAILED)],
        "never": [("first", "other", f"{lost} Claude Code may not have replied")],
    }.get(due, [])
    found = chat.notices()
    assert [notice[:2] for notice in found] == [notice[:2] for notice in expected]
    assert all(real[2].startswith(want[2]) for real, want in zip(found, expected, strict=True))

    # The accounts have emails; the stored chat and the text for the model must not.
    with Session(chat.engine) as session:
        stored = [(row.content, row.router_metadata) for row in session.query(AgentMessageModel)]
    assert "@example.com" not in json.dumps([stored, chat.given()], default=str)
    assert cli_accounts.find(_CLAUDE, chat.home).email == "home@example.com"

    new = chat.home if action == "second_switch" else cli_accounts.FIRST
    assert chat.account() == (new if sessions else chat.work)
    # Only the chat's newest CLI can wait for the next message. After a Stop that is the old one.
    if sessions or action == "sign_out":
        assert await _gone(old.proc.pid)
    assert len(kept_clis.kept) == (0 if not sessions and action == "sign_out" else 1)
    for pid in chat.fed.pids():
        assert pid in [entry.proc.pid for entry in kept_clis.kept.values()] or await _gone(pid)


async def test_a_due_reply_that_fails_with_no_text_tells_it_in_the_last_reply(switching: _SwitchingChat) -> None:
    """The failed reply leaves no row, so the reply before it shows the notice.

    Args:
        switching: The chat.
    """
    await switching.owe()
    request = await switching.switch()
    switching.fed.feed(_INIT, _FAILED, cli=0)
    await switching.answer(request)
    assert switching.rows() == ["one", "first", "two", "answer"]
    [(reply, kind, message)] = switching.notices()
    assert (reply, kind) == ("first", "other")
    assert message == f"{agent_mod._WAKE_FAILED} Claude Code could not answer: API Error: 500"


async def test_a_sign_out_before_a_turn_takes_the_due_reply_tells_that_it_is_lost(
    switching: _SwitchingChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLI stops with its half reply, so the chat gets the notice and the switch goes on.

    Args:
        switching: The chat.
        monkeypatch: Holds the turn that takes the due reply until the sign-out ended.
    """
    signed_out = asyncio.Event()

    async def wait_for_sign_out(_provider: str) -> None:
        """Wait where a turn waits for a CLI update."""
        await signed_out.wait()

    old = await switching.owe()
    request = await switching.switch()
    monkeypatch.setattr(cli_busy, "wait_for_update", wait_for_sign_out)
    switching.fed.feed(_INIT, _said("own"), cli=0)
    await _until(lambda: old.woke)
    await cli_accounts.sign_out(_CLAUDE, switching.work)
    signed_out.set()
    await switching.answer(request)
    assert switching.rows() == ["one", "first", "two", "answer"]
    [(reply, _kind, message)] = switching.notices()
    assert reply == "first"
    assert message.startswith("The account was signed out. Claude Code may not have replied")
    assert await _gone(old.proc.pid)


async def test_a_reply_of_background_work_keeps_the_picked_subagent_accounts(switching: _SwitchingChat) -> None:
    """The turn that the CLI starts itself pays its subagents from the accounts of the user's message.

    Args:
        switching: The chat.
    """
    picks = {"codex-cli": cli_accounts.add("codex-cli").id}
    await switching.owe(subagent_accounts=picks)
    await switching.begin_reply()
    switching.fed.feed(_RESULT, _SUGGESTION, cli=0)
    await _until(lambda: switching.rows()[-1:] == ["own"])
    await switching.settle()
    assert switching.routed == [picks, picks]


async def test_a_message_after_a_stopped_switch_gives_the_due_reply_in_its_place(switching: _SwitchingChat) -> None:
    """The client sends its stopped message and not the reply before it; the new session gets both in order.

    Args:
        switching: The chat.
    """
    await switching.owe()
    left = asyncio.Event()
    request = await switching.switch(left=left)
    await switching.begin_reply()
    left.set()
    switching.fed.feed(_RESULT, _SUGGESTION, cli=0)
    await switching.answer(request)
    known = [*_KNOWN, {"role": "user", "content": "two"}]
    again = switching.send("three", cli_account=cli_accounts.FIRST, chat_history=known)
    await switching.answer(asyncio.create_task(again))
    assert switching.given() == ["user: one\n\nassistant: first\n\nassistant: own\n\nuser: two"]


@pytest.mark.parametrize("wake", [["own"], ["own", "more"]])
async def test_replies_that_the_client_already_shows_are_not_given_twice(
    switching: _SwitchingChat, wake: list[str]
) -> None:
    """Only the replies that the client does not send are added, after the ones that it sends.

    Args:
        switching: The chat.
        wake: The stored replies that the CLI began by itself.
    """
    await switching.owe()
    with Session(switching.engine) as session:
        for text in wake:
            for role, content in (("user", agent_mod._WAKE_MARK), ("assistant", text)):
                session.add(AgentMessageModel(conversation_id=switching.conversation_id, role=role, content=content))
                session.flush()
        session.commit()
    known = [agent_mod.ChatTurn.model_validate(turn) for turn in [*_KNOWN, {"role": "assistant", "content": "own"}]]
    turns = agent_mod._with_wake_replies(_Store(switching.engine), switching.conversation_id, known)
    assert [turn.content for turn in turns] == ["one", "first", *wake]


async def test_a_wake_reply_that_is_stored_late_keeps_its_place(switching: _SwitchingChat) -> None:
    """A late reply has the highest id and a time before the newer message; the new session still gets it.

    Args:
        switching: The chat.
    """
    await switching.owe()
    now = datetime.now(UTC) + timedelta(minutes=1)
    rows = [
        ("user", agent_mod._WAKE_MARK, now),
        ("user", "two", now + timedelta(seconds=2)),
        ("assistant", "own", now + timedelta(seconds=1)),
    ]
    with Session(switching.engine) as session:
        for role, content, at in rows:
            session.add(
                AgentMessageModel(conversation_id=switching.conversation_id, role=role, content=content, created_at=at)
            )
            session.flush()
        session.commit()
    known = [agent_mod.ChatTurn.model_validate(turn) for turn in [*_KNOWN, {"role": "user", "content": "two"}]]
    turns = agent_mod._with_wake_replies(_Store(switching.engine), switching.conversation_id, known)
    assert [turn.content for turn in turns] == ["one", "first", "own", "two"]


def _background_start(call_id: str, tool: str) -> list[dict[str, Any]]:
    """Build the lines of a call that starts background work and returns at once.

    Args:
        call_id: The call.
        tool: ``Agent`` or ``Bash``.

    Returns:
        The call, the start of its task and its result.
    """
    inputs = {"command": "sleep 9"} if tool == "Bash" else {"description": "Look", "prompt": "Look."}
    call = {"type": "tool_use", "id": call_id, "name": tool, "input": {**inputs, "run_in_background": True}}
    result = {"type": "tool_result", "tool_use_id": call_id, "content": "started", "is_error": False}
    common = {"session_id": "sess-1", "parent_tool_use_id": None}
    return [
        {**common, "type": "assistant", "message": {"role": "assistant", "content": [call]}},
        _task_line("task_started"),
        {**common, "type": "user", "message": {"role": "user", "content": [result]}},
    ]


def _background(event: dict[str, Any]) -> tuple[str, str] | None:
    """Read the stored end of a call that runs in the background.

    Args:
        event: The stored call.

    Returns:
        The end and its reason, or ``None`` while no end is stored.
    """
    payload = event["payload"]
    return (payload["backgroundEnd"], payload.get("backgroundReason")) if "backgroundEnd" in payload else None


@pytest.mark.parametrize("tool", ["Agent", "Bash"])
@pytest.mark.parametrize("action", ["switch", "sign_out"])
async def test_open_background_work_of_the_left_account_stores_a_true_end(
    switching: _SwitchingChat, action: str, tool: str
) -> None:
    """The work stops with its account's CLI, so its call never stays open and never shows as completed.

    Args:
        switching: The chat.
        action: How the chat leaves the account.
        tool: The kind of the open work.
    """
    first = asyncio.create_task(switching.send("one", conversation_id=None, cli_account=switching.work))
    await _until(lambda: switching.fed.prompts() == 1)
    switching.fed.feed(_INIT, *_background_start("tu_a", tool), _said("first"), _RESULT, _SUGGESTION)
    stream = await asyncio.wait_for(first, 10)
    switching.conversation_id = json.loads(stream.split("data: ", 1)[1].split("\n", 1)[0])["conversation_id"]
    old = kept_clis.kept["sess-1"]

    def ends() -> list[tuple[str, str] | None]:
        """Read the stored ends of the chat's calls.

        Returns:
            One entry for each call.
        """
        with Session(switching.engine) as session:
            rows = session.query(AgentMessageModel).order_by(AgentMessageModel.id).all()
            return [_background(call) for row in rows for call in row.tool_calls or []]

    assert ends() == [None]
    if action == "switch":
        again = switching.send("two", cli_account=cli_accounts.FIRST, chat_history=_KNOWN)
        await switching.answer(asyncio.create_task(again))
    else:
        await cli_accounts.sign_out(_CLAUDE, switching.work)
    await _until(lambda: ends() != [None])
    assert ends() == [("lost", "settings_changed" if action == "switch" else "signed_out")]
    assert await _gone(old.proc.pid)


@pytest.mark.parametrize("chat", ["new", "saved", "not_stored"])
def test_a_subagent_call_lists_the_models_of_the_chats_codex_account(
    switching: _SwitchingChat,
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    chat: str,
) -> None:
    """The first turn of a new chat has a record too, and a chat that is not stored has its pick.

    Args:
        switching: Gives the local state.
        client: The test client.
        monkeypatch: Replaces the model list and the agent.
        chat: The kind of chat that asks.
    """
    work = cli_accounts.add("codex-cli").id
    asked: list[tuple[bool, str | None]] = []

    async def menu(
        *_args: Any,
        fresh_cli: bool = True,
        accounts: Mapping[str, str],
        tagged: Sequence[str] = (),
        **_kwargs: Any,
    ) -> list[CatalogModel]:
        """Record the account.

        Args:
            *_args: Unused.
            fresh_cli: Whether the CLIs list again.
            accounts: The accounts asked for.
            tagged: The tagged models.
            **_kwargs: Unused.

        Returns:
            The account's own model, or no model for the default account.
        """
        asked.append((fresh_cli, accounts.get("codex-cli")))
        own = CatalogModel(value="codex-cli/work-only", label="Work", provider="codex-cli", available=True)
        return [own] if (fresh_cli or own.value in tagged) and accounts.get("codex-cli") == work else []

    async def turn(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Record the account as the CLI turn does, then ask for the subagent models.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's end.
        """
        # The tagged model is ready at the turn's start, so the note does not refuse it.
        assert "codex-cli/work-only" in kwargs["subagents"].catalog.efforts
        if target := kwargs["feedback_target"]:
            cli_accounts.remember("codex-cli", work, agent_mod.local_workspace(target.conversation_id))
        asked.clear()
        await kwargs["subagents"].refresh()
        listed.append(list(asked))
        yield {"event": "done", "data": {"assistant_message": "ok", "model": _CODEX_PICK}}

    listed: list[list[tuple[bool, str | None]]] = []
    monkeypatch.setattr(agent_mod, "local_menu_models", menu)
    monkeypatch.setattr(agent_mod, "run_generalist_agent", turn)
    body: dict[str, Any] = {
        "user_message": "x",
        "chat_history": [],
        "wizard_state": {},
        "model": _CODEX_PICK,
        "cli_account": work,
        "persist": chat != "not_stored",
        "model_tags": [{"value": "codex-cli/work-only", "label": "Work"}],
    }
    reply = client.post("/optimizations/generalist-agent", json=body)
    if chat == "saved":
        meta = json.loads(reply.text.split("data: ", 1)[1].split("\n", 1)[0])
        saved = {**body, "conversation_id": meta["conversation_id"], "cli_account": None}
        client.post("/optimizations/generalist-agent", json=saved)
    assert listed == [[(True, work)]] * (2 if chat == "saved" else 1)


@pytest.mark.parametrize("stored", [True, False])
def test_a_codex_pick_reaches_the_subagents_of_a_claude_turn(
    switching: _SwitchingChat,
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    stored: bool,
) -> None:
    """The user picked a Codex account, and then tagged a Codex model in a message to Claude.

    Args:
        switching: Gives the local state.
        client: The test client.
        monkeypatch: Replaces the model list and the agent.
        stored: Whether the chat is stored.
    """
    work = cli_accounts.add("codex-cli").id
    asked: list[str | None] = []
    routed: list[dict[str, str]] = []

    async def menu(*_args: Any, accounts: Mapping[str, str], **_kwargs: Any) -> list[CatalogModel]:
        """Record the account.

        Args:
            *_args: Unused.
            accounts: The accounts asked for.
            **_kwargs: Unused.

        Returns:
            No model.
        """
        asked.append(accounts.get("codex-cli"))
        return []

    async def turn(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Read the subagents' routing as a subagent call does.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's end.
        """
        routed.append(dict((await kwargs["subagents"].refresh()).accounts))
        yield {"event": "done", "data": {"assistant_message": "ok", "model": _PICK}}

    monkeypatch.setattr(agent_mod, "local_menu_models", menu)
    monkeypatch.setattr(agent_mod, "run_generalist_agent", turn)
    body = {
        "user_message": "x",
        "chat_history": [],
        "wizard_state": {},
        "model": _PICK,
        "subagent_accounts": {"codex-cli": work},
        "persist": stored,
    }
    client.post("/optimizations/generalist-agent", json=body)
    assert (asked, routed) == ([work, work], [{"codex-cli": work}])


@pytest.mark.parametrize("chat", ["new", "saved", "not_stored", "claude"])
@pytest.mark.parametrize("provider_id", ["pi", "opencode", "fx"])
def test_a_subagent_runs_the_models_of_the_chats_account_only(
    switching: _SwitchingChat,
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    provider_id: str,
    chat: str,
) -> None:
    """Pi, OpenCode and fx list the models of an account's sign-ins, and the subagent runs on the chat's account.

    Args:
        switching: Gives the local state.
        client: The test client.
        monkeypatch: Replaces the CLI and the agent, and puts the real listing back.
        provider_id: The CLI.
        chat: The kind of chat that asks; ``claude`` is a turn of Claude with a pick for the CLI's subagents.
    """
    work = cli_accounts.add(provider_id).id
    accepted, refused = f"{provider_id}/only-{work}", f"{provider_id}/only-first"
    provider, claude = registry.PROVIDERS[provider_id], registry.PROVIDERS[_CLAUDE]

    async def listed(account: str | None = None) -> list[ProviderModel]:
        """List one model that only this account has.

        Args:
            account: The account asked for.

        Returns:
            The model.
        """
        return [ProviderModel(f"only-{account or 'first'}", "Model")]

    async def no_agents() -> list[Any]:
        """List no registry agent.

        Returns:
            Nothing.
        """
        return []

    async def turn(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Record the account as the CLI turn does, then pick both models as a subagent call does.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's end.
        """
        assert accepted in kwargs["subagents"].catalog.efforts
        if chat != "claude" and (target := kwargs["feedback_target"]):
            cli_accounts.remember(provider_id, work, agent_mod.local_workspace(target.conversation_id))
        catalog = (await kwargs["subagents"].refresh()).catalog
        assert resolve_pick(catalog, accepted, None) == (accepted, None)
        with pytest.raises(SubagentPickError, match="not in this chat's model catalogue"):
            resolve_pick(catalog, refused, None)
        checked.append(chat)
        yield {"event": "done", "data": {"assistant_message": "ok", "model": body["model"]}}

    checked: list[str] = []
    monkeypatch.setattr(registry, "PROVIDERS", {_CLAUDE: claude, provider_id: provider})
    monkeypatch.setattr(registry, "_account_rows", {})
    monkeypatch.setattr(registry.acp_registry, "refresh_providers", no_agents)
    monkeypatch.setattr(registry, "host_cli_models", host_cli_models)
    monkeypatch.setattr(registry, "tagged_rows", tagged_rows)
    # On the class: the undo of a patch on the shared instance leaves an attribute that hides later patches.
    monkeypatch.setattr(type(claude), "available", lambda self: False)
    monkeypatch.setattr(type(provider), "available", lambda self: True)
    monkeypatch.setattr(type(provider), "list_models", staticmethod(listed))
    monkeypatch.setattr(type(provider), "list_account_models", staticmethod(listed))
    monkeypatch.setattr(agent_mod, "run_generalist_agent", turn)
    body: dict[str, Any] = {
        "user_message": "x",
        "chat_history": [],
        "wizard_state": {},
        "model": _PICK if chat == "claude" else f"{provider_id}/shared",
        "persist": chat != "not_stored",
        "model_tags": [{"value": accepted, "label": "Work"}],
        **({"subagent_accounts": {provider_id: work}} if chat == "claude" else {"cli_account": work}),
    }
    reply = client.post("/optimizations/generalist-agent", json=body)
    if chat == "saved":
        meta = json.loads(reply.text.split("data: ", 1)[1].split("\n", 1)[0])
        saved = {**body, "conversation_id": meta["conversation_id"], "cli_account": None}
        client.post("/optimizations/generalist-agent", json=saved)
    assert checked == [chat] * (2 if chat == "saved" else 1)
