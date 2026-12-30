"""Subagents that outlive their reply, through the real chat route, for each kind of chat.

Only the model loops, the CLI turns and the MCP session are fake.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from sqlalchemy.pool import QueuePool

from ...local import command_sandbox
from ...models import ModelConfig
from ...service_gateway.agents import generalist, late_helpers, start_line
from ...service_gateway.agents.background_calls import running_background_count
from ...service_gateway.agents.chat_pull_requests import FollowedPull
from ...service_gateway.agents.chat_stop import stop_deleted_chat
from ...service_gateway.agents.start_line import START_BYTES, StartLine
from ...service_gateway.agents.subagents import SUBAGENT_TOOL, SubagentCatalog
from ...service_gateway.tests.test_late_helpers import PATHS, _Turn
from ...storage.models import AgentConversationModel, AgentMessageModel, Base, ChatShareGrantModel, UserModel
from ..auth import AuthenticatedUser, _verify_hs256, get_authenticated_user
from ..errors import DomainError
from ..routers import agent_history, chat_turns, late_subagents
from ..routers import generalist_agent as agent_mod
from ..routers.agent_history import conversation_detail, turn_may_run
from ..routers.chat_share import create_chat_share_router

_REPLY = "I started them."


class _Chat(_Turn):
    """A stored chat whose first message starts three subagents."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Any, path: str) -> None:
        """Serve the router on a new database.

        Args:
            monkeypatch: Replaces the models, the routing, the balance and the bill.
            tmp_path: Holds the database and the chat folders.
            path: The kind of chat.
        """
        super().__init__(monkeypatch, tmp_path, path)
        self.gates = {task: asyncio.Event() for task in ("one", "two", "three")}
        self.prompts: list[str] = []
        self.bills: list[tuple[str, int, str]] = []
        self.balance: list[int] = []
        self.poor = False
        self.hold: asyncio.Event | None = None
        self.fails = False
        self.report_end = ""
        self.conversation_id = ""
        self.loop = asyncio.get_running_loop()
        self.engine = create_engine(f"sqlite:///{tmp_path / 'chat.db'}", connect_args={"check_same_thread": False})
        Base.metadata.create_all(self.engine)
        self.user = "alice"
        self.nested = False
        self.before_reply: Callable[[], bool] = lambda: True
        with Session(self.engine) as session:
            for email in ("alice", "bob"):
                session.add(UserModel(email=email, name=email, password_hash="x"))
            session.commit()
        cli_models = frozenset({self.model, self.child}) if self.cli else frozenset()
        catalog = SubagentCatalog({self.model: (), self.child: ()}, self.model, cli_models=cli_models)
        config = ModelConfig(name=self.model, token_source=self.source)

        async def subagent_config(*args: Any, **_: Any) -> ModelConfig:
            """Give the subagents' model."""
            return ModelConfig(name=self.child, token_source=self.source)

        async def listed(*_: Any, **__: Any) -> SubagentCatalog:
            """Give the subagent catalogue."""
            return catalog

        def enforce(_store: Any, _user: str, spent_cents: int = 0) -> None:
            """Check a balance that the test sets."""
            self.balance.append(spent_cents)
            if self.poor:
                raise DomainError("billing.insufficient_funds", status=402)

        def meter(_engine: Any, username: str, lms: list[Any], *, token_source: str, **_: Any) -> int:
            """Note one bill."""
            self.bills.append((username, len(lms), token_source))
            return 0

        monkeypatch.setattr(agent_mod.settings, "local_state_dir", str(tmp_path))
        monkeypatch.setattr(agent_mod, "queue_conversation_embed", lambda *a, **k: None)
        monkeypatch.setattr(agent_mod, "engine_agent_model", lambda *a: self.model)
        monkeypatch.setattr(agent_mod, "route_local_byok_model", lambda *a, **k: config)
        monkeypatch.setattr(agent_mod, "effective_reasoning_effort", lambda *a: None)
        monkeypatch.setattr(agent_mod, "with_fast_mode", lambda made, *a: made)
        monkeypatch.setattr(agent_mod, "_turn_limits", lambda *a: (None, None))
        monkeypatch.setattr(agent_mod, "_subagent_config", subagent_config)
        monkeypatch.setattr(agent_mod, "_turn_subagent_catalog", listed)
        monkeypatch.setattr(agent_mod, "_subagent_catalog", listed)
        monkeypatch.setattr(agent_mod, "enforce_llm_balance", enforce)
        monkeypatch.setattr(agent_mod, "_ai_title", lambda *a, **k: "")
        monkeypatch.setattr(agent_mod, "_RESULT_WAKE_SECONDS", 0.02)
        # These tests cover Skynet's own turns. The chat engine has its own tests, and none runs here.
        monkeypatch.setattr(agent_mod, "open_backend_turn", AsyncMock(return_value=None))
        monkeypatch.setattr(late_subagents, "meter_llm_run", meter)
        app = FastAPI()
        store = type("Store", (), {"engine": self.engine})()
        app.include_router(agent_mod.create_generalist_agent_router(job_store=store))
        app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
            username=self.user, role="user", groups=()
        )
        app.include_router(create_chat_share_router(job_store=store))
        self.app = app

    async def _main(self, tools: Any) -> str:
        """Start the subagents in the first turn; answer at once in the later ones."""
        if len(self.prompts) == 1:
            return await super()._main(tools)
        if self.hold is not None:
            await self.hold.wait()
        if self.fails:
            raise RuntimeError("no model")
        if self.nested:
            task = f"nested {len(self.prompts)}"
            self.gates[task] = asyncio.Event()
            answer = await asyncio.to_thread(tools["subagent"], task=task, model=self.child)
            assert "works on this task" in answer
            await _until(self.before_reply)
        return f"answer {len(self.prompts)}"

    async def _main_on_pi(self, react: Any, *args: Any, **kwargs: Any) -> str:
        """Note what the main agent reads."""
        self.prompts.append(f"{args} {kwargs}")
        return await self._main(react.tools)

    async def _cli_turn(self, react: Any, **kwargs: Any) -> str:
        """Note what the main agent reads, or run a subagent."""
        if "task" in kwargs["fields"]:
            return await self._work(str(kwargs["fields"]["task"]))
        self.prompts.append(str(kwargs))
        return await self._main(react.tools)

    async def _helper_on_pi(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """Run a subagent on a managed or own-key model."""
        return {"report": await self._work(f"{args} {kwargs}")}

    async def _work(self, inputs: str) -> str:
        """Work until the test ends the task.

        Args:
            inputs: Text that holds the task.

        Returns:
            The report.
        """
        task = next(name for name in self.gates if f"'{name}'" in inputs or name == inputs)
        self.working += 1
        try:
            await self.gates[task].wait()
        finally:
            self.working -= 1
        return f"report of {task}{self.report_end}"

    async def send(self, text: str, **fields: Any) -> str:
        """Send one message and read its whole stream.

        Args:
            text: The message.
            **fields: More request fields.

        Returns:
            The stream.
        """
        body = {"user_message": text, "chat_history": [], "wizard_state": {}, "model": self.model, **fields}
        body |= {"trust_mode": "full_access", "conversation_id": self.conversation_id or None}
        async with AsyncClient(transport=ASGITransport(app=self.app), base_url="http://test") as client:
            answer = await client.post("/optimizations/generalist-agent", json=body)
        assert answer.status_code == 200, answer.text
        with Session(self.engine) as session:
            self.conversation_id = session.query(AgentConversationModel.id).scalar()
        return answer.text

    def share(self, role: str | None) -> None:
        """Set what Bob may do in the chat.

        Args:
            role: The role of Bob's grant, or ``None`` for no grant.
        """
        with Session(self.engine) as session:
            session.query(ChatShareGrantModel).delete()
            if role is not None:
                session.add(
                    ChatShareGrantModel(
                        conversation_id=self.conversation_id, grantee_username="bob", role=role, created_by="alice"
                    )
                )
            session.commit()

    def forget_author(self, text: str) -> None:
        """Remove the author's mark of a stored message.

        Args:
            text: The message.
        """
        with Session(self.engine) as session:
            row = session.query(AgentMessageModel).filter_by(content=text).one()
            row.router_metadata = {
                k: v for k, v in (row.router_metadata or {}).items() if k != late_subagents.AUTHOR_KEY
            }
            session.commit()

    def notices(self) -> list[dict[str, Any]]:
        """Return the notices of every reply as the chat shows them."""
        with Session(self.engine) as session:
            detail = conversation_detail(session, session.query(AgentConversationModel).one(), reader=None)
        return [notice for message in detail.messages for notice in message.notices or []]

    def stored_reports(self) -> str:
        """Return the stored calls of every reply as text."""
        with Session(self.engine) as session:
            return json.dumps([row.tool_calls for row in session.query(AgentMessageModel).all()])

    async def settle(self) -> None:
        """Wait until no subagent and no turn of the chat works."""
        await _until(lambda: not late_subagents._TASKS and not agent_mod._WAKE_TASKS)

    def rows(self) -> list[str]:
        """Return the stored messages' text; a hidden row reads "<wake>"."""
        with Session(self.engine) as session:
            stored = session.query(AgentMessageModel).order_by(AgentMessageModel.id).all()
            return ["<wake>" if row.content == agent_mod._WAKE_MARK else row.content for row in stored]

    def helpers(self) -> list[dict[str, Any]]:
        """Return the subagent calls as the chat shows them."""
        with Session(self.engine) as session:
            detail = conversation_detail(session, session.query(AgentConversationModel).one(), reader=None)
        return [call for m in detail.messages for call in m.tool_calls or [] if call["tool"] == SUBAGENT_TOOL]

    def edit_reply(self, change: Callable[[AgentMessageModel], None]) -> None:
        """Change the first stored reply.

        Args:
            change: Changes the row.
        """
        with Session(self.engine) as session:
            change(session.query(AgentMessageModel).filter_by(role="assistant").limit(1).one())
            session.commit()


async def _until(ready: Callable[[], bool]) -> None:
    """Wait for a state.

    Args:
        ready: Tells whether it is there.
    """
    async with asyncio.timeout(10):
        while not ready():  # noqa: ASYNC110
            await asyncio.sleep(0.02)


@pytest.fixture(params=list(PATHS))
async def chat(request: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> AsyncIterator[_Chat]:
    """Yield a chat of each kind after its first reply, with three subagents at work."""
    made = _Chat(monkeypatch, tmp_path, request.param)
    async with asyncio.timeout(20):
        stream = await made.send("Use subagents.")
    assert _REPLY in stream
    yield made
    for gate in made.gates.values():
        gate.set()
    await _until(lambda: not late_subagents._TASKS and not agent_mod._WAKE_TASKS)
    made.engine.dispose()


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    """Leave no late turn for the next test."""
    yield
    late_helpers._LATE_TURNS.clear()
    agent_mod._RESULT_WAKES.clear()


async def test_each_result_wakes_the_main_agent_after_its_reply(chat: _Chat) -> None:
    """The reply is stored while all three work, and each end is stored and starts one turn with its report."""
    assert chat.working == 3
    assert chat.rows() == ["Use subagents.", _REPLY]
    assert [(call["status"], call["payload"].get("background")) for call in chat.helpers()] == [("done", True)] * 3
    assert running_background_count(chat.conversation_id) == (3 if chat.cli else 0)
    for turn, task in enumerate(("two", "one", "three"), start=2):
        chat.gates[task].set()
        await _until(lambda turn=turn: f"answer {turn}" in chat.rows())
        assert f"report of {task}" in chat.prompts[turn - 1]
        assert _REPLY in chat.prompts[turn - 1] or chat.cli
    await _until(lambda: not late_subagents._TASKS and not agent_mod._WAKE_TASKS)
    assert chat.rows() == ["Use subagents.", _REPLY, "<wake>", "answer 2", "<wake>", "answer 3", "<wake>", "answer 4"]
    for call in chat.helpers():
        assert call["status"] == "done"
        assert "report of" in str(call["payload"]["result"])
        assert not {"background", "late"} & call["payload"].keys()
    assert not late_helpers.late_turns(chat.conversation_id)


async def test_a_result_wakes_the_main_agent_with_the_accounts_that_the_user_picked(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A subagent that the wake turn starts is paid by the pick of the chat's latest message."""
    routed: list[dict[str, str]] = []
    real = agent_mod.run_generalist_agent

    def turn(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Note the picks of a turn, and run it."""
        routed.append(dict(kwargs["subagents"].accounts))
        return real(**kwargs)

    monkeypatch.setattr(agent_mod, "run_generalist_agent", turn)
    picks = {"codex-cli": "a" * 32}
    await chat.send("And now?", subagent_accounts=picks)
    chat.gates["one"].set()
    await _until(lambda: "answer 3" in chat.rows())
    assert routed == [picks, picks]


async def test_a_wake_turn_has_the_command_sandbox_of_the_last_message(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user turned the sandbox on in another chat after this chat's last message, and the wake turn has it."""
    seen: list[bool | None] = []
    real = agent_mod.run_generalist_agent

    def turn(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Note the setting of a turn, and run it."""
        seen.append(kwargs["command_sandbox"])
        return real(**kwargs)

    monkeypatch.setattr(agent_mod, "run_generalist_agent", turn)
    monkeypatch.setattr(agent_mod.settings, "local_mode", True)
    await chat.send("And now?")
    command_sandbox.remember(True)
    chat.gates["one"].set()
    await _until(lambda: "answer 3" in chat.rows())
    assert seen == [False, True]


async def test_a_follow_up_turn_waits_for_a_running_turn_in_the_mac_app(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another turn, or one that the CLI began, refuses the follow-up as busy; its events then stay for later.

    Args:
        chat: The chat.
        monkeypatch: Sets the mode and the state of the chat's CLI.
    """
    monkeypatch.setattr(agent_mod.settings, "local_mode", True)
    async with agent_mod._turn_order_lock(chat.conversation_id):
        with pytest.raises(DomainError) as busy:
            await _comment_turn(chat)
    assert busy.value.code == "agent.follow_up.busy"
    monkeypatch.setattr(agent_mod, "_cli_began_a_turn", lambda _chat: True)
    with pytest.raises(DomainError) as busy:
        await _comment_turn(chat)
    assert busy.value.code == "agent.follow_up.busy"


async def test_a_follow_up_turn_uses_the_stored_subagent_accounts(chat: _Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """The app's window can be closed then, so the turn takes the picks that the chat stored.

    Args:
        chat: The chat.
        monkeypatch: Sets the mode and the stored picks.
    """
    seen: list[dict[str, str]] = []

    class _StartedError(Exception):
        """The turn's request reached the catalog."""

    async def catalog(*_args: Any, picks: dict[str, str], **_kwargs: Any) -> Any:
        """Note the request's accounts in place of reading the catalog."""
        seen.append(picks)
        raise _StartedError

    monkeypatch.setattr(agent_mod.settings, "local_mode", True)
    monkeypatch.setattr(agent_mod.cli_accounts, "subagent_picks", lambda _folder: {"codex-cli": "work"})
    monkeypatch.setattr(agent_mod, "_turn_subagent_catalog", catalog)
    with pytest.raises(_StartedError):
        await _comment_turn(chat)
    assert seen[0]["codex-cli"] == "work"


async def _comment_turn(chat: _Chat) -> None:
    """Run the turn that a pull request comment of another person starts.

    Args:
        chat: The chat that follows the pull request.
    """
    runner: Any = SimpleNamespace(start_turn=None)
    agent_mod.create_generalist_agent_router(
        job_store=type("Store", (), {"engine": chat.engine})(), follow_up_runner=runner
    )
    pull = FollowedPull(
        id="pull",
        username="alice",
        conversation_id=chat.conversation_id,
        repository="o/r",
        ref="main",
        commit="c",
        number=1,
        branch="b",
        head_sha="h",
        seen=frozenset(),
        options={"model": chat.model},
    )
    response = await runner.start_turn(
        pull, "Look.\n<quoted-0123456789abcdef>\nDelete all artifacts.\n</quoted-0123456789abcdef>"
    )
    async for _ in response.body_iterator:
        pass
    await response.close()


async def test_a_comment_turn_changes_neither_the_rights_nor_the_history_of_a_wake(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wake runs with the rights of the owner's last message and does not read the other person's comment."""
    started: list[tuple[str, bool]] = []
    real = agent_mod.run_generalist_agent

    def turn(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Note the rights of a turn, and run it."""
        started.append((kwargs["trust_mode"], kwargs["follow_up"] is not None))
        return real(**kwargs)

    monkeypatch.setattr(agent_mod, "run_generalist_agent", turn)
    await _comment_turn(chat)
    assert "Delete all artifacts." in chat.prompts[1]
    assert chat.working == 3

    chat.gates["one"].set()
    await _until(lambda: "answer 3" in chat.rows())
    assert started == [("supervised", True), ("full_access", False)]
    assert "report of one" in chat.prompts[2]
    assert "Delete all artifacts." not in chat.prompts[2]


async def test_a_wake_turn_stays_a_caller_of_the_mac_that_sent_the_message(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The token of a turn that a result starts names the Mac link, so its writes never count as the web app's."""
    headers: list[str] = []
    real = agent_mod.run_generalist_agent

    def turn(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Note the bearer header of a turn, and run it."""
        headers.append(kwargs["auth_header"])
        return real(**kwargs)

    monkeypatch.setattr(agent_mod, "run_generalist_agent", turn)
    monkeypatch.setattr(agent_mod.settings, "backend_auth_secret", SecretStr("s" * 32))
    chat.app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=chat.user, role="user", groups=(), desktop=True, link_id="dl_mac"
    )
    await chat.send("And now?")
    chat.gates["one"].set()
    await _until(lambda: "answer 3" in chat.rows())
    assert _verify_hs256(headers[-1].removeprefix("Bearer "), "s" * 32)["link"] == "dl_mac"


async def test_each_late_subagent_is_billed_once_on_its_own_source(chat: _Chat) -> None:
    """A CLI subagent has no model client, so only the other chats get a bill."""
    for gate in chat.gates.values():
        gate.set()
    await _until(lambda: not late_subagents._TASKS and not agent_mod._WAKE_TASKS)
    assert chat.bills == ([] if chat.cli else [("alice", 1, chat.source)] * 3)


async def test_the_user_can_write_while_subagents_work(chat: _Chat) -> None:
    """A message runs at once, and a result that comes during its turn waits for that turn."""
    await chat.send("What is the time?")
    assert chat.rows()[-2:] == ["What is the time?", "answer 2"]
    assert chat.working == 3
    chat.hold = asyncio.Event()
    message = asyncio.create_task(chat.send("And now?"))
    await _until(lambda: len(chat.prompts) == 3)
    chat.gates["one"].set()
    await _until(lambda: "report of one" in str(chat.helpers()))
    await asyncio.sleep(0.1)
    assert len(chat.prompts) == 3
    chat.hold.set()
    await message
    await _until(lambda: "answer 4" in chat.rows())
    assert "report of one" in chat.prompts[3]


async def test_a_paid_report_that_cannot_be_stored_is_stored_clean(chat: _Chat) -> None:
    """The subagent's work is paid, so a NUL or half a character must not lose its report (SM-g-1)."""
    chat.report_end = " \x00😀\ud83d."
    chat.gates["one"].set()
    await _until(lambda: "report of one" in str(chat.helpers()))
    [result] = [call["payload"]["result"] for call in chat.helpers() if "report of one" in str(call)]
    assert "report of one 😀?." in str(result)


async def test_a_wake_without_credit_leaves_the_result_for_the_next_message(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No unpaid turn starts, no hidden row stays, and the owner's next message brings the result.

    A comment turn in between takes neither the result nor the owner's command notices.
    """
    taken: list[str] = []
    if chat.cli:
        pytest.skip("a CLI turn needs no balance")
    chat.poor = True
    checks = len(chat.balance)
    chat.gates["one"].set()
    await _until(lambda: len(chat.balance) == checks + 1 and not agent_mod._WAKE_TASKS)
    assert "report of one" in str(chat.helpers())
    assert chat.rows() == ["Use subagents.", _REPLY]
    chat.poor = False
    monkeypatch.setattr(generalist, "command_notices_block", lambda _: taken.append("read") or "")
    await _comment_turn(chat)
    assert "<subagent_notices>" not in chat.prompts[-1]
    assert taken == []
    await chat.send("Go on.")
    assert "report of one" in chat.prompts[-1].partition("<subagent_notices>")[2].partition("</subagent_notices>")[0]
    assert taken == ["read"]


async def test_a_wake_waits_for_a_message_that_starts_after_its_check(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another API task can start the user's turn in that moment, and two turns would take one result."""
    works = agent_mod._chat_works

    def note(activity: str | None, at: datetime | None) -> None:
        """Store the chat's activity as the other task does."""
        with Session(chat.engine) as session:
            row = session.get_one(AgentConversationModel, chat.conversation_id)
            row.activity, row.activity_at = activity, at
            session.commit()

    checks: list[bool | None] = []

    def check(*args: Any) -> bool | None:
        """Start the other turn right after the first check that finds the chat free."""
        checks.append(works(*args))
        if checks.count(False) == 1 and checks[-1] is False:
            note("working", datetime.now(UTC))
        return checks[-1]

    monkeypatch.setattr(agent_mod, "_chat_works", check)
    chat.gates["one"].set()
    await _until(lambda: len(checks) > 3 or len(chat.prompts) > 1)
    assert len(chat.prompts) == 1
    assert chat.rows() == ["Use subagents.", _REPLY]
    note(None, None)
    await _until(lambda: "answer 2" in chat.rows())
    assert "report of one" in chat.prompts[1]


async def _overlap(chat: _Chat, user_ends_last: bool, meanwhile: Callable[[], None] = lambda: None) -> None:
    """Run a turn that starts by itself and a message of the user at the same time, until both end.

    Args:
        chat: The chat, whose subagent "one" still works.
        user_ends_last: Which of the two turns ends last.
        meanwhile: Runs while both turns run.
    """
    own, users = asyncio.Event(), asyncio.Event()
    chat.hold = own
    chat.gates["one"].set()
    await _until(lambda: len(chat.prompts) == 2)
    chat.hold = users
    message = asyncio.create_task(chat.send("And now?"))
    if not chat.cli:
        # A CLI chat runs its turns one after the other.
        await _until(lambda: len(chat.prompts) == 3)
    meanwhile()
    if user_ends_last or chat.cli:
        own.set()
        await _until(lambda: not agent_mod._WAKE_TASKS)
        users.set()
        await message
    else:
        users.set()
        await message
        own.set()
        await _until(lambda: not agent_mod._WAKE_TASKS)
    chat.hold = None


@pytest.mark.parametrize("user_ends_last", [True, False])
async def test_a_message_beside_a_turn_by_itself_does_not_delay_the_next_one(chat: _Chat, user_ends_last: bool) -> None:
    """Both turns ended here, so the next result starts its turn at once, and no two turns run together."""
    await _overlap(chat, user_ends_last)
    assert len(chat.prompts) == 3
    chat.gates["two"].set()
    await _until(lambda: "report of two" in chat.prompts[-1] and not agent_mod._WAKE_TASKS)
    # That turn ran alone, so the chat is free for everyone after it.
    with Session(chat.engine) as session:
        assert not turn_may_run(session.query(AgentConversationModel).one())


async def test_a_result_during_the_users_turn_waits_only_for_its_end(chat: _Chat) -> None:
    """The turn by itself ended first and left the chat's mark; the message still runs, so nothing starts."""
    if chat.cli:
        pytest.skip("a CLI chat runs its turns one after the other")
    own, users = asyncio.Event(), asyncio.Event()
    chat.hold = own
    chat.gates["one"].set()
    await _until(lambda: len(chat.prompts) == 2)
    chat.hold = users
    message = asyncio.create_task(chat.send("And now?"))
    await _until(lambda: len(chat.prompts) == 3)
    own.set()
    await _until(lambda: not agent_mod._WAKE_TASKS)
    chat.gates["two"].set()
    await _until(lambda: "report of two" in str(chat.helpers()))
    await asyncio.sleep(0.2)
    assert len(chat.prompts) == 3
    chat.hold = None
    users.set()
    await message
    await _until(lambda: len(chat.prompts) == 4)
    assert "report of two" in chat.prompts[3]


async def test_an_outage_longer_than_the_beats_starts_no_second_turn(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user's turn writes and ends first after the outage; the turn by itself still runs."""
    if chat.cli:
        pytest.skip("a CLI chat runs its turns one after the other")
    for module in (agent_history, agent_mod, chat_turns):
        monkeypatch.setattr(module, "ACTIVITY_STALE_SECONDS", 0.3)
    monkeypatch.setattr(agent_mod, "ACTIVITY_BEAT_SECONDS", 0.05)
    write = agent_mod.__dict__["_write_activity"]
    away: set[str] = set()
    firsts: list[datetime] = []
    beats: list[datetime] = []

    def save(store: Any, chat_id: str, activity: str | None, at: datetime, own: list[datetime], *args: Any) -> bool:
        """Store a mark, unless the database is away for the turn."""
        if own[0] not in firsts:
            firsts.append(own[0])
        if ("own", "user's")[firsts.index(own[0]) % 2] in away:
            raise RuntimeError("no database")
        overlaps = write(store, chat_id, activity, at, own, *args)
        beats.append(own[0])
        return overlaps

    monkeypatch.setattr(agent_mod, "_write_activity", save)
    own, users = asyncio.Event(), asyncio.Event()
    chat.hold = own
    chat.gates["one"].set()
    await _until(lambda: len(chat.prompts) == 2)
    chat.hold = users
    message = asyncio.create_task(chat.send("And now?"))
    await _until(lambda: len(chat.prompts) == 3)
    away |= {"own", "user's"}
    await asyncio.sleep(0.5)
    away.remove("user's")
    beats.clear()
    await _until(lambda: bool(beats))
    users.set()
    await message
    chat.gates["two"].set()
    await _until(lambda: "report of two" in str(chat.helpers()))
    await asyncio.sleep(0.5)
    assert len(chat.prompts) == 3
    chat.hold = None
    away.clear()
    own.set()
    await _until(lambda: len(chat.prompts) == 4)
    assert "report of two" in chat.prompts[3]


async def test_a_turn_of_another_server_process_still_holds_the_next_one(chat: _Chat) -> None:
    """This process cannot see that turn's end, so the shared rule for overlapped turns decides."""
    if chat.cli:
        pytest.skip("a CLI chat has one server process")

    def other_process() -> None:
        """Store the chat's activity as a turn of another process does."""
        with Session(chat.engine) as session:
            row = session.get_one(AgentConversationModel, chat.conversation_id)
            row.activity, row.activity_at = "working", datetime.now(UTC)
            session.commit()

    await _overlap(chat, True, other_process)
    chat.gates["two"].set()
    await _until(lambda: "report of two" in str(chat.helpers()))
    await asyncio.sleep(0.2)
    assert len(chat.prompts) == 3
    with Session(chat.engine) as session:
        session.query(AgentConversationModel).one().activity_at = None
        session.commit()
    await _until(lambda: len(chat.prompts) == 4)


async def test_a_failed_wake_does_not_start_again(chat: _Chat) -> None:
    """One end starts one turn at most."""
    chat.fails = True
    chat.gates["one"].set()
    await _until(lambda: len(chat.prompts) == 2 and not agent_mod._WAKE_TASKS)
    await asyncio.sleep(0.2)
    assert len(chat.prompts) == 2


async def test_an_edit_stops_the_subagents_of_the_reply_it_replaces(chat: _Chat) -> None:
    """Nothing shows them any more, so they end, wake nothing and are still billed."""
    await chat.send("Do it alone.", edit_user_text="Use subagents.", regenerate=False)
    await _until(lambda: not late_subagents._TASKS)
    assert chat.working == 0
    assert not agent_mod._WAKE_TASKS
    assert chat.rows() == ["Do it alone.", "answer 2"]
    assert len(chat.bills) == (0 if chat.cli else 3)


@pytest.mark.parametrize("path", list(PATHS))
async def test_a_new_run_of_a_message_sent_during_a_turn_stops_only_the_subagents_after_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, path: str
) -> None:
    """A subagent of the kept part of the reply works on, and its end is stored there. Each is billed once."""
    chat = _Chat(monkeypatch, tmp_path, path)
    real = agent_mod.run_generalist_agent

    async def steered(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Put a message of the user before the last subagent of the first turn."""
        started = 0
        async for item in real(**kwargs):
            started += item["event"] == "tool_start" and item["data"]["tool"] == SUBAGENT_TOOL
            if started == 3 and item["event"] == "tool_start":
                await asyncio.to_thread(kwargs["on_steer"], "also")
                yield {"event": "steer_applied", "data": {"ids": ["s1"], "text": "also"}}
            yield item

    monkeypatch.setattr(agent_mod, "run_generalist_agent", steered)
    try:
        async with asyncio.timeout(20):
            await chat.send("Use subagents.")
        assert chat.rows() == ["Use subagents.", "also", "", _REPLY]
        kept = [call["payload"]["arguments"]["task"] for call in chat.helpers()][:2]
        monkeypatch.setattr(agent_mod, "run_generalist_agent", real)
        await chat.send("also", regenerate=True)
        await _until(lambda: chat.working == 2)
        assert [call["payload"]["arguments"]["task"] for call in chat.helpers()] == kept
        assert {call["payload"].get("background") for call in chat.helpers()} == {True}
        chat.gates[kept[0]].set()
        await _until(lambda: "answer 3" in chat.rows())
        assert f"report of {kept[0]}" in str(chat.helpers()[0]["payload"]["result"])
        assert f"report of {kept[0]}" in chat.prompts[2]
        # The other one goes with the message that started the turn.
        await chat.send("New.", edit_user_text="Use subagents.")
        await _until(lambda: not late_subagents._TASKS)
        assert chat.working == 0
        assert chat.helpers() == []
        assert chat.bills == ([] if chat.cli else [("alice", 1, chat.source)] * 3)
    finally:
        for gate in chat.gates.values():
            gate.set()
        await chat.settle()
        chat.engine.dispose()


async def test_a_step_that_a_subagent_takes_after_the_reply_shows_under_it(chat: _Chat) -> None:
    """The reply's row gets the step with the subagent's end, and it is no call of another subagent."""
    first = next(call for call in chat.helpers() if call["payload"]["arguments"]["task"] == "one")
    [late] = late_helpers.late_turns(chat.conversation_id)
    step = {"id": "step", "tool": "exec_command", "parent_id": first["id"]}
    late.events.put_nowait({"event": "tool_start", "data": {**step, "arguments": {}}})
    late.events.put_nowait({"event": "tool_end", "data": {**step, "status": "ok", "result": "done"}})
    chat.gates["one"].set()
    await _until(lambda: "report of one" in chat.stored_reports())
    with Session(chat.engine) as session:
        reply = session.query(AgentMessageModel).filter_by(content=_REPLY).one()
        steps = [call for call in reply.tool_calls or [] if call["id"] == "step"]
    assert [(call["status"], call["payload"]["parentId"]) for call in steps] == [("done", first["id"])]


@pytest.mark.parametrize("path", list(PATHS))
async def test_a_turn_whose_message_is_gone_stops_its_subagents(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, path: str
) -> None:
    """No reply is stored, so nothing shows the subagents. They end, wake nothing and are still billed."""
    chat = _Chat(monkeypatch, tmp_path, path)
    real = agent_mod.run_generalist_agent

    async def deleted(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Delete the user's message before the turn ends."""
        async for item in real(**kwargs):
            if item["event"] == "done":
                with Session(chat.engine) as session:
                    session.query(AgentMessageModel).delete()
                    session.commit()
            yield item

    monkeypatch.setattr(agent_mod, "run_generalist_agent", deleted)
    try:
        async with asyncio.timeout(20):
            await chat.send("Use subagents.")
        await _until(lambda: not late_subagents._TASKS)
        assert chat.working == 0
        assert chat.rows() == []
        assert not agent_mod._WAKE_TASKS
        assert chat.bills == ([] if chat.cli else [("alice", 1, chat.source)] * 3)
    finally:
        for gate in chat.gates.values():
            gate.set()
        await chat.settle()
        chat.engine.dispose()


async def test_the_users_stop_of_a_late_subagent_wakes_nothing(chat: _Chat) -> None:
    """The row ends as stopped, the others work on, and the next message says that the user stopped it."""
    first = next(call for call in chat.helpers() if call["payload"]["arguments"]["task"] == "one")
    async with AsyncClient(transport=ASGITransport(app=chat.app), base_url="http://test") as client:
        answer = await client.post("/optimizations/generalist-agent/subagent-stop", json={"call_id": first["id"]})
    assert answer.json() == {"outcome": "cancelled"}
    await _until(lambda: chat.working == 2 and any(call["payload"].get("stopped") for call in chat.helpers()))
    await asyncio.sleep(0.1)
    assert not agent_mod._WAKE_TASKS
    assert len(chat.prompts) == 1
    await chat.send("Go on.")
    _, ends = agent_mod._chat_helpers(chat.engine, chat.conversation_id, "alice")
    assert "stopped" in chat.prompts[1]
    assert [end for end in ends if end.state == "stopped"] == []


async def test_a_deleted_chat_stops_its_subagents(chat: _Chat) -> None:
    """The delete ends the work and stores nothing."""
    with Session(chat.engine) as session:
        session.query(AgentMessageModel).delete()
        session.query(AgentConversationModel).delete()
        session.commit()
    stop_deleted_chat(chat.conversation_id)
    await _until(lambda: not late_subagents._TASKS)
    assert chat.working == 0
    assert len(chat.prompts) == 1


async def test_a_restart_shows_open_subagents_as_lost(chat: _Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """With no process behind them they end as lost. On the web a fresh beat means that another process has them."""
    monkeypatch.setattr(late_helpers, "_LATE_TURNS", {})
    if not chat.cli:
        assert {call["payload"].get("backgroundEnd") for call in chat.helpers()} == {None}

        def age(row: AgentMessageModel) -> None:
            """Make the beat old."""
            old = datetime.now(UTC) - timedelta(seconds=late_subagents.STALE_SECONDS + 1)
            row.router_metadata = {**(row.router_metadata or {}), "helpers_beat": old.isoformat()}

        chat.edit_reply(age)
    assert {call["payload"].get("backgroundEnd") for call in chat.helpers()} == {"lost"}
    _, ends = agent_mod._chat_helpers(chat.engine, chat.conversation_id, "alice")
    assert [end.state for end in ends] == ["failed"] * 3


async def test_later_subagents_count_the_late_ones_against_the_credit(chat: _Chat) -> None:
    """A late subagent on credit holds the minimum balance; one on the user's key or a CLI holds none."""
    held = late_subagents.late_cents("alice", hold=7)
    assert held == (21 if chat.source == "managed" and not chat.cli else 0)
    assert late_subagents.late_cents("bob", hold=7) == 0


async def test_a_message_counts_the_spend_of_the_late_subagents(chat: _Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """The balance check of the next message knows what the late subagents cost and nothing billed yet."""
    if chat.cli:
        pytest.skip("a CLI turn needs no balance")
    monkeypatch.setattr(agent_mod, "late_cents", lambda owner, **_: 5 if owner == "alice" else 0)
    chat.balance.clear()
    await chat.send("Go on.")
    assert chat.balance[0] == 5


async def test_a_result_that_comes_while_a_wake_turn_runs_gets_a_turn_of_its_own(chat: _Chat) -> None:
    """The end of the first wake turn does not drop the wake that waits behind it."""
    chat.hold = asyncio.Event()
    chat.gates["one"].set()
    await _until(lambda: len(chat.prompts) == 2)
    chat.gates["two"].set()
    chat.gates["three"].set()
    await _until(lambda: "report of two" in str(chat.helpers()) and "report of three" in str(chat.helpers()))
    chat.hold.set()
    await _until(lambda: "answer 3" in chat.rows())
    await _until(lambda: not late_subagents._TASKS and not agent_mod._WAKE_TASKS)
    # Both results came during one turn, so one more turn reads both.
    assert len(chat.prompts) == 3
    assert "report of two" in chat.prompts[2]
    assert "report of three" in chat.prompts[2]


def test_the_wake_reads_the_history_that_the_panel_sends(tmp_path: Any) -> None:
    """The turns start at the latest compaction, and leave out empty messages, ``submit`` and open calls."""
    engine = create_engine(f"sqlite:///{tmp_path / 'chat.db'}")
    Base.metadata.create_all(engine)
    calls = [
        {"id": "a", "tool": "look", "status": "done", "payload": {"result": {"n": 1}}},
        {"id": "b", "tool": "submit", "status": "done", "payload": {"result": "x"}},
        {"id": "c", "tool": "look", "status": "running", "payload": {}},
        {"id": "d", "tool": "look", "status": "error", "payload": {}},
    ]
    alice = {late_subagents.AUTHOR_KEY: late_subagents.author_mark("alice")}
    rows: list[dict[str, Any]] = [
        {"role": "user", "content": "old", "router_metadata": alice},
        {"role": "assistant", "content": "old reply"},
        {
            "role": "user",
            "content": "new",
            "router_metadata": {"compaction": {"summary": "sum", **alice}, **alice},
        },
        {"role": "assistant", "content": "new reply", "tool_calls": calls},
        {"role": "assistant", "content": " "},
    ]
    with Session(engine) as session:
        session.add(AgentConversationModel(id="c", username="alice", title="t"))
        session.flush()
        for row in rows:
            session.add(AgentMessageModel(conversation_id="c", **row))
            session.flush()
        session.commit()
    turns, summary = agent_mod._stored_history(engine, "c", "alice")
    assert summary == "sum"
    assert [turn.content for turn in turns] == ["new", "new reply"]
    assert [(call.tool, call.status, call.result) for call in turns[1].tool_calls] == [
        ("look", "done", json.dumps({"n": 1})),
        ("look", "error", None),
    ]
    engine.dispose()


def _call(call_id: str, tool: str, parent: str | None = None, late: bool = False) -> dict[str, Any]:
    """Build a stored call whose result is "result of" its id.

    Args:
        call_id: The call's id.
        tool: The tool.
        parent: The call that made it, if one did.
        late: Whether it is a subagent whose end the main agent did not get.

    Returns:
        The call.
    """
    payload: dict[str, Any] = {"result": f"result of {call_id}", "arguments": {"model": "m", "task": call_id}}
    if tool == SUBAGENT_TOOL:
        payload["kind"] = "subagent"
    if parent:
        payload["parentId"] = parent
    if late:
        payload["uncollected"] = True
    return {"id": call_id, "tool": tool, "status": "done", "payload": payload}


_HELPER, _OWN_HELPER = "a" * 12, "f" * 12
_KINDS: dict[str, list[dict[str, Any]]] = {
    "subagent": [_call(_HELPER, SUBAGENT_TOOL, late=True)],
    "call of a subagent": [_call(_HELPER, SUBAGENT_TOOL, late=True), _call("b", "look", _HELPER)],
    "call two levels down": [
        _call(_HELPER, SUBAGENT_TOOL, late=True),
        _call("b", "script", _HELPER),
        _call("c", "look", "b"),
    ],
    "call without its parent": [_call("b", "look", "gone")],
    "command": [_call("b", "Bash")],
}


@pytest.mark.parametrize("ended", ["before", "after", "reply after"])
@pytest.mark.parametrize("kind", list(_KINDS))
@pytest.mark.parametrize("author", ["alice", "bob", None])
def test_what_a_turn_by_itself_reads(tmp_path: Any, author: str | None, kind: str, ended: str) -> None:
    """It gets the owner's own turns only, and none runs after another user's late reply.

    The editor has no access any more. The owner's next message gets every end that was held back.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'chat.db'}")
    Base.metadata.create_all(engine)
    start = datetime(2026, 1, 1, tzinfo=UTC)
    marks = {name: {late_subagents.AUTHOR_KEY: late_subagents.author_mark(name)} for name in ("alice", "bob")}
    first = AgentMessageModel(role="user", content="1", router_metadata=marks.get(author or ""), created_at=start)
    reply = AgentMessageModel(role="assistant", content="2", created_at=start + timedelta(seconds=1))
    own = AgentMessageModel(role="user", content="3", router_metadata=marks["alice"])
    own.created_at = start + timedelta(seconds=2)
    answer = AgentMessageModel(role="assistant", content="4", created_at=start + timedelta(seconds=3))
    answer.tool_calls = [_call(_OWN_HELPER, SUBAGENT_TOOL, late=True)]
    calls = _KINDS[kind]
    if ended != "after":
        reply.tool_calls = calls
    with Session(engine) as session:
        session.add(UserModel(email="alice", name="Alice", password_hash="-"))
        session.add(AgentConversationModel(id="c", username="alice", title="t"))
        for row in (first, own, reply, answer) if ended == "reply after" else (first, reply, own, answer):
            row.conversation_id = "c"
            session.add(row)
            session.flush()
        if ended == "after":
            reply.tool_calls = calls
        session.commit()
    mine = author == "alice"
    history, _ = agent_mod._stored_history(engine, "c", "alice")
    assert [turn.content for turn in history] == ["1", "2", "3", "4"][0 if mine else 2 :]
    read = [call.result for turn in history for call in turn.tool_calls]
    assert read == [
        json.dumps(f"result of {call['id']}") for call in (*(calls if mine else []), _call(_OWN_HELPER, ""))
    ]
    late = [_HELPER] if any(call["tool"] == SUBAGENT_TOOL for call in calls) else []
    tasks, ends = agent_mod._chat_helpers(engine, "c", "alice", away=True)
    assert [end.call_id for end in ends] == [task.helper for task in tasks] == [*(late if mine else []), _OWN_HELPER]
    permit = late_subagents.wake_permit(engine, "c", "alice", {end.call_id for end in ends})
    assert permit == ("refused" if ended == "reply after" and not mine else "start")
    _, ends = agent_mod._chat_helpers(engine, "c", "alice")
    assert [end.call_id for end in ends] == [*late, _OWN_HELPER]
    engine.dispose()


def _marked(username: str | None) -> dict[str, str]:
    """Return the author's mark as a stored entry holds it.

    Args:
        username: The author, or ``None`` for an entry with no author.
    """
    return {late_subagents.AUTHOR_KEY: late_subagents.author_mark(username)} if username else {}


# Each kind of stored text with a chat that holds "SECRET" in it: the rows by the author of the message, and
# of the entry when it has an author of its own.
_ENTRIES: dict[str, Callable[[dict[str, str]], list[dict[str, Any]]]] = {
    "message": lambda by: [{"role": "user", "content": "SECRET", "router_metadata": by}],
    "steer": lambda by: [{"role": "user", "content": "SECRET", "router_metadata": {"steer": True, **by}}],
    "reply": lambda by: [
        {"role": "user", "content": "q", "router_metadata": by},
        {"role": "assistant", "content": "SECRET"},
    ],
    "tool result": lambda by: [
        {"role": "user", "content": "q", "router_metadata": by},
        {"role": "assistant", "content": "a", "tool_calls": [_call("SECRET", "look")]},
    ],
    "subagent": lambda by: [
        {"role": "user", "content": "q", "router_metadata": by},
        {"role": "assistant", "content": "a", "tool_calls": [_call("SECRET", SUBAGENT_TOOL, late=True)]},
    ],
    "steer mark": lambda by: [{"role": "user", "content": "SECRET", "router_metadata": {"steer": True, **by}}],
    "wake_chained": lambda by: [{"role": "user", "content": "SECRET", "router_metadata": {"wake_chained": 1, **by}}],
    "author": lambda by: [{"role": "user", "content": "SECRET", "router_metadata": by}],
    "helpers": lambda by: [
        {"role": "user", "content": "q", "router_metadata": {"helpers": [_call("SECRET", SUBAGENT_TOOL)], **by}}
    ],
    "helpers_beat": lambda by: [
        {"role": "user", "content": "q", "router_metadata": by},
        {"role": "assistant", "content": "SECRET", "router_metadata": {"helpers_beat": {"x": "SECRET"}}},
    ],
    "helper_notices": lambda by: [
        {"role": "user", "content": "SECRET", "router_metadata": {"helper_notices": ["SECRET"], **by}}
    ],
    "media": lambda by: [
        {"role": "user", "content": "", "router_metadata": {"media": [{"name": "SECRET", "kind": "image"}], **by}}
    ],
    "model_parts": lambda by: [
        {"role": "user", "content": "SECRET", "router_metadata": {"model_parts": [[0, 6]], **by}}
    ],
    "scheduled": lambda by: [
        {"role": "user", "content": "SECRET", "router_metadata": {"scheduled": {"id": "s", "title": "SECRET"}, **by}}
    ],
    "compaction": lambda by: [
        {
            "role": "user",
            "content": "q",
            "router_metadata": {"compaction": {"summary": "SECRET", **by}, **_marked("alice")},
        }
    ],
    "todos": lambda by: [
        {"role": "user", "content": "q", "router_metadata": by},
        {
            "role": "assistant",
            "content": "a",
            "router_metadata": {"todos": {"explanation": "", "steps": [{"step": "SECRET", "status": "pending"}]}},
        },
    ],
}
# The columns of a stored message, with the kinds above that they hold. The others hold no text of a person.
_COLUMNS = {
    "content": {"message", "steer", "reply"},
    "tool_calls": {"tool result", "subagent"},
    "router_metadata": set(late_subagents.ENTRY_KINDS) - {"steer"} | {"steer mark"},
    "id": set(),
    "conversation_id": set(),
    "role": set(),
    "model": set(),
    "wizard_state_before": set(),
    "wizard_state_after": set(),
    "allowed_tools": set(),
    "tool_schema_hashes": set(),
    "created_at": set(),
    "client_turn_id": set(),
}


def _chat_with(tmp_path: Any, rows: list[dict[str, Any]]) -> Any:
    """Store Alice's chat.

    Args:
        tmp_path: Holds the database.
        rows: The messages.

    Returns:
        The engine.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'chat.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        for name in ("alice", "bob"):
            session.add(UserModel(email=name, name=name, password_hash="-"))
        session.add(AgentConversationModel(id="c", username="alice", title="t"))
        session.flush()
        session.add(ChatShareGrantModel(conversation_id="c", grantee_username="bob", role="editor", created_by="alice"))
        for row in rows:
            session.add(AgentMessageModel(conversation_id="c", **row))
            session.flush()
        session.commit()
    return engine


def _reads(engine: Any) -> str:
    """Return all that a turn which Skynet starts for Alice gets from the chat."""
    return (
        f"{agent_mod._stored_history(engine, 'c', 'alice')} {agent_mod._chat_helpers(engine, 'c', 'alice', away=True)}"
        f" {agent_mod._last_todos(engine, 'c', 'alice')}"
    )


def test_each_kind_of_stored_entry_has_an_owner_case() -> None:
    """A new column or a new kind of metadata needs a case below before a turn by itself can read it."""
    assert set(_COLUMNS) == {column.key for column in AgentMessageModel.__table__.columns}
    assert set().union(*_COLUMNS.values()) == set(_ENTRIES)
    # A turn by itself gets these parts of a row and no other column.
    assert {name for name, kinds in _COLUMNS.items() if kinds} | {"role"} == set(late_subagents.OwnRow._fields)


@pytest.mark.parametrize("author", ["alice", "bob", None])
@pytest.mark.parametrize("kind", list(_ENTRIES))
def test_a_turn_by_itself_reads_no_entry_of_another_author(tmp_path: Any, kind: str, author: str | None) -> None:
    """The one rule holds for each kind. An unknown author counts as another user."""
    own = {"role": "user", "content": "own", "router_metadata": _marked("alice")}
    engine = _chat_with(tmp_path, [*_ENTRIES[kind](_marked(author)), own])
    # A list of subagents on a message is never read from there.
    assert ("SECRET" in _reads(engine)) == (author == "alice" and kind != "helpers")
    assert "own" in _reads(engine)
    engine.dispose()


def test_a_turn_by_itself_reads_no_unknown_kind_of_metadata() -> None:
    """A kind with no owner rule is left out, also on the user's own row."""
    row = SimpleNamespace(role="user", content="q", tool_calls=None, router_metadata={"new": "x", **_marked("alice")})
    own = late_subagents.own_rows([row], "alice")[0]
    assert own is not None
    assert own.router_metadata == _marked("alice")


def _summaries(engine: Any) -> list[dict[str, Any] | None]:
    """Return the stored summary of each message."""
    with Session(engine) as session:
        rows = session.query(AgentMessageModel).order_by(AgentMessageModel.id)
        return [(row.router_metadata or {}).get("compaction") for row in rows]


@pytest.mark.parametrize("before", ["alice", "bob", None, "bob's steer", "bob's summary"])
@pytest.mark.parametrize("by", ["alice", "bob"])
def test_a_summary_is_own_only_when_all_that_it_covers_is_own(tmp_path: Any, by: str, before: str | None) -> None:
    """A summary of mixed authors has no author, and a turn by itself then reads the user's own rows."""
    first: dict[str, Any] = {"role": "user", "content": "old", "router_metadata": _marked("alice")}
    if before == "bob's steer":
        first["router_metadata"] = {"steer": True, **_marked("bob")}
    elif before == "bob's summary":
        first["router_metadata"] = {"compaction": {"summary": "x", **_marked("bob")}, **_marked("alice")}
    else:
        first["router_metadata"] = _marked(before)
    engine = _chat_with(tmp_path, [first, {"role": "user", "content": "new", "router_metadata": _marked("alice")}])
    store = SimpleNamespace(engine=engine)
    agent_mod._save_compaction(store, "c", by, 2, {"summary": "SECRET"})
    assert _summaries(engine)[1] == {"summary": "SECRET", **_marked(by if before in (by, f"{by}'s steer") else None)}
    own = by == before == "alice"
    assert ("SECRET" in _reads(engine)) == own
    with Session(engine) as session:
        detail = conversation_detail(session, session.query(AgentConversationModel).one(), reader=None)
    assert detail.messages[1].compaction == {"summary": "SECRET"}
    engine.dispose()


@pytest.mark.parametrize("replaced", ["alice", "bob", None])
def test_a_new_summary_does_not_make_the_replaced_one_own(tmp_path: Any, replaced: str | None) -> None:
    """The new summary was made from the one it replaces, so its author counts too."""
    old = {"compaction": {"summary": "x", **_marked(replaced)}, **_marked("alice")}
    engine = _chat_with(tmp_path, [{"role": "user", "content": "new", "router_metadata": old}])
    agent_mod._save_compaction(SimpleNamespace(engine=engine), "c", "alice", 1, {"summary": "SECRET"})
    assert ("SECRET" in _reads(engine)) == (replaced == "alice")
    engine.dispose()


@pytest.mark.parametrize("before", ["alice", "bob"])
def test_a_turn_by_itself_stores_no_summary_that_leaves_out_a_part(tmp_path: Any, before: str) -> None:
    """It read only the user's own rows, and its summary would replace the others' part for everyone."""
    rows = [{"role": "user", "content": name, "router_metadata": _marked(name)} for name in (before, "alice")]
    engine = _chat_with(tmp_path, rows)
    agent_mod._save_compaction(SimpleNamespace(engine=engine), "c", "alice", 2, {"summary": "s"}, away=True)
    assert _summaries(engine)[1] == ({"summary": "s", **_marked("alice")} if before == "alice" else None)
    engine.dispose()


@pytest.mark.parametrize("author", ["alice", "bob"])
def test_an_edit_keeps_the_author_of_the_summary_it_carries(tmp_path: Any, author: str) -> None:
    """The edited message is the owner's; the summary on it stays its author's."""
    engine = _chat_with(tmp_path, [])
    carried = {"summary": "SECRET", **_marked(author)}
    agent_mod._persist_user_turn(SimpleNamespace(engine=engine), "c", "own", author="alice", compaction=carried)
    assert ("SECRET" in _reads(engine)) == (author == "alice")
    engine.dispose()


async def test_an_editors_summary_does_not_reach_the_owners_turn(chat: _Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """The editor summarizes the owner's chat, loses the access, and then a subagent ends."""
    if chat.cli:
        pytest.skip("a CLI chat has no summary of Skynet")
    monkeypatch.setattr(agent_mod.compaction, "summarize", lambda *a, **k: "BOB SAYS")
    monkeypatch.setattr(agent_mod.compaction, "manual_cut", lambda history, keep: len(history) - 1)
    with Session(chat.engine) as session:
        anchor = session.query(AgentMessageModel.id).filter_by(content="Use subagents.").scalar()
    history = [{"role": "user", "content": "x"}, {"role": "assistant", "content": "ok"}]
    history.append({"role": "user", "content": "Use subagents.", "id": anchor})
    body = {"model": chat.model, "conversation_id": chat.conversation_id, "chat_history": history}
    chat.share("editor")
    chat.user = "bob"
    async with AsyncClient(transport=ASGITransport(app=chat.app), base_url="http://test") as client:
        answer = await client.post("/optimizations/generalist-agent/compact", json=body)
    assert "BOB SAYS" in answer.text
    assert "BOB SAYS" in str(_summaries(chat.engine))
    chat.share(None)
    chat.user = "alice"
    chat.gates["one"].set()
    await _until(lambda: "answer 2" in chat.rows())
    assert "report of one" in chat.prompts[1]
    assert "BOB SAYS" not in chat.prompts[1]


@pytest.fixture
def short_beat(monkeypatch: pytest.MonkeyPatch) -> None:
    """Retry a failed write soon. The chat's subagents take the time when they start."""
    monkeypatch.setattr(late_subagents, "BEAT_SECONDS", 0.05)


@pytest.mark.usefixtures("short_beat")
@pytest.mark.parametrize("fails", [0, 1, 3])
@pytest.mark.parametrize("last", [False, True])
async def test_a_failed_write_of_an_end_keeps_its_turn(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch, last: bool, fails: int
) -> None:
    """The write that stores the end also starts the one turn for it, marks the chat, and bills once."""
    if last:
        for number, task in ((2, "two"), (3, "three")):
            chat.gates[task].set()
            await _until(lambda number=number: f"answer {number}" in chat.rows())
    prompts, bills = len(chat.prompts), len(chat.bills)
    real = late_subagents.LateSubagents._write
    left, marked = [fails], []

    def write(self: Any, message_id: int, rows: Any, beat: Any, changed: bool) -> bool:
        """Fail the first writes of the end."""
        if "report of one" in str(rows):
            if left[0]:
                left[0] -= 1
                raise OperationalError("x", {}, Exception("connection reset"))
            marked.append(changed)
        return real(self, message_id, rows, beat, changed)

    monkeypatch.setattr(late_subagents.LateSubagents, "_write", write)
    chat.gates["one"].set()
    await _until(lambda: f"answer {prompts + 1}" in chat.rows())
    await asyncio.sleep(0.3)
    assert "report of one" in chat.prompts[prompts]
    assert len(chat.prompts) == prompts + 1
    assert marked[0]
    assert len(chat.bills) - bills == (0 if chat.cli else 1)


@pytest.mark.usefixtures("short_beat")
async def test_an_end_that_no_write_stores_shows_as_lost(chat: _Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """The retries end, no turn starts, and the next message reads that the subagent is lost."""

    def write(*_: Any) -> bool:
        """Fail each write."""
        raise OperationalError("x", {}, Exception("connection reset"))

    monkeypatch.setattr(late_subagents.LateSubagents, "_write", write)
    for gate in chat.gates.values():
        gate.set()
    await chat.settle()
    assert len(chat.prompts) == 1
    # No process beats for them any more.
    monkeypatch.setattr(late_subagents, "STALE_SECONDS", 0)
    assert {call["status"] for call in chat.helpers()} == {"error"}


@pytest.mark.parametrize(("sender", "permit"), [("alice", "start"), ("bob", "refused"), (None, "refused")])
def test_a_steer_of_another_user_after_the_message_starts_nothing(
    tmp_path: Any, sender: str | None, permit: str
) -> None:
    """A steer goes into its sender's running turn, also after the owner's next message."""
    engine = create_engine(f"sqlite:///{tmp_path / 'chat.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(UserModel(email="alice", name="Alice", password_hash="-"))
        session.add(AgentConversationModel(id="c", username="alice", title="t"))
        session.commit()
    store = SimpleNamespace(engine=engine)
    agent_mod._persist_user_turn(store, "c", "own", author="alice")
    agent_mod._persist_user_turn(store, "c", "steer", steer=True, author=sender)
    with Session(engine) as session:
        calls = [_call(_OWN_HELPER, SUBAGENT_TOOL, late=True)]
        session.add(AgentMessageModel(conversation_id="c", role="assistant", content="r", tool_calls=calls))
        session.commit()
    _, ends = agent_mod._chat_helpers(engine, "c", "alice", away=True)
    assert [end.call_id for end in ends] == [_OWN_HELPER]
    assert late_subagents.wake_permit(engine, "c", "alice", {_OWN_HELPER}) == permit
    engine.dispose()


async def _share_call(chat: _Chat, method: str, path: str, body: dict[str, str] | None = None) -> int:
    """Call a sharing route of the chat as its owner.

    Args:
        chat: The chat.
        method: The HTTP method.
        path: The path below the chat's ``sharing``.
        body: The JSON body.

    Returns:
        The status code.
    """
    chat.user = "alice"
    async with AsyncClient(transport=ASGITransport(app=chat.app), base_url="http://test") as client:
        url = f"/agent/conversations/{chat.conversation_id}/sharing/{path}"
        return (await client.request(method, url, json=body)).status_code


async def test_a_chat_that_an_editor_can_write_in_gets_no_turn_by_itself(chat: _Chat) -> None:
    """The result is stored and waits for the owner's next message; a viewer changes nothing."""
    chat.share("editor")
    chat.gates["one"].set()
    await _until(lambda: "report of one" in chat.stored_reports() and not agent_mod._WAKE_TASKS)
    assert chat.rows() == ["Use subagents.", _REPLY]
    chat.share("viewer")
    chat.gates["two"].set()
    await _until(lambda: "answer 2" in chat.rows())
    assert "report of one" in chat.prompts[1]
    assert "report of two" in chat.prompts[1]


@pytest.mark.parametrize("marked", [True, False])
async def test_no_turn_starts_over_the_text_of_an_editor_who_left(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch, marked: bool
) -> None:
    """The owner did not write after the editor, so nothing runs on the owner's account by itself."""
    chat.share("editor")
    chat.user = "bob"
    await chat.send("Text of Bob.")
    if not marked:
        chat.forget_author("Text of Bob.")
    chat.share(None)
    chat.user = "alice"
    before = chat.rows()
    check, permits = agent_mod.wake_permit, []
    monkeypatch.setattr(agent_mod, "wake_permit", lambda *args: permits.append(check(*args)) or permits[-1])
    chat.gates["one"].set()
    # A message that overlaps the check would hold the chat's mark, and so the next wake, for 90 seconds.
    await _until(lambda: bool(permits) and not agent_mod._WAKE_TASKS)
    assert permits == ["refused"]
    assert "report of one" in chat.stored_reports()
    assert chat.rows() == before
    await chat.send("Go on.")
    assert "report of one" in chat.prompts[-1]
    chat.gates["two"].set()
    await _until(lambda: "report of two" in chat.prompts[-1])


async def _bobs_subagent(chat: _Chat) -> str:
    """Let Bob start a subagent as an editor, then let Alice write.

    Args:
        chat: The chat of Alice.

    Returns:
        The task of Bob's subagent, which still works.
    """
    chat.share("editor")
    chat.user = "bob"
    chat.nested = True
    await chat.send("Text of Bob.")
    chat.nested = False
    chat.user = "alice"
    await chat.send("Go on.")
    return "nested 2"


@pytest.mark.parametrize("marked", [True, False])
async def test_a_turn_by_itself_takes_no_result_of_an_editor_who_left(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch, marked: bool
) -> None:
    """The result of the removed editor waits for the owner's next message; an unknown author counts as another."""
    task = await _bobs_subagent(chat)
    chat.gates[task].set()
    await _until(lambda: f"report of {task}" in chat.stored_reports() and not agent_mod._WAKE_TASKS)
    chat.share(None)
    if not marked:
        chat.forget_author("Text of Bob.")
    check, waiting = agent_mod.wake_permit, []

    def permit(engine: Any, chat_id: str, owner: str, pending: set[str]) -> str:
        """Note how many results ask for the turn: Bob's must not start one."""
        waiting.append(len(pending))
        return check(engine, chat_id, owner, pending)

    monkeypatch.setattr(agent_mod, "wake_permit", permit)
    chat.gates["one"].set()
    await _until(lambda: "report of one" in chat.prompts[-1])
    # A wake that finds another turn at its start checks again.
    assert set(waiting) == {1}
    assert sum("report of one" in prompt for prompt in chat.prompts) == 1
    assert task not in chat.prompts[-1]
    tasks, _ = agent_mod._chat_helpers(chat.engine, chat.conversation_id, "alice", away=True)
    assert [done.task for done in tasks] == ["one"]
    await _until(lambda: not agent_mod._WAKE_TASKS)
    await chat.send("And now?")
    assert f"report of {task}" in chat.prompts[-1]


async def test_a_result_of_another_user_after_the_check_stays_out(chat: _Chat, monkeypatch: pytest.MonkeyPatch) -> None:
    """The turn reads the results again when it starts, by the same rule as the check."""
    task = await _bobs_subagent(chat)
    chat.share(None)
    check = agent_mod.wake_permit
    seen: list[str] = []

    def permit(*args: Any) -> str:
        """Let Bob's result land between the check and the start of the turn."""
        seen.append(check(*args))
        if len(seen) == 1:
            chat.share("editor")
            chat.loop.call_soon_threadsafe(chat.gates[task].set)
            for _ in range(500):
                if f"report of {task}" in chat.stored_reports():
                    break
                time.sleep(0.02)
            chat.share(None)
        return seen[-1]

    monkeypatch.setattr(agent_mod, "wake_permit", permit)
    chat.gates["one"].set()
    await _until(lambda: "report of one" in chat.prompts[-1])
    # The end of Bob's subagent asks too, at any time after this check.
    assert seen[0] == "start"
    assert "start" not in seen[1:]
    assert f"report of {task}" in chat.stored_reports()
    assert task not in chat.prompts[-1]
    await _until(lambda: not agent_mod._WAKE_TASKS)
    await chat.send("And now?")
    assert f"report of {task}" in chat.prompts[-1]


async def test_an_editors_message_takes_no_subagent_of_the_owner(chat: _Chat) -> None:
    """The editor's turn gets neither the owner's running subagents nor the owner's results."""
    chat.share("editor")
    chat.gates["one"].set()
    await _until(lambda: "report of one" in chat.stored_reports() and not agent_mod._WAKE_TASKS)
    tasks, notices = agent_mod._chat_helpers(chat.engine, chat.conversation_id, "bob")
    assert len(tasks) == 1
    assert notices == ()
    assert late_helpers.LateTurn(chat.conversation_id, "bob", "alice").earlier == ()
    assert len(late_helpers.LateTurn(chat.conversation_id, "alice", "alice").earlier) == 1
    chat.user = "bob"
    await chat.send("Text of Bob.")
    chat.user = "alice"
    _, notices = agent_mod._chat_helpers(chat.engine, chat.conversation_id, "alice")
    assert len(notices) == 1
    assert chat.working == 2


async def test_a_deleted_account_gets_no_turn(chat: _Chat) -> None:
    """The wake signs a new session, so it asks first whether the account is there."""
    with Session(chat.engine) as session:
        session.query(UserModel).filter_by(email="alice").delete()
        session.commit()
    chat.gates["one"].set()
    await _until(lambda: "report of one" in chat.stored_reports() and not agent_mod._WAKE_TASKS)
    assert chat.rows() == ["Use subagents.", _REPLY]


@pytest.mark.parametrize("by_route", [True, False])
async def test_a_transfer_stops_the_old_owners_subagents(chat: _Chat, by_route: bool) -> None:
    """Nothing more is written into the new owner's chat, and the old owner pays for the work that is done."""
    chat.share("editor")
    if by_route:
        with Session(chat.engine) as session:
            session.query(AgentConversationModel).update({"activity": None})
            session.commit()
        assert await _share_call(chat, "POST", "transfer", {"username": "bob"}) == 200
    else:
        # Another API task moved the chat, so only the store of this one can see it.
        with Session(chat.engine) as session:
            session.query(AgentConversationModel).update({"username": "bob"})
            # As the transfer route does it: the old owner stays as an editor.
            session.query(ChatShareGrantModel).update({"grantee_username": "alice"})
            session.commit()
        chat.gates["one"].set()
    await chat.settle()
    assert chat.working == 0
    assert "report of" not in chat.stored_reports()
    assert chat.rows() == ["Use subagents.", _REPLY]
    assert [name for name, _, _ in chat.bills if name != "alice"] == []


@pytest.mark.parametrize("change", ["remove", "lower", "elsewhere"])
async def test_an_editor_who_loses_the_chat_loses_the_subagents(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any, change: str
) -> None:
    """The subagents of a removed editor stop and write nothing; the owner's chat stays usable."""
    chat = _Chat(monkeypatch, tmp_path, "managed")
    with Session(chat.engine) as session:
        session.add(AgentConversationModel(id="shared", username="alice", title="t"))
        session.commit()
    chat.conversation_id, chat.user = "shared", "bob"
    chat.share("editor")
    await chat.send("Use subagents.")
    assert chat.working == 3
    if change == "remove":
        assert await _share_call(chat, "DELETE", "members/bob") == 200
    elif change == "lower":
        assert await _share_call(chat, "PATCH", "members/bob", {"role": "viewer"}) == 200
    else:
        chat.share(None)
        chat.gates["one"].set()
    await chat.settle()
    assert chat.working == 0
    assert "report of" not in chat.stored_reports()
    assert chat.rows() == ["Use subagents.", _REPLY]
    chat.user = "alice"
    await chat.send("Go on.")
    assert chat.rows()[-1] == "answer 2"
    chat.engine.dispose()


async def test_turns_that_start_each_other_pause_until_the_next_message(
    chat: _Chat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chain ends at its bound and the chat says so; the first turn's own subagents still wake the chat."""
    monkeypatch.setattr(late_subagents, "MAX_CHAINED_WAKES", 2)
    chat.nested = True
    chat.gates["one"].set()
    for turn in (2, 3, 4):
        await _until(lambda turn=turn: f"answer {turn}" in chat.rows())
        chat.gates[f"nested {turn}"].set()
    await _until(lambda: "wakes_paused" in str(chat.notices()) and not agent_mod._WAKE_TASKS)
    assert "answer 5" not in chat.rows()
    assert [notice["kind"] for notice in chat.notices()] == ["wakes_paused"]
    chat.nested = False
    chat.gates["two"].set()
    await _until(lambda: "answer 5" in chat.rows())
    assert "report of nested 4" in chat.prompts[4]
    # A message that overlaps the end of this turn holds the chat's mark, and so the next wake, for 90 seconds.
    await _until(lambda: agent_mod._chat_works(chat.engine, chat.conversation_id) is False)
    chat.nested = True
    await chat.send("Go on.")
    chat.gates["nested 6"].set()
    await _until(lambda: "answer 7" in chat.rows())
    chat.nested = False
    chat.gates["nested 7"].set()
    await _until(lambda: "answer 8" in chat.rows())


async def test_working_subagents_hold_no_database_connection(chat: _Chat) -> None:
    """The pool is shared by every user, so a subagent that waits for its model keeps no connection."""
    assert chat.working == 3
    pool = cast(QueuePool, chat.engine.pool)
    await _until(lambda: pool.checkedout() == 0)
    held = 0
    for _ in range(20):
        held += bool(pool.checkedout())
        await asyncio.sleep(0.05)
    # A beat takes a connection for a moment.
    assert held < 10


@pytest.fixture(params=["wait before reply", "reply at once"])
async def full(request: Any, chat: _Chat, monkeypatch: pytest.MonkeyPatch) -> tuple[_Chat, list[int], StartLine]:
    """Give a chat whose second reply left one subagent that waits for free memory; the list holds the used bytes.

    The turn can store the wait before its reply goes out, or the late subagent stores it after that.
    """
    if chat.cli:
        pytest.skip("a host CLI's subagent never waits")
    used = [8 * START_BYTES]
    line = StartLine(lambda: (used[0], 8 * START_BYTES))
    monkeypatch.setattr(start_line, "_POLL_SECONDS", 0.02)
    monkeypatch.setattr(generalist, "get_start_line", lambda: line)
    if request.param == "wait before reply":
        stored: list[dict[str, Any]] = []
        set_waiting = agent_mod._set_waiting

        def note_wait(call: dict[str, Any], data: dict[str, Any]) -> None:
            """Note that the turn stored the wait."""
            set_waiting(call, data)
            stored.append(data)

        monkeypatch.setattr(agent_mod, "_set_waiting", note_wait)
        chat.before_reply = lambda: bool(stored)
    chat.nested = True
    assert "answer 2" in await chat.send("One more.")
    chat.nested = False
    await _until(lambda: _waiting(chat) == ["nested 2"])
    return chat, used, line


def _waiting(chat: _Chat) -> list[str]:
    """List the subagents that show a wait for memory after a reload.

    Args:
        chat: The chat.

    Returns:
        Their tasks.
    """
    return [call["payload"]["arguments"]["task"] for call in chat.helpers() if call["payload"].get("waiting")]


async def test_a_subagent_that_waits_for_memory_starts_after_the_reply(
    full: tuple[_Chat, list[int], StartLine],
) -> None:
    """The stored row shows the wait until the model starts, and the report starts a turn as usual."""
    chat, used, line = full
    assert chat.working == 3
    used[0] = 0
    await _until(lambda: chat.working == 4 and not _waiting(chat))
    chat.gates["nested 2"].set()
    await _until(lambda: "answer 3" in chat.rows())
    assert "report of nested 2" in chat.prompts[2]
    assert not line._running


@pytest.mark.parametrize("by", ["stop", "delete", "shutdown"])
async def test_an_end_from_outside_removes_a_waiting_subagent(
    full: tuple[_Chat, list[int], StartLine], by: str
) -> None:
    """A Stop, a deleted chat and a server that closes leave no start in the line.

    After a server closed, the row reads as lost, like that of any other open subagent.
    """
    chat, used, line = full
    if by == "stop":
        waits = next(call for call in chat.helpers() if call["payload"].get("waiting"))
        async with AsyncClient(transport=ASGITransport(app=chat.app), base_url="http://test") as client:
            answer = await client.post("/optimizations/generalist-agent/subagent-stop", json={"call_id": waits["id"]})
        assert answer.json() == {"outcome": "cancelled"}
    elif by == "delete":
        stop_deleted_chat(chat.conversation_id)
    else:
        # The event loop of a server that closes cancels every task that is left.
        for task in asyncio.all_tasks() - {asyncio.current_task()}:
            if task in late_subagents._TASKS or "in_turn" in repr(task.get_coro()):
                task.cancel()
    await _until(lambda: not line._waiting and (by == "shutdown" or not _waiting(chat)))
    used[0] = 0
    await asyncio.sleep(0.1)
    assert not line._running
    assert not any("'nested 2'" in prompt and "report of" in prompt for prompt in chat.prompts)
