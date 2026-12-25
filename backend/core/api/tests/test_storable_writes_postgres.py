"""Store text that PostgreSQL refuses through each write of the run, hardening and draft paths.

PostgreSQL refuses a NUL and half a character in text and JSONB, and SQLite
accepts both, so only a real database proves these writes. A user, a
repository or a sandbox can send such text, and each write must store it clean.
CI provides a disposable database through ``APP_BUDGET_TEST_DB_URL``; without
it the module is skipped. Each test works in its own schema.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from functools import partial
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from ...config import settings
from ...models.hardening import HardeningJobModel
from ...service_gateway.embedding_pipeline.core import set_embedding_task_name
from ...storage.models import AgentStagedDatasetModel, ImageBuildModel, JobModel, McpRunDraftModel, UserModel
from .. import model_catalog
from ..auth import AuthenticatedUser, get_authenticated_user
from ..model_catalog import CatalogModel, ModelCatalogResponse
from ..remote_mcp import mount_remote_mcp
from ..remote_mcp_repo import register_repo_tools
from ..routers.hardening import create_hardening_router
from .test_hardening_router import _BODY, _seed, _waiting_fix
from .test_remote_mcp import MCP_URL, RESOURCE, USER, WRITE_TOKEN, _call, _payload, _seed_token, _Store
from .test_run_sync_postgres import TEST_DB_URL, _SchemaJobStore

pytestmark = pytest.mark.skipif(
    not TEST_DB_URL or not TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)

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
    ],
)
def test_each_write_stores_clean_text(
    store: _SchemaJobStore, write: Callable[[_SchemaJobStore, str], list[Any]], kind: str
) -> None:
    """A NUL goes, half a character becomes ``?``, and correct text stays the same."""
    sent, stored = _TEXTS[kind]
    texts = write(store, sent)
    assert texts == [stored] * len(texts)


def test_a_reject_note_and_a_draft_id_with_a_nul_are_stored(store: _SchemaJobStore) -> None:
    """The note goes to the next draft of the fix, and the draft id finds its job again (SM-e-1)."""
    client = _hardening_client(store)
    _seed(store.engine, _waiting_fix("j1"))

    body = client.post("/hardening/jobs/j1/fix", json={"approve": False, "note": "שמור 😀\x00."}).json()
    assert body["rounds_detail"][0]["fix_notes"] == ["שמור 😀."]
    assert client.get("/hardening/jobs/j1").json()["rounds_detail"][0]["fix_notes"] == ["שמור 😀."]

    created = client.post("/hardening/jobs", json={**_BODY, "draft_id": "draft\x00-2"})
    assert created.status_code == 201
    latest = client.get("/hardening/jobs", params={"draft_id": "draft\x00-2"})
    assert latest.json()["id"] == created.json()["id"]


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
