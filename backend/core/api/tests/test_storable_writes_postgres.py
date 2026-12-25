"""Store text that PostgreSQL refuses through each write of the run, hardening and draft paths.

PostgreSQL refuses a NUL and half a character in text and JSONB, and SQLite
accepts both, so only a real database proves these writes. A user, a
repository or a sandbox can send such text, and each write must store it clean or
refuse it with a 422.
CI provides a disposable database through ``APP_BUDGET_TEST_DB_URL``; without
it the module is skipped. Each test works in its own schema.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime, timedelta
from functools import partial
from types import SimpleNamespace
from typing import Annotated, Any, cast
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
import sentry_sdk
from fastapi import Body, FastAPI, HTTPException, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from pydantic import BaseModel, SecretStr
from sentry_sdk.envelope import Envelope
from sentry_sdk.transport import Transport
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask
from starlette.types import Receive, Scope, Send

from ... import error_reporting
from ...billing.budgets import BudgetService
from ...config import settings
from ...models.hardening import HardeningJobModel
from ...registry.core import ServiceRegistry
from ...service_gateway.agents.background_calls import add_reply_notice, end_background_call
from ...service_gateway.agents.chat_workspace import SavedWorkspace, WorkspaceStore
from ...service_gateway.agents.feedback import FeedbackTarget, record_feedback
from ...service_gateway.embedding_pipeline.core import set_embedding_task_name
from ...storage.artifacts import save_runtime_job
from ...storage.models import (
    AgentConversationModel,
    AgentFeedbackReportModel,
    AgentMessageModel,
    AgentStagedDatasetModel,
    ArtifactJobModel,
    ArtifactModel,
    BillingCustomerModel,
    ChatWorkspaceModel,
    ExecutionUsageEvidenceModel,
    ImageBuildModel,
    JobModel,
    McpRunDraftModel,
    ScheduleRunModel,
    UserModel,
)
from ...storage.scratch_files import ScratchFiles
from ...worker.chat_schedules import KIND_INTERVAL, NewSchedule, RunResult, create_schedule, settle_run
from .. import model_catalog
from ..app import create_app
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..model_catalog import CatalogModel, ModelCatalogResponse
from ..remote_mcp import mount_remote_mcp
from ..remote_mcp_repo import register_repo_tools
from ..routers import generalist_agent as agent_mod
from ..routers.hardening import create_hardening_router
from .test_hardening_router import _BODY, _seed, _waiting_fix
from .test_remote_mcp import MCP_URL, RESOURCE, USER, WRITE_TOKEN, _call, _payload, _seed_token, _Store
from .test_run_sync_postgres import TEST_DB_URL, _SchemaJobStore

pytestmark = pytest.mark.skipif(
    not TEST_DB_URL or not TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)

# The conftest turns the title task off for every test, so keep the real one.
_REAL_AI_TITLE = agent_mod._ai_title

_TEXTS = {
    "nul": ("שלום 😀\x00.", "שלום 😀."),
    "half": ("שלום 😀\ud83d.", "שלום 😀?."),
    "correct": ("שלום 😀.", "שלום 😀."),
}


@pytest.fixture
def store() -> Iterator[_SchemaJobStore]:
    """Yield a job store in a fresh schema, dropped after the test."""
    schema = f"storable_test_{uuid4().hex}"
    assert TEST_DB_URL is not None
    admin = create_engine(TEST_DB_URL)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(TEST_DB_URL, connect_args={"options": f"-csearch_path={schema}"})
    try:
        yield _SchemaJobStore(engine)
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.fixture(autouse=True)
def _settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Serve the test models and the MCP address.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    models = [
        CatalogModel(value=value, label=value, provider="openai", available=True, supports_thinking=True)
        for value in (_BODY["attacker_model"], _BODY["judge_model"])
    ]
    monkeypatch.setattr(model_catalog, "get_catalog_cached", lambda: ModelCatalogResponse(providers=[], models=models))
    monkeypatch.setattr(settings, "mcp_resource_url", RESOURCE)


def _hardening_client(store: _SchemaJobStore) -> TestClient:
    """Build a hardening client that alice uses.

    Args:
        store: The job store.

    Returns:
        The client.
    """
    app = FastAPI()
    app.include_router(create_hardening_router(job_store=SimpleNamespace(engine=store.engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username="alice", role="user", groups=()
    )
    return TestClient(app)


def _job(store: _SchemaJobStore) -> str:
    """Create a run.

    Args:
        store: The job store.

    Returns:
        The run id.
    """
    optimization_id = str(uuid4())
    store.create_job(optimization_id, username="alice")
    return optimization_id


def _overview(store: _SchemaJobStore, value: str) -> list[Any]:
    """Write a run's name and description, as submit and rename do.

    Args:
        store: The job store.
        value: The text.

    Returns:
        The stored texts.
    """
    optimization_id = _job(store)
    store.set_payload_overview(optimization_id, {"name": value, "description": value, "username": "alice"})
    with Session(store.engine) as session:
        overview = session.scalars(select(JobModel.payload_overview)).one()
    return [overview["name"], overview["description"]]


def _run_events(store: _SchemaJobStore, value: str) -> list[Any]:
    """Write a run's message, payload, step event and log line, as the worker does.

    Args:
        store: The job store.
        value: The text.

    Returns:
        The stored texts.
    """
    optimization_id = _job(store)
    store.update_job(optimization_id, message=value, payload={"objective": value})
    store.record_progress(optimization_id, "step", {"note": value})
    store.append_log(optimization_id, level="INFO", logger_name="sandbox", message=value)
    job = store.get_job(optimization_id)
    [event] = store.get_progress_events(optimization_id)
    [line] = store.get_logs(optimization_id)
    payload = job["payload"]
    assert payload is not None
    return [job["message"], payload["objective"], event["metrics"]["note"], line["message"]]


def _image_log(store: _SchemaJobStore, value: str) -> list[Any]:
    """Write the build log of a repository's Dockerfile.

    Args:
        store: The job store.
        value: The text.

    Returns:
        The stored texts.
    """
    store.save_image_build("alice", "sha256:1", builder="codebuild", image=None, size_bytes=None, log=value)
    with Session(store.engine) as session:
        return [session.scalars(select(ImageBuildModel.log)).one()]


def _staged_dataset(store: _SchemaJobStore, value: str) -> list[Any]:
    """Stage a dataset for a submit.

    Args:
        store: The job store.
        value: The text.

    Returns:
        The stored texts.
    """
    store.stage_dataset("alice", value, [{value: value}])
    with Session(store.engine) as session:
        row = session.scalars(select(AgentStagedDatasetModel)).one()
        [[column, cell]] = row.rows[0].items()
        return [row.dataset_filename, column, cell]


def _embedding_name(store: _SchemaJobStore, value: str) -> list[Any]:
    """Rename a run that the search index holds.

    Args:
        store: The job store.
        value: The text.

    Returns:
        The stored texts.
    """
    with store.engine.begin() as connection:
        # The real table needs the pgvector extension, which the test database can lack.
        connection.execute(
            text("CREATE TABLE job_embeddings (optimization_id text, task_name varchar(255), updated_at timestamptz)")
        )
        connection.execute(text("INSERT INTO job_embeddings VALUES ('run-1')"))
    set_embedding_task_name(store, "run-1", value)
    with store.engine.connect() as connection:
        return [connection.execute(text("SELECT task_name FROM job_embeddings")).scalar_one()]


def _hardening_create(store: _SchemaJobStore, value: str) -> list[Any]:
    """Create a hardening job with the text in its scorer.

    Args:
        store: The job store.
        value: The text.

    Returns:
        The stored and the returned texts.
    """
    body = json.dumps({**_BODY, "scorer": {"metric_code": value}})
    response = _hardening_client(store).post(
        "/hardening/jobs", content=body, headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 201
    with Session(store.engine) as session:
        job = session.scalars(select(HardeningJobModel.job)).one()
    return [job["scorer"]["metric_code"], response.json()["scorer"]["metric_code"]]


def _chat(store: _SchemaJobStore) -> tuple[str, int]:
    """Save alice's chat with one message, and a reply whose background call still runs.

    Args:
        store: The job store.

    Returns:
        The chat's id and the message's id.
    """
    now = datetime.now(UTC)
    call = {"id": "call", "tool": "Task", "status": "done", "payload": {"background": True}}
    with Session(store.engine) as session:
        session.add(
            AgentConversationModel(
                id="chat", username="alice", title="cut", pinned=False, created_at=now, updated_at=now
            )
        )
        session.flush()
        message = AgentMessageModel(conversation_id="chat", role="user", content="hi", created_at=now)
        session.add(message)
        session.flush()
        session.add(
            AgentMessageModel(conversation_id="chat", role="assistant", content="ok", tool_calls=[call], created_at=now)
        )
        session.commit()
        return "chat", message.id


def _chat_titles(store: _SchemaJobStore, value: str) -> list[Any]:
    """Name a new chat with the paid title model, then with a CLI's title.

    Args:
        store: The job store.
        value: The text.

    Returns:
        The answered and the stored titles.
    """
    chat, _ = _chat(store)

    def title() -> Any:
        """Read the stored title, and put the cut title back."""
        with Session(store.engine) as session:
            row = session.scalars(select(AgentConversationModel)).one()
            stored, row.title = row.title, cast(Any, "cut")
            session.commit()
            return stored

    with (
        patch.object(agent_mod, "enforce_llm_balance"),
        patch.object(agent_mod, "_next_prompt_lm", return_value=(object(), None)),
        patch.object(agent_mod, "write_chat_title", return_value=value),
        patch.object(agent_mod, "meter_llm_run"),
    ):
        answered = [_REAL_AI_TITLE(store, "alice", None, chat, "hi", "cut")]
    stored = [title()]

    async def from_cli() -> str:
        """Save the CLI's title."""
        task, on_title = agent_mod._cli_title_task(store, chat, "cut")
        await on_title(value)
        return await task

    answered.append(asyncio.run(from_cli()))
    return [*answered, *stored, title()]


def _chat_ends(store: _SchemaJobStore, value: str) -> list[Any]:
    """Store what comes after a reply: a background report, a notice and the late metadata.

    Args:
        store: The job store.
        value: The text.

    Returns:
        The stored texts.
    """
    chat, message_id = _chat(store)
    end = {"backgroundEnd": "done", "backgroundEndedAt": 1, "backgroundReport": value}
    assert end_background_call(store.engine, chat, "call", end)
    assert add_reply_notice(store.engine, chat, {"text": value})
    agent_mod._save_late_metadata(store, message_id, {"helpers": [{"report": value}]})
    with Session(store.engine) as session:
        message, reply = session.scalars(select(AgentMessageModel).order_by(AgentMessageModel.id)).all()
        calls, meta, late = cast(Any, reply.tool_calls), cast(Any, reply.router_metadata), message.router_metadata
    return [
        calls[0]["payload"]["transcript"][0]["text"],
        meta["notices"][0]["text"],
        cast(Any, late)["helpers"][0]["report"],
    ]


def _chat_tools(store: _SchemaJobStore, value: str) -> list[Any]:
    """Write what the agent's own tools store: a feedback report, a scratch file and the commands of a box.

    Args:
        store: The job store.
        value: The text.

    Returns:
        The stored texts.
    """
    chat, message_id = _chat(store)
    target = FeedbackTarget(store.engine, "alice", chat, message_id)
    record_feedback(target, agent=value, tool_name=value, user_quote=value, summary=value)
    files = ScratchFiles(store.engine, chat)
    files.write("a.txt", value)
    with Session(store.engine) as session:
        session.add(
            ChatWorkspaceModel(id="w", conversation_id=chat, repository="a/b", ref="main", commit="c", box_id="box")
        )
        session.commit()
    workspaces = WorkspaceStore(store.engine, MagicMock(), "alice", chat)
    workspaces.set_commands("w", "box", [{"id": "1", "text": value}])

    def commands() -> Any:
        """Read the stored command's text."""
        with Session(store.engine) as session:
            return session.scalars(select(ChatWorkspaceModel.commands)).one()[0]["text"]

    started = commands()
    saved = SavedWorkspace("w", "a/b", "main", "c")
    workspaces.save(saved, "box", lambda _trees: (saved, set()), lambda: [{"id": "2", "text": value}])
    with Session(store.engine) as session:
        report = session.scalars(select(AgentFeedbackReportModel)).one()
        return [
            report.agent,
            report.tool_name,
            report.user_quote,
            report.summary,
            files.read("a.txt"),
            started,
            commands(),
        ]


def _chat_schedule(store: _SchemaJobStore, value: str) -> list[Any]:
    """Create a schedule, then store the error of its paid run.

    Args:
        store: The job store.
        value: The text.

    Returns:
        The stored texts.
    """
    chat, _ = _chat(store)
    now = datetime.now(UTC)
    new = NewSchedule(value, value, KIND_INTERVAL, "full_access", interval=timedelta(hours=2))
    with Session(store.engine) as session:
        row = create_schedule(session, "alice", chat, new, now)
        row.lease_token = "lease"
        session.add(
            ScheduleRunModel(username="alice", schedule_id=row.id, trigger="schedule", token="lease", created_at=now)
        )
        session.commit()
        assert settle_run(session, row.id, "lease", RunResult(error=value, cents=1), now)
        session.commit()
        return [row.title, row.prompt, row.last_error, session.scalars(select(ScheduleRunModel.error)).one()]


def _runtime_job(store: _SchemaJobStore, value: str) -> list[Any]:
    """Insert a runtime row with a result, then change its result.

    Args:
        store: The job store.
        value: The text.

    Returns:
        The stored texts.
    """
    with Session(store.engine) as session:
        session.add(ArtifactModel(id="a", username="alice", kind="app", title="t"))
        session.commit()
    save = partial(save_runtime_job, store.engine, artifact_id="a", username="alice", request={}, status="done")

    def output() -> Any:
        """Read the stored output."""
        with Session(store.engine) as session:
            return cast(Any, session.scalars(select(ArtifactJobModel.result)).one())["output"]

    job_id = save(result={"output": value})
    inserted = output()
    save(result={"output": value}, job_id=job_id)
    return [inserted, output()]


def _usage_evidence(store: _SchemaJobStore, value: str) -> list[Any]:
    """Write the text with each budget call that stores evidence: extend, pending, settle, reject and release.

    Args:
        store: The job store.
        value: The text.

    Returns:
        The stored texts.
    """
    with Session(store.engine) as session:
        session.add(
            BillingCustomerModel(username="alice", stripe_customer_id="fixture", balance_cents=50, grant_remaining=0)
        )
        session.commit()
    service = BudgetService(engine=store.engine)
    budget = service.create("alice", 50, idempotency_key="b")

    def dispatched(key: str, provider_id: str | None = None) -> str:
        """Reserve and dispatch one sandbox operation.

        Args:
            key: The operation key.
            provider_id: The provider's id of the request, when it gave one.

        Returns:
            The operation id.
        """
        operation = service.reserve(
            budget.id,
            "alice",
            operation_key=key,
            generation=0,
            phase="setup",
            cost_kind="sandbox",
            request_fingerprint="fixture",
            price_snapshot={"version": "fixture-v1"},
            max_cents=10,
        )
        service.mark_dispatched(operation.id, "alice", provider_id)
        return operation.id

    evidence = {"text": value}
    settled = dispatched("settled", "provider-1")
    service.extend_coverage(
        settled, "alice", evidence_key="extended", max_cents=20, max_wallet_cents=20, evidence=evidence
    )
    service.mark_pending(settled, "alice", evidence_key="pending", evidence=evidence)
    service.settle(settled, "alice", evidence_key="settled", actual_cents=2, evidence=evidence)
    service.reject(dispatched("rejected"), "alice", evidence_key="rejected", evidence=evidence)
    released = dispatched("released")
    service.mark_pending(released, "alice")
    service.release_unconfirmed(
        released, "alice", dispatched_before=datetime.now(UTC) + timedelta(minutes=1), reason=value
    )
    with Session(store.engine) as session:
        documents = session.scalars(select(ExecutionUsageEvidenceModel.evidence)).all()
    assert len(documents) == 5
    return [document.get("text", document.get("reason")) for document in documents]


@pytest.mark.parametrize("kind", _TEXTS)
@pytest.mark.parametrize(
    "write",
    [
        _overview,
        _run_events,
        _image_log,
        _staged_dataset,
        _embedding_name,
        _hardening_create,
        _chat_titles,
        _chat_ends,
        _chat_tools,
        _chat_schedule,
        _runtime_job,
        _usage_evidence,
    ],
)
def test_each_write_stores_clean_text(
    store: _SchemaJobStore, write: Callable[[_SchemaJobStore, str], list[Any]], kind: str
) -> None:
    """A NUL goes, half a character becomes ``?``, and correct text stays the same."""
    sent, stored = _TEXTS[kind]
    texts = write(store, sent)
    assert texts == [stored] * len(texts)


def test_a_reject_note_with_a_nul_is_stored(store: _SchemaJobStore) -> None:
    """The note goes to the next draft of the fix (SM-e-1)."""
    client = _hardening_client(store)
    _seed(store.engine, _waiting_fix("j1"))

    body = client.post("/hardening/jobs/j1/fix", json={"approve": False, "note": "שמור 😀\x00."}).json()
    assert body["rounds_detail"][0]["fix_notes"] == ["שמור 😀."]
    assert client.get("/hardening/jobs/j1").json()["rounds_detail"][0]["fix_notes"] == ["שמור 😀."]


@pytest.mark.parametrize("kind", _TEXTS)
def test_an_mcp_run_draft_stores_clean_text(store: _SchemaJobStore, kind: str) -> None:
    """The start and each step of an MCP run draft store their texts clean."""
    sent, stored = _TEXTS[kind]
    with Session(store.engine) as session:
        session.add(UserModel(email=USER, name="Alice Example", password_hash="x"))
        session.commit()
    _seed_token(store.engine, WRITE_TOKEN, "runs:read runs:write", "mg_write")
    app = FastAPI()
    mcp_store = _Store(store.engine)
    mount_remote_mcp(
        app, job_store=mcp_store, get_worker=object, extensions=[partial(register_repo_tools, job_store=mcp_store)]
    )
    # A constrained field refuses half a character, so only the free case dict takes every text.
    name = sent if kind != "half" else stored
    with TestClient(app) as client:
        draft_id = _payload(_call(client, "repo_draft_start", {"objective": "Go.", "name": name}))["draft_id"]
        arguments = {"draft_id": draft_id, "cases": [{"prompt": sent}]}
        call = {"name": "repo_draft_set_data", "arguments": arguments}
        response = client.post(
            MCP_URL,
            headers={
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
                "Authorization": f"Bearer {WRITE_TOKEN}",
            },
            # The client's own encoder refuses half a character; a real caller sends the escape.
            content=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call}),
        )
        assert not response.json()["result"].get("isError"), response.text
    with Session(store.engine) as session:
        spec = session.scalars(select(McpRunDraftModel.spec)).one()
    assert (spec["name"], spec["data"]["cases"]) == (stored, [{"prompt": stored}])


@pytest.fixture
def app_client(store: _SchemaJobStore) -> TestClient:
    """Return alice's client of the real app on the test schema.

    Args:
        store: The job store.

    Returns:
        A client that returns server errors as responses.
    """
    with (
        patch("core.api.app.get_job_store", return_value=store),
        patch("core.api.app.get_worker", return_value=MagicMock()),
    ):
        app = create_app(registry=ServiceRegistry())
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username="alice", role="user", groups=()
    )
    # No ``with``: the lifespan starts sweepers that these writes do not need.
    return TestClient(app, raise_server_exceptions=False)


def _send(client: TestClient, method: str, path: str, body: Any) -> Any:
    """Send a JSON body that can hold half a character, which the client's own encoder refuses.

    Args:
        client: The client.
        method: The HTTP method.
        path: The route.
        body: The body.

    Returns:
        The response.
    """
    return client.request(method, path, content=json.dumps(body), headers={"Content-Type": "application/json"})


def _saved_dataset(client: TestClient, cell: str = "1") -> str:
    """Save a dataset with correct text.

    Args:
        client: The client.
        cell: The only cell; equal datasets share one id.

    Returns:
        The dataset id.
    """
    body = {"name": "d", "dataset": [{"a": cell}], "column_schema": {"column_order": ["a"]}}
    return _send(client, "POST", "/datasets/library", body).json()["dataset"]["id"]


@pytest.mark.parametrize(
    ("method", "field", "kind"),
    [
        *(("POST", field, "nul") for field in ("name", "source", "schema_key", "schema_value")),
        *(("POST", field, "half") for field in ("schema_key", "schema_value", "cell", "column")),
        *(("PUT", field, "nul") for field in ("schema_key", "schema_value")),
        *(("PUT", field, "half") for field in ("schema_key", "schema_value", "cell", "column")),
        ("PATCH", "name", "nul"),
    ],
)
def test_a_dataset_write_refuses_text_that_cannot_be_stored(
    app_client: TestClient, method: str, field: str, kind: str
) -> None:
    """Each dataset write answers 422 before it stores anything (SM-f-2).

    The length limit of a name and a source already refuses half a character.
    """
    dataset_id = _saved_dataset(app_client)
    bad = _TEXTS[kind][0]
    schema = {"schema_key": {"column_roles": {bad: "input"}}, "schema_value": {"column_order": [bad]}}.get(field, {})
    rows = [{bad if field == "column" else "a": bad if field == "cell" else "2"}]
    if method == "POST":
        texts = {field: bad} if field in ("name", "source") else {}
        response = _send(
            app_client, method, "/datasets/library", {"name": "e", "dataset": rows, "column_schema": schema, **texts}
        )
    elif method == "PUT":
        body = {"rows": rows, "column_schema": schema}
        response = _send(app_client, method, f"/datasets/library/{dataset_id}/rows", body)
    else:
        response = _send(app_client, method, f"/datasets/library/{dataset_id}", {"name": bad})

    assert (response.status_code, response.json().get("code")) == (422, "artifacts.text_unstorable"), response.text
    assert [item["name"] for item in app_client.get("/datasets/library").json()["datasets"]] == ["d"]
    assert app_client.get(f"/datasets/library/{dataset_id}/rows").json()["rows"] == [{"a": "1"}]


def test_a_dataset_keeps_correct_text_and_a_nul_in_a_cell(app_client: TestClient) -> None:
    """Correct text stays the same, and rows with a NUL read back as they were sent."""
    good = _TEXTS["correct"][0]
    # A whole character that JSON sends as two escapes is correct text.
    body = {"name": good, "dataset": [{good: "a\x00b"}], "column_schema": {"column_order": [good]}}
    saved = _send(app_client, "POST", "/datasets/library", body)
    assert saved.status_code == 200, saved.text
    dataset = saved.json()["dataset"]
    assert dataset["name"] == good
    read = app_client.get(f"/datasets/library/{dataset['id']}/rows").json()
    assert (read["rows"], read["column_schema"]) == (body["dataset"], body["column_schema"])


@pytest.mark.parametrize("kind", ["nul", "correct"])
def test_a_rename_answers_with_the_name_it_stored(app_client: TestClient, store: _SchemaJobStore, kind: str) -> None:
    """The answer of a rename is the stored name, not the sent one (SM-f-1)."""
    sent, stored = _TEXTS[kind]
    path = f"/optimizations/{_owned_job(store)}/name"
    response = _send(app_client, "PATCH", path, {"name": f" {sent} "})
    assert (response.status_code, response.json()["name"]) == (200, stored)
    with Session(store.engine) as session:
        assert session.scalars(select(JobModel.payload_overview)).one()["name"] == stored


@pytest.mark.parametrize("name", ["\x00", " \x00 ", "  "])
def test_a_rename_refuses_a_name_that_is_empty_when_clean(
    app_client: TestClient, store: _SchemaJobStore, name: str
) -> None:
    """A name of NULs and spaces only does not replace the old name."""
    path = f"/optimizations/{_owned_job(store)}/name"
    assert _send(app_client, "PATCH", path, {"name": name}).status_code == 422
    with Session(store.engine) as session:
        assert session.scalars(select(JobModel.payload_overview)).one()["name"] == "old"


def _owned_job(store: _SchemaJobStore) -> str:
    """Create alice's run with a name.

    Args:
        store: The job store.

    Returns:
        The run id.
    """
    optimization_id = _job(store)
    store.set_payload_overview(optimization_id, {"name": "old", "username": "alice"})
    return optimization_id


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PUT", "/account/agent-instructions", {"instructions": "a\x00"}),
        ("PATCH", "/account/experience", {"intake": {"k": "a\x00"}}),
        ("POST", "/telemetry/events", {"events": [{"name": "e", "properties": {"k": "a\ud83d"}}]}),
        ("POST", "/dashboard/search", {"query": "a\x00"}),
        ("POST", "/optimizations/bulk-pin", {"optimization_ids": ["a\x00"], "value": True}),
        ("POST", "/agent/conversations/bulk-delete", {"ids": ["a\x00"]}),
        ("GET", "/datasets/library/a%00/rows", None),
        ("GET", "/hardening/jobs?draft_id=draft%00", None),
        # An id is not cleaned: two different ids must not become one.
        ("POST", "/hardening/jobs", {**_BODY, "draft_id": "draft\x00"}),
        # The answer repeats the text, so its encoding fails and not a write.
        ("POST", "/usage/storage/staged/bulk-delete", {"ids": ["a\ud83d"]}),
    ],
)
def test_other_routes_refuse_text_that_postgresql_cannot_hold(
    app_client: TestClient, method: str, path: str, body: Any
) -> None:
    """A route with no check of its own answers 422 from the app's error handler, not 500."""
    response = _send(app_client, method, path, body)
    assert (response.status_code, response.json().get("code")) == (422, "artifacts.text_unstorable"), response.text


@pytest.mark.parametrize(
    "statement", [None, "SELECT CAST('x' AS jsonb)", "SELECT CAST('x' AS integer)", "SELECT chr(-1)", "SELECT 1/0"]
)
def test_other_database_errors_stay_a_generic_500(
    app_client: TestClient, store: _SchemaJobStore, statement: str | None
) -> None:
    """Only text that cannot be stored gets the 422: another refused value is a fault of the code."""

    def probe() -> None:
        """Run the statement, or raise the parent class of an encoding error."""
        if statement is None:
            raise ValueError("boom")
        with store.engine.connect() as connection:
            connection.execute(text(statement))

    cast(FastAPI, app_client.app).add_api_route("/__probe", probe)
    assert app_client.get("/__probe").status_code == 500


class _KeptEvents(Transport):
    """A Sentry transport that keeps each envelope and sends nothing."""

    def __init__(self) -> None:
        """Start with no envelope."""
        super().__init__()
        self.payloads: list[tuple[str | None, dict[str, Any]]] = []

    def capture_envelope(self, envelope: Envelope) -> None:
        """Keep the parts of the envelope.

        Args:
            envelope: What the SDK would send.
        """
        self.payloads += [(item.type, item.payload.json or {}) for item in envelope.items]

    def errors(self) -> list[list[tuple[str, str]]]:
        """Return the type and the text of each error in each error event, the cause first."""
        return [
            [(value["type"], value["value"]) for value in payload["exception"]["values"]]
            for kind, payload in self.payloads
            if kind == "event"
        ]


@pytest.fixture
def sentry(monkeypatch: pytest.MonkeyPatch) -> Iterator[_KeptEvents]:
    """Run the real error reporting setup, with a transport that sends nothing.

    Args:
        monkeypatch: Sets the DSN and the transport.

    Yields:
        The transport.
    """
    kept = _KeptEvents()
    before = sentry_sdk.get_global_scope().client
    monkeypatch.setattr(settings, "sentry_dsn", SecretStr("https://key@example.invalid/1"))
    monkeypatch.setattr(settings, "sentry_traces_sample_rate", 1.0)
    monkeypatch.setattr(error_reporting, "_configured", False)
    monkeypatch.setattr(sentry_sdk, "init", partial(sentry_sdk.init, transport=kept))
    # Its own scope, so an event holds no breadcrumb of an earlier test.
    with sentry_sdk.isolation_scope() as scope:
        scope.clear()
        assert error_reporting.configure_error_reporting("backend")
        yield kept
        sentry_sdk.get_client().close(timeout=0)
    sentry_sdk.get_global_scope().set_client(before)


def _served(client: TestClient) -> TestClient:
    """Return a client whose server logs each error that the app raises, as uvicorn does.

    Args:
        client: The client of the app.

    Returns:
        A client of the same app.
    """
    app = client.app

    async def server(scope: Scope, receive: Receive, send: Send) -> None:
        """Run the app, and log its error with the traceback."""
        try:
            await app(scope, receive, send)
        except Exception:
            logging.getLogger("uvicorn.error").exception("Exception in ASGI application\n")
            raise

    return TestClient(server, raise_server_exceptions=False)


def _log_text(caplog: pytest.LogCaptureFixture) -> str:
    """Return every log record of every logger, with its traceback.

    Args:
        caplog: The records.

    Returns:
        The text.
    """
    return "\n".join(logging.Formatter("%(name)s %(message)s").format(record) for record in caplog.records)


def _telemetry(value: str) -> dict[str, Any]:
    """Return a telemetry batch.

    Args:
        value: The text of a property.

    Returns:
        The body.
    """
    return {"events": [{"name": "page_view", "properties": {"k": value}}]}


@pytest.mark.parametrize(
    ("method", "path", "route", "body", "kind"),
    [
        ("PATCH", "/account/experience", None, lambda text: {"intake": {"k": text}}, "nul"),
        ("POST", "/telemetry/events", None, _telemetry, "nul"),
        ("POST", "/telemetry/events", None, _telemetry, "half"),
        ("POST", "/__probe", None, lambda text: text, "nul"),
        ("POST", "/__probe", None, lambda text: text, "half"),
        ("POST", "/__probe/words-in-path", "/__probe/{word}", lambda text: text, "half"),
    ],
    ids=["account-nul", "telemetry-nul", "telemetry-half", "driver-nul", "driver-half", "path-half"],
)
def test_text_that_cannot_be_stored_is_reported_once_without_the_text(
    sentry: _KeptEvents,
    app_client: TestClient,
    store: _SchemaJobStore,
    caplog: pytest.LogCaptureFixture,
    method: str,
    path: str,
    route: str | None,
    body: Callable[[str], Any],
    kind: str,
) -> None:
    """A server or a model can make the text, so the 422 also reports the fault, with no text (SM-g-1, SM-h-1)."""

    def probe(value: Annotated[str, Body()]) -> None:
        """Write the text through the driver."""
        with store.engine.connect() as connection:
            connection.execute(text("SELECT CAST(:value AS text)"), {"value": value})

    cast(FastAPI, app_client.app).add_api_route(route or "/__probe", probe, methods=["POST"])
    with caplog.at_level(logging.DEBUG):
        response = _send(_served(app_client), method, path, body("private-words" + _TEXTS[kind][0]))
    assert (response.status_code, response.json().get("code")) == (422, "artifacts.text_unstorable"), response.text
    [[(name, report)]] = sentry.errors()
    assert name == "RuntimeError"
    assert report.startswith(f"Text that cannot be stored in {method} {route or path} (")
    # The payloads also hold the context, the breadcrumbs, the stack and the trace.
    assert "private-words" not in json.dumps(sentry.payloads)
    logs = _log_text(caplog)
    assert "private-words" not in logs
    assert "uvicorn.error" not in logs
    assert f"core.api.app {report}" in logs


def test_the_refusal_of_text_stays_readable_from_the_web_app(app_client: TestClient) -> None:
    """The browser hides an answer with no CORS header, and refuses one with two."""

    def probe() -> None:
        """Encode half a character."""
        "a\ud83d".encode()

    cast(FastAPI, app_client.app).add_api_route("/__probe", probe)
    origin = settings.cors_origins_list[0]
    response = app_client.get("/__probe", headers={"Origin": origin})
    assert response.status_code == 422
    assert response.headers.get_list("access-control-allow-origin") == [origin]
    assert response.json()["trace_id"] == response.headers["x-request-id"]


def _streamed(error: Callable[[], object]) -> StreamingResponse:
    """Return an answer that fails after its first part.

    Args:
        error: Raises the error.

    Returns:
        The answer.
    """

    def parts() -> Iterator[str]:
        """Send one part, then fail."""
        yield "first"
        error()

    return StreamingResponse(parts())


@pytest.mark.parametrize("place", ["stream", "background"])
def test_an_error_after_the_answer_started_is_reported_once_without_the_text(
    sentry: _KeptEvents, app_client: TestClient, caplog: pytest.LogCaptureFixture, place: str
) -> None:
    """The status is sent, so the server must cut the answer off, and the report still holds no text."""

    def fail() -> None:
        """Encode half a character."""
        "private-words\ud83d".encode()

    def probe() -> Response:
        """Fail in the stream or after the answer."""
        if place == "stream":
            return _streamed(fail)
        return Response("first", background=BackgroundTask(fail))

    cast(FastAPI, app_client.app).add_api_route("/__probe", probe, response_model=None)
    with caplog.at_level(logging.DEBUG):
        assert _served(app_client).get("/__probe").status_code == 200
    report = ("RuntimeError", "Text that cannot be stored in GET /__probe (UnicodeEncodeError)")
    assert sentry.errors() == [[report]]
    assert "private-words" not in json.dumps(sentry.payloads)
    logs = _log_text(caplog)
    assert "private-words" not in logs
    assert "uvicorn.error Exception in ASGI application" in logs


class _Unknown(BaseModel):
    count: int


def _raise(error: BaseException) -> None:
    """Raise the error.

    Args:
        error: The error.
    """
    raise error


_OTHER_ERRORS: dict[str, tuple[Callable[[], object], int, str | None]] = {
    "value": (lambda: int("x"), 500, "ValueError"),
    "pydantic": (lambda: _Unknown.model_validate({"count": "x"}), 500, "ValidationError"),
    "json": (lambda: json.loads("{"), 500, "JSONDecodeError"),
    "database": (lambda: _raise(OperationalError("SELECT 1", {}, Exception("gone"))), 500, "OperationalError"),
    "http": (lambda: _raise(HTTPException(status_code=409, detail="taken")), 409, None),
    "domain": (lambda: _raise(DomainError("dataset.not_found", status=404)), 404, None),
    "request": (lambda: _raise(RequestValidationError([])), 422, None),
}


@pytest.mark.parametrize("started", [False, True], ids=["answer", "stream"])
@pytest.mark.parametrize("name", _OTHER_ERRORS)
def test_other_errors_keep_their_answer_and_their_report(
    sentry: _KeptEvents, app_client: TestClient, name: str, started: bool
) -> None:
    """Each other error keeps its answer, and an unhandled one keeps one report with its own traceback."""
    error, status, reported = _OTHER_ERRORS[name]

    def probe() -> Response:
        """Fail before the answer or in the stream."""
        if started:
            return _streamed(error)
        error()
        return Response()

    cast(FastAPI, app_client.app).add_api_route("/__probe", probe, response_model=None)
    response = app_client.get("/__probe")
    if started:
        assert response.status_code == 200
        # Starlette raises its own error for a handled type, with the first one as the cause.
        [chain] = sentry.errors()
        assert chain[-1][0] == (reported or "RuntimeError")
        return
    assert response.status_code == status
    assert response.json().get("code") != "artifacts.text_unstorable"
    assert [chain[-1][0] for chain in sentry.errors()] == ([reported] if reported else [])
    if reported:
        [event] = [payload for kind, payload in sentry.payloads if kind == "event"]
        frames = event["exception"]["values"][-1]["stacktrace"]["frames"]
        assert "probe" in [frame["function"] for frame in frames]


@pytest.mark.parametrize("bad", ["a\x00", "a\ud83d"], ids=["nul", "half"])
def test_a_bulk_delete_skips_an_id_that_cannot_be_stored(app_client: TestClient, bad: str) -> None:
    """One bad id does not hide which datasets the request deleted."""
    first, last = _saved_dataset(app_client), _saved_dataset(app_client, "2")
    response = _send(app_client, "POST", "/datasets/library/bulk-delete", {"ids": [first, bad, last]})
    assert response.status_code == 200, response.text
    assert response.json()["deleted"] == [first, last]
    assert [item["reason"] for item in response.json()["skipped"]] == ["not_found"]


@pytest.mark.parametrize("kind", _TEXTS)
def test_a_chat_stores_the_message_that_the_model_reads(
    app_client: TestClient, store: _SchemaJobStore, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """A new message, its edit and its retry are stored, and the model reads the stored text (SM-g-2)."""
    sent, stored = _TEXTS[kind]
    with Session(store.engine) as session:
        session.add(UserModel(email="alice", name="Alice Example", password_hash="x"))
        session.add(
            BillingCustomerModel(
                username="alice", stripe_customer_id="fixture", balance_cents=10_000, grant_remaining=0
            )
        )
        session.commit()
    seen: list[dict[str, Any]] = []

    async def turn(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Note what the model reads and answer.

        Args:
            **kwargs: The agent's arguments.

        Yields:
            The end of the turn.
        """
        seen.append(kwargs)
        yield {"event": "done", "data": {"assistant_message": "ok", "model": "m"}}

    monkeypatch.setattr(agent_mod, "run_generalist_agent", turn)
    monkeypatch.setattr(agent_mod, "queue_conversation_embed", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(agent_mod, "_ai_title", lambda *_args, **_kwargs: "")
    end = len(sent)

    def say(message: str, **fields: Any) -> list[tuple[str, Any]]:
        """Send a message whose last character the user did not write.

        Args:
            message: The message.
            **fields: More request fields.

        Returns:
            The stored user messages with their marked places.
        """
        body = {"user_message": message, "wizard_state": {"note": sent}, "trust_mode": "ask", "chat_history": []}
        response = _send(app_client, "POST", "/optimizations/generalist-agent", {**body, **fields})
        assert response.status_code == 200, response.text
        assert "conversation_meta" in response.text
        with Session(store.engine) as session:
            rows = session.scalars(select(AgentMessageModel).where(AgentMessageModel.role == "user")).all()
            return [(row.content, cast(Any, row.router_metadata or {}).get("model_parts")) for row in rows]

    marked = [[len(stored) - 1, len(stored)]]
    assert say(sent, model_parts=[[end - 1, end]]) == [(stored, marked)]
    with Session(store.engine) as session:
        chat = session.scalars(select(AgentConversationModel.id)).one()
    history = [
        {"role": "user", "content": sent, "model_parts": [[end - 1, end]]},
        {"role": "assistant", "content": "ok"},
    ]
    assert say(sent, conversation_id=chat, regenerate=True) == [(stored, None)]
    assert say("2" + sent, conversation_id=chat, edit_user_text=sent) == [("2" + stored, None)]
    assert say(sent, conversation_id=chat, chat_history=history) == [("2" + stored, None), (stored, None)]
    assert [turn["user_message"] for turn in seen] == [stored, stored, "2" + stored, stored]
    assert [list(part) for part in seen[0]["model_parts"]] == marked
    assert seen[-1]["chat_history"][0]["content"] == stored
    assert [list(part) for part in seen[-1]["chat_history"][0]["model_parts"]] == marked
