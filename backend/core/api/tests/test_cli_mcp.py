"""Tests for the CLI-control MCP server of the Mac app.

The OAuth routes, the settings routes, the tunnel and the MCP server are the
real ones. The chat routes are fakes that keep their contract, so no CLI and
no model runs.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Any
from urllib.parse import parse_qs, urlsplit

import fakeredis
import httpx
import pytest
from fastapi import Body, Depends, FastAPI
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import SecretStr
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from ...config import settings
from ...constants import WAKE_MARK
from ...local import cli_mcp_state, hosted_link
from ...local.picked_folders import PICKED_FOLDERS_FILE
from ...storage.models import AgentConversationModel, AgentMessageModel, Base, McpGrantModel, UserModel
from ...worker.chat_schedules import wider_mode
from .. import cli_mcp_tunnel, mcp_relay
from ..auth import AuthenticatedUser, get_authenticated_user
from ..cli_mcp import mount_cli_mcp
from ..errors import DomainError
from ..mcp_oauth import PERMISSION_MODES
from ..remote_mcp_routes import session_token
from ..routers.local_cli_mcp import create_local_cli_mcp_router
from ..routers.mcp_oauth import create_mcp_oauth_router
from .test_cli_mcp_tunnel import _add_link, _server, _until
from .test_mcp_oauth import _domain_error_json, _pkce, _Store

USER = "alice@example.test"
OTHER = "bob@example.test"
SECRET = "x" * 40
ORIGIN = "http://127.0.0.1:8123"
REDIRECT = "http://127.0.0.1:5000/callback"
MODEL = "claude-code/opus"
UserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]


class FakeChats:
    """The app's chat routes, with a script in the message text instead of a CLI."""

    def __init__(self, engine: Any) -> None:
        """Hold the database.

        Args:
            engine: The Mac's database.
        """
        self.engine = engine
        self.sent: list[dict[str, Any]] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.release = asyncio.Event()
        self.turns: dict[str, str] = {}

    def add_message(self, chat_id: str, role: str, content: str, **values: Any) -> int:
        """Store one message.

        Args:
            chat_id: The chat.
            role: The author.
            content: The text.
            **values: Other columns.

        Returns:
            The message's id.
        """
        with Session(self.engine) as session:
            row = AgentMessageModel(conversation_id=chat_id, role=role, content=content, **values)
            session.add(row)
            session.commit()
            return row.id

    def add_chat(self, chat_id: str, username: str = USER) -> None:
        """Store one chat.

        Args:
            chat_id: The chat.
            username: Its owner.
        """
        with Session(self.engine) as session:
            session.add(AgentConversationModel(id=chat_id, username=username, title=f"Title {chat_id}"))
            session.commit()

    async def stream(self, body: dict[str, Any], chat_id: str) -> AsyncIterator[str]:
        """Play one turn.

        Args:
            body: The request.
            chat_id: The chat.

        Yields:
            The events.
        """

        def event(name: str, data: dict[str, Any]) -> str:
            """Return one event as text."""
            return f"event: {name}\ndata: {json.dumps(data)}\n\n"

        text = body["user_message"]
        asked = self.add_message(chat_id, "user", text)
        yield event("conversation_meta", {"conversation_id": chat_id, "user_message_id": asked})
        yield ": keep-alive\n\n"
        if text == "permission":
            card = {"id": "p1", "tool": "Bash", "title": "Run", "detail": "ls", "chat_rule": True}
            # One block in two parts, as a socket can cut it.
            whole = event("pending_approval", {**card, "arguments": {"token": "hidden-value"}})
            yield whole[:30]
            yield whole[30:]
            yield event("pending_approval", {**card, "id": "schedule-1"})
            yield event("pending_approval", {**card, "id": "p2", "chat_rule": False})
        if text == "question":
            plain = {"id": "q", "question": "Which?", "options": [{"label": "A"}]}
            yield event("user_input_request", {"request_id": "u1", "questions": [plain]})
            hidden = {**plain, "id": "mcp_tool_call_approval_1"}
            yield event("user_input_request", {"request_id": "u2", "questions": [hidden]})
            yield event("user_input_request", {"request_id": "u3", "questions": [{**plain, "confirm": True}]})
        if text in ("hold", "permission", "question"):
            await self.release.wait()
        if text == "fail":
            yield event("error", {"code": "x", "error": "The usage limit is reached."})
        self.add_message(chat_id, "assistant", f"Done: {text}", model=body["model"])
        yield event("done", {})

    def mount(self, app: FastAPI) -> None:
        """Add the fake routes.

        Args:
            app: The Mac's app.
        """

        @app.post("/optimizations/generalist-agent")
        async def send(user: UserDep, body: Annotated[dict[str, Any], Body()]) -> Any:
            """Start a turn, or answer a repeated request."""
            if body["user_message"] == "refuse":
                return JSONResponse(status_code=409, content={"error": "busy", "detail": "Try later."})
            key = body["client_turn_id"]
            if key in self.turns:
                return {"conversation_id": self.turns[key], "turn_id": 1, "state": "running"}
            self.sent.append({**body, "username": user.username})
            chat_id = body.get("conversation_id") or f"chat-{len(self.sent)}"
            self.turns[key] = chat_id
            if not body.get("conversation_id"):
                self.add_chat(chat_id, user.username)
            return StreamingResponse(self.stream(body, chat_id), media_type="text/event-stream")

        def record(method: str, path: str, reply: dict[str, Any]) -> None:
            """Add a route that keeps its body."""

            async def route(user: UserDep, body: Annotated[dict[str, Any] | None, Body()] = None) -> Any:
                """Keep the body and answer."""
                self.calls.append((f"{method} {path}", body or {}))
                if path.endswith("/stop"):
                    self.release.set()
                return reply

            app.add_api_route(path, route, methods=[method])

        record("POST", "/optimizations/generalist-agent/confirm", {"resolved": True})
        record("POST", "/optimizations/generalist-agent/input", {"resolved": True})
        record("POST", "/optimizations/generalist-agent/stop", {})
        record("POST", "/optimizations/agent-steer", {"id": "s1"})
        record("POST", "/optimizations/agent-steer/withdraw", {"ids": ["s1"], "delivered": []})
        record("PATCH", "/agent/conversations/{chat_id}", {})
        record("PUT", "/agent/conversations/{chat_id}/archive", {})
        record("DELETE", "/agent/conversations/{chat_id}/archive", {})

        @app.get("/agent/conversations")
        def listing(user: UserDep, q: str = "", limit: int = 20, offset: int = 0) -> list[dict[str, Any]]:
            """List the caller's chats."""
            with Session(self.engine) as session:
                rows = session.scalars(
                    select(AgentConversationModel).where(AgentConversationModel.username == user.username)
                )
                return [
                    {"id": r.id, "title": r.title, "workspace": {"cli_account": "secret-account"}}
                    for r in rows
                    if q in r.title
                ][offset : offset + limit]

        @app.get("/agent/conversations/{chat_id}")
        def detail(chat_id: str, user: UserDep, limit: int = 20, before_id: int = 10**9) -> dict[str, Any]:
            """Return one page of a chat."""
            with Session(self.engine) as session:
                rows = session.scalars(
                    select(AgentMessageModel)
                    .where(AgentMessageModel.conversation_id == chat_id, AgentMessageModel.id < before_id)
                    .order_by(AgentMessageModel.id.desc())
                ).all()
                messages = [
                    {
                        "id": r.id,
                        "role": r.role,
                        "content": r.content,
                        "tool_calls": [{"tool": "Bash", "status": "done", "arguments": {"key": "hidden-value"}}],
                    }
                    for r in rows[:limit]
                ]
                return {"messages": messages[::-1], "has_more": len(rows) > limit}

        @app.get("/local/host-cli/models")
        def models(user: UserDep) -> dict[str, Any]:
            """List two CLIs."""
            row = {"provider": "claude-code", "provider_label": "Claude Code", "account": "secret-account"}
            return {
                "models": [
                    {
                        **row,
                        "value": MODEL,
                        "label": "Opus",
                        "reasoning_efforts": ["low", "high"],
                        "capabilities": ["steer"],
                        "modes": list(PERMISSION_MODES),
                    },
                    {**row, "value": "claude-code/plain", "label": "Plain", "modes": ["supervised"]},
                ],
                "signed_out": [{"provider": "codex-cli", "provider_label": "Codex"}],
            }

        @app.get("/local/cli-usage")
        def usage(user: UserDep) -> dict[str, Any]:
            """Report one CLI's limits."""
            quota = {
                "status": "ok",
                "email": "secret-account",
                "windows": [{"window": "5h", "used_percent": 40, "resets_at": None, "email": "secret-account"}],
            }
            return {"clis": [{"cli": "claude", "account": "secret-account", "quota": quota}], "providers": []}


@pytest.fixture
async def mac(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[SimpleNamespace]:
    """Run the Mac's app with the server on.

    Yields:
        The parts of the test world.
    """
    state = tmp_path / "state"
    project = tmp_path / "project"
    state.mkdir()
    project.mkdir()
    (state / PICKED_FOLDERS_FILE).write_text(json.dumps([str(project), str(tmp_path / "gone")]))
    for name, value in {
        "local_mode": True,
        "local_state_dir": str(state),
        "mcp_resource_url": f"{ORIGIN}/remote-mcp",
        "app_public_url": "http://localhost:3000",
        "backend_auth_secret": SecretStr(SECRET),
    }.items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(cli_mcp_tunnel, "_connector", None)
    engine = create_engine(f"sqlite:///{tmp_path / 'mac.db'}")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        for name in (USER, OTHER):
            session.add(UserModel(email=name, name="A User", password_hash="x"))
        session.commit()
    store = _Store(engine)
    app = FastAPI()
    app.state.job_store = store
    app.add_exception_handler(DomainError, _domain_error_json)
    app.include_router(create_mcp_oauth_router(job_store=store))
    app.include_router(create_local_cli_mcp_router(job_store=store))
    chats = FakeChats(engine)
    chats.mount(app)
    control = mount_cli_mcp(app, job_store=store)
    cli_mcp_state.set_enabled(True)
    ready, ended = asyncio.Event(), asyncio.Event()

    async def live() -> None:
        """Run the app's lifespan in one task, as a server does."""
        async with app.router.lifespan_context(app):
            ready.set()
            await ended.wait()

    lifespan = asyncio.create_task(live())
    await ready.wait()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as client:
        yield SimpleNamespace(
            app=app, client=client, chats=chats, control=control, engine=engine, project=str(project), store=store
        )
        chats.release.set()
        await asyncio.gather(*(t.task for t in control.turns.values() if t.task), return_exceptions=True)
    ended.set()
    await lifespan


def _owner(username: str = USER) -> dict[str, str]:
    """Return the headers of a user who is signed in to the app."""
    return {"Authorization": f"Bearer {session_token(username, SECRET)}"}


async def _sign_in(
    mac: SimpleNamespace,
    mode: str = "supervised",
    *,
    access: str = "control",
    username: str = USER,
    agent: httpx.AsyncClient | None = None,
    path: str = "",
    base: str = ORIGIN,
) -> dict[str, Any]:
    """Connect an agent through the whole OAuth flow.

    Args:
        mac: The test world.
        mode: The mode that the user grants.
        access: ``read`` or ``control``.
        username: The user who approves.
        agent: The agent's client, when it is not on the Mac.
        path: The path of the public address.
        base: The issuer that the agent knows.

    Returns:
        The token reply.
    """
    agent = agent or mac.client
    resource = f"{base}/cli-mcp"
    registered = await agent.post(
        f"{path}/oauth/register", json={"client_name": "Cloud agent", "redirect_uris": [REDIRECT]}
    )
    client_id = registered.json()["client_id"]
    verifier, challenge = _pkce()
    request = {
        "client_id": client_id,
        "redirect_uri": REDIRECT,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "scope": "chats:read chats:control",
        "state": "s",
        "resource": resource,
    }
    page = await agent.get(f"{path}/oauth/authorize", params={**request, "response_type": "code"})
    assert page.status_code in (302, 303, 307), page.text
    assert urlsplit(page.headers["location"]).hostname in ("localhost", "127.0.0.1")
    approved = await mac.client.post(
        "/oauth/consent",
        json={
            **request,
            "decision": "approve",
            "access": access,
            "permission_mode": mode if access == "control" else None,
        },
        headers=_owner(username),
    )
    assert approved.status_code == 200, approved.text
    query = parse_qs(urlsplit(approved.json()["redirect_url"]).query)
    assert query["iss"] == [base]
    tokens = await agent.post(
        f"{path}/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": query["code"][0],
            "code_verifier": verifier,
            "redirect_uri": REDIRECT,
            "client_id": client_id,
            "resource": resource,
        },
    )
    assert tokens.status_code == 200, tokens.text
    return tokens.json()


async def _post(client: httpx.AsyncClient, token: str | None, tool: str, path: str = "", **arguments: Any) -> Any:
    """Send one tool call.

    Args:
        client: The agent's client.
        token: The agent's token.
        tool: The tool.
        path: The path of the public address.
        **arguments: The tool's arguments.

    Returns:
        The HTTP response.
    """
    return await client.post(
        f"{path}/cli-mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}},
        headers={
            "accept": "application/json, text/event-stream",
            **({"authorization": f"Bearer {token}"} if token else {}),
        },
    )


class Agent:
    """A connected agent."""

    def __init__(self, client: httpx.AsyncClient, token: str) -> None:
        """Hold the connection.

        Args:
            client: The agent's client.
            token: The agent's token.
        """
        self.client = client
        self.token = token

    async def __call__(self, tool: str, **arguments: Any) -> Any:
        """Call one tool, and check that the answer holds no secret.

        Args:
            tool: The tool.
            **arguments: Its arguments.

        Returns:
            The result, or the error text.
        """
        answer = await _post(self.client, self.token, tool, **arguments)
        assert answer.status_code == 200, answer.text
        assert "secret-account" not in answer.text
        assert "hidden-value" not in answer.text
        assert "skym_" not in answer.text
        result = answer.json()["result"]
        return result["content"][0]["text"] if result.get("isError") else result["structuredContent"]


async def _agent(mac: SimpleNamespace, mode: str = "supervised", **options: Any) -> Agent:
    """Connect an agent.

    Args:
        mac: The test world.
        mode: The granted mode.
        **options: More options of the sign-in.

    Returns:
        The agent.
    """
    return Agent(mac.client, (await _sign_in(mac, mode, **options))["access_token"])


async def _start(call: Agent, mac: SimpleNamespace, message: str = "hello", **options: Any) -> Any:
    """Start a chat with the usual choices."""
    return await call(
        "start_chat",
        **{
            "project": mac.project,
            "model": MODEL,
            "message": message,
            "client_request_id": f"r-{message}",
            **options,
        },
    )


def test_modes_have_the_order_of_the_app() -> None:
    """The ceiling and the app agree about which mode allows more."""
    for index, mode in enumerate(PERMISSION_MODES):
        assert [wider_mode(other, mode) for other in PERMISSION_MODES] == [n > index for n in range(4)]


async def test_start_wait_and_read(mac: SimpleNamespace) -> None:
    """An agent starts a chat as the user, waits for it and reads it."""
    call = await _agent(mac, "auto")
    started = await _start(call, mac, permission_mode="auto", effort="high")
    assert "wait_for_chat" in started["next"]
    chat_id = started["chat_id"]
    waited = await call("wait_for_chat", chat_id=chat_id, timeout_seconds=10)
    assert waited["status"] == "idle"
    assert waited["last_answer"]["text"] == "Done: hello"
    sent = mac.chats.sent[0]
    assert sent["username"] == USER
    assert (sent["trust_mode"], sent["model"], sent["reasoning_effort"]) == ("auto", MODEL, "high")
    assert sent["workspace"] == {"repo_provider": "local", "repo_path": mac.project}
    assert "cli_account" not in sent
    read = await call("read_chat", chat_id=chat_id, limit=1)
    assert [m["role"] for m in read["messages"]] == ["assistant"]
    assert read["messages"][0]["tool_calls"] == [{"tool": "Bash", "status": "done"}]
    older = await call("read_chat", chat_id=chat_id, limit=1, before_id=read["next_before_id"])
    assert older["messages"][0]["text"] == "hello"
    assert read["permission_mode"] == "auto"


async def test_a_retry_starts_one_chat(mac: SimpleNamespace) -> None:
    """The same request id finds the first chat, also after this process forgot it."""
    call = await _agent(mac)
    first, second = await asyncio.gather(_start(call, mac), _start(call, mac))
    await call("wait_for_chat", chat_id=first["chat_id"], timeout_seconds=10)
    mac.control.turns.clear()
    third = await _start(call, mac)
    assert first["chat_id"] == second["chat_id"] == third["chat_id"]
    assert len(mac.chats.sent) == 1


async def test_a_refused_message_can_be_sent_again(mac: SimpleNamespace) -> None:
    """The agent sees the app's refusal, and the same id is not used up."""
    call = await _agent(mac)
    for _ in range(2):
        assert "busy: Try later." in await _start(call, mac, "refuse")


async def test_start_takes_only_listed_choices(mac: SimpleNamespace, tmp_path: Path) -> None:
    """A folder, model, effort or mode that Skynet does not offer starts nothing."""
    call = await _agent(mac, "full_access")
    listed = await call("list_projects")
    assert listed == {"projects": [{"name": "project", "path": mac.project}]}
    for path in (str(tmp_path), f"{mac.project}/..", "/", str(tmp_path / "gone")):
        assert "unknown_project" in await _start(call, mac, project=path)
    assert "unknown_model" in await _start(call, mac, model="openai/paid")
    assert "unsupported_effort" in await _start(call, mac, effort="max")
    assert "unsupported_mode" in await _start(call, mac, model="claude-code/plain", permission_mode="auto")
    assert mac.chats.sent == []


async def test_start_in_a_new_worktree(mac: SimpleNamespace) -> None:
    """The worktree choice reaches the chat route."""
    call = await _agent(mac)
    await _start(call, mac, new_worktree=True, worktree_base="main")
    assert mac.chats.sent[0]["workspace"] == {
        "repo_provider": "local",
        "repo_path": mac.project,
        "env_mode": "worktree",
        "worktree_base": "main",
    }


async def test_list_clis_shows_limits_and_only_granted_modes(mac: SimpleNamespace) -> None:
    """The list has no account, and no mode above the grant."""
    call = await _agent(mac, "auto_accept_edits")
    listed = await call("list_clis")
    cli = listed["clis"][0]
    assert cli["limits"]["windows"] == [{"window": "5h", "used_percent": 40, "resets_at": None}]
    assert cli["models"][0]["permission_modes"] == ["supervised", "auto_accept_edits"]
    assert listed["signed_out"] == ["Codex"]


async def test_the_granted_mode_is_a_ceiling(mac: SimpleNamespace) -> None:
    """Start, configure, send, steer and answer all refuse a looser mode."""
    strict = await _agent(mac, "supervised")
    loose = await _agent(mac, "full_access")
    assert "permission_mode_denied" in await _start(strict, mac, permission_mode="auto_accept_edits")
    chat_id = (await _start(loose, mac, "permission", permission_mode="full_access"))["chat_id"]
    for tool, extra in (
        ("send_message", {"message": "x", "client_request_id": "1"}),
        ("send_message", {"message": "x", "client_request_id": "1", "delivery": "steer"}),
        ("configure_chat", {"permission_mode": "supervised"}),
        ("configure_chat", {"effort": "low"}),
    ):
        assert "permission_mode_denied" in await strict(tool, chat_id=chat_id, **extra)
    refused = await strict("answer_request", chat_id=chat_id, request_id="p1", decision="approve")
    assert "user_must_answer" in refused
    mine = (await _start(strict, mac, "mine"))["chat_id"]
    assert "permission_mode_denied" in await strict("configure_chat", chat_id=mine, permission_mode="auto")
    assert len(mac.chats.sent) == 2
    assert mac.chats.calls == []


async def test_a_message_from_the_app_makes_the_mode_unknown(mac: SimpleNamespace) -> None:
    """Only a full-access agent continues a chat that the user worked in after it."""
    strict = await _agent(mac, "auto")
    chat_id = (await _start(strict, mac))["chat_id"]
    await strict("wait_for_chat", chat_id=chat_id, timeout_seconds=10)
    mac.chats.add_message(chat_id, "user", WAKE_MARK)
    assert "chat_id" in await strict("send_message", chat_id=chat_id, message="two", client_request_id="2")
    await strict("wait_for_chat", chat_id=chat_id, timeout_seconds=10)
    mac.chats.add_message(chat_id, "user", "from the app")
    denied = await strict("send_message", chat_id=chat_id, message="three", client_request_id="3")
    assert "permission_mode_denied" in denied
    assert "permission_mode_denied" in await strict("configure_chat", chat_id=chat_id, effort="low")
    loose = await _agent(mac, "full_access")
    assert "chat_id" in await loose("send_message", chat_id=chat_id, message="four", client_request_id="4")
    # The mode is not known, so the turn takes the strictest one.
    assert [sent["trust_mode"] for sent in mac.chats.sent] == ["supervised"] * 3


async def test_configure_changes_the_next_message(mac: SimpleNamespace) -> None:
    """The new model settings hold for the next message."""
    call = await _agent(mac, "auto")
    chat_id = (await _start(call, mac))["chat_id"]
    await call("wait_for_chat", chat_id=chat_id, timeout_seconds=10)
    await call("configure_chat", chat_id=chat_id, effort="low", permission_mode="auto")
    await call("send_message", chat_id=chat_id, message="next", client_request_id="n")
    sent = mac.chats.sent[1]
    assert (sent["trust_mode"], sent["reasoning_effort"], sent["conversation_id"]) == ("auto", "low", chat_id)


async def test_permissions_need_full_access(mac: SimpleNamespace) -> None:
    """A full-access agent allows one time only, and never a protected action."""
    loose = await _agent(mac, "full_access")
    chat_id = (await _start(loose, mac, "permission", permission_mode="supervised"))["chat_id"]
    waited = await loose("wait_for_chat", chat_id=chat_id, timeout_seconds=10)
    assert waited["status"] == "waiting_for_user"
    requests = (await loose("list_requests", chat_id=chat_id))["requests"]
    assert {r["request_id"]: r["you_may_answer"] for r in requests} == {"p1": True, "schedule-1": False, "p2": False}
    middle = await _agent(mac, "auto")
    for agent, request_id in ((middle, "p1"), (loose, "schedule-1"), (loose, "p2")):
        refused = await agent("answer_request", chat_id=chat_id, request_id=request_id, decision="approve")
        assert "user_must_answer" in refused
    assert "unknown_request" in await loose("answer_request", chat_id=chat_id, request_id="p9", decision="approve")
    await loose("answer_request", chat_id=chat_id, request_id="p1", decision="approve")
    assert mac.chats.calls == [
        (
            "POST /optimizations/generalist-agent/confirm",
            {"call_id": "p1", "approved": True, "scope": "once"},
        )
    ]


async def test_questions_are_not_a_way_around_permissions(mac: SimpleNamespace) -> None:
    """An agent answers plain questions, but not a permission in the form of a question."""
    call = await _agent(mac, "supervised")
    chat_id = (await _start(call, mac, "question"))["chat_id"]
    await _until(lambda: any(len(t.pending) == 3 for t in mac.control.turns.values()))
    hidden = {"mcp_tool_call_approval_1": ["A"]}
    assert "user_must_answer" in await call("answer_request", chat_id=chat_id, request_id="u2", answers=hidden)
    assert "user_must_answer" in await call("answer_request", chat_id=chat_id, request_id="u3", answers={"q": ["A"]})
    assert "question ids" in await call("answer_request", chat_id=chat_id, request_id="u1", answers={"other": ["A"]})
    await call("answer_request", chat_id=chat_id, request_id="u1", answers={"q": ["A"]})
    assert mac.chats.calls == [
        ("POST /optimizations/generalist-agent/input", {"call_id": "u1", "answers": {"q": ["A"]}})
    ]


async def test_steer_and_interrupt(mac: SimpleNamespace) -> None:
    """Steer reaches the running turn, interrupt stops it, and unread text comes back."""
    call = await _agent(mac)
    chat_id = (await _start(call, mac, "hold"))["chat_id"]
    running = await call("wait_for_chat", chat_id=chat_id, timeout_seconds=0)
    assert running["status"] == "running"
    steered = await call("send_message", chat_id=chat_id, message="also", client_request_id="s", delivery="steer")
    assert steered["status"] == "steered"
    assert (await call("interrupt_chat", chat_id=chat_id))["stopped"] == 1
    turn = next(iter(mac.control.turns.values()))
    await turn.task
    ended = await call("wait_for_chat", chat_id=chat_id, timeout_seconds=5)
    assert ended["undelivered_messages"] == ["also"]
    key = mac.chats.sent[0]["steer_key"]
    assert [body.get("steer_key") for _, body in mac.chats.calls] == [key] * 3
    nothing = await call("send_message", chat_id=chat_id, message="x", client_request_id="t", delivery="steer")
    assert "no_turn_to_steer" in nothing


async def test_a_failed_turn_reports_its_error(mac: SimpleNamespace) -> None:
    """The CLI's own limit error reaches the agent, and nothing tries again."""
    call = await _agent(mac)
    chat_id = (await _start(call, mac, "fail"))["chat_id"]
    ended = await call("wait_for_chat", chat_id=chat_id, timeout_seconds=10)
    assert ended["error"] == "The usage limit is reached."
    assert len(mac.chats.sent) == 1


async def test_list_rename_and_archive(mac: SimpleNamespace) -> None:
    """The small tools call the app's routes."""
    mac.chats.add_chat("one")
    call = await _agent(mac)
    assert [c["chat_id"] for c in (await call("list_chats", query="one"))["chats"]] == ["one"]
    await call("rename_chat", chat_id="one", title="New")
    await call("archive_chat", chat_id="one")
    await call("archive_chat", chat_id="one", archived=False)
    assert [name for name, _ in mac.chats.calls] == [
        "PATCH /agent/conversations/{chat_id}",
        "PUT /agent/conversations/{chat_id}/archive",
        "DELETE /agent/conversations/{chat_id}/archive",
    ]


async def test_an_agent_sees_only_its_users_chats(mac: SimpleNamespace) -> None:
    """Every chat tool answers as if another user's chat does not exist."""
    mac.chats.add_chat("theirs", OTHER)
    call = await _agent(mac, "full_access")
    assert (await call("list_chats"))["chats"] == []
    for tool, extra in {
        "read_chat": {},
        "wait_for_chat": {},
        "send_message": {"message": "x", "client_request_id": "1"},
        "interrupt_chat": {},
        "configure_chat": {},
        "list_requests": {},
        "answer_request": {"request_id": "p1", "decision": "approve"},
        "rename_chat": {"title": "x"},
        "archive_chat": {},
    }.items():
        assert "chat_not_found" in await call(tool, chat_id="theirs", **extra), tool
    assert mac.chats.sent == mac.chats.calls == []


async def test_a_read_only_agent_changes_nothing(mac: SimpleNamespace) -> None:
    """Each tool that is not marked read-only needs the control scope."""
    mac.chats.add_chat("one")
    call = await _agent(mac, access="read")
    listing = await mac.client.post(
        "/cli-mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"accept": "application/json, text/event-stream", "authorization": f"Bearer {call.token}"},
    )
    tools = listing.json()["result"]["tools"]
    writers = {tool["name"] for tool in tools if not tool["annotations"]["readOnlyHint"]}
    assert writers == {
        "start_chat",
        "send_message",
        "interrupt_chat",
        "configure_chat",
        "answer_request",
        "rename_chat",
        "archive_chat",
    }
    assert "insufficient_scope" in await _start(call, mac)
    needed = {
        "send_message": {"message": "x", "client_request_id": "1"},
        "answer_request": {"request_id": "p1"},
        "rename_chat": {"title": "x"},
    }
    for tool in writers - {"start_chat"}:
        assert "insufficient_scope" in await call(tool, chat_id="one", **needed.get(tool, {})), tool
    assert "messages" in await call("read_chat", chat_id="one")


async def test_the_switch_and_a_removed_agent_stop_calls_at_once(mac: SimpleNamespace) -> None:
    """Off refuses all calls and keeps the sign-in; remove ends it, also during a wait."""
    call = await _agent(mac)
    chat_id = (await _start(call, mac, "hold"))["chat_id"]
    off = await mac.client.put("/local/cli-mcp", json={"enabled": False}, headers=_owner())
    assert off.json()["enabled"] is False
    refused = await _post(mac.client, call.token, "list_projects")
    assert (refused.status_code, refused.json()["error"]) == (403, "mcp.cli_disabled")
    await mac.client.put("/local/cli-mcp", json={"enabled": True}, headers=_owner())
    waiting = asyncio.create_task(call("wait_for_chat", chat_id=chat_id, timeout_seconds=20))
    await asyncio.sleep(0.2)
    clients = (await mac.client.get("/local/cli-mcp/clients", headers=_owner())).json()["clients"]
    assert (clients[0]["server"], clients[0]["permission_mode"]) == ("cli", "supervised")
    assert clients[0]["scopes"] == ["chats:read", "chats:control"]
    path = f"/local/cli-mcp/clients/{clients[0]['id']}"
    assert (await mac.client.delete(path, headers=_owner(OTHER))).status_code == 404
    assert (await mac.client.delete(path, headers=_owner())).status_code == 204
    assert "access_ended" in await waiting
    assert (await _post(mac.client, call.token, "list_projects")).status_code == 401
    assert (await mac.client.delete(path, headers=_owner())).status_code == 404


async def test_the_server_is_off_by_default(mac: SimpleNamespace) -> None:
    """A Mac without a saved choice refuses calls, and its settings say off."""
    (Path(settings.local_state_dir) / cli_mcp_state.STATE_FILE).unlink()
    shape = (await mac.client.get("/local/cli-mcp", headers=_owner())).json()
    assert shape["enabled"] is False
    assert shape["url"] == f"{ORIGIN}/cli-mcp"
    assert shape["optimization_url"] == f"{ORIGIN}/remote-mcp"
    assert shape["public_url"] is None
    assert (await _post(mac.client, "any", "list_projects")).status_code == 403


async def test_settings_need_the_owner_and_the_mac(mac: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """An agent's token opens no settings route, and a hosted server has none."""
    call = await _agent(mac, "full_access")
    for headers in ({}, {"Authorization": f"Bearer {call.token}"}):
        assert (await mac.client.get("/local/cli-mcp", headers=headers)).status_code == 401
        answer = await mac.client.put("/local/cli-mcp/tunnel", json={"enabled": True}, headers=headers)
        assert answer.status_code == 401
    monkeypatch.setattr(settings, "local_mode", False)
    assert (await mac.client.get("/local/cli-mcp", headers=_owner())).status_code == 404


async def test_host_origin_and_token_checks(mac: SimpleNamespace) -> None:
    """A page, another host name, a missing token or a foreign token gets nothing."""
    call = await _agent(mac)
    for origin in ("https://evil.example", ORIGIN, "null"):
        answer = await mac.client.post(
            "/cli-mcp", json={}, headers={"origin": origin, "authorization": f"Bearer {call.token}"}
        )
        assert answer.status_code == 403
    foreign = await mac.client.post(
        "/cli-mcp", json={}, headers={"host": "evil.example", "authorization": f"Bearer {call.token}"}
    )
    assert foreign.status_code == 404
    missing = await _post(mac.client, None, "list_projects")
    assert missing.status_code == 401
    assert f"{ORIGIN}/.well-known/oauth-protected-resource/cli-mcp" in missing.headers["www-authenticate"]
    for token in ("wrong", session_token(USER, SECRET)):
        assert (await _post(mac.client, token, "list_projects")).status_code == 401


async def test_tokens_of_the_optimization_server_do_not_work_here(mac: SimpleNamespace) -> None:
    """The resource of the grant decides, not the scopes or the format."""
    call = await _agent(mac)
    with Session(mac.engine) as session:
        grant = session.scalar(select(McpGrantModel))
        assert grant is not None
        assert timedelta(days=29) < grant.absolute_expires_at - datetime.now(UTC).replace(tzinfo=None)
        assert grant.absolute_expires_at - datetime.now(UTC).replace(tzinfo=None) <= timedelta(days=30)
        grant.resource = f"{ORIGIN}/remote-mcp"
        session.commit()
    assert (await _post(mac.client, call.token, "list_projects")).status_code == 401


async def test_the_tunnel_switch_needs_the_server(mac: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """The public address cannot go on alone, and it goes off with the server."""
    changes: list[bool] = []
    monkeypatch.setattr("core.api.routers.local_cli_mcp.set_tunnel_enabled", changes.append)
    path = "/local/cli-mcp/tunnel"
    await mac.client.put("/local/cli-mcp", json={"enabled": False}, headers=_owner())
    answer = await mac.client.put(path, json={"enabled": True}, headers=_owner())
    assert (answer.status_code, answer.json()["code"]) == (409, "mcp.cli_disabled")
    await mac.client.put("/local/cli-mcp", json={"enabled": True}, headers=_owner())
    answer = await mac.client.put(path, json={"enabled": True}, headers=_owner())
    assert set(answer.json()["tunnel"]) == {"available", "enabled", "state", "message"}
    assert changes == [False, True]


async def test_a_cloud_agent_works_through_the_tunnel(
    mac: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sign-in, approval and a tool call pass the relay and the connector; each stop works at once."""
    hosted = create_engine(f"sqlite:///{tmp_path / 'hosted.db'}")
    Base.metadata.create_all(hosted)
    link = _add_link(hosted, "mac-1")
    monkeypatch.setattr(mcp_relay, "shared_redis_client", lambda: fakeredis.FakeRedis(decode_responses=True))
    monkeypatch.setattr(mcp_relay, "_HEARTBEAT_SECONDS", 0.1)
    monkeypatch.setattr(cli_mcp_tunnel, "_SIGN_IN_CHECK_SECONDS", 0.05)
    monkeypatch.setattr(hosted_link, "link_status", lambda *_args: object())
    monkeypatch.setattr(hosted_link, "access_token", lambda *_args: link)
    monkeypatch.setattr(hosted_link, "refresh_after", lambda *_args, **_kwargs: link)
    store = SimpleNamespace(engine=hosted)
    relay = FastAPI()
    relay.state.job_store = store
    mcp_relay.mount_relay(relay, job_store=store, redis=fakeredis.FakeAsyncRedis(decode_responses=True))
    async with AsyncExitStack() as stack:
        origin = await stack.enter_async_context(_server(relay))
        monkeypatch.setattr(settings, "hosted_api_url", origin)
        connector = cli_mcp_tunnel.TunnelConnector(mac.app, mac.store)
        monkeypatch.setattr(cli_mcp_tunnel, "_connector", connector)
        connector.start()
        stack.push_async_callback(connector.stop)
        on = await mac.client.put("/local/cli-mcp/tunnel", json={"enabled": True}, headers=_owner())
        assert on.json()["tunnel"]["enabled"] is True
        await _until(lambda: connector.state == "connected")
        path = f"/mac/{mcp_relay.mac_id_of('mac-1')}"
        base = f"{origin}{path}"
        shape = (await mac.client.get("/local/cli-mcp", headers=_owner())).json()
        assert shape["public_url"] == f"{base}/cli-mcp"
        agent = await stack.enter_async_context(httpx.AsyncClient(base_url=origin, timeout=20))

        missing = await _post(agent, None, "list_projects", path)
        assert missing.status_code == 401
        metadata = missing.headers["www-authenticate"].split('resource_metadata="')[1].split('"')[0]
        described = (await agent.get(metadata)).json()
        assert described["resource"] == f"{base}/cli-mcp"
        assert described["authorization_servers"] == [base]

        token = (await _sign_in(mac, "auto", agent=agent, path=path, base=base))["access_token"]
        listed = await _post(agent, token, "list_projects", path)
        assert listed.json()["result"]["structuredContent"]["projects"][0]["path"] == mac.project
        started = await _post(
            agent,
            token,
            "start_chat",
            path,
            project=mac.project,
            model=MODEL,
            message="cloud",
            client_request_id="c",
        )
        chat_id = started.json()["result"]["structuredContent"]["chat_id"]
        waited = await _post(agent, token, "wait_for_chat", path, chat_id=chat_id, timeout_seconds=10)
        assert waited.json()["result"]["structuredContent"]["last_answer"]["text"] == "Done: cloud"

        # A token works only at the address that it was made for.
        assert (await _post(mac.client, token, "list_projects")).status_code == 401
        local = (await _sign_in(mac))["access_token"]
        assert (await _post(agent, local, "list_projects", path)).status_code == 401
        # The user's own sign-in opens nothing from outside either.
        for private in ("/oauth/consent", "/local/cli-mcp", "/agent/conversations"):
            assert (await agent.post(f"{path}{private}", json={}, headers=_owner())).status_code == 404
            inner = await _through_tunnel(mac.app, "POST", private, base)
            assert inner == 404

        clients = (await mac.client.get("/local/cli-mcp/clients", headers=_owner())).json()["clients"]
        for client in clients:
            await mac.client.delete(f"/local/cli-mcp/clients/{client['id']}", headers=_owner())
        assert (await _post(agent, token, "list_projects", path)).status_code == 401

        off = await mac.client.put("/local/cli-mcp", json={"enabled": False}, headers=_owner())
        assert off.json()["tunnel"]["enabled"] is False
        assert await _through_tunnel(mac.app, "POST", "/oauth/register", base) == 403
        await _until(lambda: connector.state == "off")
        assert (await _post(agent, token, "list_projects", path)).status_code >= 400


async def _through_tunnel(app: FastAPI, method: str, path: str, base: str) -> int:
    """Call the Mac's app as the connector does, without the relay's own checks.

    Args:
        app: The Mac's app.
        method: The HTTP method.
        path: The path.
        base: The public base.

    Returns:
        The HTTP status.
    """

    async def marked(scope: Any, receive: Any, send: Any) -> None:
        """Add the public mark."""
        await app({**scope, cli_mcp_tunnel.PUBLIC_BASE_KEY: base}, receive, send)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=marked), base_url="http://127.0.0.1") as client:
        return (await client.request(method, path, json={}, headers=_owner())).status_code
