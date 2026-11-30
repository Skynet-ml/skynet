"""Tests for the artifact bridge routes (SKY-1049).

The routes run on in-memory SQLite with foreign keys on, as in Postgres. The
tests cover the rollout switch, the owner check, schema rejection, paging,
column create, a write by a non-owner of the dataset, a write conflict, the
storage limits and the dataset bind.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from ...config import settings
from ...registry.core import ServiceRegistry
from ...storage.artifacts import MAX_STORAGE_VALUE_BYTES
from ...storage.dataset_library import DatasetBusyError, DatasetLibraryStore, PostgresDatasetBlobStore, row_revision
from ...storage.models import AgentConversationModel, ArtifactModel, Base, DatasetShareGrantModel
from ...storage.remote import RemoteDBJobStore
from ..app import create_app
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers.artifact_bridge import create_artifact_bridge_router
from ..routers.artifacts import create_artifacts_router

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
def harness(monkeypatch: pytest.MonkeyPatch) -> _Harness:
    """Build a harness with the switch on and the bridge router mounted.

    Args:
        monkeypatch: Pytest monkeypatch.

    Returns:
        The harness.
    """
    monkeypatch.setattr(settings, "artifacts_enabled", True)
    return _Harness()


def test_bridge_routes_are_404_when_the_switch_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """With the switch off, no bridge route exists in the app."""
    monkeypatch.setattr(settings, "artifacts_enabled", False)
    with patch("core.api.app.get_job_store"), patch("core.api.app.get_worker"):
        app = create_app(registry=ServiceRegistry())
    assert [path for path in app.openapi()["paths"] if "/bridge" in path] == []
    client = TestClient(app)
    aid = "a" * 36
    requests = [
        ("POST", f"/artifacts/{aid}/bridge/data/read"),
        ("POST", f"/artifacts/{aid}/bridge/data/write_columns"),
        ("GET", f"/artifacts/{aid}/bridge/storage?key=k"),
        ("PUT", f"/artifacts/{aid}/bridge/storage"),
        ("PUT", f"/artifacts/{aid}/bridge/dataset"),
    ]
    assert [client.request(method, path, json={}).status_code for method, path in requests] == [404] * len(requests)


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
