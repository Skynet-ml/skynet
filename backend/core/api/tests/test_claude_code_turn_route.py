"""Tests for the chat routes with a host CLI pick (SKY-1286).

A ``claude-code/<model>`` or ``codex-cli/<model>`` pick runs the turn on the
user's own CLI in the Mac app. It needs no Skynet balance, and the hosted app refuses it.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from ...constants import TOKEN_SOURCE_BYOK
from ...local.chat_providers import acp_registry
from ...models import ModelConfig
from ...service_gateway.agents.cli_turn import CLI_SESSION_FILE, AttachedFile, CliTurnSettings
from ...storage.models import Base, ChatMediaModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import generalist_agent as agent_mod
from ..routers import local_runtime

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
    monkeypatch.setattr(agent_mod, "enforce_llm_balance", lambda job_store, username: None)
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


def test_the_host_cli_models_route_lists_the_signed_in_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Mac app route returns the host CLI rows, and the hosted app has no such route.

    Args:
        monkeypatch: Sets the mode and the CLI rows.
    """
    rows = [{"value": _PICK, "label": "Haiku"}, {"value": _CODEX_PICK, "label": "GPT-6.3 Astra"}]

    async def models() -> list[dict[str, str]]:
        """Return the fixed rows.

        Returns:
            The rows.
        """
        return rows

    monkeypatch.setattr(local_runtime.registry, "host_cli_models", models)
    app = FastAPI()
    app.include_router(local_runtime.create_local_runtime_router())
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username=_USER, role="user", groups=())
    monkeypatch.setattr(local_runtime.settings, "local_mode", True)
    assert TestClient(app).get("/local/host-cli/models").json() == {"models": rows}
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
    """Plan mode, rollback, effort and fast mode reach the CLI turn's settings.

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
        "rollback_turns": 3,
        "reasoning_effort": "high",
        "fast_mode": True,
    }
    assert client.post("/optimizations/generalist-agent", json=body).status_code == 200
    assert seen[0]["cli_settings"] == CliTurnSettings(
        effort="high", fast_mode=True, interaction_mode="plan", rollback_turns=3
    )
    too_far = client.post("/optimizations/generalist-agent", json={**body, "rollback_turns": 51})
    assert too_far.status_code == 422
    assert len(seen) == 1


def test_an_edit_rewinds_the_cli_to_the_session_index_of_the_last_kept_turn(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The route reads the kept turn's stored CLI index, so the client's count is only a signal.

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
    # An older client sends no rollback count; the edit itself rewinds the CLI.
    assert client.post("/optimizations/generalist-agent", json=edit).status_code == 200
    assert [call["cli_settings"].keep for call in seen] == [None, None, ("k", 3)]
    assert seen[-1]["cli_settings"].rollback_turns > 0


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
    refused = client.post("/optimizations/generalist-agent", json={**body, "rollback_turns": 1})
    assert refused.status_code == 422
    # The detail is readable text, not the bare key.
    assert "does not support reverting" in refused.text
    # The edit flag alone is enough: a client that sends no count is refused too.
    edit = client.post("/optimizations/generalist-agent", json={**body, "edit_user_text": "hi"})
    assert edit.status_code == 422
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
    assert (settings.interaction_mode, settings.rollback_turns) == ("default", 0)
    engine.dispose()


class _Inputs:
    """A question registry double that answers with a fixed outcome."""

    def __init__(self, outcome: str) -> None:
        """Store the outcome.

        Args:
            outcome: What ``resolve`` returns.
        """
        self.outcome = outcome
        self.calls: list[tuple[str, str, dict[str, list[str]]]] = []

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
    monkeypatch.setattr(agent_mod, "enforce_llm_balance", lambda job_store, username: None)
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
        json={**body, "conversation_id": cid, "user_message": "second", "regenerate": True, "rollback_turns": 1},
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
        json={**body, "conversation_id": cid, "user_message": "second", "regenerate": True, "rollback_turns": 1},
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
    monkeypatch.setattr(agent_mod, "chat_lock", _Lock)
    body = {"user_message": "first", "chat_history": [], "wizard_state": {}, "model": "muse/m"}
    first = client.post("/optimizations/generalist-agent", json=body)
    cid = json.loads(first.text.split("data: ", 1)[1].split("\n", 1)[0])["conversation_id"]
    assert locked == []
    retry = client.post("/optimizations/generalist-agent", json={**body, "conversation_id": cid, "regenerate": True})
    assert retry.status_code == 200, retry.text
    assert locked == [agent_mod.local_workspace(cid) / CLI_SESSION_FILE]
