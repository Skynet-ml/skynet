"""Tests for the artifact bridge routes (SKY-1049).

The routes run on in-memory SQLite with foreign keys on, as in Postgres. The
tests cover the owner check, schema rejection, paging,
column create, a write by a non-owner of the dataset, a write conflict, the
storage limits, the dataset bind and the setup gate of a shared UI
(SKY-1057). The Model block tests (SKY-1050) run the real budget ledger and
dispatch; only the provider is a mock transport.
"""

from __future__ import annotations

import inspect
import json
import re
from unittest.mock import patch

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from ...billing.tests.test_protected_dispatch import CATALOG
from ...config import settings
from ...connectors import dataset_mcp, registry
from ...connectors.base import Entry
from ...connectors.vault import ConnectorVault
from ...i18n_en import ENGLISH_MESSAGES
from ...i18n_keys import I18nKey
from ...local import hosted_link
from ...storage.artifacts import MAX_STORAGE_VALUE_BYTES, SETUP_PENDING, ArtifactJobStore, ArtifactLibraryStore
from ...storage.dataset_library import DatasetBusyError, DatasetLibraryStore, PostgresDatasetBlobStore, row_revision
from ...storage.models import (
    AgentConversationModel,
    ArtifactConnectorGrantModel,
    ArtifactModel,
    Base,
    BillingCustomerModel,
    DatasetShareGrantModel,
    UserModel,
)
from ...storage.remote import RemoteDBJobStore
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import artifact_bridge, artifact_jobs
from ..routers import connectors as connectors_router
from ..routers.artifact_bridge import create_artifact_bridge_router, get_bridge_user
from ..routers.artifacts import create_artifacts_router

_ERROR_CODE = re.compile(r'"(artifacts\.[a-z_]+(?:\.[a-z_]+)*)"')

_ALICE = AuthenticatedUser(username="alice", role="user", groups=())
_BOB = AuthenticatedUser(username="bob", role="user", groups=())
_ROWS = [{"text": f"row {index}", "label": None} for index in range(7)]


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
        """Mount the artifact and bridge routers and seed two chats and two datasets."""
        self.store = _MemStore()
        self.user = _ALICE
        self.app = FastAPI()
        self.app.include_router(create_artifacts_router(job_store=self.store))
        self.app.include_router(create_artifact_bridge_router(job_store=self.store))
        self.app.dependency_overrides[get_authenticated_user] = lambda: self.user
        self.app.state.job_store = self.store

        def _bridge_user(request: Request, artifact_id: str, authorization: str | None = Header(default=None)):
            """Run the real job-token check, and sign in as the switchable user otherwise."""
            if (authorization or "").startswith("Bearer skyj_"):
                return get_bridge_user(request, artifact_id, authorization)
            return self.user

        self.app.dependency_overrides[get_bridge_user] = _bridge_user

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
        self.datasets = DatasetLibraryStore(self.store.engine, PostgresDatasetBlobStore(self.store.engine))
        with Session(self.store.engine) as session:
            session.add(AgentConversationModel(id="chat-a", username="alice", title="a"))
            session.add(AgentConversationModel(id="chat-b", username="bob", title="b"))
            session.commit()
        self.ds_alice = self._save("alice", _ROWS, {"column_order": ["text", "label"]})
        self.ds_bob = self._save("bob", [{"text": "b"}], {})
        with Session(self.store.engine) as session:
            session.add(
                DatasetShareGrantModel(
                    dataset_id=self.ds_bob, grantee_username="alice", role="editor", created_by="bob"
                )
            )
            session.commit()

    def _save(self, owner: str, rows: list[dict], column_schema: dict) -> str:
        """Save rows as a library dataset.

        Args:
            owner: The dataset owner.
            rows: The rows.
            column_schema: The column schema.

        Returns:
            The dataset id.
        """
        staged = self.datasets.stage(rows, column_schema)
        return self.datasets.commit_staged(owner_username=owner, name=owner, source="upload", staged=staged).id

    def artifact(self, dataset_id: str | None = None) -> str:
        """Create an artifact as Alice, optionally bound to a dataset.

        Args:
            dataset_id: The dataset to bind, written straight to the row.

        Returns:
            The artifact id.
        """
        body = {"conversation_id": "chat-a", "kind": "html", "title": "Labels", "content": "<p>"}
        response = self.client.post("/artifacts", json=body)
        assert response.status_code == 201, response.text
        artifact_id = response.json()["id"]
        if dataset_id is not None:
            with Session(self.store.engine) as session:
                session.get(ArtifactModel, artifact_id).dataset_id = dataset_id
                session.commit()
        return artifact_id


@pytest.fixture
def harness() -> _Harness:
    """Build a harness with the bridge router mounted.

    Returns:
        The harness.
    """
    return _Harness()


def test_bridge_routes_carry_no_agent_tag(harness: _Harness) -> None:
    """The bridge serves the page, so the generalist never gets it as a tool."""
    for path, item in harness.app.openapi()["paths"].items():
        if "/bridge" in path:
            for operation in item.values():
                assert "agent" not in operation.get("tags", [])


def test_data_read_pages_rows_with_the_columns(harness: _Harness) -> None:
    """A read returns one page of rows, each with its id and revision, and the column list."""
    artifact_id = harness.artifact(harness.ds_alice)
    response = harness.client.post(f"/artifacts/{artifact_id}/bridge/data/read", json={"limit": 3, "offset": 5})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["columns"] == ["text", "label"]
    assert body["total"] == 7
    assert [row["id"] for row in body["rows"]] == [5, 6]
    assert body["rows"][0]["values"] == _ROWS[5]
    assert body["rows"][0]["rev"] == row_revision(_ROWS[5])
    assert (body["offset"], body["limit"], body["dataset_id"]) == (5, 3, harness.ds_alice)


def test_data_read_does_not_read_the_artifact_content(harness: _Harness) -> None:
    """A bridge data read takes one artifact query and never reads the versions, which can hold 1 MiB each."""
    artifact_id = harness.artifact(harness.ds_alice)
    statements: list[str] = []

    def keep(_conn, _cursor, statement: str, _parameters, _context, _executemany) -> None:
        """Keep the SQL of each statement."""
        statements.append(statement)

    event.listen(harness.store.engine, "before_cursor_execute", keep)
    try:
        response = harness.client.post(f"/artifacts/{artifact_id}/bridge/data/read", json={})
    finally:
        event.remove(harness.store.engine, "before_cursor_execute", keep)
    assert response.status_code == 200, response.text
    assert sum("FROM artifacts" in statement for statement in statements) == 1
    assert not any("artifact_versions" in statement for statement in statements)


def test_storage_read_and_dataset_binding_do_not_read_the_artifact_content(harness: _Harness) -> None:
    """A storage read takes two queries, and neither call reads the versions, which can hold 1 MiB each."""
    artifact_id = harness.artifact()
    storage = f"/artifacts/{artifact_id}/bridge/storage"
    assert harness.client.put(storage, json={"key": "k", "value": [1]}).status_code == 200
    statements: list[str] = []

    def keep(_conn, _cursor, statement: str, _parameters, _context, _executemany) -> None:
        """Keep the SQL of each statement."""
        statements.append(statement)

    event.listen(harness.store.engine, "before_cursor_execute", keep)
    try:
        read = harness.client.get(storage, params={"key": "k"})
        read_count = len(statements)
        bound = harness.client.put(f"/artifacts/{artifact_id}/bridge/dataset", json={"dataset_id": harness.ds_alice})
    finally:
        event.remove(harness.store.engine, "before_cursor_execute", keep)
    assert read.json() == {"key": "k", "found": True, "value": [1]}
    assert read_count == 2
    assert (bound.status_code, bound.json()) == (200, {"dataset_id": harness.ds_alice})
    assert not any("artifact_versions" in statement for statement in statements)
    page = harness.client.post(f"/artifacts/{artifact_id}/bridge/data/read", json={})
    assert page.json()["dataset_id"] == harness.ds_alice


@pytest.mark.parametrize(
    "body",
    [{"limit": 501}, {"limit": 0}, {"offset": -1}, {"limit": "many"}, {"extra": 1}],
)
def test_data_read_rejects_a_bad_body(harness: _Harness, body: dict) -> None:
    """A read above 500 rows, a negative offset or an unknown field is refused."""
    artifact_id = harness.artifact(harness.ds_alice)
    response = harness.client.post(f"/artifacts/{artifact_id}/bridge/data/read", json=body)
    assert response.status_code == 422


def test_data_calls_without_a_bound_dataset_get_no_dataset(harness: _Harness) -> None:
    """An artifact with no dataset gets the typed no-dataset error from read and write."""
    artifact_id = harness.artifact()
    read = harness.client.post(f"/artifacts/{artifact_id}/bridge/data/read", json={})
    write = harness.client.post(
        f"/artifacts/{artifact_id}/bridge/data/write_columns",
        json={"rows": [{"id": 0, "rev": "x", "values": {"label": "a"}}]},
    )
    assert (read.status_code, read.json()["code"]) == (409, "artifacts.bridge.no_dataset")
    assert (write.status_code, write.json()["code"]) == (409, "artifacts.bridge.no_dataset")


def test_data_calls_on_a_deleted_dataset_get_no_dataset(harness: _Harness) -> None:
    """A bound dataset that was deleted reads as no dataset, so the chat can ask for another."""
    artifact_id = harness.artifact(harness.ds_alice)
    assert harness.datasets.delete_dataset(harness.ds_alice)
    read = harness.client.post(f"/artifacts/{artifact_id}/bridge/data/read", json={})
    assert (read.status_code, read.json()["code"]) == (409, "artifacts.bridge.no_dataset")


def test_write_columns_creates_a_column_and_marks_the_first_label(harness: _Harness) -> None:
    """A write sets values, creates a missing column and sets ``first_label_write_at``."""
    artifact_id = harness.artifact(harness.ds_alice)
    response = harness.client.post(
        f"/artifacts/{artifact_id}/bridge/data/write_columns",
        json={"rows": [{"id": 2, "rev": row_revision(_ROWS[2]), "values": {"label": "spam", "score": 0.9}}]},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["written"] == 1
    assert body["created_columns"] == ["score"]
    assert body["columns"] == ["text", "label", "score"]
    assert body["revs"] == {"2": row_revision({"text": "row 2", "label": "spam", "score": 0.9})}
    rows = harness.datasets.get_rows(harness.ds_alice)
    assert len(rows) == 7
    assert rows[2] == {"text": "row 2", "label": "spam", "score": 0.9}
    with Session(harness.store.engine) as session:
        assert session.get(ArtifactModel, artifact_id).first_label_write_at is not None


def test_write_columns_conflict_returns_the_current_value(harness: _Harness) -> None:
    """A row that changed after the read gets a typed conflict with its current value."""
    artifact_id = harness.artifact(harness.ds_alice)
    stale = row_revision(_ROWS[0])
    path = f"/artifacts/{artifact_id}/bridge/data/write_columns"
    first = harness.client.post(path, json={"rows": [{"id": 0, "rev": stale, "values": {"label": "a"}}]})
    assert first.status_code == 200, first.text
    second = harness.client.post(path, json={"rows": [{"id": 0, "rev": stale, "values": {"label": "b"}}]})
    assert second.status_code == 409
    body = second.json()
    assert body["code"] == "artifacts.bridge.conflict"
    assert body["params"]["row_id"] == 0
    assert body["params"]["current"] == {"text": "row 0", "label": "a"}
    assert body["params"]["rev"] == row_revision({"text": "row 0", "label": "a"})
    assert harness.datasets.get_rows(harness.ds_alice)[0]["label"] == "a"


@pytest.mark.parametrize(
    "values", [{"a\x00b": 1}, {"label": "\ud800"}, {"label": {"x": ["bad\x00"]}}, {"label": float("nan")}]
)
def test_write_columns_refuses_unstorable_text_and_writes_nothing(harness: _Harness, values: dict) -> None:
    """A NUL, a lone surrogate or a NaN in a column name or a value gets the typed 422 before any write."""
    artifact_id = harness.artifact(harness.ds_alice)
    # The client's own encoder cannot write a lone surrogate, so the body is ASCII JSON, as a browser sends it.
    response = harness.client.post(
        f"/artifacts/{artifact_id}/bridge/data/write_columns",
        content=json.dumps({"rows": [{"id": 0, "rev": row_revision(_ROWS[0]), "values": values}]}),
        headers={"content-type": "application/json"},
    )
    assert (response.status_code, response.json()["code"]) == (422, "artifacts.text_unstorable")
    assert harness.datasets.get_rows(harness.ds_alice) == _ROWS


def test_write_columns_while_another_write_holds_the_dataset_is_busy(
    harness: _Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write that finds the dataset locked gets a typed 409, so the frame can try again."""
    artifact_id = harness.artifact(harness.ds_alice)

    def busy(*_args: object, **_kwargs: object) -> None:
        """Act as a store whose dataset another write holds.

        Raises:
            DatasetBusyError: Always.
        """
        raise DatasetBusyError

    monkeypatch.setattr(DatasetLibraryStore, "write_columns", busy)
    response = harness.client.post(
        f"/artifacts/{artifact_id}/bridge/data/write_columns",
        json={"rows": [{"id": 0, "rev": row_revision(_ROWS[0]), "values": {"label": "x"}}]},
    )
    assert (response.status_code, response.json()["code"]) == (409, "artifacts.bridge.busy")


def test_write_columns_refuses_too_many_new_columns(harness: _Harness) -> None:
    """One call adds at most 20 new columns; existing columns do not count."""
    artifact_id = harness.artifact(harness.ds_alice)
    path = f"/artifacts/{artifact_id}/bridge/data/write_columns"
    many = {f"c{index}": 1 for index in range(21)}
    response = harness.client.post(path, json={"rows": [{"id": 0, "rev": row_revision(_ROWS[0]), "values": many}]})
    assert (response.status_code, response.json()["code"]) == (422, "artifacts.bridge.too_many_columns")
    assert harness.datasets.get_rows(harness.ds_alice) == _ROWS
    fits = {"text": "t", "label": "l", **{f"c{index}": 1 for index in range(20)}}
    response = harness.client.post(path, json={"rows": [{"id": 0, "rev": row_revision(_ROWS[0]), "values": fits}]})
    assert response.status_code == 200, response.text


def test_write_columns_refuses_a_dataset_above_the_file_cap(harness: _Harness) -> None:
    """A write that takes the stored dataset over the per-file cap gets 413 and writes nothing."""
    artifact_id = harness.artifact(harness.ds_alice)
    with patch.object(settings, "dataset_max_file_bytes", 10):
        response = harness.client.post(
            f"/artifacts/{artifact_id}/bridge/data/write_columns",
            json={"rows": [{"id": 0, "rev": row_revision(_ROWS[0]), "values": {"label": "x" * 1000}}]},
        )
    assert (response.status_code, response.json()["code"]) == (413, "dataset.library.too_large")
    assert harness.datasets.get_rows(harness.ds_alice) == _ROWS


def test_write_columns_that_grows_the_dataset_checks_the_owner_quota(harness: _Harness) -> None:
    """A write that adds bytes goes through the storage quota; over it, nothing is written."""
    artifact_id = harness.artifact(harness.ds_alice)
    with patch.object(harness.store, "get_effective_user_storage_quota", return_value=0):
        response = harness.client.post(
            f"/artifacts/{artifact_id}/bridge/data/write_columns",
            json={"rows": [{"id": 0, "rev": row_revision(_ROWS[0]), "values": {"label": "spam"}}]},
        )
    assert (response.status_code, response.json()["code"]) == (409, "user.storage.quota_exceeded")
    assert harness.datasets.get_rows(harness.ds_alice) == _ROWS


def test_write_by_a_non_owner_of_the_dataset_is_403(harness: _Harness) -> None:
    """An editor grant lets the artifact read the dataset, but only the dataset owner writes."""
    artifact_id = harness.artifact(harness.ds_bob)
    read = harness.client.post(f"/artifacts/{artifact_id}/bridge/data/read", json={})
    assert read.status_code == 200, read.text
    write = harness.client.post(
        f"/artifacts/{artifact_id}/bridge/data/write_columns",
        json={"rows": [{"id": 0, "rev": row_revision({"text": "b"}), "values": {"label": "x"}}]},
    )
    assert (write.status_code, write.json()["code"]) == (403, "dataset.library.forbidden")
    assert harness.datasets.get_rows(harness.ds_bob) == [{"text": "b"}]


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [{"id": 0, "rev": "x", "values": {}}],
        [{"id": -1, "rev": "x", "values": {"a": 1}}],
        [{"id": 0, "rev": "x", "values": {"": 1}}],
        [{"id": 0, "values": {"a": 1}}],
        [{"id": index, "rev": "x", "values": {"a": 1}} for index in range(501)],
    ],
)
def test_write_columns_rejects_a_bad_body(harness: _Harness, rows: list) -> None:
    """No rows, empty values, a negative id, an empty column, no revision or above 500 rows is refused."""
    artifact_id = harness.artifact(harness.ds_alice)
    response = harness.client.post(f"/artifacts/{artifact_id}/bridge/data/write_columns", json={"rows": rows})
    assert response.status_code == 422


def test_every_bridge_route_is_404_for_another_account(harness: _Harness) -> None:
    """Bob cannot use the bridge of Alice's artifact; he gets the artifact 404."""
    artifact_id = harness.artifact(harness.ds_alice)
    harness.user = _BOB
    base = f"/artifacts/{artifact_id}/bridge"
    responses = [
        harness.client.post(f"{base}/data/read", json={}),
        harness.client.post(
            f"{base}/data/write_columns", json={"rows": [{"id": 0, "rev": "x", "values": {"label": "a"}}]}
        ),
        harness.client.get(f"{base}/storage", params={"key": "k"}),
        harness.client.put(f"{base}/storage", json={"key": "k", "value": 1}),
        harness.client.put(f"{base}/dataset", json={"dataset_id": harness.ds_bob}),
    ]
    assert [(r.status_code, r.json()["code"]) for r in responses] == [(404, "artifacts.not_found")] * 5


def test_storage_set_and_get_round_trip(harness: _Harness) -> None:
    """A stored JSON value reads back; an unknown key reads as not found."""
    artifact_id = harness.artifact()
    base = f"/artifacts/{artifact_id}/bridge/storage"
    assert harness.client.get(base, params={"key": "k"}).json() == {"key": "k", "found": False, "value": None}
    put = harness.client.put(base, json={"key": "k", "value": {"seen": [1, 2]}})
    assert put.status_code == 200, put.text
    assert put.json()["bytes_used"] > 0
    assert harness.client.get(base, params={"key": "k"}).json() == {
        "key": "k",
        "found": True,
        "value": {"seen": [1, 2]},
    }


def test_storage_set_above_the_key_limit_is_413(harness: _Harness) -> None:
    """A value above 256 KB gets the typed key-limit error."""
    artifact_id = harness.artifact()
    response = harness.client.put(
        f"/artifacts/{artifact_id}/bridge/storage", json={"key": "k", "value": "x" * MAX_STORAGE_VALUE_BYTES}
    )
    assert (response.status_code, response.json()["code"]) == (413, "artifacts.bridge.storage_key_too_large")


def test_storage_set_above_the_artifact_limit_is_413(harness: _Harness) -> None:
    """Keys above 5 MB in total get the typed artifact-limit error."""
    artifact_id = harness.artifact()
    base = f"/artifacts/{artifact_id}/bridge/storage"
    value = "x" * (MAX_STORAGE_VALUE_BYTES - 10)
    for index in range(20):
        assert harness.client.put(base, json={"key": f"k{index}", "value": value}).status_code == 200
    response = harness.client.put(base, json={"key": "one-more", "value": value})
    assert (response.status_code, response.json()["code"]) == (413, "artifacts.bridge.storage_full")


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_storage_refuses_a_number_postgres_json_cannot_hold(harness: _Harness, value: float) -> None:
    """NaN and Infinity parse as JSON here but not in Postgres, so they get the typed 422."""
    artifact_id = harness.artifact()
    response = harness.client.put(
        f"/artifacts/{artifact_id}/bridge/storage",
        content=json.dumps({"key": "k", "value": value}),
        headers={"content-type": "application/json"},
    )
    assert (response.status_code, response.json()["code"]) == (422, "artifacts.text_unstorable")


@pytest.mark.parametrize("depth", [66, 300, 900])
def test_storage_refuses_a_value_deeper_than_the_bridge_allows(harness: _Harness, depth: int) -> None:
    """A deep value gets the typed 422, not a crash on the save or on every later read.

    The outer array is level 0, so 65 nested arrays reach level 64, the limit the frame also checks.
    """
    artifact_id = harness.artifact()
    response = harness.client.put(
        f"/artifacts/{artifact_id}/bridge/storage",
        content='{"key": "k", "value": ' + "[" * depth + "]" * depth + "}",
        headers={"content-type": "application/json"},
    )
    assert (response.status_code, response.json()["code"]) == (422, "artifacts.text_unstorable")
    deepest = harness.client.put(
        f"/artifacts/{artifact_id}/bridge/storage",
        content='{"key": "k", "value": ' + "[" * 65 + "]" * 65 + "}",
        headers={"content-type": "application/json"},
    )
    assert deepest.status_code == 200, deepest.text
    assert harness.client.get(f"/artifacts/{artifact_id}/bridge/storage", params={"key": "k"}).status_code == 200


@pytest.mark.parametrize("key", ["", "k" * 201])
def test_storage_rejects_a_bad_key(harness: _Harness, key: str) -> None:
    """An empty key or a key above 200 characters is refused."""
    artifact_id = harness.artifact()
    response = harness.client.put(f"/artifacts/{artifact_id}/bridge/storage", json={"key": key, "value": 1})
    assert response.status_code == 422


def test_bind_dataset_needs_the_dataset_owner(harness: _Harness) -> None:
    """The owner binds their own dataset; a shared dataset does not bind."""
    artifact_id = harness.artifact()
    path = f"/artifacts/{artifact_id}/bridge/dataset"
    shared = harness.client.put(path, json={"dataset_id": harness.ds_bob})
    assert (shared.status_code, shared.json()["code"]) == (404, "dataset.library.not_found")
    own = harness.client.put(path, json={"dataset_id": harness.ds_alice})
    assert own.status_code == 200, own.text
    assert own.json() == {"dataset_id": harness.ds_alice}
    read = harness.client.post(f"/artifacts/{artifact_id}/bridge/data/read", json={"limit": 1})
    assert read.json()["total"] == 7


class _Provider:
    """A mock provider that serves the price catalog and answers each call with a fixed cost."""

    def __init__(self) -> None:
        """Start with no recorded calls and a valid catalog."""
        self.posts: list[httpx.Request] = []
        self.timeouts: list[float | None] = []
        self.catalog: httpx.Response | None = None
        self.content = "spam"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        """Answer one request.

        Args:
            request: The request.

        Returns:
            The catalog for a GET, or a chat answer that reports its cost.
        """
        if request.method == "GET":
            return self.catalog or httpx.Response(200, json={"data": CATALOG})
        self.posts.append(request)
        return httpx.Response(
            200,
            # ``json=`` refuses half a character; a real provider sends the escape.
            content=json.dumps(
                {
                    "id": "gen-synthetic",
                    "model": "fixture/text",
                    "choices": [{"message": {"role": "assistant", "content": self.content}}],
                    "usage": {"prompt_tokens": 8, "completion_tokens": 2, "cost": "0.004"},
                }
            ),
            headers={"Content-Type": "application/json"},
        )


@pytest.fixture
def model(harness: _Harness, monkeypatch: pytest.MonkeyPatch) -> _Provider:
    """Fund alice, serve the provider from a mock, and accept the fixture model.

    Args:
        harness: The app.
        monkeypatch: Pytest monkeypatch.

    Returns:
        The mock provider.
    """
    provider = _Provider()
    with Session(harness.store.engine) as session:
        session.add(
            BillingCustomerModel(username="alice", stripe_customer_id="fixture", balance_cents=100, grant_remaining=0)
        )
        session.commit()
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(settings, "openrouter_api_key", SecretStr("synthetic-platform-key"))
    monkeypatch.setattr(settings, "usage_markup", 1.0)
    monkeypatch.setattr(artifact_jobs, "require_known_model", lambda _model: None)
    monkeypatch.setattr(artifact_jobs, "data_policy_for", lambda _username: None)
    monkeypatch.setattr(artifact_jobs, "own_openrouter_key", lambda _engine, _username, _model: None)

    def client(timeout: float | None = None) -> httpx.Client:
        """Send to the mock provider and record the timeout that the route asked for.

        Args:
            timeout: The route's timeout.

        Returns:
            The client.
        """
        provider.timeouts.append(timeout)
        return httpx.Client(transport=httpx.MockTransport(provider), trust_env=False)

    monkeypatch.setattr(artifact_bridge, "_client", client)
    return provider


_CALL = {"model": "fixture/text", "prompt": "label this", "max_tokens": 100}


def test_a_shared_ui_uses_the_bridge_only_after_its_setup_stage(harness: _Harness, model: _Provider) -> None:
    """While the setup stage is pending, data, storage and model calls get the artifact 404; the confirm opens them."""
    artifact_id = harness.artifact(harness.ds_alice)
    with Session(harness.store.engine) as session:
        session.get(ArtifactModel, artifact_id).setup_state = SETUP_PENDING
        session.commit()
    base = f"/artifacts/{artifact_id}/bridge"

    def calls() -> list[httpx.Response]:
        """Call each gated route once.

        Returns:
            The responses: data read, storage set, storage get, budget, model call.
        """
        return [
            harness.client.post(f"{base}/data/read", json={}),
            harness.client.put(f"{base}/storage", json={"key": "k", "value": 1}),
            harness.client.get(f"{base}/storage", params={"key": "k"}),
            harness.client.put(f"{base}/budget", json={"cap_cents": 500}),
            harness.client.post(f"{base}/model/call", json=_CALL),
        ]

    assert [(r.status_code, r.json()["code"]) for r in calls()] == [(404, "artifacts.not_found")] * 5
    assert model.posts == []
    ArtifactLibraryStore(harness.store.engine).confirm_setup("alice", artifact_id, network=False)
    read, stored, got, cap, call = calls()
    assert [r.status_code for r in (read, stored, got, cap, call)] == [200] * 5
    assert (got.json()["value"], call.json()["text"]) == (1, "spam")


def test_the_first_call_asks_for_a_budget_with_a_default_and_an_estimate(harness: _Harness, model: _Provider) -> None:
    """A new artifact answers the first paid call with the budget question and sends nothing paid."""
    artifact_id = harness.artifact()
    response = harness.client.post(f"/artifacts/{artifact_id}/bridge/model/call", json=_CALL)
    assert (response.status_code, response.json()["code"]) == (409, "artifacts.bridge.budget_needed")
    assert response.json()["detail"] == ENGLISH_MESSAGES["artifacts.bridge.budget_needed"]
    params = response.json()["params"]
    assert params["default_cap_cents"] == 500
    assert params["estimate"]["byok"] is False
    assert 0 <= params["estimate"]["low_cents"] <= params["estimate"]["high_cents"]
    assert model.posts == []


def test_after_the_cap_is_set_the_call_runs_and_its_cost_is_metered(harness: _Harness, model: _Provider) -> None:
    """The cap answer lets the next call run with no second question; the spend counts against the cap."""
    artifact_id = harness.artifact()
    cap = harness.client.put(f"/artifacts/{artifact_id}/bridge/budget", json={"cap_cents": 500})
    assert cap.status_code == 200, cap.text
    assert cap.json() == {"cap_cents": 500, "spent_cents": 0}
    response = harness.client.post(f"/artifacts/{artifact_id}/bridge/model/call", json=_CALL)
    assert response.status_code == 200, response.text
    assert response.json() == {"text": "spam", "spent_cents": 1, "cap_cents": 500}
    assert len(model.posts) == 1
    assert model.posts[0].headers["authorization"] == "Bearer synthetic-platform-key"


@pytest.mark.parametrize(
    ("answer", "text"),
    [("ok 😀\ud83d.", "ok 😀?."), ("ok\x00.", "ok."), ("שלום 😀", "שלום 😀")],
    ids=["half", "nul", "good"],
)
def test_a_paid_answer_with_broken_text_still_reaches_the_app(
    harness: _Harness, model: _Provider, answer: str, text: str
) -> None:
    """The user paid for the answer, so half a character in it must not turn it into an error (SM-g-1)."""
    model.content = answer
    artifact_id = harness.artifact()
    harness.client.put(f"/artifacts/{artifact_id}/bridge/budget", json={"cap_cents": 500})
    response = harness.client.post(f"/artifacts/{artifact_id}/bridge/model/call", json=_CALL)
    assert (response.status_code, response.json()) == (200, {"text": text, "spent_cents": 1, "cap_cents": 500})
    assert len(model.posts) == 1


def test_the_cap_stops_the_call_and_a_raise_lets_it_run(harness: _Harness, model: _Provider) -> None:
    """At the cap the call stops with the spend and the cap; only a raise lets it run again."""
    artifact_id = harness.artifact()
    harness.client.put(f"/artifacts/{artifact_id}/bridge/budget", json={"cap_cents": 1})
    stopped = harness.client.post(f"/artifacts/{artifact_id}/bridge/model/call", json=_CALL)
    assert (stopped.status_code, stopped.json()["code"]) == (402, "artifacts.bridge.cap_reached")
    assert stopped.json()["params"] == {"spent_cents": 0, "cap_cents": 1}
    assert model.posts == []
    raised = harness.client.put(f"/artifacts/{artifact_id}/bridge/budget", json={"cap_cents": 501})
    assert raised.json()["cap_cents"] == 501
    assert harness.client.post(f"/artifacts/{artifact_id}/bridge/model/call", json=_CALL).status_code == 200


def test_an_empty_wallet_gets_the_no_credit_error(harness: _Harness, model: _Provider) -> None:
    """With no funds, setting the cap answers the existing insufficient-funds 402."""
    with Session(harness.store.engine) as session:
        session.get(BillingCustomerModel, "alice").balance_cents = 0
        session.commit()
    artifact_id = harness.artifact()
    response = harness.client.put(f"/artifacts/{artifact_id}/bridge/budget", json={"cap_cents": 500})
    assert (response.status_code, response.json()["code"]) == (402, "billing.insufficient_funds")


def test_a_byok_call_spends_nothing_from_the_cap(
    harness: _Harness, model: _Provider, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A caller with an own key pays the provider directly; the cap spend stays at zero.

    The lookup gets the called model, so a key whose allowed models exclude it is not used (SKY-960).
    """
    looked_up: list[str] = []

    def own_key(_engine: object, _username: str, model_id: str) -> str:
        """Record the model the lookup checks and return the own key."""
        looked_up.append(model_id)
        return "own-key"

    monkeypatch.setattr(artifact_jobs, "own_openrouter_key", own_key)
    artifact_id = harness.artifact()
    harness.client.put(f"/artifacts/{artifact_id}/bridge/budget", json={"cap_cents": 1})
    response = harness.client.post(f"/artifacts/{artifact_id}/bridge/model/call", json=_CALL)
    assert response.status_code == 200, response.text
    assert response.json()["spent_cents"] == 0
    assert model.posts[0].headers["authorization"] == "Bearer own-key"
    assert set(looked_up) == {"openrouter/fixture/text"}


def test_the_estimate_makes_no_paid_call(harness: _Harness, model: _Provider) -> None:
    """The estimate reads the free catalog and grows with the rows."""
    artifact_id = harness.artifact()
    path = f"/artifacts/{artifact_id}/bridge/model/estimate"
    one = harness.client.post(path, json={**_CALL, "rows": 1})
    many = harness.client.post(path, json={**_CALL, "rows": 100})
    assert one.status_code == 200, one.text
    assert one.json()["byok"] is False
    assert many.json()["high_cents"] >= one.json()["high_cents"] >= 1
    assert model.posts == []


def test_the_model_routes_need_the_artifact_owner(harness: _Harness, model: _Provider) -> None:
    """Bob gets 404 on each Model block route of alice's artifact."""
    artifact_id = harness.artifact()
    harness.user = _BOB
    responses = [
        harness.client.post(f"/artifacts/{artifact_id}/bridge/model/call", json=_CALL),
        harness.client.post(f"/artifacts/{artifact_id}/bridge/model/estimate", json=_CALL),
        harness.client.put(f"/artifacts/{artifact_id}/bridge/budget", json={"cap_cents": 500}),
    ]
    assert [response.status_code for response in responses] == [404, 404, 404]
    assert model.posts == []


@pytest.mark.parametrize(
    "body",
    [
        {**_CALL, "model": ""},
        {**_CALL, "prompt": ""},
        {**_CALL, "max_tokens": 0},
        {**_CALL, "max_tokens": 4097},
        {**_CALL, "extra": 1},
    ],
)
def test_a_bad_model_call_is_refused(harness: _Harness, model: _Provider, body: dict) -> None:
    """The schema refuses an empty model or prompt, an output limit out of range and extra fields."""
    artifact_id = harness.artifact()
    response = harness.client.post(f"/artifacts/{artifact_id}/bridge/model/call", json=body)
    assert response.status_code == 422


def test_an_unknown_model_is_refused(harness: _Harness, model: _Provider, monkeypatch: pytest.MonkeyPatch) -> None:
    """A model outside the catalog gets the catalog's typed 422 and no provider traffic."""

    def _unknown(_model: str) -> None:
        """Refuse every model.

        Args:
            _model: The model (unused).

        Raises:
            DomainError: Always.
        """
        raise DomainError("models.unknown_model", status=422)

    monkeypatch.setattr(artifact_jobs, "require_known_model", _unknown)
    artifact_id = harness.artifact()
    response = harness.client.post(f"/artifacts/{artifact_id}/bridge/model/call", json=_CALL)
    assert (response.status_code, response.json()["code"]) == (422, "models.unknown_model")
    assert model.posts == []


def test_an_empty_wallet_gets_the_no_credit_error_before_any_cap_question(harness: _Harness, model: _Provider) -> None:
    """With no funds and no budget, the first call answers no credit, not a cap question that cannot succeed."""
    with Session(harness.store.engine) as session:
        session.get(BillingCustomerModel, "alice").balance_cents = 0
        session.commit()
    artifact_id = harness.artifact()
    response = harness.client.post(f"/artifacts/{artifact_id}/bridge/model/call", json=_CALL)
    assert (response.status_code, response.json()["code"]) == (402, "billing.insufficient_funds")
    assert model.posts == []


def test_the_catalog_reads_use_the_short_timeout(harness: _Harness, model: _Provider) -> None:
    """The estimate and the budget question read the free catalog with the short timeout."""
    artifact_id = harness.artifact()
    harness.client.post(f"/artifacts/{artifact_id}/bridge/model/call", json=_CALL)
    harness.client.post(f"/artifacts/{artifact_id}/bridge/model/estimate", json={**_CALL, "rows": 2})
    assert model.timeouts == [artifact_bridge.CATALOG_TIMEOUT_SECONDS] * 2


def test_a_catalog_that_is_not_json_is_a_catalog_failure(harness: _Harness, model: _Provider) -> None:
    """A catalog body that is not JSON gives 502 on the estimate, and a question with no estimate on a call."""
    model.catalog = httpx.Response(200, text="<html>")
    artifact_id = harness.artifact()
    estimated = harness.client.post(f"/artifacts/{artifact_id}/bridge/model/estimate", json={**_CALL, "rows": 2})
    assert (estimated.status_code, estimated.json()["code"]) == (502, "artifacts.bridge.model_failed")
    asked = harness.client.post(f"/artifacts/{artifact_id}/bridge/model/call", json=_CALL)
    assert (asked.status_code, asked.json()["code"]) == (409, "artifacts.bridge.budget_needed")
    assert asked.json()["params"]["estimate"] is None


@pytest.mark.parametrize(
    "catalog",
    [[], {"data": {"id": _CALL["model"], "endpoints": {"x": 1}}}, {"data": {"id": _CALL["model"], "endpoints": [1]}}],
)
def test_a_catalog_with_the_wrong_shape_is_a_catalog_failure(
    harness: _Harness, model: _Provider, catalog: object
) -> None:
    """A JSON catalog of the wrong shape gives 502, a question with no estimate, and nothing paid."""
    model.catalog = httpx.Response(200, json=catalog)
    artifact_id = harness.artifact()
    estimated = harness.client.post(f"/artifacts/{artifact_id}/bridge/model/estimate", json={**_CALL, "rows": 2})
    assert (estimated.status_code, estimated.json()["code"]) == (502, "artifacts.bridge.model_failed")
    asked = harness.client.post(f"/artifacts/{artifact_id}/bridge/model/call", json=_CALL)
    assert (asked.status_code, asked.json()["code"]) == (409, "artifacts.bridge.budget_needed")
    assert asked.json()["params"]["estimate"] is None
    harness.client.put(f"/artifacts/{artifact_id}/bridge/budget", json={"cap_cents": 500})
    called = harness.client.post(f"/artifacts/{artifact_id}/bridge/model/call", json=_CALL)
    assert (called.status_code, called.json()["code"]) == (502, "artifacts.bridge.model_failed")
    assert model.posts == []


def test_a_call_with_a_catalog_that_is_not_json_is_a_provider_failure(harness: _Harness, model: _Provider) -> None:
    """With a budget set, a catalog body that is not JSON gives 502 and sends nothing paid."""
    artifact_id = harness.artifact()
    harness.client.put(f"/artifacts/{artifact_id}/bridge/budget", json={"cap_cents": 500})
    model.catalog = httpx.Response(200, text="<html>")
    response = harness.client.post(f"/artifacts/{artifact_id}/bridge/model/call", json=_CALL)
    assert (response.status_code, response.json()["code"]) == (502, "artifacts.bridge.model_failed")
    assert model.posts == []


class _Connector:
    """A fake connector that records the credential each tool gets."""

    PROVIDER = "kaggle"
    PRUNE_EMPTY_FOLDERS = False

    def __init__(self) -> None:
        """Start with no calls."""
        self.calls: list[tuple[str, str, str]] = []

    def browse(self, secret, location: str, search: str) -> list[Entry]:
        """List one file.

        Args:
            secret: The caller's credential.
            location: The folder ref.
            search: The name filter.

        Returns:
            One entry.
        """
        self.calls.append(("browse", secret.access_token, location))
        return [Entry(ref="data.csv", name="data.csv", kind="file", size=3)]

    def preview(self, secret, ref: str) -> dict:
        """Show the first rows of a file.

        Args:
            secret: The caller's credential.
            ref: The file ref.

        Returns:
            The rows.
        """
        self.calls.append(("preview", secret.access_token, ref))
        return {"columns": [{"name": "a", "type": "int"}], "rows": [{"a": 1}], "num_rows_total": 1, "token": "leak"}


@pytest.fixture
def connector(harness: _Harness, monkeypatch: pytest.MonkeyPatch) -> _Connector:
    """Put a fake Kaggle connector in the registry and connect it for Alice and Bob.

    Args:
        harness: The harness.
        monkeypatch: Pytest monkeypatch.

    Returns:
        The fake connector.
    """
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode()))
    fake = _Connector()
    monkeypatch.setitem(registry.PROVIDERS, "kaggle", fake)
    # Kaggle left the dataset providers (SKY-1321); the fake keeps its slug only as a test name.
    monkeypatch.setattr(dataset_mcp, "PROVIDERS", dataset_mcp.PROVIDERS | {"kaggle"})
    vault = ConnectorVault(harness.store.engine)
    vault.save("alice", "kaggle", access_token="alice-key", auth_method="token", account_label=None)
    vault.save("bob", "kaggle", access_token="bob-key", auth_method="token", account_label=None)
    return fake


_BROWSE = {"connector": "kaggle", "tool": "browse", "args": {"location": ""}}


def _call(harness: _Harness, artifact_id: str, body: dict = _BROWSE) -> httpx.Response:
    """Post one connector call for an artifact.

    Args:
        harness: The harness.
        artifact_id: The artifact.
        body: The call.

    Returns:
        The response.
    """
    return harness.client.post(f"/artifacts/{artifact_id}/bridge/connectors/call", json=body)


def _grant(harness: _Harness, artifact_id: str, connector: str = "kaggle") -> httpx.Response:
    """Allow a connector for an artifact, as the chat card does.

    Args:
        harness: The harness.
        artifact_id: The artifact.
        connector: The connector slug.

    Returns:
        The response.
    """
    return harness.client.put(f"/artifacts/{artifact_id}/bridge/connectors/grant", json={"connector": connector})


def test_the_first_connector_call_asks_for_a_grant_and_runs_nothing(harness: _Harness, connector: _Connector) -> None:
    """With no grant, the call answers a typed grant question with the name and the tool (SKY-1052)."""
    response = _call(harness, harness.artifact())
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "artifacts.bridge.connector_grant_needed"
    assert body["params"] == {"connector": "kaggle", "connector_name": "Kaggle", "tool": "browse"}
    assert connector.calls == []


def test_after_the_allow_the_call_runs_and_the_next_call_asks_nothing(harness: _Harness, connector: _Connector) -> None:
    """The allow keeps a grant; this and later calls run with the caller's credential (SKY-1052)."""
    artifact_id = harness.artifact()
    assert _call(harness, artifact_id).status_code == 409
    assert _grant(harness, artifact_id).json() == {"connector": "kaggle"}
    first = _call(harness, artifact_id)
    assert first.status_code == 200, first.text
    assert first.json() == {
        "result": {"entries": [{"ref": "data.csv", "name": "data.csv", "kind": "file", "size": 3, "modified": None}]}
    }
    second = _call(harness, artifact_id, {"connector": "kaggle", "tool": "preview", "args": {"ref": "data.csv"}})
    assert second.json() == {
        "result": {"columns": [{"name": "a", "type": "int"}], "rows": [{"a": 1}], "num_rows_total": 1}
    }
    assert connector.calls == [("browse", "alice-key", ""), ("preview", "alice-key", "data.csv")]
    assert "alice-key" not in first.text + second.text


def test_on_the_mac_a_connector_call_runs_on_the_hosted_connection(
    harness: _Harness, connector: _Connector, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no credential on the Mac, the page's read tools go through the hosted MCP proxy (SKY-1240)."""
    made: list[tuple[str, dict]] = []
    hosted_engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(hosted_engine)
    ConnectorVault(hosted_engine).save(
        "alice", "kaggle", access_token="alice-key", auth_method="token", account_label=None
    )
    ConnectorVault(harness.store.engine).remove("alice", "kaggle")

    class _ProxyBroker:
        """Stand in for the broker to the hosted proxy; hosted's own dataset broker answers."""

        def __init__(self, url: str, **_kwargs: object) -> None:
            """Keep the proxy URL.

            Args:
                url: The proxy URL.
                **_kwargs: The broker options.
            """
            self.url = url

        def dispatch(self, body: dict):
            """Answer one call as the hosted proxy does, with the credential hosted stores.

            Args:
                body: The JSON-RPC request.

            Returns:
                The JSON-RPC answer.
            """
            made.append((self.url, body["params"]))
            hosted = dataset_mcp.DatasetToolsBroker(
                hosted_engine, "alice", "kaggle", check_admission=lambda: None, reconnect_errors=True
            )
            return hosted.dispatch(body)

    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "hosted_api_url", "https://hosted.test")
    row = {"id": "c-kaggle", "name": "kaggle", "kind": "dataset", "preset": "kaggle", "status": "connected"}
    monkeypatch.setattr(hosted_link, "mcp_connections", lambda _engine, _username: [row])
    monkeypatch.setattr(connectors_router, "McpToolsBroker", _ProxyBroker)
    artifact_id = harness.artifact()
    assert _call(harness, artifact_id).status_code == 409
    assert made == []
    _grant(harness, artifact_id)
    first = _call(harness, artifact_id)
    second = _call(harness, artifact_id, {"connector": "kaggle", "tool": "preview", "args": {"ref": "data.csv"}})
    assert first.json() == {
        "result": {
            "entries": [{"ref": "data.csv", "name": "data.csv", "kind": "file", "size": 3, "modified": None}],
            "truncated": False,
        }
    }
    assert second.json() == {
        "result": {"columns": [{"name": "a", "type": "int"}], "rows": [{"a": 1}], "num_rows_total": 1}
    }
    browse = {"name": "dataset_browse", "arguments": {"path": "", "query": "", "offset": 0}}
    assert made == [
        ("https://hosted.test/v1/mcp/c-kaggle", browse),
        ("https://hosted.test/v1/mcp/c-kaggle", {"name": "dataset_preview", "arguments": {"ref": "data.csv"}}),
    ]
    assert "alice-key" not in first.text + second.text


def test_on_the_mac_a_local_credential_runs_the_call_in_process(
    harness: _Harness, connector: _Connector, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A credential in the Mac's own vault wins over a hosted connection, as before the proxy (SKY-1240)."""

    def no_proxy(*_args: object, **_kwargs: object) -> None:
        """Fail the test if the call goes to the hosted proxy.

        Args:
            *_args: Ignored.
            **_kwargs: Ignored.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError("the call went to the hosted proxy")

    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "hosted_api_url", "https://hosted.test")
    row = {"id": "c-kaggle", "name": "kaggle", "kind": "dataset", "preset": "kaggle", "status": "connected"}
    monkeypatch.setattr(hosted_link, "mcp_connections", lambda _engine, _username: [row])
    monkeypatch.setattr(connectors_router, "McpToolsBroker", no_proxy)
    artifact_id = harness.artifact()
    _grant(harness, artifact_id)

    response = _call(harness, artifact_id)

    assert response.status_code == 200, response.text
    assert connector.calls == [("browse", "alice-key", "")]


def test_a_deny_keeps_nothing_so_the_next_call_asks_again(harness: _Harness, connector: _Connector) -> None:
    """A deny stores no grant, so every later call asks again (SKY-1052)."""
    artifact_id = harness.artifact()
    assert _call(harness, artifact_id).json()["code"] == "artifacts.bridge.connector_grant_needed"
    assert _call(harness, artifact_id).json()["code"] == "artifacts.bridge.connector_grant_needed"
    with Session(harness.store.engine) as session:
        assert session.query(ArtifactConnectorGrantModel).count() == 0


def test_a_grant_covers_one_connector_on_one_artifact(harness: _Harness, connector: _Connector) -> None:
    """A grant on one artifact does not allow another artifact of the same user (SKY-1052)."""
    first, second = harness.artifact(), harness.artifact()
    _grant(harness, first)
    assert _call(harness, first).status_code == 200
    assert _call(harness, second).json()["code"] == "artifacts.bridge.connector_grant_needed"


def test_a_new_version_keeps_the_grant(harness: _Harness, connector: _Connector) -> None:
    """A rewrite of the artifact keeps its grant (SKY-1052)."""
    artifact_id = harness.artifact()
    _grant(harness, artifact_id)
    response = harness.client.post(f"/artifacts/{artifact_id}/rewrite", json={"content": "<p>2</p>"})
    assert response.status_code == 200, response.text
    assert response.json()["latest_version"] == 2
    assert _call(harness, artifact_id).status_code == 200


def test_another_user_gets_no_grant_and_cannot_grant(harness: _Harness, connector: _Connector) -> None:
    """Bob cannot call or grant on Alice's artifact, even with his own connection (SKY-1052)."""
    artifact_id = harness.artifact()
    _grant(harness, artifact_id)
    harness.user = _BOB
    responses = [_call(harness, artifact_id), _grant(harness, artifact_id)]
    assert [(r.status_code, r.json()["code"]) for r in responses] == [(404, "artifacts.not_found")] * 2
    assert connector.calls == []


def test_a_connector_the_user_did_not_connect_is_not_connected_after_the_allow(
    harness: _Harness, connector: _Connector
) -> None:
    """An unconnected connector asks like a connected one, then answers not_connected with its name (SKY-1052)."""
    artifact_id = harness.artifact()
    ConnectorVault(harness.store.engine).remove("alice", "kaggle")
    response = _call(harness, artifact_id)
    assert (response.status_code, response.json()["code"]) == (409, "artifacts.bridge.connector_grant_needed")
    _grant(harness, artifact_id)
    response = _call(harness, artifact_id)
    assert response.status_code == 409
    assert (response.json()["code"], response.json()["params"]) == ("connectors.not_connected", {"provider": "Kaggle"})
    assert connector.calls == []


def test_before_a_grant_the_page_cannot_tell_which_connectors_are_connected(
    harness: _Harness, connector: _Connector, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Before the allow, the route loads no credential and gives one answer, connected or not (SKY-1052)."""
    loads: list[str] = []
    real = artifact_bridge.connector_secret

    def counted(vault: ConnectorVault, username: str, provider: str):
        """Record each credential load, then load it.

        Args:
            vault: The vault.
            username: The account.
            provider: The connector slug.

        Returns:
            The credential.
        """
        loads.append(provider)
        return real(vault, username, provider)

    monkeypatch.setattr(artifact_bridge, "connector_secret", counted)
    artifact_id = harness.artifact()
    connected = _call(harness, artifact_id)
    ConnectorVault(harness.store.engine).remove("alice", "kaggle")
    unconnected = _call(harness, artifact_id)
    assert (connected.status_code, connected.json()) == (unconnected.status_code, unconnected.json())
    assert loads == []


def test_an_unknown_connector_is_404(harness: _Harness, connector: _Connector) -> None:
    """A slug outside the registry is refused on both routes (SKY-1052)."""
    artifact_id = harness.artifact()
    responses = [_call(harness, artifact_id, {**_BROWSE, "connector": "nope"}), _grant(harness, artifact_id, "nope")]
    assert [(r.status_code, r.json()["code"]) for r in responses] == [(404, "connectors.unknown_provider")] * 2


@pytest.mark.parametrize(
    "body",
    [
        {"connector": "kaggle", "tool": "import", "args": {}},
        {"connector": "kaggle", "tool": "browse", "args": {"location": "", "extra": 1}},
        {"connector": "kaggle", "tool": "preview", "args": {}},
        {"connector": "kaggle", "tool": "preview", "args": {"ref": ""}},
        {"connector": "", "tool": "browse"},
        {"connector": "kaggle", "tool": "browse", "secret": "x"},
    ],
)
def test_a_bad_connector_call_is_refused(harness: _Harness, connector: _Connector, body: dict) -> None:
    """A tool outside the allow-list or bad arguments run nothing (SKY-1052)."""
    artifact_id = harness.artifact()
    _grant(harness, artifact_id)
    response = _call(harness, artifact_id, body)
    assert response.status_code == 422
    assert connector.calls == []


def test_an_artifact_delete_removes_its_grants(harness: _Harness, connector: _Connector) -> None:
    """Deleting the artifact deletes its connector grants (SKY-1052)."""
    artifact_id = harness.artifact()
    _grant(harness, artifact_id)
    assert harness.client.delete(f"/artifacts/{artifact_id}").status_code == 204
    with Session(harness.store.engine) as session:
        assert session.query(ArtifactConnectorGrantModel).count() == 0


def test_every_artifact_error_code_has_english_text() -> None:
    """Each artifact code the two routers raise renders English detail, not its raw key."""
    source = inspect.getsource(artifact_bridge) + inspect.getsource(inspect.getmodule(create_artifacts_router))
    codes = set(_ERROR_CODE.findall(source))
    assert {"artifacts.not_found", "artifacts.bridge.cap_reached", "artifacts.update.no_match"} <= codes
    keys = {member.value for member in I18nKey}
    assert sorted(code for code in codes if code not in ENGLISH_MESSAGES or code not in keys) == []


def _job_token(harness: _Harness, artifact_id: str, *, account: bool = True) -> tuple[str, str]:
    """Queue and claim a job of the artifact, as the worker does.

    Args:
        harness: The harness.
        artifact_id: The artifact.
        account: Whether the owner's account row exists.

    Returns:
        The job id and its scoped token.
    """
    with Session(harness.store.engine) as session:
        session.get(ArtifactModel, artifact_id).budget_id = f"budget-{artifact_id}"
        if account and session.get(UserModel, "alice") is None:
            session.add(UserModel(email="alice", name="Alice", password_hash="x"))
        session.commit()
    jobs = ArtifactJobStore(harness.store.engine)
    job = jobs.create("alice", artifact_id, {"kind": "script", "command": "true", "max_seconds": 60})
    claimed = jobs.claim()
    assert claimed is not None
    return job.id, claimed[1]


def test_a_job_token_reaches_its_own_artifact(harness: _Harness) -> None:
    """A running job's token reads and writes the storage of its own artifact as the owner."""
    artifact_id = harness.artifact()
    _, token = _job_token(harness, artifact_id)
    harness.user = _BOB
    headers = {"Authorization": f"Bearer {token}"}
    base = f"/artifacts/{artifact_id}/bridge/storage"
    assert harness.client.put(base, json={"key": "k", "value": 1}, headers=headers).status_code == 200
    harness.user = _ALICE
    assert harness.client.get(base, params={"key": "k"}).json()["value"] == 1


def test_a_job_model_call_counts_in_the_job_cost(harness: _Harness, model: _Provider) -> None:
    """A model call with a job token keeps its usage record on the job, so the job's cost includes it."""
    artifact_id = harness.artifact()
    assert harness.client.put(f"/artifacts/{artifact_id}/bridge/budget", json={"cap_cents": 500}).status_code == 200
    with Session(harness.store.engine) as session:
        session.add(UserModel(email="alice", name="Alice", password_hash="x"))
        session.commit()
    jobs = ArtifactJobStore(harness.store.engine)
    job = jobs.create("alice", artifact_id, {"kind": "script", "command": "true", "max_seconds": 60})
    claimed = jobs.claim()
    assert claimed is not None
    headers = {"Authorization": f"Bearer {claimed[1]}"}
    response = harness.client.post(f"/artifacts/{artifact_id}/bridge/model/call", json=_CALL, headers=headers)
    assert response.status_code == 200, response.text
    assert len(model.posts) == 1
    assert jobs.cost(job.id) == response.json()["spent_cents"] == 1


def test_a_job_token_on_another_artifact_is_403(harness: _Harness) -> None:
    """The token of one artifact's job gets 403 on another artifact of the same owner."""
    own = harness.artifact()
    other = harness.artifact()
    _, token = _job_token(harness, own)
    headers = {"Authorization": f"Bearer {token}"}
    for response in (
        harness.client.get(f"/artifacts/{other}/bridge/storage", params={"key": "k"}, headers=headers),
        harness.client.post(f"/artifacts/{other}/bridge/data/read", json={}, headers=headers),
        harness.client.post(f"/artifacts/{other}/bridge/model/estimate", json={}, headers=headers),
    ):
        assert (response.status_code, response.json()["code"]) == (403, "artifacts.jobs.token_scope")


def test_a_job_token_expires_with_its_job(harness: _Harness) -> None:
    """After the job ends, or with a wrong secret, the token gets 401."""
    artifact_id = harness.artifact()
    job_id, token = _job_token(harness, artifact_id)
    base = f"/artifacts/{artifact_id}/bridge/storage"
    wrong = harness.client.get(base, params={"key": "k"}, headers={"Authorization": f"Bearer {token}x"})
    assert (wrong.status_code, wrong.json()["code"]) == (401, "artifacts.jobs.token_invalid")
    ArtifactJobStore(harness.store.engine).finish(job_id, "completed")
    ended = harness.client.get(base, params={"key": "k"}, headers={"Authorization": f"Bearer {token}"})
    assert (ended.status_code, ended.json()["code"]) == (401, "artifacts.jobs.token_invalid")


def test_a_job_token_of_a_deleted_account_is_401(harness: _Harness) -> None:
    """A job token gets the sign-in's account check: a deleted owner reaches nothing."""
    artifact_id = harness.artifact()
    _, token = _job_token(harness, artifact_id, account=False)
    response = harness.client.get(
        f"/artifacts/{artifact_id}/bridge/storage", params={"key": "k"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert (response.status_code, response.json()["code"]) == (401, "auth.account_not_found")


def test_a_job_token_cannot_reach_the_signed_in_only_routes(harness: _Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A job token is no sign-in: it cannot start or stop jobs, use connectors, or set a budget or dataset."""
    artifact_id = harness.artifact()
    job_id, token = _job_token(harness, artifact_id)
    monkeypatch.setattr(settings, "backend_auth_secret", SecretStr("test-secret"))
    del harness.app.dependency_overrides[get_authenticated_user]
    headers = {"Authorization": f"Bearer {token}"}
    base = f"/artifacts/{artifact_id}/bridge"
    for response in (
        harness.client.post(f"{base}/jobs", json={"kind": "script", "command": "echo"}, headers=headers),
        harness.client.get(f"{base}/jobs", headers=headers),
        harness.client.post(f"{base}/jobs/{job_id}/stop", headers=headers),
        harness.client.post(
            f"{base}/connectors/call", json={"connector": "github", "tool": "t", "arguments": {}}, headers=headers
        ),
        harness.client.put(f"{base}/connectors/grant", json={"connector": "github", "allowed": True}, headers=headers),
        harness.client.put(f"{base}/budget", json={"budget_id": "b"}, headers=headers),
        harness.client.put(f"{base}/dataset", json={"dataset_id": "d"}, headers=headers),
    ):
        assert response.status_code == 401, response.text
    assert ArtifactJobStore(harness.store.engine).get("alice", job_id).status == "running"


def test_the_page_starts_lists_and_stops_only_its_own_jobs(harness: _Harness) -> None:
    """The bridge's jobs calls start a job at once and see only this artifact's jobs."""
    first = harness.artifact()
    second = harness.artifact()
    for artifact_id in (first, second):
        with Session(harness.store.engine) as session:
            session.get(ArtifactModel, artifact_id).budget_id = f"budget-{artifact_id}"
            session.commit()
    started = harness.client.post(f"/artifacts/{first}/bridge/jobs", json={"kind": "script", "command": "echo"})
    assert started.status_code == 202, started.text
    job = started.json()
    assert (job["artifact_id"], job["status"]) == (first, "queued")
    other = harness.client.post(f"/artifacts/{second}/bridge/jobs", json={"kind": "script", "command": "echo"})
    assert [row["id"] for row in harness.client.get(f"/artifacts/{first}/bridge/jobs").json()] == [job["id"]]
    assert harness.client.post(f"/artifacts/{second}/bridge/jobs/{job['id']}/stop").status_code == 404
    stopped = harness.client.post(f"/artifacts/{first}/bridge/jobs/{job['id']}/stop")
    assert stopped.json()["status"] == "stopped"
    assert harness.client.get(f"/artifact-jobs/{other.json()['id']}").status_code == 404
    harness.user = _BOB
    assert harness.client.get(f"/artifacts/{first}/bridge/jobs").status_code == 404
    assert (
        harness.client.post(f"/artifacts/{first}/bridge/jobs", json={"kind": "script", "command": "x"}).status_code
        == 404
    )


def test_a_job_start_on_an_overlong_artifact_id_is_404(harness: _Harness) -> None:
    """An artifact id longer than a UUID cannot exist, so the bridge job start answers 404, not 500."""
    response = harness.client.post(f"/artifacts/{'a' * 37}/bridge/jobs", json={"kind": "script", "command": "echo"})
    assert response.status_code == 404, response.text
