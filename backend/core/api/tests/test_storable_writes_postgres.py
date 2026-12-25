"""Store text that PostgreSQL refuses through each write of the run, hardening and draft paths.

PostgreSQL refuses a NUL and half a character in text and JSONB, and SQLite
accepts both, so only a real database proves these writes. A user, a
repository or a sandbox can send such text, and each write must store it clean or
refuse it with a 422.
CI provides a disposable database through ``APP_BUDGET_TEST_DB_URL``; without
it the module is skipped. Each test works in its own schema.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from functools import partial
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from ...config import settings
from ...models.hardening import HardeningJobModel
from ...registry.core import ServiceRegistry
from ...service_gateway.embedding_pipeline.core import set_embedding_task_name
from ...storage.models import AgentStagedDatasetModel, ImageBuildModel, JobModel, McpRunDraftModel, UserModel
from .. import model_catalog
from ..app import create_app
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


def _saved_dataset(client: TestClient) -> str:
    """Save a dataset with correct text.

    Args:
        client: The client.

    Returns:
        The dataset id.
    """
    body = {"name": "d", "dataset": [{"a": "1"}], "column_schema": {"column_order": ["a"]}}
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
        ("POST", "/datasets/library/bulk-delete", {"ids": ["a\ud83d"]}),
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
    "statement", ["SELECT CAST('x' AS jsonb)", "SELECT CAST('x' AS integer)", "SELECT chr(-1)", "SELECT 1/0"]
)
def test_other_database_errors_stay_a_generic_500(
    app_client: TestClient, store: _SchemaJobStore, statement: str
) -> None:
    """Only text that cannot be stored gets the 422: another refused value is a fault of the code."""

    def probe() -> None:
        """Run the statement."""
        with store.engine.connect() as connection:
            connection.execute(text(statement))

    cast(FastAPI, app_client.app).add_api_route("/__probe", probe)
    assert app_client.get("/__probe").status_code == 500
