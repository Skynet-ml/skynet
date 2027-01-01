"""Tests for the chat routes with a host CLI pick (SKY-1286).

A ``claude-code/<model>`` or ``codex-cli/<model>`` pick runs the turn on the
user's own CLI in the Mac app. It needs no Skynet balance, and the hosted app refuses it.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import time
from collections.abc import AsyncIterator, Iterator
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ...async_tasks import closing_tasks
from ...constants import TOKEN_SOURCE_BYOK
from ...local import cli_busy
from ...local.chat_providers import acp_registry, kept_clis
from ...local.chat_providers.base import BackgroundEnded, Notice
from ...local.picked_folders import PICKED_FOLDERS_FILE
from ...models import ModelConfig
from ...notifications.catalog import ANSWER_READY
from ...notifications.preferences import configure_notification_preferences
from ...service_gateway.agents.background_calls import as_utc, end_background_call
from ...service_gateway.agents.chat_stop import allow_detached_turns, end_detached_turns
from ...service_gateway.agents.cli_turn import CLI_SESSION_FILE, AttachedFile, CliTurnSettings, background_end_data
from ...storage.models import AgentConversationModel, AgentMessageModel, Base, ChatMediaModel
from ..auth import AuthenticatedUser, _verify_hs256, get_authenticated_user
from ..errors import DomainError
from ..routers import generalist_agent as agent_mod
from ..routers import local_runtime, turn_events
from ..routers.agent_history import ACTIVITY_QUESTION, create_agent_history_router
from ..routers.turn_events import create_turn_events_router

_USER = "alice@example.com"
_PICK = "claude-code/claude-haiku-5-5"
_CODEX_PICK = "codex-cli/gpt-6.3-astra"


class _Store:
    """Job-store double exposing only the engine."""

    def __init__(self, engine: Engine) -> None:
        """Store the engine.

        Args:
            engine: The SQLite engine.
        """
        self.engine = engine


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Serve the chat router with a balance gate that always refuses.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Replaces the balance gate.

    Yields:
        The client.
    """

    def no_credit(job_store: object, username: str) -> None:
        """Refuse like an account with a zero balance.

        Args:
            job_store: Unused.
            username: Unused.

        Raises:
            DomainError: Always.
        """
        raise DomainError("billing.insufficient_funds", status=402)

    monkeypatch.setattr(agent_mod, "enforce_llm_balance", no_credit)
    monkeypatch.setattr(agent_mod, "queue_conversation_embed", lambda *a, **k: None)
    engine = create_engine(f"sqlite:///{tmp_path / 'chat.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    app = FastAPI()
    app.include_router(agent_mod.create_generalist_agent_router(job_store=_Store(engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username=_USER, role="user", groups=())
    yield TestClient(app)
    engine.dispose()


def _turn(client: TestClient, pick: str = _PICK) -> Any:
    """Send one chat turn with a host CLI pick.

    Args:
        client: The test client.
        pick: The composer's model pick.

    Returns:
        The response.
    """
    body = {"user_message": "hi", "chat_history": [], "wizard_state": {}, "trust_mode": "ask", "model": pick}
    return client.post("/optimizations/generalist-agent", json=body)


@pytest.mark.parametrize(
    "pick", [_PICK, _CODEX_PICK, "opencode/anthropic/claude-x", "pi/gpt-x", "gemini-cli/gemini-x", "acp/any"]
)
def test_the_hosted_app_refuses_a_host_cli_pick(client: TestClient, monkeypatch: pytest.MonkeyPatch, pick: str) -> None:
    """Outside the Mac app every host CLI pick is an unknown model, and no CLI turn starts.

    Args:
        client: The test client.
        monkeypatch: Turns the Mac app mode off.
        pick: The host CLI pick.
    """
    monkeypatch.setattr(agent_mod.settings, "local_mode", False)
    monkeypatch.setattr(agent_mod, "enforce_llm_balance", lambda job_store, username, **_: None)
    started: list[dict[str, Any]] = []
    monkeypatch.setattr(agent_mod, "run_generalist_agent", lambda **kwargs: started.append(kwargs))
    response = _turn(client, pick)
    assert response.status_code == 422
    assert "unknown_model" in response.text
    assert started == []


def test_the_hosted_app_lists_no_acp_registry_agents(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no Mac state folder, the ACP registry adds no provider and reads no index.

    Args:
        monkeypatch: Clears the Mac state folder.
    """
    monkeypatch.setattr(acp_registry.settings, "local_state_dir", None)
    acp_registry.default_catalog.cache_clear()
    try:
        assert acp_registry.default_catalog() is None
        assert acp_registry.providers() == []
    finally:
        acp_registry.default_catalog.cache_clear()


@pytest.mark.parametrize("pick", [_PICK, _CODEX_PICK])
def test_a_mac_app_turn_needs_no_balance_and_meters_nothing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, pick: str
) -> None:
    """With a zero balance the turn still runs on the CLI pick, and nothing is metered.

    Args:
        client: The test client.
        monkeypatch: Turns the Mac app mode on and records the turn.
        pick: The host CLI pick.
    """
    monkeypatch.setattr(agent_mod.settings, "local_mode", True)
    seen: list[dict[str, Any]] = []
    metered: list[Any] = []

    async def fake_turn(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Record the turn's arguments and answer.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        seen.append(kwargs)
        yield {"event": "done", "data": {"assistant_message": "ok", "model": pick}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", fake_turn)
    monkeypatch.setattr(agent_mod, "meter_llm_run", lambda engine, username, lms, **kwargs: metered.append(lms))
    response = _turn(client, pick)
    assert response.status_code == 200
    assert "insufficient_funds" not in response.text
    assert [call["model_config"].name for call in seen] == [pick]
    # The legacy ``ask`` an old client sends reads as the Supervised chat mode.
    assert [call["trust_mode"] for call in seen] == ["supervised"]
    assert all(lm is None for lms in metered for lm in lms)


def test_compact_refuses_a_claude_code_pick(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """``/compact`` would be a Skynet model call, so a Claude Code chat cannot use it.

    Args:
        client: The test client.
        monkeypatch: Turns the Mac app mode on.
    """
    monkeypatch.setattr(agent_mod.settings, "local_mode", True)
    response = client.post(
        "/optimizations/generalist-agent/compact",
        json={"chat_history": [{"role": "user", "content": "a"}], "model": _PICK},
    )
    assert response.status_code == 422


def test_the_host_cli_models_route_lists_the_signed_in_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Mac app route returns the host CLI rows, and the hosted app has no such route.

    Args:
        tmp_path: Holds the project folders.
        monkeypatch: Sets the mode and the CLI rows.
    """
    rows = [{"value": _PICK, "label": "Haiku"}, {"value": _CODEX_PICK, "label": "GPT-6.3 Astra"}]

    signed_out = [{"provider": "codex-cli", "provider_label": "Codex"}]
    asked: list[tuple[str | None, str | None, str | None, bool]] = []
    others: list[dict[str, str | None]] = []
    projects: list[Path | None] = []

    async def listing(
        codex_account: str | None = None,
        claude_account: str | None = None,
        provider_id: str | None = None,
        *,
        user_asked: bool = False,
        accounts: dict[str, str | None],
        project: Path | None = None,
    ) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
        """Note the accounts and return the fixed listing.

        Args:
            codex_account: The chat's Codex account.
            claude_account: The chat's Claude Code account.
            provider_id: The only provider to list.
            user_asked: Whether a user action needs the provider.
            accounts: The accounts of the other CLIs.
            project: The chat's project folder.

        Returns:
            The rows and the signed-out CLIs.
        """
        others.append(accounts)
        projects.append(project)
        asked.append((codex_account, claude_account, provider_id, user_asked))
        return rows, signed_out

    monkeypatch.setattr(local_runtime.registry, "host_cli_listing", listing)
    app = FastAPI()
    app.include_router(local_runtime.create_local_runtime_router())
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username=_USER, role="user", groups=())
    monkeypatch.setattr(local_runtime.settings, "local_mode", True)
    assert TestClient(app).get("/local/host-cli/models").json() == {
        "models": rows,
        "signed_out": signed_out,
        "failed": False,
    }
    TestClient(app).get("/local/host-cli/models?codex_account=work&claude_account=home")
    TestClient(app).get("/local/host-cli/models?provider=antigravity")
    TestClient(app).get("/local/host-cli/models?pi_account=a&opencode_account=b&fx_account=c&droid_account=d")
    assert others[-1] == {"pi": "a", "opencode": "b", "fx": "c", "antigravity": None, "acp:factory-droid": "d"}
    assert asked.pop() == (None, None, None, False)
    assert asked == [(None, None, None, False), ("work", "home", None, False), (None, None, "antigravity", True)]
    monkeypatch.setattr(local_runtime.settings, "local_state_dir", str(tmp_path))
    picked = tmp_path.resolve() / "picked"
    picked.mkdir()
    (tmp_path / PICKED_FOLDERS_FILE).write_text(json.dumps([str(picked)]))
    projects.clear()
    assert TestClient(app).get("/local/host-cli/models", params={"folder": str(picked)}).status_code == 200
    assert projects == [picked]
    # The config of a folder can name code that the CLI runs, so only a picked folder gets there.
    refused = TestClient(app).get("/local/host-cli/models", params={"folder": str(tmp_path)})
    assert (refused.status_code, projects) == (403, [picked])
    monkeypatch.setattr(local_runtime.settings, "local_mode", False)
    assert TestClient(app).get("/local/host-cli/models").status_code == 404


@pytest.mark.parametrize(
    ("sent", "mode"),
    [
        ("supervised", "supervised"),
        ("auto_accept_edits", "auto_accept_edits"),
        ("auto", "auto"),
        ("full_access", "full_access"),
        ("ask", "supervised"),
        ("auto_safe", "auto"),
        ("yolo", "full_access"),
    ],
)
def test_every_chat_request_takes_the_four_chat_modes(sent: str, mode: str) -> None:
    """The hosted and the Mac app chat share one request: four modes, legacy names mapped.

    Args:
        sent: The client's trust mode.
        mode: The chat mode the turn runs with.
    """
    request = agent_mod.GeneralistAgentRequest.model_validate(
        {"user_message": "hi", "chat_history": [], "wizard_state": {}, "trust_mode": sent}
    )
    assert request.trust_mode == mode
    assert agent_mod.GeneralistAgentRequest(user_message="hi", chat_history=[], wizard_state={}).trust_mode == (
        "supervised"
    )


def test_a_mac_app_turn_passes_the_composer_options_to_the_cli(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Plan mode, effort and fast mode reach the CLI turn's settings.

    Args:
        client: The test client.
        monkeypatch: Turns the Mac app mode on and records the turn.
    """
    monkeypatch.setattr(agent_mod.settings, "local_mode", True)
    seen: list[dict[str, Any]] = []

    async def fake_turn(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Record the turn's arguments and answer.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        seen.append(kwargs)
        yield {"event": "done", "data": {"assistant_message": "ok", "model": _PICK}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", fake_turn)
    body = {
        "user_message": "hi",
        "chat_history": [],
        "wizard_state": {},
        "model": _PICK,
        "interaction_mode": "plan",
        "reasoning_effort": "high",
        "fast_mode": True,
        "code_mode": True,
        "prompt_suggestions": True,
    }
    assert client.post("/optimizations/generalist-agent", json=body).status_code == 200
    settings = seen[0]["cli_settings"]
    # A new chat also asks the CLI to name it from the first message.
    assert settings.title_message == "hi"
    assert callable(settings.on_title)
    assert callable(settings.on_wake)
    assert dataclasses.replace(
        settings, title_message="", on_title=None, on_wake=None, on_background_end=None
    ) == CliTurnSettings(
        effort="high", fast_mode=True, interaction_mode="plan", code_mode=True, prompt_suggestions=True
    )


def test_an_edit_rewinds_the_cli_to_the_session_index_of_the_last_kept_turn(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The route reads the kept turn's stored CLI index, so the edit alone rewinds the CLI.

    T3 counts provider turns. A turn that ran three CLI turns (a plan, its follow-ups)
    still rewinds to its own index, not one turn per shown user message.

    Args:
        client: The test client.
        monkeypatch: Turns the Mac app mode on and records the turn.
    """
    monkeypatch.setattr(agent_mod.settings, "local_mode", True)
    seen: list[dict[str, Any]] = []
    turns = iter([3, 5])

    async def fake_turn(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Record the turn's arguments, report the session index and answer.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        seen.append(kwargs)
        yield {"event": "cli_session", "data": {"session": "k", "turns": next(turns, 6)}}
        yield {"event": "done", "data": {"assistant_message": "ok", "model": _PICK}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", fake_turn)
    body = {"chat_history": [], "wizard_state": {}, "model": _PICK}
    first = client.post("/optimizations/generalist-agent", json={**body, "user_message": "one"})
    cid = json.loads(first.text.split("data: ", 1)[1].split("\n", 1)[0])["conversation_id"]
    client.post("/optimizations/generalist-agent", json={**body, "user_message": "two", "conversation_id": cid})
    edit = {**body, "user_message": "two, edited", "conversation_id": cid, "edit_user_text": "two"}
    assert client.post("/optimizations/generalist-agent", json=edit).status_code == 200
    assert [call["cli_settings"].keep for call in seen] == [None, None, ("k", 3)]
    assert seen[-1]["cli_settings"].rewind


def test_a_cli_that_cannot_roll_back_refuses_an_edit_before_it_stores_anything(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Muse edit is refused with 422 before the route deletes turns, as T3's ``ensureRollback`` does.

    T3's Muse declares ``canRollbackThread: false``. A plain Muse turn still runs. With no
    Muse session (a failed turn deletes it), a retry replays the kept turns and needs no rollback.

    Args:
        client: The test client.
        tmp_path: Holds the chat folders.
        monkeypatch: Turns the Mac app mode on and records the turn.
    """
    monkeypatch.setattr(agent_mod.settings, "local_mode", True)
    monkeypatch.setattr(agent_mod.settings, "local_state_dir", str(tmp_path))
    seen: list[dict[str, Any]] = []

    async def fake_turn(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Record the turn's arguments and answer.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        seen.append(kwargs)
        yield {"event": "done", "data": {"assistant_message": "ok", "model": "muse/m"}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", fake_turn)
    body = {"user_message": "hi", "chat_history": [], "wizard_state": {}, "model": "muse/m"}
    first = client.post("/optimizations/generalist-agent", json=body)
    cid = json.loads(first.text.split("data: ", 1)[1].split("\n", 1)[0])["conversation_id"]
    body["conversation_id"] = cid
    session_file = agent_mod.local_workspace(cid) / CLI_SESSION_FILE
    session_file.parent.mkdir(parents=True, exist_ok=True)
    session = {"provider": "muse", "cwd": "/repo", "resume_id": "m-1", "session": "k", "turns": 1}
    session_file.write_text(json.dumps(session), encoding="utf-8")
    edit = client.post("/optimizations/generalist-agent", json={**body, "edit_user_text": "hi"})
    assert edit.status_code == 422
    # The detail is readable text, not the bare key.
    assert "does not support reverting" in edit.text
    retry = client.post("/optimizations/generalist-agent", json={**body, "regenerate": True})
    assert retry.status_code == 422
    assert len(seen) == 1
    session_file.unlink()
    assert client.post("/optimizations/generalist-agent", json={**body, "regenerate": True}).status_code == 200
    assert len(seen) == 2


def test_the_cli_settings_carry_the_attached_files(tmp_path: Path) -> None:
    """Every attached file reaches the CLI turn with its bytes, name and type.

    Args:
        tmp_path: Holds the database.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'media.db'}")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as session:
        row = ChatMediaModel(
            id="m1",
            username=_USER,
            filename="a.pdf",
            kind="document",
            mime_type="application/pdf",
            byte_size=3,
            data=b"pdf",
        )
        session.add(row)
        session.commit()
    request = agent_mod.GeneralistAgentRequest(user_message="hi", chat_history=[], wizard_state={}, media_ids=["m1"])
    settings = agent_mod._cli_settings(engine, request, [row])
    assert settings.files == (AttachedFile("a.pdf", "application/pdf", b"pdf"),)
    assert (settings.interaction_mode, settings.rewind) == ("default", False)
    engine.dispose()


class _Inputs:
    """A question registry double that answers with a fixed outcome."""

    def __init__(self, outcome: str) -> None:
        """Store the outcome.

        Args:
            outcome: What ``resolve`` returns.
        """
        self.outcome = outcome
        self.calls: list[tuple[str, str, Any]] = []

    def resolve(self, call_id: str, owner: str, answers: dict[str, list[str]]) -> str:
        """Record the answer.

        Args:
            call_id: The question's id.
            owner: The caller.
            answers: The answers.

        Returns:
            The fixed outcome.
        """
        self.calls.append((call_id, owner, answers))
        return self.outcome


@pytest.mark.parametrize(("outcome", "status"), [("resolved", 200), ("unknown", 404), ("forbidden", 403)])
def test_the_input_route_answers_a_waiting_cli_question(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, outcome: str, status: int
) -> None:
    """The caller's answers go to the registry; an unknown id is 404 and another user's question 403.

    Args:
        client: The test client.
        monkeypatch: Replaces the question registry and turns local mode on.
        outcome: The registry's answer.
        status: The expected HTTP status.
    """
    inputs = _Inputs(outcome)
    monkeypatch.setattr(agent_mod, "get_user_input_registry", lambda: inputs)
    monkeypatch.setattr(agent_mod.settings, "local_mode", True)
    response = client.post(
        "/optimizations/generalist-agent/input", json={"call_id": "abc123", "answers": {"q1": ["Postgres"]}}
    )
    assert response.status_code == status
    assert inputs.calls == [("abc123", _USER, {"q1": ["Postgres"]})]
    if status == 200:
        assert response.json() == {"resolved": True}


def test_an_edit_that_drops_a_steer_starts_a_new_cli_session(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OpenCode and Pi cut by user messages and a steer is one more, so the edit replays the kept history.

    Args:
        client: The test client.
        tmp_path: The folder of the client's database.
        monkeypatch: Turns the Mac app mode on and records the turn.
    """
    monkeypatch.setattr(agent_mod.settings, "local_mode", True)
    seen: list[dict[str, Any]] = []
    turns = iter([1, 2])

    async def fake_turn(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Record the turn's arguments, report the session index and answer.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        seen.append(kwargs)
        yield {"event": "cli_session", "data": {"session": "k", "turns": next(turns, 3)}}
        yield {"event": "done", "data": {"assistant_message": "ok", "model": _PICK}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", fake_turn)
    body = {"chat_history": [], "wizard_state": {}, "model": _PICK}
    first = client.post("/optimizations/generalist-agent", json={**body, "user_message": "one"})
    cid = json.loads(first.text.split("data: ", 1)[1].split("\n", 1)[0])["conversation_id"]
    client.post("/optimizations/generalist-agent", json={**body, "user_message": "two", "conversation_id": cid})
    engine = create_engine(f"sqlite:///{tmp_path / 'chat.db'}")
    agent_mod._persist_user_turn(_Store(engine), cid, "also check the tests", steer=True)
    engine.dispose()
    edit = {**body, "user_message": "two, edited", "conversation_id": cid, "edit_user_text": "two"}
    assert client.post("/optimizations/generalist-agent", json=edit).status_code == 200
    assert seen[-1]["cli_settings"].keep is None


def test_the_input_route_gives_the_files_of_an_answer(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The files of an answer pass the owner check and the limit of a message, as the files of a message do.

    Args:
        client: The test client.
        monkeypatch: Replaces the question registry and the media store.
    """
    inputs = _Inputs("resolved")
    owners: list[str] = []

    def owned(_engine: Any, username: str, media_ids: list[str]) -> list[SimpleNamespace]:
        """Load the user's one file.

        Args:
            _engine: Unused.
            username: The caller.
            media_ids: The asked ids.

        Returns:
            The rows.

        Raises:
            HTTPException: Another id is asked.
        """
        owners.append(username)
        if set(media_ids) != {"m1"}:
            raise HTTPException(status_code=404, detail="Attachment not found.")
        return [SimpleNamespace(id="m1", filename="a.png", mime_type="image/png")]

    monkeypatch.setattr(agent_mod, "get_user_input_registry", lambda: inputs)
    monkeypatch.setattr(agent_mod, "load_owned_media", owned)
    monkeypatch.setattr(agent_mod, "load_media_data", lambda _engine, _ids: {"m1": b"png"})
    monkeypatch.setattr(agent_mod.settings, "local_mode", True)
    url, body = "/optimizations/generalist-agent/input", {"call_id": "abc123", "answers": {"q1": ["Postgres"]}}
    assert client.post(url, json={**body, "attachments": {"q1": ["other"]}}).status_code == 422
    many = ["m1"] * (agent_mod.MAX_MEDIA_PER_MESSAGE // 2 + 1)
    assert client.post(url, json={**body, "attachments": {"q1": many, "q2": many}}).status_code == 422
    assert inputs.calls == []
    assert client.post(url, json={**body, "attachments": {"q1": ["m1"]}}).status_code == 200
    answers = inputs.calls[0][2]
    assert answers == {"q1": ["Postgres"]}
    assert answers.files == {"q1": (agent_mod.AttachedFile("a.png", "image/png", b"png"),)}
    assert set(owners) == {_USER}


def test_the_input_route_takes_a_long_question_as_its_id(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude Code keys each answer by the whole question text, which can be long.

    Args:
        client: The test client.
        monkeypatch: Replaces the question registry and turns local mode on.
    """
    inputs = _Inputs("resolved")
    monkeypatch.setattr(agent_mod, "get_user_input_registry", lambda: inputs)
    monkeypatch.setattr(agent_mod.settings, "local_mode", True)
    question = "Which database should the service use? " * 8
    response = client.post(
        "/optimizations/generalist-agent/input", json={"call_id": "abc123", "answers": {question: ["Postgres"]}}
    )
    assert response.status_code == 200
    assert inputs.calls == [("abc123", _USER, {question: ["Postgres"]})]


def test_a_turn_on_another_model_drops_the_chats_cli_session(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A resumed CLI session holds only its own turns, so the next CLI turn replays the chat.

    Args:
        client: The test client.
        tmp_path: Holds the chat folders.
        monkeypatch: Turns the Mac app mode on and records the turns.
    """
    monkeypatch.setattr(agent_mod.settings, "local_mode", True)
    monkeypatch.setattr(agent_mod.settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(agent_mod, "enforce_llm_balance", lambda job_store, username, **_: None)
    monkeypatch.setattr(agent_mod, "engine_agent_model", lambda job_store, username, model: "openai/gpt-x")
    monkeypatch.setattr(
        agent_mod,
        "route_local_byok_model",
        lambda picked, **kwargs: ModelConfig(name=picked, token_source=TOKEN_SOURCE_BYOK),
    )
    seen: list[dict[str, Any]] = []

    async def fake_turn(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Record the turn's arguments and answer.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        seen.append(kwargs)
        yield {"event": "done", "data": {"assistant_message": "ok"}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", fake_turn)
    body = {"user_message": "hi", "chat_history": [], "wizard_state": {}, "model": _PICK}
    first = client.post("/optimizations/generalist-agent", json=body)
    cid = json.loads(first.text.split("data: ", 1)[1].split("\n", 1)[0])["conversation_id"]
    session_file = agent_mod.local_workspace(cid) / CLI_SESSION_FILE
    session_file.parent.mkdir(parents=True, exist_ok=True)
    session_file.write_text(json.dumps({"provider": "claude", "cwd": "/repo", "resume_id": "s-1"}), encoding="utf-8")
    hosted = {key: value for key, value in body.items() if key != "model"}
    assert client.post("/optimizations/generalist-agent", json={**hosted, "conversation_id": cid}).status_code == 200
    assert len(seen) == 2
    assert not session_file.exists()


def test_a_muse_retry_that_drops_no_session_turn_runs(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Muse retry of a send that was never stored keeps every session turn, so it runs; a regenerate is refused.

    Args:
        client: The test client.
        tmp_path: Holds the chat folders.
        monkeypatch: Turns the Mac app mode on and records the turn.
    """
    monkeypatch.setattr(agent_mod.settings, "local_mode", True)
    monkeypatch.setattr(agent_mod.settings, "local_state_dir", str(tmp_path))
    seen: list[dict[str, Any]] = []

    async def fake_turn(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Record the turn, store its session index and answer.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        seen.append(kwargs)
        yield {"event": "cli_session", "data": {"session": "k", "turns": len(seen)}}
        yield {"event": "done", "data": {"assistant_message": "ok", "model": "muse/m"}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", fake_turn)
    body = {"user_message": "first", "chat_history": [], "wizard_state": {}, "model": "muse/m"}
    first = client.post("/optimizations/generalist-agent", json=body)
    cid = json.loads(first.text.split("data: ", 1)[1].split("\n", 1)[0])["conversation_id"]
    session_file = agent_mod.local_workspace(cid) / CLI_SESSION_FILE
    session_file.parent.mkdir(parents=True, exist_ok=True)
    session_file.write_text(
        json.dumps({"provider": "muse", "cwd": "/repo", "resume_id": "m-1", "session": "k", "turns": 1}),
        encoding="utf-8",
    )
    retry = client.post(
        "/optimizations/generalist-agent",
        json={**body, "conversation_id": cid, "user_message": "second", "regenerate": True},
    )
    assert retry.status_code == 200, retry.text
    assert len(seen) == 2
    # The session now holds the retried turn, so a regenerate would drop it.
    session_file.write_text(
        json.dumps({"provider": "muse", "cwd": "/repo", "resume_id": "m-1", "session": "k", "turns": 2}),
        encoding="utf-8",
    )
    regenerate = client.post(
        "/optimizations/generalist-agent",
        json={**body, "conversation_id": cid, "user_message": "second", "regenerate": True},
    )
    assert regenerate.status_code == 422
    assert len(seen) == 2


def test_a_cli_rewind_stores_its_turn_under_the_chat_lock(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A CLI rewind checks and stores its turn under the chat's lock, after a stopping turn wrote its session.

    Args:
        client: The test client.
        tmp_path: Holds the chat folders.
        monkeypatch: Turns the Mac app mode on and records the lock.
    """
    monkeypatch.setattr(agent_mod.settings, "local_mode", True)
    monkeypatch.setattr(agent_mod.settings, "local_state_dir", str(tmp_path))
    locked: list[Path | None] = []
    lock = agent_mod.chat_lock

    class _Lock:
        """Record which chat's lock the route holds."""

        def __init__(self, state_file: Path | None) -> None:
            """Keep the chat's session file.

            Args:
                state_file: The chat's session file.
            """
            self.state_file = state_file

        async def __aenter__(self) -> None:
            """Record the lock."""
            locked.append(self.state_file)

        async def __aexit__(self, *_args: object) -> None:
            """Release nothing.

            Args:
                *_args: Unused.
            """

    async def fake_turn(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Answer the turn.

        Args:
            **_kwargs: Unused.

        Yields:
            The turn's events.
        """
        yield {"event": "done", "data": {"assistant_message": "ok", "model": "muse/m"}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", fake_turn)
    monkeypatch.setattr(
        agent_mod, "chat_lock", lambda path: _Lock(path) if path.name == CLI_SESSION_FILE else lock(path)
    )
    body = {"user_message": "first", "chat_history": [], "wizard_state": {}, "model": "muse/m"}
    first = client.post("/optimizations/generalist-agent", json=body)
    cid = json.loads(first.text.split("data: ", 1)[1].split("\n", 1)[0])["conversation_id"]
    assert locked == []
    retry = client.post("/optimizations/generalist-agent", json={**body, "conversation_id": cid, "regenerate": True})
    assert retry.status_code == 200, retry.text
    assert locked == [agent_mod.local_workspace(cid) / CLI_SESSION_FILE]


class _WakingChat:
    """A stored Mac app chat whose kept CLI can begin a turn by itself, with a fake agent."""

    def __init__(self, app: Any, conversation_id: str, engine: Engine) -> None:
        """Start with no waiting CLI turn.

        Args:
            app: The app that serves the chat routes.
            conversation_id: The stored chat.
            engine: The chat's database.
        """
        self.app = app
        self.conversation_id = conversation_id
        self.engine = engine
        self.woke = False
        self.wake_reply = "the agents are done"
        self.gate = asyncio.Event()
        self.started = asyncio.Event()
        self.ran: list[str] = []
        self.wake: Any = None
        self.lost: Any = None
        self.auth_headers: list[str | None] = []
        self.tags: list[Any] = []
        self.break_first = False

    async def turn(self, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Answer a turn, after the gate opens for the wake turn and for a message that says "slow".

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        cli = kwargs["cli_settings"]
        self.wake, self.lost = cli.on_wake, cli.on_background_end
        self.auth_headers.append(kwargs["auth_header"])
        self.tags.append(kwargs["model_tags"])
        self.ran.append("wake" if cli.wake else kwargs["user_message"])
        self.started.set()
        if cli.wake or kwargs["user_message"] == "slow":
            await self.gate.wait()
        if cli.wake:
            self.woke = False
        if kwargs["user_message"] == "first with agents":
            # The parked CLI begins its turn before this first turn stores the session file.
            self.begin()
            await asyncio.sleep(0.05)
            if self.break_first:
                raise RuntimeError("the turn broke")
            self.store_session()
        if kwargs["user_message"] == "early end":
            yield {"event": "tool_start", "data": {"id": "c1", "tool": "bash", "arguments": {}}}
            yield {"event": "tool_end", "data": {"id": "c1", "tool": "bash", "status": "ok", "background": True}}
            # The kept CLI reports the end before the server stores this reply.
            self.lost([BackgroundEnded("c1", "completed", exit_code=0)])
            await asyncio.sleep(0.2)
        reply = self.wake_reply if cli.wake else f"re: {kwargs['user_message']}"
        yield {"event": "done", "data": {"assistant_message": reply, "model": _PICK}}

    def begin(self) -> None:
        """Let the kept CLI begin a turn by itself."""
        self.woke = True
        self.wake()

    def store_session(self) -> None:
        """Write the session file of the newest chat, as a CLI turn does when it ends."""
        with Session(self.engine) as session:
            newest = session.query(AgentMessageModel).order_by(AgentMessageModel.id.desc()).first()
            assert newest is not None
            self.conversation_id = str(newest.conversation_id)
        session_file = agent_mod.local_workspace(self.conversation_id) / CLI_SESSION_FILE
        session_file.parent.mkdir(parents=True, exist_ok=True)
        session_file.write_text(
            json.dumps({"provider": "claude-code", "cwd": "/r", "resume_id": "s-1"}), encoding="utf-8"
        )

    async def send(self, text: str, **extra: Any) -> str:
        """Send one user message.

        Args:
            text: The message.
            **extra: More request fields.

        Returns:
            The response's event stream.
        """
        body = {"user_message": text, "chat_history": [], "wizard_state": {}, "model": _PICK, **extra}
        async with AsyncClient(transport=ASGITransport(app=self.app), base_url="http://test") as http:
            response = await http.post(
                "/optimizations/generalist-agent", json={"conversation_id": self.conversation_id, **body}
            )
        assert response.status_code == 200, response.text
        return response.text

    async def send_until(self, text: str, conversation_id: str | None, left: asyncio.Event, **extra: Any) -> None:
        """Send one user message on a connection that the client closes.

        Args:
            text: The message.
            conversation_id: The chat, or None for a new one.
            left: The client leaves when it is set.
            **extra: More request fields.
        """
        body = {"user_message": text, "chat_history": [], "wizard_state": {}, "model": _PICK, **extra}
        payload = json.dumps({**body, "conversation_id": conversation_id}).encode()
        parts = [{"type": "http.request", "body": payload, "more_body": False}]

        async def receive() -> dict[str, Any]:
            """Give the request, then the disconnect.

            Returns:
                The next ASGI message.
            """
            if parts:
                return parts.pop()
            await left.wait()
            return {"type": "http.disconnect"}

        async def send(_message: Any) -> None:
            """Drop what the server sends to the closed connection.

            Args:
                _message: Unused.
            """

        path = "/optimizations/generalist-agent"
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "root_path": "",
            "query_string": b"",
            "headers": [(b"content-type", b"application/json"), (b"host", b"test")],
            "client": ("test", 1),
            "server": ("test", 80),
        }
        await self.app(scope, receive, send)

    async def settle(self) -> None:
        """Wait for the wake turns and the saves of ends that the server started."""
        while tasks := agent_mod._WAKE_TASKS | agent_mod._END_SAVES:
            await asyncio.gather(*tasks)

    def rows(self) -> list[str]:
        """Read the stored messages.

        Returns:
            Their text, oldest first; the hidden row reads "<wake>".
        """
        with Session(self.engine) as session:
            stored = session.query(AgentMessageModel).order_by(AgentMessageModel.id).all()
            return ["<wake>" if row.content == agent_mod._WAKE_MARK else row.content for row in stored]


@pytest.fixture
def waking_chat(client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _WakingChat:
    """Store a chat with one finished turn, whose kept CLI can begin a turn.

    Args:
        client: The test client.
        tmp_path: Holds the chat folders.
        monkeypatch: Turns the Mac app mode on and fakes the CLI.

    Returns:
        The chat.
    """
    monkeypatch.setattr(agent_mod.settings, "local_mode", True)
    monkeypatch.setattr(agent_mod.settings, "local_state_dir", str(tmp_path))
    engine = create_engine(f"sqlite:///{tmp_path / 'chat.db'}", connect_args={"check_same_thread": False})
    chat = _WakingChat(client.app, "", engine)
    monkeypatch.setattr(agent_mod, "run_generalist_agent", chat.turn)
    monkeypatch.setattr(agent_mod, "woken", lambda session_id: session_id == "s-1" and chat.woke)
    first = _turn(client)
    chat.conversation_id = json.loads(first.text.split("data: ", 1)[1].split("\n", 1)[0])["conversation_id"]
    session_file = agent_mod.local_workspace(chat.conversation_id) / CLI_SESSION_FILE
    session_file.parent.mkdir(parents=True, exist_ok=True)
    session_file.write_text(json.dumps({"provider": "claude-code", "cwd": "/r", "resume_id": "s-1"}), encoding="utf-8")
    return chat


async def test_a_wake_turn_carries_no_tag_of_the_message_before_it(waking_chat: _WakingChat) -> None:
    """The user typed nothing for that turn, so nothing in it asks for the tagged model again.

    Args:
        waking_chat: The chat.
    """
    chat = waking_chat
    tag = {"value": "codex-cli/gpt", "label": "GPT"}
    await chat.send("one", model_tags=[tag])
    chat.gate.set()
    chat.begin()
    await chat.settle()
    assert chat.ran[-2:] == ["one", "wake"]
    assert chat.tags[-2:] == [[tag], []]
    with Session(chat.engine) as session:
        [row] = session.query(AgentMessageModel).filter_by(content=agent_mod._WAKE_MARK).all()
        assert "model_tags" not in (row.router_metadata or {})


async def test_an_end_before_the_reply_is_stored_still_reaches_the_row(waking_chat: _WakingChat) -> None:
    """Work can end while its turn's reply is on the way to the database, and the row still gets that end.

    Args:
        waking_chat: The chat.
    """
    await waking_chat.send("early end")
    await waking_chat.settle()
    with Session(waking_chat.engine) as session:
        last = session.query(AgentMessageModel).order_by(AgentMessageModel.id.desc()).first()
        assert last is not None
        [call] = last.tool_calls or []
    assert call["payload"]["backgroundEnd"] == "completed"
    assert call["payload"]["backgroundExitCode"] == 0


async def test_a_message_sent_during_a_wake_turn_is_stored_and_runs_after_it(waking_chat: _WakingChat) -> None:
    """The wake turn's rows come first, and the message's stream says that the client misses that reply.

    Args:
        waking_chat: The chat.
    """
    chat = waking_chat
    await chat.send("one")
    chat.started.clear()
    chat.begin()
    await chat.started.wait()
    sent = asyncio.create_task(chat.send("two"))
    await asyncio.sleep(0.1)
    assert chat.ran == ["hi", "one", "wake"]
    assert not sent.done()
    chat.gate.set()
    stream = await sent
    assert '"after_wake": true' in stream
    assert chat.ran == ["hi", "one", "wake", "two"]
    assert chat.rows() == ["hi", "re: hi", "one", "re: one", "<wake>", "the agents are done", "two", "re: two"]
    assert "after_wake" not in await chat.send("three")


@pytest.mark.parametrize("read", [True, False])
async def test_a_kept_cli_that_ends_with_background_work_marks_its_chat_changed(
    waking_chat: _WakingChat, read: bool
) -> None:
    """The chat's change time moves, so an open tab reads it again; a read chat stays read, an unread one unread.

    Args:
        waking_chat: The fake CLI.
        read: Whether the user read the chat.
    """
    chat = waking_chat
    old = datetime(2026, 1, 1)
    await chat.send("one")
    with Session(chat.engine) as session:
        row = session.get(AgentConversationModel, chat.conversation_id)
        assert row is not None
        reply = (
            session.query(AgentMessageModel).filter_by(role="assistant").order_by(AgentMessageModel.id.desc()).first()
        )
        assert reply is not None
        reply.tool_calls = [{"id": "agent-1", "tool": "Agent", "payload": {"background": True}}]  # type: ignore[assignment]
        row.updated_at, row.last_seen_at = old, old if read else None  # type: ignore[assignment]
        session.commit()
    chat.lost([BackgroundEnded(call_id="agent-1", outcome="lost", reason="cli_closed")])
    await chat.settle()
    with Session(chat.engine) as session:
        row = session.get(AgentConversationModel, chat.conversation_id)
        assert row is not None
        assert row.updated_at.replace(tzinfo=None) > old
        assert row.last_seen_at == (row.updated_at if read else None)
        reply = (
            session.query(AgentMessageModel).filter_by(role="assistant").order_by(AgentMessageModel.id.desc()).first()
        )
        assert reply is not None
        assert reply.tool_calls is not None
        assert reply.tool_calls[0]["payload"]["backgroundReason"] == "cli_closed"
        session.delete(row)
        session.commit()
    chat.lost([BackgroundEnded(call_id="nobody", outcome="lost", reason="cli_closed")])
    await chat.settle()


async def test_a_delete_stops_the_turn_that_the_kept_cli_began(
    waking_chat: _WakingChat, caplog: pytest.LogCaptureFixture
) -> None:
    """A wake turn may have no client that could stop it, so the delete does (BG-j-1), without an error (BG-k-1).

    Args:
        waking_chat: The chat.
        caplog: Records the logs.
    """
    chat = waking_chat
    chat.app.include_router(create_agent_history_router(job_store=_Store(chat.engine)))
    await chat.send("one")
    chat.started.clear()
    chat.begin()
    await asyncio.wait_for(chat.started.wait(), 5)
    async with AsyncClient(transport=ASGITransport(app=chat.app), base_url="http://test") as http:
        assert (await http.delete(f"/agent/conversations/{chat.conversation_id}")).status_code == 204
    try:
        await asyncio.wait_for(asyncio.shield(asyncio.gather(*agent_mod._WAKE_TASKS)), 5)
    finally:
        chat.gate.set()
        await chat.settle()
    with Session(chat.engine) as session:
        assert session.get(AgentConversationModel, chat.conversation_id) is None
    assert "the agents are done" not in chat.rows()
    assert [record.getMessage() for record in caplog.records if record.levelname == "ERROR"] == []


async def test_a_client_can_follow_and_stop_the_turn_that_the_kept_cli_began(waking_chat: _WakingChat) -> None:
    """The saved chat names the running turn, its events have a log, and Stop ends it by its id.

    Args:
        waking_chat: The chat.
    """
    chat = waking_chat
    store = _Store(chat.engine)
    chat.app.include_router(create_agent_history_router(job_store=store))
    chat.app.include_router(create_turn_events_router(job_store=store))
    await chat.send("one")
    chat.started.clear()
    chat.begin()
    await asyncio.wait_for(chat.started.wait(), 5)
    async with AsyncClient(transport=ASGITransport(app=chat.app), base_url="http://test") as http:
        turn_id = (await http.get(f"/agent/conversations/{chat.conversation_id}")).json()["turn_id"]
        assert turn_id
        follow = asyncio.create_task(http.get(f"/optimizations/generalist-agent/turns/{turn_id}/events"))
        await asyncio.sleep(0.1)
        assert not follow.done()
        stop = await http.post("/optimizations/generalist-agent/stop", json={"steer_key": f"turn:{turn_id}"})
        assert stop.status_code == 204
        await asyncio.wait_for(chat.settle(), 5)
        events = await asyncio.wait_for(follow, 5)
    assert events.status_code == 200
    assert "event: conversation_meta" in events.text
    assert "event: turn_end" in events.text
    assert "the agents are done" not in chat.rows()
    assert not agent_mod._turn_order_lock(chat.conversation_id).locked()


async def test_the_app_shutdown_ends_a_turn_that_the_kept_cli_began(waking_chat: _WakingChat) -> None:
    """A card with no time limit must not hold the app open.

    Args:
        waking_chat: The chat.
    """
    chat = waking_chat
    await chat.send("one")
    chat.started.clear()
    chat.begin()
    await asyncio.wait_for(chat.started.wait(), 5)
    end_detached_turns()
    try:
        await asyncio.wait_for(chat.settle(), 5)
    finally:
        allow_detached_turns()
    assert "the agents are done" not in chat.rows()


async def test_a_message_expires_the_cards_of_the_turn_that_it_waits_for(
    waking_chat: _WakingChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A card has no time limit, so without this the message would wait for good.

    Args:
        waking_chat: The chat.
        monkeypatch: Ends the fake turn when its cards expire.
    """
    chat = waking_chat
    expired: list[str] = []

    def expire(conversation_id: str) -> None:
        """Record the chat and let its turn go on.

        Args:
            conversation_id: The chat.
        """
        expired.append(conversation_id)
        chat.gate.set()

    monkeypatch.setattr(agent_mod, "expire_wake_cards", expire)
    await chat.send("one")
    assert expired == []
    chat.started.clear()
    chat.begin()
    await asyncio.wait_for(chat.started.wait(), 5)
    await asyncio.wait_for(chat.send("two"), 5)
    assert set(expired) == {chat.conversation_id}
    assert chat.rows()[-4:] == ["<wake>", "the agents are done", "two", "re: two"]


async def test_background_work_that_ends_during_the_first_turn_still_gets_its_reply(waking_chat: _WakingChat) -> None:
    """A new chat has no id and no session file when its first turn starts, and the wake turn waits for both.

    Args:
        waking_chat: The fake CLI.
    """
    chat = waking_chat
    chat.gate.set()
    await chat.send("first with agents", conversation_id=None)
    await chat.settle()
    assert chat.rows()[-4:] == ["first with agents", "re: first with agents", "<wake>", "the agents are done"]
    await asyncio.wait_for(chat.send("two"), 5)
    assert chat.rows()[-2:] == ["two", "re: two"]


async def test_a_first_turn_that_breaks_frees_the_chat(waking_chat: _WakingChat) -> None:
    """The first turn's lock ends with its response, also after an error.

    Args:
        waking_chat: The fake CLI.
    """
    chat = waking_chat
    chat.break_first = True
    chat.gate.set()
    with pytest.raises(RuntimeError):
        await chat.send("first with agents", conversation_id=None)
    chat.woke = False
    await asyncio.wait_for(chat.settle(), 5)
    chat.store_session()
    await asyncio.wait_for(chat.send("two"), 5)
    assert chat.rows()[-2:] == ["two", "re: two"]


async def test_a_first_turn_whose_client_leaves_frees_the_chat(waking_chat: _WakingChat) -> None:
    """Stop closes the first turn's request, and the next message does not wait for it.

    Args:
        waking_chat: The fake CLI.
    """
    chat = waking_chat
    chat.started.clear()
    left = asyncio.Event()
    request = asyncio.create_task(chat.send_until("slow", None, left))
    await asyncio.wait_for(chat.started.wait(), 5)
    chat.store_session()
    assert agent_mod._turn_order_lock(chat.conversation_id).locked()
    left.set()
    await asyncio.sleep(0.05)
    chat.gate.set()
    await asyncio.wait_for(request, 5)
    await asyncio.wait_for(chat.send("two"), 5)
    assert chat.rows()[-2:] == ["two", "re: two"]


async def test_a_message_that_meets_an_unread_cli_turn_lets_the_wake_turn_go_first(waking_chat: _WakingChat) -> None:
    """The CLI began its turn, and the message takes the chat before the wake turn does.

    Args:
        waking_chat: The chat.
    """
    chat = waking_chat
    await chat.send("one")
    chat.gate.set()
    sent = asyncio.create_task(chat.send("two"))
    async with agent_mod._turn_order_lock(chat.conversation_id):
        # The message waits first in the queue, then the CLI's turn starts to wait behind it.
        await asyncio.sleep(0.1)
        chat.begin()
        await asyncio.sleep(0)
    await sent
    assert chat.ran == ["hi", "one", "wake", "two"]
    assert chat.rows()[-4:] == ["<wake>", "the agents are done", "two", "re: two"]


async def test_a_wake_turn_waits_for_the_running_message(waking_chat: _WakingChat) -> None:
    """A wake turn that starts during a user turn stores its rows after that turn's reply.

    Args:
        waking_chat: The chat.
    """
    chat = waking_chat
    await chat.send("one")
    chat.started.clear()
    sent = asyncio.create_task(chat.send("slow"))
    await chat.started.wait()
    chat.begin()
    await asyncio.sleep(0.05)
    assert chat.ran == ["hi", "one", "slow"]
    chat.gate.set()
    await sent
    await chat.settle()
    assert chat.rows()[-4:] == ["slow", "re: slow", "<wake>", "the agents are done"]


async def test_a_wake_turn_waits_for_the_running_update(waking_chat: _WakingChat) -> None:
    """An update refuses turns, and nothing would start the wake turn a second time.

    Args:
        waking_chat: The chat.
    """
    chat = waking_chat
    await chat.send("one")
    chat.gate.set()
    assert cli_busy.begin_update("claude-code")
    try:
        chat.woke = True
        wake = chat.wake()
        await asyncio.sleep(0.05)
        # The wait does not hold the chat, so a message gets its refusal at once.
        assert not agent_mod._turn_order_lock(chat.conversation_id).locked()
        assert chat.ran == ["hi", "one"]
        assert not wake.done()
    finally:
        cli_busy.end_update("claude-code")
    await asyncio.wait_for(wake, 5)
    assert chat.rows()[-2:] == ["<wake>", "the agents are done"]


async def test_a_wake_turn_that_a_message_already_streamed_stores_nothing(waking_chat: _WakingChat) -> None:
    """A message's own turn can stream what the CLI began, so the late wake turn has nothing to add.

    Args:
        waking_chat: The chat.
    """
    chat = waking_chat
    await chat.send("one")
    async with agent_mod._turn_order_lock(chat.conversation_id):
        chat.begin()
        await asyncio.sleep(0)
        chat.woke = False
    await chat.settle()
    assert chat.rows()[-2:] == ["one", "re: one"]


async def test_a_wake_turn_ends_its_stream_with_done(waking_chat: _WakingChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """The turn that the kept CLI began has the same end event as a message's turn.

    Args:
        waking_chat: The chat.
        monkeypatch: Records what the streams send.
    """
    chat = waking_chat
    await chat.send("one")
    sent: list[str] = []
    serialize = agent_mod.sse_from_events

    async def recorded(source: AsyncIterator[dict[str, Any]]) -> AsyncIterator[str]:
        """Record the stream's text.

        Args:
            source: The events.

        Yields:
            The same text.
        """
        async for text in serialize(source):
            sent.append(text)
            yield text

    monkeypatch.setattr(agent_mod, "sse_from_events", recorded)
    chat.gate.set()
    chat.begin()
    await chat.settle()
    assert chat.ran[-1] == "wake"
    ends = [text for text in sent if text.startswith(("event: done\n", "event: error\n"))]
    assert len(ends) == 1
    assert ends[0].startswith("event: done\n")


async def test_a_wake_turn_with_no_reply_leaves_no_row(waking_chat: _WakingChat) -> None:
    """The hidden row goes with the reply that never came.

    Args:
        waking_chat: The chat.
    """
    chat = waking_chat
    await chat.send("one")
    chat.wake_reply = ""
    chat.gate.set()
    chat.begin()
    await chat.settle()
    assert chat.ran[-1] == "wake"
    assert chat.rows()[-2:] == ["one", "re: one"]


@pytest.mark.parametrize("step", ["chat_command_tools", "_auto_review_sender"])
async def test_a_wake_turn_whose_start_fails_leaves_no_row(
    waking_chat: _WakingChat, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """The hidden row goes when the turn fails after it is stored, and the chat's next message runs.

    Args:
        waking_chat: The chat.
        monkeypatch: Breaks one step of the start.
        step: The step that fails, inside or after the part that frees the turn claim.
    """
    chat = waking_chat
    await chat.send("one")
    seen: list[list[str]] = []

    def fail(*_args: Any, **_kwargs: Any) -> None:
        """Note the stored rows, then fail.

        Args:
            *_args: Unused.
            **_kwargs: Unused.

        Raises:
            RuntimeError: Always.
        """
        seen.append(chat.rows())
        raise RuntimeError("the start broke")

    with monkeypatch.context() as broken:
        broken.setattr(agent_mod, step, fail)
        chat.begin()
        await chat.settle()
    assert [rows[-1] for rows in seen] == ["<wake>"]
    assert chat.rows()[-2:] == ["one", "re: one"]
    stream = await asyncio.wait_for(chat.send("two"), 5)
    assert "after_wake" not in stream
    assert chat.rows()[-4:] == ["one", "re: one", "two", "re: two"]


async def test_a_wake_turn_whose_start_fails_keeps_the_open_question(
    waking_chat: _WakingChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The chat still waits for the user's answer after the failed start.

    Args:
        waking_chat: The chat.
        monkeypatch: Breaks the start after the hidden row is stored.
    """
    chat = waking_chat
    await chat.send("one")
    with Session(chat.engine) as session:
        reply = session.query(AgentMessageModel).order_by(AgentMessageModel.id.desc()).first()
        row = session.get(AgentConversationModel, chat.conversation_id)
        assert reply is not None
        assert row is not None
        question = {"question": "Which one?", "options": [{"label": "A"}, {"label": "B"}]}
        reply.tool_calls = [{"tool": "ask_user", "status": "done", "payload": {"result": {"questions": [question]}}}]
        row.activity = ACTIVITY_QUESTION
        session.commit()

    def fail(*_args: Any, **_kwargs: Any) -> None:
        """Fail the start.

        Args:
            *_args: Unused.
            **_kwargs: Unused.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("the start broke")

    with monkeypatch.context() as broken:
        broken.setattr(agent_mod, "chat_command_tools", fail)
        chat.begin()
        await chat.settle()
    assert chat.rows()[-2:] == ["one", "re: one"]
    with Session(chat.engine) as session:
        row = session.get(AgentConversationModel, chat.conversation_id)
        assert row is not None
        assert row.activity == ACTIVITY_QUESTION


async def test_a_message_whose_client_leaves_during_the_wait_is_stored(waking_chat: _WakingChat) -> None:
    """Stop and a dropped stream both close the request; the message still lands after the wake turn.

    Args:
        waking_chat: The chat.
    """
    chat = waking_chat
    await chat.send("one")
    chat.started.clear()
    chat.begin()
    await chat.started.wait()
    left = asyncio.Event()
    request = asyncio.create_task(chat.send_until("two", chat.conversation_id, left))
    await asyncio.sleep(0.05)
    left.set()
    await asyncio.sleep(0.05)
    chat.gate.set()
    await request
    await chat.settle()
    assert chat.rows()[4:7] == ["<wake>", "the agents are done", "two"]
    # The chat is free again.
    await asyncio.wait_for(chat.send("three"), 5)
    assert chat.rows()[-2:] == ["three", "re: three"]


async def test_a_refused_message_frees_the_chat(waking_chat: _WakingChat, monkeypatch: pytest.MonkeyPatch) -> None:
    """A turn that fails before its stream starts does not keep the next one waiting.

    Args:
        waking_chat: The chat.
        monkeypatch: Refuses one claim.
    """
    chat = waking_chat
    claim = agent_mod._turn_owner

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        """Refuse the turn.

        Args:
            *_args: Unused.
            **_kwargs: Unused.

        Raises:
            DomainError: Always.
        """
        raise DomainError("agent.conversation.not_found", status=404)

    monkeypatch.setattr(agent_mod, "_turn_owner", refuse)
    with pytest.raises(AssertionError):
        await chat.send("one")
    monkeypatch.setattr(agent_mod, "_turn_owner", claim)
    await asyncio.wait_for(chat.send("two"), 5)
    assert chat.rows()[-2:] == ["two", "re: two"]


async def test_a_retry_after_a_wake_turn_replaces_the_users_turn(waking_chat: _WakingChat) -> None:
    """The hidden row is not the latest user turn, so a retry leaves no copy of the message.

    Args:
        waking_chat: The chat.
    """
    chat = waking_chat
    await chat.send("one")
    chat.gate.set()
    chat.begin()
    await chat.settle()
    session_file = agent_mod.local_workspace(chat.conversation_id) / CLI_SESSION_FILE
    session_file.unlink()
    await chat.send("one", regenerate=True)
    assert chat.rows() == ["hi", "re: hi", "one", "re: one"]


async def test_the_end_of_background_work_is_stored_on_the_call_that_started_it(waking_chat: _WakingChat) -> None:
    """The end can come in the same turn or in a later one; an unknown id changes nothing.

    Args:
        waking_chat: The chat.
    """
    chat = waking_chat
    shell = {"tool": "Bash", "arguments": {"command": "sleep 9", "run_in_background": True}}

    async def script(events: list[dict[str, Any]], message_id: int | None = None) -> list[dict[str, Any]]:
        """Run events through the persistence wrapper.

        Args:
            events: The turn's events before ``done``.
            message_id: The turn's user row.

        Returns:
            The events that reach the client.
        """

        async def source() -> AsyncIterator[dict[str, Any]]:
            """Replay the events.

            Yields:
                Each event, then ``done``.
            """
            for event in events:
                yield event
            yield {"event": "done", "data": {"assistant_message": "ok", "model": _PICK}}

        wrapped = agent_mod._wrap_with_persistence(
            source(),
            job_store=SimpleNamespace(engine=chat.engine),
            conversation_id=chat.conversation_id,
            title="t",
            user_message_id=message_id,
        )
        return [event async for event in wrapped]

    def ends() -> list[Any]:
        """Read the stored ends.

        Returns:
            Each stored call's id and end.
        """
        with Session(chat.engine) as session:
            rows = session.query(AgentMessageModel).order_by(AgentMessageModel.id).all()
            return [(c["id"], c["payload"].get("backgroundEnd")) for row in rows for c in row.tool_calls or []]

    started = [
        event
        for call_id in ("b1", "b2")
        for event in (
            {"event": "tool_start", "data": {"id": call_id, **shell}},
            {"event": "tool_end", "data": {"id": call_id, "tool": "Bash", "status": "ok", "result": "started"}},
        )
    ]
    first = await script([*started, {"event": "background_end", "data": {"id": "b1", "outcome": "completed"}}])
    assert ends() == [("b1", "completed"), ("b2", None)]
    sent = [event["data"] for event in first if event["event"] == "background_end"]
    assert [(data["id"], data["backgroundEnd"]) for data in sent] == [("b1", "completed")]
    assert isinstance(sent[0]["backgroundEndedAt"], int)
    second = await script(
        [
            {"event": "background_end", "data": {"id": "b2", "outcome": "failed"}},
            {"event": "background_end", "data": {"id": "nobody", "outcome": "failed"}},
        ]
    )
    assert ends() == [("b1", "completed"), ("b2", "failed")]
    assert [event["data"]["id"] for event in second if event["event"] == "background_end"] == ["b2"]


@pytest.mark.parametrize("wrote", [None, "Interim", "The report."], ids=["silent", "interim", "same-text"])
@pytest.mark.parametrize("later", [False, True], ids=["same-turn", "later-turn"])
async def test_a_background_agents_report_is_its_last_stored_text(
    waking_chat: _WakingChat, later: bool, wrote: str | None
) -> None:
    """A reload reads the report where the panel reads a subagent's text, and never twice.

    Args:
        waking_chat: The chat.
        later: Whether the agent ends in a later turn than the one that started it.
        wrote: The text that the agent wrote while its turn ran.
    """
    chat = waking_chat
    agent = {"tool": "Agent", "arguments": {"prompt": "look"}}
    started = [
        {"event": "tool_start", "data": {"id": "a1", **agent}},
        {"event": "tool_start", "data": {"id": "c1", "tool": "Read", "arguments": {}, "parent_id": "a1"}},
        {"event": "tool_end", "data": {"id": "c1", "tool": "Read", "status": "ok", "result": "x", "parent_id": "a1"}},
        *([{"event": "message_patch", "data": {"chunk": wrote, "parent_id": "a1"}}] if wrote else []),
        {"event": "tool_end", "data": {"id": "a1", "tool": "Agent", "status": "ok", "background": True}},
    ]
    end = background_end_data(BackgroundEnded(call_id="a1", outcome="completed", report="The report."))
    ended = [{"event": "background_end", "data": end}]
    done = {"event": "done", "data": {"assistant_message": "ok", "model": _PICK}}
    sent: list[dict[str, Any]] = []
    for events in [started, ended] if later else [[*started, *ended]]:

        async def source(turn: list[dict[str, Any]] = events) -> AsyncIterator[dict[str, Any]]:
            """Replay one turn.

            Args:
                turn: The turn's events before ``done``.

            Yields:
                Each event, then ``done``.
            """
            for event in [*turn, done]:
                yield event

        wrapped = agent_mod._wrap_with_persistence(
            source(),
            job_store=SimpleNamespace(engine=chat.engine),
            conversation_id=chat.conversation_id,
            title="t",
            user_message_id=None,
        )
        sent += [event["data"] async for event in wrapped if event["event"] == "background_end"]
    assert [data["backgroundReport"] for data in sent] == ["The report."]
    with Session(chat.engine) as session:
        rows = session.query(AgentMessageModel).order_by(AgentMessageModel.id).all()
        payload = next(call["payload"] for row in rows for call in row.tool_calls or [] if call["id"] == "a1")
    assert "backgroundReport" not in payload
    texts = [entry for entry in payload["transcript"] if entry["kind"] == "text"]
    assert [entry["text"] for entry in texts] == (["Interim"] if wrote == "Interim" else []) + ["The report."]
    assert set(texts[-1]) == {"kind", "text", "at", "end", "tools"}
    assert texts[-1]["tools"] == 1


@pytest.mark.parametrize("link_id", [None, "dl_mac"])
async def test_a_wake_turn_signs_a_new_session_token(
    waking_chat: _WakingChat, monkeypatch: pytest.MonkeyPatch, link_id: str | None
) -> None:
    """The first message's token can expire while the agents run, so the wake turn does not reuse it.

    Args:
        waking_chat: The chat.
        monkeypatch: Sets the auth secret.
        link_id: The Mac that sent the message. Its wake turn stays a caller of that Mac.
    """
    waking_chat.app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=_USER, role="user", groups=(), desktop=link_id is not None, link_id=link_id
    )
    chat = waking_chat
    monkeypatch.setattr(agent_mod.settings, "backend_auth_secret", SecretStr("s" * 32))
    await chat.send("one")
    chat.gate.set()
    chat.begin()
    await chat.settle()
    header = chat.auth_headers[-1]
    assert header is not None
    payload = _verify_hs256(header.removeprefix("Bearer "), "s" * 32)
    assert payload["exp"] - payload["iat"] == agent_mod._WAKE_TOKEN_SECONDS
    assert payload["role"] == "user"
    assert payload.get("link") == link_id
    assert agent_mod._wake_authorization("a@b.c", "Bearer skyd_x") == "Bearer skyd_x"


async def test_a_cli_message_waits_until_a_hosted_turn_forgets_the_cli_session(
    waking_chat: _WakingChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A CLI turn sent right after a hosted turn must not resume the session that lacks the hosted turn.

    A late forget would also end the CLI that the second turn uses, with its background work.

    Args:
        waking_chat: The chat.
        monkeypatch: Routes the hosted model and holds back the forget.
    """
    chat = waking_chat
    monkeypatch.setattr(agent_mod, "enforce_llm_balance", lambda job_store, username, **_: None)
    monkeypatch.setattr(agent_mod, "engine_agent_model", lambda job_store, username, model: "openai/gpt-x")
    monkeypatch.setattr(
        agent_mod,
        "route_local_byok_model",
        lambda picked, **kwargs: ModelConfig(name=picked, token_source=TOKEN_SOURCE_BYOK),
    )
    session_file = agent_mod.local_workspace(chat.conversation_id) / CLI_SESSION_FILE
    forget = agent_mod.forget_cli_session
    forgetting, go_on = asyncio.Event(), asyncio.Event()
    resumed: dict[str, bool] = {}

    async def slow_forget(state_file: Path) -> None:
        """Forget the session once the test lets it.

        Args:
            state_file: The chat's session file.
        """
        forgetting.set()
        await go_on.wait()
        await forget(state_file)

    async def fake_turn(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Record whether the turn finds a session to resume, and answer.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        resumed[kwargs["user_message"]] = session_file.exists()
        yield {"event": "done", "data": {"assistant_message": "ok"}}

    monkeypatch.setattr(agent_mod, "forget_cli_session", slow_forget)
    monkeypatch.setattr(agent_mod, "run_generalist_agent", fake_turn)
    hosted = asyncio.create_task(chat.send("hosted", model=None))
    await asyncio.wait_for(forgetting.wait(), 5)
    cli = asyncio.create_task(chat.send("cli"))
    await asyncio.wait({cli}, timeout=0.5)
    go_on.set()
    await asyncio.gather(hosted, cli)
    assert resumed == {"hosted": False, "cli": False}


def _early_end_turn(
    chat: _WakingChat,
    monkeypatch: pytest.MonkeyPatch,
    outcome: Literal["lost", "completed"],
    finish: Any,
    *,
    after_close: bool = False,
) -> None:
    """Answer the next turns with one that leaves work running, whose end comes before the reply is stored.

    Args:
        chat: The chat.
        monkeypatch: Replaces the agent.
        outcome: How the work ended.
        finish: Gives the turn's last event; it can raise.
        after_close: Whether the CLI reports the end only when the turn's stream closes.
    """

    async def turn(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Start background work, report its end outside the stream, and finish.

        Args:
            **kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        chat.lost = kwargs["cli_settings"].on_background_end
        end = BackgroundEnded("tu_a", outcome, "cli_closed" if outcome == "lost" else "")
        yield {
            "event": "tool_start",
            "data": {"id": "tu_a", "tool": "Bash", "arguments": {"command": "x", "run_in_background": True}},
        }
        yield {
            "event": "tool_end",
            "data": {"id": "tu_a", "tool": "Bash", "status": "ok", "result": "started", "background": True},
        }
        try:
            if not after_close:
                chat.lost([end])
                # An end that is saved at once finds no stored reply.
                await chat.settle()
            yield await finish()
        finally:
            if after_close:
                chat.lost([end])

    monkeypatch.setattr(agent_mod, "run_generalist_agent", turn)


def _stored_end(chat: _WakingChat) -> str | None:
    """Read the stored end of the call ``tu_a``.

    Args:
        chat: The chat.

    Returns:
        The end, or None while the call shows as running.
    """
    with Session(chat.engine) as session:
        for row in session.query(AgentMessageModel).all():
            for call in row.tool_calls or []:
                if call["id"] == "tu_a":
                    return call["payload"].get("backgroundEnd")
    raise AssertionError("the call is not stored")


async def _done() -> dict[str, Any]:
    """Finish a turn.

    Returns:
        The last event.
    """
    return {"event": "done", "data": {"assistant_message": "ok", "model": _PICK}}


@pytest.mark.parametrize("outcome", ["lost", "completed"])
async def test_an_end_before_the_reply_is_stored_reaches_the_open_chat_and_the_reply(
    waking_chat: _WakingChat, monkeypatch: pytest.MonkeyPatch, outcome: Literal["lost", "completed"]
) -> None:
    """The open chat learns of the end before ``done``, after which it reads nothing.

    Args:
        waking_chat: The chat.
        monkeypatch: Replaces the agent.
        outcome: How the work ended.
    """
    _early_end_turn(waking_chat, monkeypatch, outcome, _done)
    stream = await waking_chat.send("go")
    names = [line.removeprefix("event: ") for line in stream.splitlines() if line.startswith("event: ")]
    assert names.count("background_end") == 1
    assert names.index("background_end") < names.index("done")
    data = stream.split("event: background_end\n", 1)[1].split("data: ", 1)[1].split("\n", 1)[0]
    assert (json.loads(data)["id"], json.loads(data)["backgroundEnd"]) == ("tu_a", outcome)
    assert _stored_end(waking_chat) == outcome
    with Session(waking_chat.engine) as session:
        changed = as_utc(session.query(AgentConversationModel).one().updated_at)
    # The end is a write after the reply, so a tab that missed it reads the chat again.
    assert changed > datetime.fromisoformat(_event(stream, "done")["updated_at"])


def _event(stream: str, name: str) -> dict[str, Any]:
    """Read the data of one streamed event.

    Args:
        stream: The turn's response.
        name: The event's name.

    Returns:
        The data of the first such event.
    """
    return json.loads(stream.split(f"event: {name}\n", 1)[1].split("data: ", 1)[1].split("\n", 1)[0])


async def test_the_turn_events_name_the_saved_times_that_their_writes_join(
    waking_chat: _WakingChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tab can tell from the times that an end was stored after ``done``, or between two writes.

    Args:
        waking_chat: The chat.
        monkeypatch: Replaces the agent.
    """

    async def turn(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Start background work and finish.

        Args:
            **_kwargs: The turn's arguments.

        Yields:
            The turn's events.
        """
        yield {
            "event": "tool_start",
            "data": {"id": "tu_a", "tool": "Bash", "arguments": {"command": "x", "run_in_background": True}},
        }
        yield {
            "event": "tool_end",
            "data": {"id": "tu_a", "tool": "Bash", "status": "ok", "result": "started", "background": True},
        }
        yield await _done()

    def saved() -> str:
        """Read the chat's saved time.

        Returns:
            The time as the events write it.
        """
        with Session(waking_chat.engine) as session:
            return as_utc(session.query(AgentConversationModel).one().updated_at).isoformat()

    monkeypatch.setattr(agent_mod, "run_generalist_agent", turn)
    before = saved()
    stream = await waking_chat.send("go")
    meta, done = _event(stream, "conversation_meta"), _event(stream, "done")
    assert meta["updated_from"] == before
    assert done["updated_from"] == meta["updated_at"]
    assert done["updated_at"] == saved()
    assert meta["updated_at"] < done["updated_at"]

    end = {"backgroundEnd": "completed"}
    assert end_background_call(waking_chat.engine, waking_chat.conversation_id, "tu_a", end)
    ended = saved()
    assert ended > done["updated_at"]
    assert _event(await waking_chat.send("next"), "conversation_meta")["updated_from"] == ended

    new_chat = _event(await waking_chat.send("new", conversation_id=None), "conversation_meta")
    assert new_chat["updated_from"] is None
    assert new_chat["updated_at"] > ended


async def test_a_lost_reply_between_turns_is_a_notice_on_the_stored_reply(
    waking_chat: _WakingChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No turn runs when the CLI stops, so the chat's record gets the notice and a new saved time.

    Args:
        waking_chat: The chat.
        monkeypatch: Replaces the agent.
    """
    _early_end_turn(waking_chat, monkeypatch, "completed", _done)
    done = _event(await waking_chat.send("go"), "done")
    for text in ("one", "two"):
        waking_chat.lost([Notice(level="warning", message=text)])
        await waking_chat.settle()
    with Session(waking_chat.engine) as session:
        replies = session.query(AgentMessageModel).filter_by(role="assistant").order_by(AgentMessageModel.id).all()
        earlier, notices = [(reply.router_metadata or {}).get("notices") or [] for reply in replies]
        saved = as_utc(session.query(AgentConversationModel).one().updated_at).isoformat()
    assert [(row["level"], row["message"]) for row in notices] == [("warning", "one"), ("warning", "two")]
    assert all(row["at"] > 0 for row in notices)
    assert earlier == []
    assert saved > done["updated_at"]
    assert _stored_end(waking_chat) == "completed"


async def test_an_end_before_a_failed_turn_is_stored_reaches_the_open_chat_and_the_reply(
    waking_chat: _WakingChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed turn stores its reply only after its stream, so the end goes out before the error.

    Args:
        waking_chat: The chat.
        monkeypatch: Replaces the agent.
    """

    async def fail() -> dict[str, Any]:
        """Fail the turn.

        Returns:
            The last event.
        """
        return {"event": "error", "data": {"error": "broken"}}

    _early_end_turn(waking_chat, monkeypatch, "lost", fail)
    stream = await waking_chat.send("go")
    await waking_chat.settle()
    assert 0 < stream.find("event: background_end") < stream.find("event: error")
    assert _stored_end(waking_chat) == "lost"


@pytest.mark.parametrize("after_close", [False, True])
async def test_an_end_around_a_stop_is_stored_with_the_stopped_reply(
    waking_chat: _WakingChat, monkeypatch: pytest.MonkeyPatch, after_close: bool
) -> None:
    """The user stops the turn; the CLI reports the end before or after the reply is stored.

    Args:
        waking_chat: The chat.
        monkeypatch: Replaces the agent.
        after_close: Whether the end comes after the stop.
    """
    left = asyncio.Event()

    async def stopped() -> dict[str, Any]:
        """Run until the client leaves.

        Returns:
            Nothing: the stop ends the wait.
        """
        left.set()
        await asyncio.Event().wait()
        return {}

    _early_end_turn(waking_chat, monkeypatch, "lost", stopped, after_close=after_close)
    await asyncio.wait_for(waking_chat.send_until("go", waking_chat.conversation_id, left), 10)
    await waking_chat.settle()
    assert _stored_end(waking_chat) == "lost"


async def test_an_end_of_a_turn_whose_chat_is_deleted_is_dropped(
    waking_chat: _WakingChat, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """No reply holds the call, so the open chat gets no end and the late ends of the turn raise nothing.

    Args:
        waking_chat: The chat.
        monkeypatch: Replaces the agent.
        caplog: Reads the errors.
    """

    async def deleted() -> dict[str, Any]:
        """Delete the chat, then finish.

        Returns:
            The last event.
        """
        with Session(waking_chat.engine) as session:
            session.query(AgentMessageModel).delete()
            session.query(AgentConversationModel).delete()
            session.commit()
        return await _done()

    _early_end_turn(waking_chat, monkeypatch, "lost", deleted)
    stream = await waking_chat.send("go")
    waking_chat.lost([BackgroundEnded("tu_a", "lost", "cli_closed")])
    await waking_chat.settle()
    assert "event: background_end" not in stream
    assert "The end of the background work was not saved" not in caplog.text
    assert waking_chat.rows() == []


class _HeldAnswer:
    """A chat whose answer waits for two subagents of its kept CLI."""

    def __init__(self, chat: _WakingChat, reply_id: int) -> None:
        """Keep a CLI with two open tasks, and hold the answer.

        Args:
            chat: The chat, whose last turn is stored.
            reply_id: The reply that started the subagents.
        """
        self.chat = chat
        self.key = str(reply_id)
        self.told: list[str] = []
        self.cli = kept_clis.KeptCli(
            provider_id="claude-code",
            proc=SimpleNamespace(pid=0, returncode=0),  # ty: ignore[invalid-argument-type]
            loop=asyncio.get_running_loop(),
            open_tasks={"t1", "t2"},
            task_calls={"t1": "c1", "t2": "c2"},
        )
        # Reads on until the CLI begins a turn, as the watcher of a real CLI.
        self.cli.watcher = asyncio.create_task(asyncio.sleep(60))
        notices = turn_events.TurnNotices("1", chat.conversation_id, _USER)
        turn_events._HELD_ANSWERS[chat.conversation_id] = (notices, (ANSWER_READY, self.key, reply_id))

    def end(self, task: str, outcome: Any) -> None:
        """Report the end of a subagent, as the watcher of a kept CLI does.

        Args:
            task: The task.
            outcome: How it ended.
        """
        self.cli.open_tasks.discard(task)
        self.cli.reply_until = time.monotonic() + kept_clis.REPLY_SECONDS
        self.chat.lost([BackgroundEnded(self.cli.task_calls[task], outcome)])

    def begin(self) -> None:
        """Let the CLI begin the turn with the results."""
        assert self.cli.watcher is not None
        self.cli.woke = self.chat.woke = True
        self.cli.watcher.cancel()
        self.cli.watcher = None
        self.cli.wake = self.chat.wake()

    async def settle(self) -> None:
        """Wait until the turns ended and told what they had to tell."""
        await self.chat.settle()
        while tasks := set(closing_tasks):
            await asyncio.wait(tasks)


@pytest.fixture
async def held_answer(waking_chat: _WakingChat, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_HeldAnswer]:
    """Store a reply with two background subagents, and hold its answer.

    Args:
        waking_chat: The chat.
        monkeypatch: Shortens the waits and replaces the notification.

    Yields:
        The held answer.
    """
    await waking_chat.send("one")
    with Session(waking_chat.engine) as session:
        reply = session.query(AgentMessageModel).order_by(AgentMessageModel.id.desc()).first()
        assert reply is not None
        reply.tool_calls = [
            {"id": call, "tool": "subagent", "status": "done", "payload": {"background": True}} for call in ("c1", "c2")
        ]
        reply_id = reply.id
        session.commit()
    monkeypatch.setattr(turn_events, "_HELD_ANSWERS", {})
    monkeypatch.setattr(turn_events, "_ALONE_SECONDS", 0.0)
    monkeypatch.setattr(kept_clis, "BEGIN_SECONDS", 0.2)
    held = _HeldAnswer(waking_chat, reply_id)
    monkeypatch.setitem(kept_clis.kept, "s-1", held.cli)
    monkeypatch.setattr(turn_events, "_send_notice", lambda _user, _event, _chat, key, *_: held.told.append(key))
    configure_notification_preferences(waking_chat.engine)
    yield held
    configure_notification_preferences(None)
    if held.cli.watcher is not None:
        held.cli.watcher.cancel()


@pytest.mark.parametrize("raises", [True, False])
async def test_a_held_answer_is_told_when_the_turn_with_the_results_fails(
    held_answer: _HeldAnswer, monkeypatch: pytest.MonkeyPatch, raises: bool
) -> None:
    """No later turn has the results then.

    Args:
        held_answer: The held answer.
        monkeypatch: Breaks the turn.
        raises: Whether the turn raises, or ends with an error event.
    """

    async def broken(**_kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Take the CLI, and fail."""
        held_answer.chat.woke = False
        kept_clis.kept.pop("s-1", None)
        if raises:
            raise RuntimeError("the turn broke")
        yield {"event": "error", "data": {"error": "the turn broke"}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", broken)
    held_answer.end("t1", "completed")
    held_answer.end("t2", "completed")
    held_answer.begin()
    await held_answer.settle()
    assert held_answer.told == [held_answer.key]


async def test_a_held_answer_is_told_when_the_turn_with_the_results_cannot_start(
    held_answer: _HeldAnswer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CLI stays kept with a turn that nobody reads.

    Args:
        held_answer: The held answer.
        monkeypatch: Refuses the turn.
    """

    async def refuse(_provider_id: str) -> None:
        """Fail before the turn.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("no turn")

    monkeypatch.setattr(cli_busy, "wait_for_update", refuse)
    held_answer.end("t1", "completed")
    held_answer.end("t2", "completed")
    held_answer.begin()
    await held_answer.settle()
    assert held_answer.told == [held_answer.key]


async def test_a_held_answer_is_told_when_the_person_stops_the_last_subagent(held_answer: _HeldAnswer) -> None:
    """A stop of one of two subagents changes nothing, as the other one still runs.

    Args:
        held_answer: The held answer.
    """
    held_answer.end("t1", "cancelled")
    await held_answer.settle()
    assert held_answer.told == []
    assert turn_events._HELD_ANSWERS
    held_answer.end("t2", "cancelled")
    await held_answer.settle()
    assert held_answer.told == [held_answer.key]


@pytest.mark.parametrize("first", ["completed", "cancelled"])
async def test_the_turn_with_the_results_tells_a_held_answer_one_time(held_answer: _HeldAnswer, first: str) -> None:
    """That turn tells its own reply, and nothing tells the held one beside it.

    Args:
        held_answer: The held answer.
        first: How the first subagent ended.
    """
    held_answer.end("t1", first)
    held_answer.end("t2", "completed")
    await asyncio.sleep(0.05)
    held_answer.begin()
    held_answer.chat.gate.set()
    await held_answer.settle()
    assert len(held_answer.told) == 1
    assert held_answer.told != [held_answer.key]
    assert not turn_events._HELD_ANSWERS


async def test_a_stop_of_the_turn_with_the_results_tells_nothing(held_answer: _HeldAnswer) -> None:
    """The person who stops it is at the chat.

    Args:
        held_answer: The held answer.
    """
    turn_events.TurnNotices("2", held_answer.chat.conversation_id, _USER).end(stopped=True)
    assert not turn_events._HELD_ANSWERS
    await held_answer.settle()
    assert held_answer.told == []
