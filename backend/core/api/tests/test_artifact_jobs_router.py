"""Tests for the artifact job routes (SKY-1053).

The routes run on in-memory SQLite with foreign keys on, as in Postgres. The
tests cover the start that returns at once, each typed
start error (both running-job limits, the 6-hour limit, the budget states),
stop, output, messages and the owner check.
"""

from __future__ import annotations

import functools
import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from ...billing.artifact_budget import ModelRoute
from ...billing.operation_pricing import ChargePolicy
from ...i18n_en import ENGLISH_MESSAGES
from ...i18n_keys import I18nKey
from ...storage.artifacts import MAX_JOBS_PER_ARTIFACT, MAX_JOBS_PER_USER, ArtifactJobStore
from ...storage.models import AgentConversationModel, ArtifactJobModel, ArtifactModel, Base, JobModel
from ...storage.remote import RemoteDBJobStore
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import artifact_jobs
from ..routers.artifact_jobs import create_artifact_jobs_router
from ..routers.artifacts import create_artifacts_router

_ALICE = AuthenticatedUser(username="alice", role="user", groups=())
_BOB = AuthenticatedUser(username="bob", role="user", groups=())
_ERROR_CODE = re.compile(r'"(artifacts\.[a-z_]+(?:\.[a-z_]+)*)"')


def _foreign_keys_on(dbapi_connection: object, _record: object) -> None:
    """Turn on SQLite foreign keys, as in Postgres.

    Args:
        dbapi_connection: The new DB-API connection.
        _record: The pool record (unused).
    """
    dbapi_connection.execute("PRAGMA foreign_keys=ON")  # type: ignore[attr-defined]


class _MemStore(RemoteDBJobStore):
    """In-memory SQLite job store (no pgvector)."""

    def __init__(self) -> None:
        """Build an in-memory SQLite engine and create the ORM tables."""
        self._engine = create_engine(
            "sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        event.listen(self._engine, "connect", _foreign_keys_on)
        Base.metadata.create_all(self._engine)
        self._session_factory = sessionmaker(bind=self._engine)


class _Harness:
    """One app on one store, with a switch for the signed-in user."""

    def __init__(self) -> None:
        """Mount the artifact and job routers and seed one chat for each user."""
        self.store = _MemStore()
        self.user = _ALICE
        self.app = FastAPI()
        self.app.include_router(create_artifacts_router(job_store=self.store))
        self.app.include_router(create_artifact_jobs_router(job_store=self.store))
        self.app.dependency_overrides[get_authenticated_user] = lambda: self.user

        @self.app.exception_handler(DomainError)
        async def _domain_error_handler(_request, exc: DomainError) -> JSONResponse:
            """Mirror the app-level envelope so tests can assert on ``code``."""
            return JSONResponse(
                status_code=exc.status_code,
                content={"detail": exc.detail, "code": exc.code, "params": exc.params},
            )

        @self.app.exception_handler(RequestValidationError)
        async def _validation_error_handler(_request, _exc: RequestValidationError) -> JSONResponse:
            """Mirror the app-level 422, which does not echo the input back."""
            return JSONResponse(status_code=422, content={"code": "invalid_request"})

        self.client = TestClient(self.app)
        with Session(self.store.engine) as session:
            session.add(AgentConversationModel(id="chat-a", username="alice", title="a"))
            session.add(AgentConversationModel(id="chat-b", username="bob", title="b"))
            session.commit()

    def artifact(self, *, budget: bool = True, chat: str = "chat-a") -> str:
        """Create an artifact as the current user, with a budget by default.

        Args:
            budget: Give the artifact a budget id, written straight to the row.
            chat: The current user's chat.

        Returns:
            The artifact id.
        """
        body = {"conversation_id": chat, "kind": "app", "title": "Jobs", "content": "<p>"}
        response = self.client.post("/artifacts", json=body)
        assert response.status_code == 201, response.text
        artifact_id = response.json()["id"]
        if budget:
            with Session(self.store.engine) as session:
                session.get(ArtifactModel, artifact_id).budget_id = f"budget-{artifact_id}"
                session.commit()
        return artifact_id

    def start(self, artifact_id: str, **extra: object):
        """Start a script job.

        Args:
            artifact_id: The artifact.
            **extra: Fields that replace the default script body.

        Returns:
            The response.
        """
        body = {"artifact_id": artifact_id, "kind": "script", "command": "echo hi", "files": {"a.txt": "x"}}
        return self.client.post("/artifact-jobs", json=body | extra)


@pytest.fixture
def harness() -> _Harness:
    """Build a harness.

    Returns:
        The harness.
    """
    return _Harness()


def test_start_returns_the_queued_job_at_once(harness: _Harness) -> None:
    """The start queues the job and returns its id; the job is the artifact's."""
    artifact_id = harness.artifact()
    response = harness.start(artifact_id, network=True, title="Score")
    assert response.status_code == 202, response.text
    job = response.json()
    assert (job["status"], job["kind"], job["network"], job["title"]) == ("queued", "script", True, "Score")
    listed = harness.client.get("/artifact-jobs", params={"artifact_id": artifact_id}).json()
    assert [row["id"] for row in listed] == [job["id"]]
    assert harness.client.get(f"/artifact-jobs/{job['id']}").json()["status"] == "queued"


def test_a_start_from_another_chat_lists_in_that_chat(harness: _Harness) -> None:
    """A start that names the caller's other chat lists there; another user's chat is not found, and "" is invalid."""
    with Session(harness.store.engine) as session:
        session.add(AgentConversationModel(id="chat-a2", username="alice", title="a2"))
        session.commit()
    artifact_id = harness.artifact()
    foreign = harness.start(artifact_id, conversation_id="chat-b")
    assert (foreign.status_code, foreign.json()["code"]) == (404, "agent.conversation.not_found")
    assert harness.start(artifact_id, conversation_id="").status_code == 422
    job_id = harness.start(artifact_id, conversation_id="chat-a2").json()["id"]
    for chat, expected in (("chat-a2", [job_id]), ("chat-a", [])):
        listed = harness.client.get("/artifact-jobs", params={"conversation_id": chat}).json()
        assert [row["id"] for row in listed] == expected


def test_network_is_off_by_default(harness: _Harness) -> None:
    """A script job starts with no network unless the start turns it on."""
    assert harness.start(harness.artifact()).json()["network"] is False


def test_stop_ends_the_job(harness: _Harness) -> None:
    """The stop ends a queued job as stopped by the user."""
    job_id = harness.start(harness.artifact()).json()["id"]
    stopped = harness.client.post(f"/artifact-jobs/{job_id}/stop").json()
    assert (stopped["status"], stopped["reason"]) == ("stopped", "stopped_by_user")


def test_start_without_a_budget_answers_budget_needed(harness: _Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """An artifact with no budget gets the budget question, or the no-credit error with an empty wallet.

    A start that names a foreign chat gets the chat error first.
    """
    artifact_id = harness.artifact(budget=False)
    monkeypatch.setattr(artifact_jobs, "has_funds", lambda _engine, _user: True)
    response = harness.start(artifact_id)
    assert (response.status_code, response.json()["code"]) == (409, "artifacts.bridge.budget_needed")
    assert response.json()["params"]["default_cap_cents"] == 500
    monkeypatch.setattr(artifact_jobs, "has_funds", lambda _engine, _user: False)
    response = harness.start(artifact_id)
    assert (response.status_code, response.json()["code"]) == (402, "billing.insufficient_funds")
    foreign = harness.start(artifact_id, conversation_id="chat-b")
    assert (foreign.status_code, foreign.json()["code"]) == (404, "agent.conversation.not_found")
    assert harness.client.get("/artifact-jobs").json() == []


def test_the_artifact_limit_refuses_a_fourth_job(harness: _Harness) -> None:
    """An artifact runs at most three active jobs; the fourth start is a typed 429."""
    artifact_id = harness.artifact()
    for _ in range(MAX_JOBS_PER_ARTIFACT):
        assert harness.start(artifact_id).status_code == 202
    response = harness.start(artifact_id)
    assert (response.status_code, response.json()["code"]) == (429, "artifacts.jobs.limit_artifact")
    assert response.json()["params"]["max"] == 3


def test_the_user_limit_refuses_an_eleventh_job(harness: _Harness) -> None:
    """A user runs at most ten active jobs; the eleventh start is a typed 429."""
    for _ in range(MAX_JOBS_PER_USER // 2):
        artifact_id = harness.artifact()
        harness.start(artifact_id)
        harness.start(artifact_id)
    response = harness.start(harness.artifact())
    assert (response.status_code, response.json()["code"]) == (429, "artifacts.jobs.limit_user")
    assert response.json()["params"]["max"] == 10


def test_a_run_time_above_six_hours_is_refused(harness: _Harness) -> None:
    """The start refuses a run time above 6 hours with a typed error."""
    response = harness.start(harness.artifact(), max_seconds=6 * 3600 + 1)
    assert (response.status_code, response.json()["code"]) == (422, "artifacts.jobs.max_runtime")
    assert harness.start(harness.artifact(), max_seconds=6 * 3600).status_code == 202


@pytest.mark.parametrize(
    "extra",
    [
        {"command": " "},
        {"files": {"../x": "y"}},
        {"files": {"/etc/x": "y"}},
        {"files": {"a/../b": "y"}},
        {"files": {".": "y"}},
        {"files": {"a/": "y"}},
        {"files": {"a//b": "y"}},
        {"kind": "agent", "prompt": "do it"},
        {"kind": "agent", "prompt": "do it", "model": "m", "files": {f"f{n}": "x" for n in range(51)}},
    ],
)
def test_a_bad_start_request_is_refused(harness: _Harness, extra: dict) -> None:
    """A script needs a command and safe file paths; an agent needs a prompt and a model."""
    response = harness.start(harness.artifact(), **extra)
    assert response.status_code == 422
    assert response.json()["code"] in {"artifacts.jobs.bad_request", "artifacts.jobs.bad_files"}


def test_a_tool_list_longer_than_the_tools_is_refused(harness: _Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The tool list holds each sandbox tool at most once, so its size has a limit."""
    route = ModelRoute(api_key="k", policy=ChargePolicy("byok_model"), data_policy=None)
    monkeypatch.setattr(artifact_jobs, "model_route", lambda _engine, _user, model: (model, route))
    start = functools.partial(harness.start, harness.artifact(), kind="agent", prompt="p", model="m")
    assert start(tools=["run_command"] * 4).status_code == 422
    assert start(tools=["run_command", "read_file", "write_file"]).status_code == 202


def test_an_agent_job_keeps_its_prompt_model_and_tools(harness: _Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """An agent job stores the exact model slug and every tool by default."""
    route = ModelRoute(api_key="k", policy=ChargePolicy("byok_model"), data_policy=None)
    monkeypatch.setattr(artifact_jobs, "model_route", lambda _engine, _user, model: (model.split("/")[-1], route))
    response = harness.start(harness.artifact(), kind="agent", prompt="label rows", model="openrouter/m")
    assert response.status_code == 202, response.text
    with Session(harness.store.engine) as session:
        request = session.get(ArtifactJobModel, response.json()["id"]).request
    assert request["model"] == "m"
    assert request["tools"] == ["run_command", "read_file", "write_file"]


def test_an_empty_tool_list_stays_empty_and_duplicates_collapse(
    harness: _Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent with ``tools: []`` gets no tool, and a repeated tool is kept once."""
    route = ModelRoute(api_key="k", policy=ChargePolicy("byok_model"), data_policy=None)
    monkeypatch.setattr(artifact_jobs, "model_route", lambda _engine, _user, model: (model, route))
    for tools, kept in (([], []), (["read_file", "read_file", "run_command"], ["read_file", "run_command"])):
        response = harness.start(harness.artifact(), kind="agent", prompt="p", model="m", tools=tools)
        assert response.status_code == 202, response.text
        with Session(harness.store.engine) as session:
            assert session.get(ArtifactJobModel, response.json()["id"]).request["tools"] == kept


def test_output_reads_from_an_offset(harness: _Harness) -> None:
    """The output route reads the kept output from the offset the caller sends."""
    job_id = harness.start(harness.artifact()).json()["id"]
    ArtifactJobStore(harness.store.engine).append_output(job_id, "hello world")
    body = harness.client.get(f"/artifact-jobs/{job_id}/output", params={"offset": 6}).json()
    assert (body["text"], body["offset"], body["next_offset"], body["total"]) == ("world", 6, 11, 11)


def test_a_message_goes_only_to_an_agent_job(harness: _Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A script job refuses a message with a typed 409; an agent job takes it."""
    artifact_id = harness.artifact()
    script_id = harness.start(artifact_id).json()["id"]
    response = harness.client.post(f"/artifact-jobs/{script_id}/messages", json={"text": "hi"})
    assert (response.status_code, response.json()["code"]) == (409, "artifacts.jobs.not_messageable")
    route = ModelRoute(api_key="k", policy=ChargePolicy("byok_model"), data_policy=None)
    monkeypatch.setattr(artifact_jobs, "model_route", lambda _engine, _user, model: (model, route))
    agent_id = harness.start(artifact_id, kind="agent", prompt="p", model="m").json()["id"]
    assert harness.client.post(f"/artifact-jobs/{agent_id}/messages", json={"text": "hi"}).status_code == 200
    assert ArtifactJobStore(harness.store.engine).take_messages(agent_id) == ["hi"]


def test_an_agent_start_on_another_users_artifact_reads_no_model_key(
    harness: _Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner check runs first: a foreign artifact gets 404 before the caller's model key is read."""
    routed: list[str] = []

    def route(_engine: object, user: str, model: str) -> tuple[str, ModelRoute]:
        """Record the read and route the model.

        Args:
            _engine: The database.
            user: The caller.
            model: The model.

        Returns:
            The slug and a route.
        """
        routed.append(user)
        return model, ModelRoute(api_key="k", policy=ChargePolicy("byok_model"), data_policy=None)

    monkeypatch.setattr(artifact_jobs, "model_route", route)
    artifact_id = harness.artifact()
    harness.user = _BOB
    response = harness.start(artifact_id, kind="agent", prompt="p", model="m")
    assert (response.status_code, response.json()["code"]) == (404, "artifacts.not_found")
    assert routed == []


def test_another_user_cannot_see_start_or_stop_a_job(harness: _Harness) -> None:
    """Bob gets 404 on Alice's artifact and job, and his list is empty."""
    artifact_id = harness.artifact()
    job_id = harness.start(artifact_id).json()["id"]
    harness.user = _BOB
    assert harness.start(artifact_id).status_code == 404
    for response in (
        harness.client.get(f"/artifact-jobs/{job_id}"),
        harness.client.post(f"/artifact-jobs/{job_id}/stop"),
        harness.client.get(f"/artifact-jobs/{job_id}/output"),
        harness.client.post(f"/artifact-jobs/{job_id}/messages", json={"text": "x"}),
        harness.client.get("/artifact-jobs", params={"artifact_id": artifact_id}),
    ):
        assert response.status_code == 404
    assert harness.client.get("/artifact-jobs").json() == []
    harness.user = _ALICE
    assert harness.client.get(f"/artifact-jobs/{job_id}").json()["status"] == "queued"


def test_every_job_error_code_has_a_message() -> None:
    """Each error code in the job routes has an English message and an i18n key."""
    source = Path(artifact_jobs.__file__).read_text(encoding="utf-8")
    codes = set(_ERROR_CODE.findall(source))
    assert {"artifacts.jobs.limit_artifact", "artifacts.jobs.limit_user", "artifacts.jobs.max_runtime"} <= codes
    keys = {member.value for member in I18nKey}
    assert sorted(code for code in codes if code not in ENGLISH_MESSAGES or code not in keys) == []


def test_the_chat_filter_lists_only_the_callers_jobs_of_that_chat(harness: _Harness) -> None:
    """``job_list`` with a chat lists that chat's jobs; another user's chat gives an empty list (SKY-1069)."""
    job_id = harness.start(harness.artifact()).json()["id"]
    harness.client.post(f"/artifact-jobs/{job_id}/stop")
    listed = harness.client.get("/artifact-jobs", params={"conversation_id": "chat-a"})
    assert [(row["id"], row["status"]) for row in listed.json()] == [(job_id, "stopped")]
    other = harness.client.get("/artifact-jobs", params={"conversation_id": "chat-b"})
    assert (other.status_code, other.json()) == (200, [])
    harness.user = _BOB
    assert harness.client.get("/artifact-jobs", params={"conversation_id": "chat-a"}).json() == []


def test_chat_runs_list_the_runs_of_the_callers_chat(harness: _Harness) -> None:
    """``/artifact-jobs/runs`` lists the chat's runs; another user's chat gives an empty list (SKY-1069)."""
    with Session(harness.store.engine) as session:
        session.add(
            JobModel(
                optimization_id="run-1",
                status="success",
                username="alice",
                conversation_id="chat-a",
                payload_overview={"name": "Tune"},
            )
        )
        session.commit()
    runs = harness.client.get("/artifact-jobs/runs", params={"conversation_id": "chat-a"})
    assert runs.status_code == 200, runs.text
    assert [(row["id"], row["name"], row["status"]) for row in runs.json()] == [("run-1", "Tune", "success")]
    harness.user = _BOB
    assert harness.client.get("/artifact-jobs/runs", params={"conversation_id": "chat-a"}).json() == []
    assert harness.client.get("/artifact-jobs/runs").status_code == 422
