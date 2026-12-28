"""Tests for the connectors router (Hugging Face).

Runs the router against an in-memory SQLite store with every Hugging Face
call mocked at the :mod:`httpx` boundary, so the tests cover the vault
round-trip (ciphertext only, masked views), the token fallback, the OAuth
start/callback/finish steps, and the parquet import path through the library's gated
save.
"""

from __future__ import annotations

import io
import json
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from ...billing import mcp_oauth_client
from ...billing.mcp_broker import McpEndpointAuthError, McpToolRefusalError
from ...billing.model_dispatch import ModelHTTPResult
from ...config import settings
from ...connectors import dataset_mcp, github, langfuse, notion, registry
from ...connectors import huggingface as hf
from ...connectors import oauth as generic_oauth
from ...connectors.base import Credential, Entry
from ...connectors.github_repo import RepoFetchError
from ...connectors.vault import ConnectorVault
from ...local import git_access, hosted_link
from ...storage.dataset_library import DatasetLibraryStore, PostgresDatasetBlobStore
from ...storage.models import Base, McpServerConnectionModel, UserConnectorModel, WebAuthnChallengeModel
from ...storage.remote import RemoteDBJobStore
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import connectors as connectors_router
from ..routers.connectors import create_connectors_router
from ..routers.mcp_connections import create_mcp_connections_router, get_connectors_user
from ..routers.mcp_proxy import approval_required_meta, connector_auth_failure
from ..routers.optimizations import repository as repository_router

_ALICE = AuthenticatedUser(username="alice", role="user", groups=())


class _MemStore(RemoteDBJobStore):
    """In-memory SQLite job store for connector tests (no pgvector)."""

    def __init__(self) -> None:
        """Build an in-memory SQLite engine and create the ORM tables."""
        self._engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self._engine)
        self._session_factory = sessionmaker(bind=self._engine)


def _make_client(user: AuthenticatedUser = _ALICE) -> tuple[TestClient, _MemStore]:
    """Mount the connectors router authed as ``user`` with the error envelope.

    Args:
        user: Identity the auth dependency resolves to for every request.

    Returns:
        A ``(client, store)`` pair sharing one in-memory store.
    """
    store = _MemStore()
    app = FastAPI()
    app.include_router(create_connectors_router(job_store=store))
    app.dependency_overrides[get_authenticated_user] = lambda: user

    @app.exception_handler(DomainError)
    async def _domain_error_handler(_request, exc: DomainError) -> JSONResponse:
        """Mirror the app-level envelope so tests can assert on ``code``."""
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "code": exc.code, "params": exc.params},
        )

    return TestClient(app), store


@pytest.fixture
def vault_key(monkeypatch: pytest.MonkeyPatch) -> str:
    """Configure a throwaway Fernet key for the duration of a test."""
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(key))
    monkeypatch.setattr(settings, "hf_oauth_client_id", None)
    monkeypatch.setattr(settings, "hf_oauth_client_secret", None)
    monkeypatch.setattr(settings, "hf_oauth_redirect_uri", None)
    return key


def _response(status: int, body: Any = None, content: bytes | None = None) -> httpx.Response:
    """Build an httpx response with a request attached (so ``.json()`` works).

    Args:
        status: HTTP status.
        body: JSON body, if any.
        content: Raw bytes body, if any.

    Returns:
        The response.
    """
    request = httpx.Request("GET", "https://huggingface.co/")
    if content is not None:
        return httpx.Response(status, content=content, request=request)
    return httpx.Response(status, json=body, request=request)


def test_list_is_empty_and_reports_oauth_unavailable(vault_key: str) -> None:
    """A fresh user sees the HF provider unlinked with no OAuth button."""
    client, _ = _make_client()
    body = client.get("/connectors").json()
    assert body["connectors"][0] == {
        "provider": "huggingface",
        "connected": False,
        "status": None,
        "account_label": None,
        "auth_method": None,
        "oauth_available": False,
        "connected_at": None,
    }


def test_save_token_verifies_and_stores_ciphertext(vault_key: str) -> None:
    """A pasted token is checked against whoami and never stored in the clear."""
    client, store = _make_client()
    with patch("core.connectors.huggingface.httpx.get", return_value=_response(200, {"name": "alice-hf"})) as get:
        response = client.put("/connectors/huggingface/token", json={"token": "hf_secret"})
    assert response.status_code == 200
    entry = response.json()["connectors"][0]
    assert entry["connected"] is True
    assert entry["account_label"] == "alice-hf"
    assert entry["auth_method"] == "token"
    assert entry["status"] == "connected"
    assert get.call_args.kwargs["headers"]["Authorization"] == "Bearer hf_secret"
    with Session(store.engine) as session:
        row = session.execute(select(UserConnectorModel)).scalar_one()
    assert b"hf_secret" not in row.secret_ciphertext
    assert ConnectorVault(store.engine).resolve("alice", "huggingface").access_token == "hf_secret"


def test_save_token_rejected_by_hub(vault_key: str) -> None:
    """A 401 from whoami surfaces as an invalid-token error and stores nothing."""
    client, _ = _make_client()
    with patch("core.connectors.huggingface.httpx.get", return_value=_response(401, {"error": "bad"})):
        response = client.put("/connectors/huggingface/token", json={"token": "nope"})
    assert response.status_code == 400
    assert response.json()["code"] == "connectors.hf_invalid_token"
    assert client.get("/connectors").json()["connectors"][0]["connected"] is False


def test_save_token_requires_vault_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a vault key the link is refused with 503 before calling HF."""
    monkeypatch.setattr(settings, "byok_vault_key", None)
    client, _ = _make_client()
    with patch("core.connectors.huggingface.httpx.get", return_value=_response(200, {"name": "x"})):
        response = client.put("/connectors/huggingface/token", json={"token": "hf_secret"})
    assert response.status_code == 503
    assert response.json()["code"] == "connectors.vault_not_configured"


def test_delete_is_idempotent(vault_key: str) -> None:
    """Disconnecting twice succeeds both times and leaves the user unlinked."""
    client, _ = _make_client()
    with patch("core.connectors.huggingface.httpx.get", return_value=_response(200, {"name": "alice-hf"})):
        client.put("/connectors/huggingface/token", json={"token": "hf_secret"})
    first = client.delete("/connectors/huggingface")
    second = client.delete("/connectors/huggingface")
    assert first.status_code == second.status_code == 200
    assert second.json()["connectors"][0]["connected"] is False


def test_oauth_start_503_when_unconfigured(vault_key: str) -> None:
    """Starting OAuth without a client id is refused."""
    client, _ = _make_client()
    response = client.post("/connectors/huggingface/oauth/start")
    assert response.status_code == 503
    assert response.json()["code"] == "connectors.hf_oauth_not_configured"


_BOB = AuthenticatedUser(username="bob", role="user", groups=())


def oauth_fragment(response: httpx.Response) -> dict[str, str]:
    """Assert a callback redirect that carries the finish values in the fragment.

    Args:
        response: The callback's response.

    Returns:
        The fragment values, one per key.
    """
    assert response.status_code == 303
    target = urlparse(response.headers["location"])
    assert "error" not in target.query, target.query
    return {key: values[0] for key, values in parse_qs(target.fragment).items()}


def _hf_start(client: TestClient) -> str:
    """Start the Hugging Face sign-in and return the state.

    Args:
        client: The test client.

    Returns:
        The encrypted state from the authorize URL.
    """
    start = client.post("/connectors/huggingface/oauth/start")
    assert start.status_code == 200
    return parse_qs(urlparse(start.json()["authorize_url"]).query)["state"][0]


def _hf_finish(client: TestClient, state: str, code: str = "code-xyz") -> tuple[httpx.Response, Any]:
    """Call the finish route with Hugging Face's token and userinfo calls mocked.

    Args:
        client: The test client.
        state: The state from the callback.
        code: The code from the callback.

    Returns:
        The finish response and the mock of the token call.
    """
    token_body = {"access_token": "at-1", "refresh_token": "rt-1", "expires_in": 28800, "scope": "openid profile"}
    with (
        patch("core.connectors.huggingface.httpx.post", return_value=_response(200, token_body)) as post,
        patch(
            "core.connectors.huggingface.httpx.get",
            return_value=_response(200, {"preferred_username": "alice-hf"}),
        ),
    ):
        response = client.post("/connectors/huggingface/oauth/finish", json={"state": state, "code": code})
    return response, post


def test_oauth_start_and_finish_link_the_account(vault_key: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The callback only forwards the code; the signed-in finish stores the tokens."""
    monkeypatch.setattr(settings, "hf_oauth_client_id", "client-123")
    monkeypatch.setattr(settings, "app_public_url", "https://app.example")
    client, store = _make_client()
    assert client.get("/connectors").json()["connectors"][0]["oauth_available"] is True

    start = client.post("/connectors/huggingface/oauth/start")
    assert start.status_code == 200
    url = urlparse(start.json()["authorize_url"])
    assert url.netloc == "huggingface.co"
    query = parse_qs(url.query)
    assert query["client_id"] == ["client-123"]
    assert query["code_challenge_method"] == ["S256"]
    assert query["redirect_uri"] == ["http://testserver/connectors/huggingface/oauth/callback"]
    state = query["state"][0]
    payload = hf.parse_state(state)
    assert payload["u"] == "alice"

    with patch("core.connectors.huggingface.httpx.post") as never:
        callback = client.get(
            "/connectors/huggingface/oauth/callback",
            params={"code": "code-xyz", "state": state},
            follow_redirects=False,
        )
    never.assert_not_called()
    assert callback.headers["location"].startswith("https://app.example/?settings=connectors#")
    assert oauth_fragment(callback) == {
        "oauth_flow": "connector:huggingface",
        "oauth_state": state,
        "oauth_code": "code-xyz",
    }
    assert client.get("/connectors").json()["connectors"][0]["connected"] is False
    assert ConnectorVault(store.engine).resolve("alice", "huggingface") is None

    finish, post = _hf_finish(client, state)
    assert finish.status_code == 200, finish.text
    assert finish.json()["connectors"][0]["connected"] is True
    form = post.call_args.kwargs["data"]
    assert form["code"] == "code-xyz"
    assert form["code_verifier"] == payload["v"]
    assert form["client_id"] == "client-123"
    assert "client_secret" not in form

    entry = client.get("/connectors").json()["connectors"][0]
    assert entry["connected"] is True
    assert entry["auth_method"] == "oauth"
    assert entry["account_label"] == "alice-hf"
    secret = ConnectorVault(store.engine).resolve("alice", "huggingface")
    assert secret.access_token == "at-1"
    assert secret.refresh_token == "rt-1"
    assert secret.expires_at is not None


def test_oauth_finish_by_another_user_is_refused(vault_key: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A state that Alice started cannot link a Hugging Face account to Bob."""
    monkeypatch.setattr(settings, "hf_oauth_client_id", "client-123")
    client, store = _make_client()
    state = _hf_start(client)
    client.app.dependency_overrides[get_authenticated_user] = lambda: _BOB
    finish, post = _hf_finish(client, state)
    assert finish.status_code == 403
    assert finish.json()["code"] == "connectors.hf_oauth_state_invalid"
    post.assert_not_called()
    vault = ConnectorVault(store.engine)
    assert vault.resolve("bob", "huggingface") is None
    assert vault.resolve("alice", "huggingface") is None


def test_oauth_finish_needs_a_signed_in_caller(vault_key: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a bearer token the finish route answers 401 and trades nothing."""
    monkeypatch.setattr(settings, "hf_oauth_client_id", "client-123")
    client, store = _make_client()
    state = _hf_start(client)
    client.app.dependency_overrides.pop(get_authenticated_user)
    finish, post = _hf_finish(client, state)
    assert finish.status_code == 401
    post.assert_not_called()
    assert ConnectorVault(store.engine).resolve("alice", "huggingface") is None


def test_oauth_finish_refuses_a_bad_expired_or_used_state(vault_key: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A forged or expired state never reaches Hugging Face; a used code is refused there."""
    monkeypatch.setattr(settings, "hf_oauth_client_id", "client-123")
    client, store = _make_client()

    forged, post = _hf_finish(client, "garbage")
    assert forged.status_code == 400
    assert forged.json()["code"] == "connectors.hf_oauth_state_invalid"
    post.assert_not_called()

    state = _hf_start(client)
    with patch("cryptography.fernet.time.time", return_value=time.time() + 3600):
        expired, post = _hf_finish(client, state)
    assert expired.status_code == 400
    assert expired.json()["code"] == "connectors.hf_oauth_state_invalid"
    post.assert_not_called()

    first, _ = _hf_finish(client, state)
    assert first.status_code == 200
    with patch(
        "core.connectors.huggingface.httpx.post",
        return_value=_response(400, {"error": "invalid_grant"}),
    ):
        reused = client.post("/connectors/huggingface/oauth/finish", json={"state": state, "code": "code-xyz"})
    assert reused.status_code == 400
    assert reused.json()["code"] == "connectors.hf_oauth_failed"
    assert ConnectorVault(store.engine).resolve("alice", "huggingface").access_token == "at-1"


def test_oauth_callback_without_a_code_redirects_with_error(vault_key: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A declined sign-in bounces back with an error code and no fragment."""
    monkeypatch.setattr(settings, "hf_oauth_client_id", "client-123")
    monkeypatch.setattr(settings, "app_public_url", "https://app.example")
    client, _ = _make_client()
    callback = client.get(
        "/connectors/huggingface/oauth/callback",
        params={"error": "access_denied", "state": "s"},
        follow_redirects=False,
    )
    assert callback.status_code == 303
    assert callback.headers["location"] == (
        "https://app.example/?settings=connectors&connector_error=connectors.hf_oauth_failed"
    )


def test_expired_oauth_token_is_refreshed_before_use(vault_key: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A stale access token is exchanged for a fresh one via the refresh grant."""
    monkeypatch.setattr(settings, "hf_oauth_client_id", "client-123")
    client, store = _make_client()
    ConnectorVault(store.engine).save(
        "alice",
        "huggingface",
        access_token="old",
        auth_method="oauth",
        account_label="alice-hf",
        refresh_token="rt-1",
        expires_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    with (
        patch(
            "core.connectors.huggingface.httpx.post",
            return_value=_response(200, {"access_token": "new", "refresh_token": "rt-2", "expires_in": 3600}),
        ),
        patch("core.connectors.huggingface.httpx.get", return_value=_response(200, [])) as get,
    ):
        response = client.get("/connectors/huggingface/datasets", params={"search": "squad"})
    assert response.status_code == 200
    assert get.call_args.kwargs["headers"]["Authorization"] == "Bearer new"
    assert ConnectorVault(store.engine).resolve("alice", "huggingface").refresh_token == "rt-2"


def test_search_maps_hub_results(vault_key: str) -> None:
    """Hub search works anonymously and trims each hit to the compact shape."""
    client, _ = _make_client()
    hub = [{"id": "rajpurkar/squad", "author": "rajpurkar", "downloads": 12, "likes": 3, "gated": "auto"}]
    with patch("core.connectors.huggingface.httpx.get", return_value=_response(200, hub)) as get:
        response = client.get("/connectors/huggingface/datasets", params={"search": "squad", "limit": 5})
    assert response.status_code == 200
    assert response.json() == {
        "datasets": [
            {
                "id": "rajpurkar/squad",
                "author": "rajpurkar",
                "downloads": 12,
                "likes": 3,
                "private": False,
                "gated": True,
                "last_modified": None,
            }
        ]
    }
    assert "Authorization" not in get.call_args.kwargs["headers"]
    assert get.call_args.kwargs["params"]["search"] == "squad"


def test_splits_merge_sizes_and_404_unknown_dataset(vault_key: str) -> None:
    """Splits carry viewer sizes; an unknown repo maps to 404."""
    client, _ = _make_client()

    def fake_get(url: str, **kwargs: Any) -> httpx.Response:
        if url.endswith("/splits"):
            return _response(200, {"splits": [{"config": "default", "split": "train"}]})
        return _response(
            200,
            {
                "size": {
                    "splits": [{"config": "default", "split": "train", "num_rows": 7, "num_bytes_parquet_files": 99}]
                }
            },
        )

    with patch("core.connectors.huggingface.httpx.get", side_effect=fake_get):
        response = client.get("/connectors/huggingface/datasets/owner/name/splits")
    assert response.json() == {"splits": [{"config": "default", "split": "train", "num_rows": 7, "num_bytes": 99}]}

    with patch("core.connectors.huggingface.httpx.get", return_value=_response(404, {"error": "missing"})):
        response = client.get("/connectors/huggingface/datasets/owner/missing/splits")
    assert response.status_code == 404
    assert response.json()["code"] == "connectors.hf_dataset_not_found"
    assert response.json()["params"]["repo_id"] == "owner/missing"


def test_preview_flattens_types_and_image_cells(vault_key: str) -> None:
    """Preview rows come back JSON-friendly with viewer image assets as URLs."""
    client, _ = _make_client()
    viewer = {
        "features": [
            {"name": "question", "type": {"_type": "Value", "dtype": "string"}},
            {"name": "image", "type": {"_type": "Image"}},
        ],
        "rows": [
            {"row_idx": 0, "row": {"question": "q", "image": {"src": "https://x/img.png", "height": 1, "width": 1}}}
        ],
        "num_rows_total": 42,
    }
    with patch("core.connectors.huggingface.httpx.get", return_value=_response(200, viewer)):
        response = client.get(
            "/connectors/huggingface/datasets/owner/name/preview", params={"config": "default", "split": "train"}
        )
    assert response.json() == {
        "columns": [{"name": "question", "type": "string"}, {"name": "image", "type": "Image"}],
        "rows": [{"question": "q", "image": "https://x/img.png"}],
        "num_rows_total": 42,
    }


def _parquet_bytes(rows: list[dict[str, Any]]) -> bytes:
    """Serialise rows to an in-memory parquet file.

    Args:
        rows: Row dicts sharing one schema.

    Returns:
        The parquet bytes.
    """
    buffer = io.BytesIO()
    pq.write_table(pa.Table.from_pylist(rows), buffer)
    return buffer.getvalue()


class _StreamCtx:
    """Minimal stand-in for ``httpx.stream`` yielding fixed bytes."""

    def __init__(self, payload: bytes) -> None:
        """Remember the bytes to stream.

        Args:
            payload: Body to yield.
        """
        self._payload = payload
        self.status_code = 200

    def __enter__(self) -> _StreamCtx:
        """Enter the context, returning the fake response."""
        return self

    def __exit__(self, *_exc: object) -> None:
        """Leave the context."""

    def iter_bytes(self):
        """Yield the body in one chunk."""
        yield self._payload


def test_import_saves_split_to_library(vault_key: str) -> None:
    """A parquet-backed split lands in the library with source ``huggingface``."""
    client, store = _make_client()
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8
    payload = _parquet_bytes(
        [
            {"question": "What is 2+2?", "answer": "4", "image": {"bytes": png, "path": "a.png"}},
            {"question": "Capital of France?", "answer": "Paris", "image": {"bytes": None, "path": "b.png"}},
        ]
    )
    parquet_listing = {
        "parquet_files": [
            {"config": "default", "split": "train", "url": "https://huggingface.co/x/0.parquet", "size": len(payload)},
            {"config": "default", "split": "test", "url": "https://huggingface.co/x/1.parquet", "size": 5},
        ]
    }
    with (
        patch("core.connectors.huggingface.httpx.get", return_value=_response(200, parquet_listing)),
        patch("core.connectors.huggingface.httpx.stream", return_value=_StreamCtx(payload)) as stream,
    ):
        response = client.post(
            "/connectors/huggingface/import",
            json={"repo_id": "owner/name", "config": "default", "split": "train"},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["deduplicated"] is False
    assert body["dataset"]["source"] == "huggingface"
    assert body["dataset"]["name"] == "owner/name · train"
    assert body["dataset"]["row_count"] == 2
    assert body["dataset"]["column_count"] == 3
    assert stream.call_count == 1

    with Session(store.engine) as session:
        assert session.execute(select(UserConnectorModel)).first() is None
    rows, schema = _library_rows(store, body["dataset"]["id"])
    assert rows[0]["question"] == "What is 2+2?"
    assert rows[0]["image"].startswith("data:image/png;base64,")
    assert rows[1]["image"] == "b.png"
    assert schema["column_order"] == ["question", "answer", "image"]
    assert schema["column_kinds"] == {"image": "image"}


def _library_rows(store: _MemStore, dataset_id: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Read a saved dataset's rows and schema straight from the library store.

    Args:
        store: The in-memory store.
        dataset_id: Id of the saved dataset.

    Returns:
        ``(rows, column_schema)``.
    """
    library = DatasetLibraryStore(store.engine, PostgresDatasetBlobStore(store.engine))
    record = library.get_dataset(dataset_id)
    assert record is not None
    rows = library.get_rows(dataset_id)
    assert rows is not None
    return rows, record.column_schema


def test_import_refuses_oversized_split_before_download(vault_key: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A split whose parquet files dwarf the file cap is refused with 413 up front."""
    monkeypatch.setattr(settings, "dataset_max_file_bytes", 1000)
    client, _ = _make_client()
    listing = {
        "parquet_files": [
            {"config": "default", "split": "train", "url": "https://huggingface.co/x/0.parquet", "size": 5000}
        ]
    }
    with (
        patch("core.connectors.huggingface.httpx.get", return_value=_response(200, listing)),
        patch("core.connectors.huggingface.httpx.stream") as stream,
    ):
        response = client.post(
            "/connectors/huggingface/import",
            json={"repo_id": "owner/name", "config": "default", "split": "train"},
        )
    stream.assert_not_called()
    assert response.status_code == 413
    assert response.json()["code"] == "connectors.hf_import_too_large"


def test_normalize_cell_handles_bytes_dates_and_nesting() -> None:
    """Cell coercion covers the parquet value types the library can't store raw."""
    stamp = datetime(2024, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert hf.normalize_cell({"a": [b"\x00\x01", stamp]}) == {"a": ["AAE=", stamp.isoformat()]}
    assert hf.normalize_cell(json.loads("null")) is None


def _connection_kinds(store: _MemStore) -> list[tuple[str, str, str | None]]:
    """Read alice's MCP connections.

    Args:
        store: The test store.

    Returns:
        ``(name, kind, preset)`` for each connection.
    """
    with Session(store.engine) as session:
        rows = session.execute(select(McpServerConnectionModel).filter_by(username="alice")).scalars()
        return sorted((row.name, row.kind, row.preset) for row in rows)


def test_link_and_unlink_add_and_remove_the_dataset_connection(vault_key: str) -> None:
    """Add one dataset connection when the user links Hugging Face, and delete it on disconnect."""
    client, store = _make_client()
    with patch("core.connectors.huggingface.httpx.get", return_value=_response(200, {"name": "alice-hf"})):
        client.put("/connectors/huggingface/token", json={"token": "hf_secret"})
        client.put("/connectors/huggingface/token", json={"token": "hf_secret"})
    linked = _connection_kinds(store)
    client.delete("/connectors/huggingface")

    assert linked == [("huggingface", "dataset", "huggingface")]
    assert _connection_kinds(store) == []


@pytest.fixture
def bound_store(vault_key: str) -> Any:
    """Mount the router and bind the MCP connection store to its engine.

    Yields:
        The client and the store.
    """
    client, store = _make_client()
    mcp_oauth_client.configure_mcp_connections(store.engine)
    yield client, store
    mcp_oauth_client.configure_mcp_connections(None)


def _approvals(store: _MemStore, name: str) -> dict[str, str]:
    """Read the tool modes of one of alice's MCP connections.

    Args:
        store: The test store.
        name: The connection name.

    Returns:
        The tool modes.
    """
    with Session(store.engine) as session:
        row = session.execute(select(McpServerConnectionModel).filter_by(username="alice", name=name)).scalar_one()
        return dict(row.tool_approvals or {})


def test_a_reconnect_keeps_the_dataset_tool_modes_that_the_user_set(bound_store: Any) -> None:
    """Keep ``prompt`` for a dataset tool when the user saves a new credential for a linked provider."""
    client, store = bound_store
    with patch("core.connectors.huggingface.httpx.get", return_value=_response(200, {"name": "alice-hf"})):
        client.put("/connectors/huggingface/token", json={"token": "hf_secret"})
        first = _approvals(store, "huggingface")
        (connection_id,) = [view.id for view in mcp_oauth_client.list_connections("alice")]
        assert mcp_oauth_client.set_tool_approval("alice", connection_id, "dataset_read", "prompt")
        client.put("/connectors/huggingface/token", json={"token": "hf_new_secret"})

    assert first == dict.fromkeys(("dataset_browse", "dataset_preview", "dataset_read"), "auto")
    assert _approvals(store, "huggingface") == {"dataset_browse": "auto", "dataset_preview": "auto"}


def test_unlink_keeps_a_remote_connection_of_the_provider(vault_key: str) -> None:
    """Keep the user's remote Hugging Face MCP connection when the user unlinks the connector."""
    client, store = _make_client()
    with Session(store.engine) as session:
        session.add(
            McpServerConnectionModel(
                username="alice",
                name="hf-mcp",
                title="hf-mcp",
                preset="huggingface",
                server_url="https://huggingface.co/mcp",
                status="connected",
                tool_approvals={},
            )
        )
        session.commit()
    with patch("core.connectors.huggingface.httpx.get", return_value=_response(200, {"name": "alice-hf"})):
        client.put("/connectors/huggingface/token", json={"token": "hf_secret"})
    client.delete("/connectors/huggingface")

    assert _connection_kinds(store) == [("hf-mcp", "remote", "huggingface")]


def test_deleting_the_remote_connection_keeps_the_dataset_tool_modes(bound_store: Any) -> None:
    """A dataset tool on ``auto`` through the remote row default stays ``auto`` on the new dataset connection."""
    client, store = bound_store
    _with_mcp_routes(client)
    with Session(store.engine) as session:
        session.add(
            McpServerConnectionModel(
                username="alice",
                name="hf-mcp",
                title="hf-mcp",
                preset="huggingface",
                server_url="https://huggingface.co/mcp",
                status="connected",
                tool_approvals={mcp_oauth_client.DEFAULT_MODE_KEY: "auto"},
            )
        )
        session.commit()
    ConnectorVault(store.engine).save(
        "alice", "huggingface", access_token="hf", auth_method="token", account_label=None
    )
    (remote,) = mcp_oauth_client.list_connections("alice")
    assert mcp_oauth_client.set_tool_approval("alice", remote.id, "dataset_read", "auto")
    assert mcp_oauth_client.set_tool_approval("alice", remote.id, "dataset_browse", "prompt")

    assert client.delete(f"/mcp/connections/{remote.id}").status_code == 204

    assert _approvals(store, "huggingface") == {
        "dataset_browse": "prompt",
        "dataset_preview": "auto",
        "dataset_read": "auto",
    }


def _with_mcp_routes(client: TestClient) -> None:
    """Mount the MCP connection routes on the connectors test app, for the same caller.

    Args:
        client: A client from :func:`_make_client`.
    """
    app = client.app
    assert isinstance(app, FastAPI)
    app.include_router(create_mcp_connections_router())
    _as(client, _ALICE)


def _as(client: TestClient, user: AuthenticatedUser) -> None:
    """Make every route of the test app answer as ``user``.

    Args:
        client: The test client.
        user: The caller.
    """
    app = client.app
    assert isinstance(app, FastAPI)
    app.dependency_overrides[get_authenticated_user] = lambda: user
    app.dependency_overrides[get_connectors_user] = lambda: user


def _handle(callback: httpx.Response) -> tuple[str, str]:
    """Read the connection id and the one-time handle from a web sign-in callback redirect.

    Args:
        callback: The provider callback answer.

    Returns:
        The connection id and the handle.
    """
    assert callback.status_code == 303
    location = urlparse(callback.headers["location"])
    assert location.netloc == "app.example"
    query = parse_qs(location.query)
    assert (query["settings"], query["mcp"]) == (["connectors"], ["authorized"])
    return query["connection"][0], parse_qs(location.fragment)["handle"][0]


def test_an_oauth_dataset_preset_connects_through_the_provider_callback(
    bound_store: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sign in to Hugging Face from ``POST /mcp/connections``; only the owner's finish keeps the token (SKY-1240)."""
    monkeypatch.setattr(settings, "hf_oauth_client_id", "client-123")
    monkeypatch.setattr(settings, "app_public_url", "https://app.example")
    client, store = bound_store
    _with_mcp_routes(client)

    started = client.post("/mcp/connections", json={"kind": "dataset", "preset": "huggingface"})

    assert started.status_code == 200, started.text
    body = started.json()
    url = urlparse(body["authorize_url"])
    assert url.netloc == "huggingface.co"
    assert parse_qs(url.query)["redirect_uri"] == ["http://testserver/connectors/huggingface/oauth/callback"]
    assert (body["connection"]["kind"], body["connection"]["preset"]) == ("dataset", "huggingface")
    assert body["connection"]["status"] == "pending"
    state = parse_qs(url.query)["state"][0]
    with patch("core.connectors.huggingface.httpx.post") as never:
        callback = client.get(
            "/connectors/huggingface/oauth/callback",
            params={"code": "code-xyz", "state": state},
            follow_redirects=False,
        )
    never.assert_not_called()
    connection_id, handle = _handle(callback)
    assert connection_id == body["connection"]["id"]
    assert "code-xyz" not in callback.headers["location"]

    legacy, post = _hf_finish(client, state)
    assert (legacy.status_code, legacy.json()["code"]) == (400, "connectors.hf_oauth_state_invalid")
    post.assert_not_called()

    _as(client, _BOB)
    stolen = client.post(f"/mcp/connections/{connection_id}/finish", json={"handle": handle})
    assert (stolen.status_code, stolen.json()["code"]) == (404, "mcp_connection.not_found")
    _as(client, _ALICE)

    token_body = {"access_token": "at-1", "refresh_token": "rt-1", "expires_in": 28800, "scope": "openid"}
    with (
        patch("core.connectors.huggingface.httpx.post", return_value=_response(200, token_body)) as post,
        patch("core.connectors.huggingface.httpx.get", return_value=_response(200, {"preferred_username": "a-hf"})),
    ):
        finished = client.post(f"/mcp/connections/{connection_id}/finish", json={"handle": handle})
        reused = client.post(f"/mcp/connections/{connection_id}/finish", json={"handle": handle})

    assert finished.status_code == 200, finished.text
    assert (finished.json()["status"], finished.json()["kind"]) == ("connected", "dataset")
    assert post.call_args.kwargs["data"]["code"] == "code-xyz"
    assert reused.status_code == 400
    assert ConnectorVault(store.engine).resolve("bob", "huggingface") is None
    secret = ConnectorVault(store.engine).resolve("alice", "huggingface")
    assert secret is not None
    assert (secret.access_token, secret.refresh_token) == ("at-1", "rt-1")
    listed = client.get("/mcp/connections").text
    assert "at-1" not in listed
    assert "rt-1" not in listed
    assert _approvals(store, "huggingface") == dict.fromkeys(
        ("dataset_browse", "dataset_preview", "dataset_read"), "auto"
    )


def test_a_generic_oauth_dataset_preset_ends_with_a_mac_handle(
    bound_store: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sign in to Notion on its registered callback and finish through the Mac app redirect (SKY-1240)."""
    monkeypatch.setattr(settings, "notion_oauth_client_id", "notion-client")
    monkeypatch.setattr(settings, "notion_oauth_redirect_uri", "https://api.example/connectors/notion/oauth/callback")
    client, store = bound_store
    _with_mcp_routes(client)

    started = client.post("/mcp/connections", json={"kind": "dataset", "preset": "notion", "client": "mac"})

    assert started.status_code == 200, started.text
    query = parse_qs(urlparse(started.json()["authorize_url"]).query)
    assert query["redirect_uri"] == ["https://api.example/connectors/notion/oauth/callback"]
    callback = client.get(
        "/connectors/notion/oauth/callback",
        params={"code": "code-n", "state": query["state"][0]},
        follow_redirects=False,
    )
    assert callback.status_code == 303
    location = urlparse(callback.headers["location"])
    assert f"{location.scheme}://{location.netloc}{location.path}" == "skynet://connectors/callback"
    answer = parse_qs(location.query)
    assert answer["status"] == ["authorized"]

    legacy = client.post("/connectors/notion/oauth/finish", json={"state": query["state"][0], "code": "code-n"})
    assert (legacy.status_code, legacy.json()["code"]) == (400, "connectors.oauth_state_invalid")

    tokens = generic_oauth.TokenSet(access_token="nt-1", refresh_token=None, expires_at=None, scope=None)
    with (
        patch.object(generic_oauth, "exchange_code", return_value=tokens) as exchange,
        patch.object(notion, "fetch_account_label", return_value="Alice's workspace"),
    ):
        finished = client.post(
            f"/mcp/connections/{answer['connection'][0]}/finish", json={"handle": answer["handle"][0]}
        )

    assert finished.status_code == 200, finished.text
    assert (finished.json()["status"], finished.json()["preset"]) == ("connected", "notion")
    verifier = generic_oauth.parse_state(notion.oauth_app(), query["state"][0])["v"]
    redirect_uri = "https://api.example/connectors/notion/oauth/callback"
    assert exchange.call_args.args[1:] == ("code-n", verifier, redirect_uri)
    secret = ConnectorVault(store.engine).resolve("alice", "notion")
    assert secret is not None
    assert secret.access_token == "nt-1"


def test_a_credential_dataset_preset_checks_the_credentials_first(
    bound_store: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refuse bad Kaggle credentials with the module's error and keep nothing; link good ones (SKY-1240)."""
    client, store = bound_store
    _with_mcp_routes(client)

    def refuse(fields: dict[str, str]) -> Any:
        """Refuse every pair, as Langfuse does for a bad key.

        Args:
            fields: The pasted fields.

        Raises:
            DomainError: Always.
        """
        raise DomainError("connectors.invalid_credentials", status=400)

    body = {
        "kind": "dataset",
        "preset": "langfuse",
        "credentials": {"public_key": "pk-lf-1", "secret_key": "kg-secret"},
    }
    monkeypatch.setattr(langfuse, "verify_credentials", refuse)
    refused = client.post("/mcp/connections", json=body)

    assert (refused.status_code, refused.json()["code"]) == (400, "connectors.invalid_credentials")
    assert "kg-secret" not in refused.text
    assert ConnectorVault(store.engine).resolve("alice", "langfuse") is None
    assert _connection_kinds(store) == []

    monkeypatch.setattr(
        langfuse,
        "verify_credentials",
        lambda fields: Credential(secret=json.dumps(fields), auth_method="credentials", account_label="alice"),
    )
    linked = client.post("/mcp/connections", json=body)

    assert linked.status_code == 200, linked.text
    assert linked.json()["authorize_url"] is None
    connection = linked.json()["connection"]
    assert (connection["kind"], connection["preset"], connection["status"]) == ("dataset", "langfuse", "connected")
    assert "kg-secret" not in linked.text
    secret = ConnectorVault(store.engine).resolve("alice", "langfuse")
    assert secret is not None
    assert json.loads(secret.access_token)["secret_key"] == "kg-secret"


@pytest.mark.parametrize(
    "way",
    [
        {"preset": "huggingface"},
        {"preset": "langfuse", "credentials": {"public_key": "pk-lf-1", "secret_key": "kg-secret"}},
    ],
)
@pytest.mark.parametrize("terms", [{"tool_approvals": {"*": "prompt"}}, {"tool_approvals": {}}, {"must_be_new": True}])
def test_a_dataset_connection_refuses_the_terms_of_a_move(
    bound_store: Any, monkeypatch: pytest.MonkeyPatch, way: dict[str, Any], terms: dict[str, Any]
) -> None:
    """Say so before a sign-in starts or a credential is checked: a dataset link cannot keep them."""
    monkeypatch.setattr(settings, "hf_oauth_client_id", "client-123")
    monkeypatch.setattr(settings, "app_public_url", "https://app.example")
    client, store = bound_store
    _with_mcp_routes(client)

    with patch.object(langfuse, "verify_credentials") as never:
        refused = client.post("/mcp/connections", json={"kind": "dataset", **terms, **way})

    assert (refused.status_code, refused.json()["code"]) == (422, "mcp_connection.invalid_request")
    never.assert_not_called()
    assert ConnectorVault(store.engine).resolve("alice", "langfuse") is None
    assert _connection_kinds(store) == []


def test_a_dataset_preset_must_be_a_dataset_provider(bound_store: Any) -> None:
    """Refuse a ``dataset`` connection for a provider that has no dataset tools."""
    client, store = bound_store
    _with_mcp_routes(client)

    answer = client.post("/mcp/connections", json={"kind": "dataset", "preset": "linear"})

    assert (answer.status_code, answer.json()["code"]) == (422, "mcp_connection.invalid_preset")
    assert _connection_kinds(store) == []


class _HostedKaggle:
    """A fake Kaggle connector that only hosted runs, with the credential hosted stores."""

    PROVIDER = "kaggle"
    PRUNE_EMPTY_FOLDERS = False
    ROWS = 250

    def __init__(self) -> None:
        """Start with no calls."""
        self.tokens: list[str] = []
        self.reads = 0

    def browse(self, secret: Any, location: str, search: str) -> list[Entry]:
        """List one file.

        Args:
            secret: The stored credential.
            location: The folder ref.
            search: The name filter.

        Returns:
            One entry.
        """
        self.tokens.append(secret.access_token)
        return [Entry(ref=f"{location}data.csv", name="data.csv", kind="file", size=3)]

    def preview(self, secret: Any, ref: str) -> dict[str, Any]:
        """Show the first rows of a file.

        Args:
            secret: The stored credential.
            ref: The file ref.

        Returns:
            The columns and the first rows.
        """
        self.tokens.append(secret.access_token)
        return {"columns": [{"name": "a", "type": "int"}], "rows": [{"a": 0}], "num_rows_total": self.ROWS}

    def import_ref(self, secret: Any, ref: str) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
        """Read every row of a file.

        Args:
            secret: The stored credential.
            ref: The file ref.

        Returns:
            The rows, the column schema and the default name.
        """
        self.tokens.append(secret.access_token)
        self.reads += 1
        return [{"a": i} for i in range(self.ROWS)], {"column_order": ["a"]}, "data"


class _ProxyBroker:
    """Stand in for the broker to the hosted MCP proxy: hosted's own dataset broker answers.

    Each call runs :class:`dataset_mcp.DatasetToolsBroker` on the hosted store,
    as the hosted proxy does, so the Mac store never needs the credential.
    """

    hosted_engine: Any = None
    provider: str = "kaggle"
    refusal: Exception | None = None
    made: list[_ProxyBroker] = []
    # A hosted server before whole reads answers only pages, and hosted gives
    # a whole read only to a request with the import header.
    whole = True

    def __init__(self, url: str, **kwargs: Any) -> None:
        """Keep the URL and the token source that the route gives.

        Args:
            url: The proxy URL.
            **kwargs: The broker options.
        """
        self.url = url
        self.token_source = kwargs["token_source"]
        self.headers = kwargs.get("headers")
        self.calls: list[dict[str, Any]] = []
        self._tool_names: set[str] | None = None
        _ProxyBroker.made.append(self)

    def dispatch(self, body: dict[str, Any]) -> ModelHTTPResult:
        """Answer one ``tools/call`` as the hosted proxy does.

        Args:
            body: The JSON-RPC request.

        Returns:
            The JSON-RPC answer.
        """
        self.calls.append(body["params"])
        if self.refusal is not None:
            raise self.refusal
        hosted = dataset_mcp.DatasetToolsBroker(
            self.hosted_engine,
            "alice",
            self.provider,
            check_admission=lambda: None,
            reconnect_errors=True,
            whole_reads=self.whole
            and (self.headers or {}).get(dataset_mcp.WHOLE_READ_HEADER) == dataset_mcp.WHOLE_READ_VALUE,
        )
        return hosted.dispatch(body)


@pytest.fixture
def mac(vault_key: str, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Run the router as the Mac app, with Kaggle linked on a separate hosted store.

    Args:
        vault_key: Fixture that configures the vault key.
        monkeypatch: Pytest fixture.

    Returns:
        The Mac client, the Mac store and the fake connector.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "hosted_api_url", "https://hosted.test")
    fake = _HostedKaggle()
    monkeypatch.setitem(registry.PROVIDERS, "kaggle", fake)
    # Kaggle left the dataset providers (SKY-1321); the fake keeps its slug only as a test name.
    monkeypatch.setattr(dataset_mcp, "PROVIDERS", dataset_mcp.PROVIDERS | {"kaggle"})
    hosted = _MemStore()
    ConnectorVault(hosted.engine).save(
        "alice", "kaggle", access_token="kaggle-key", auth_method="token", account_label=None
    )
    rows = [
        {"id": "c-wait", "name": "kaggle-2", "kind": "dataset", "preset": "kaggle", "status": "pending"},
        {"id": "c-notion", "name": "notion", "kind": "remote", "preset": "notion", "status": "connected"},
        {"id": "c-kaggle", "name": "kaggle", "kind": "dataset", "preset": "kaggle", "status": "connected"},
    ]
    monkeypatch.setattr(hosted_link, "mcp_connections", lambda _engine, _username: rows)
    monkeypatch.setattr(hosted_link, "access_token", lambda _engine, _username: "desktop-token")
    monkeypatch.setattr(connectors_router, "McpToolsBroker", _ProxyBroker)
    monkeypatch.setattr(_ProxyBroker, "hosted_engine", hosted.engine)
    monkeypatch.setattr(_ProxyBroker, "refusal", None)
    monkeypatch.setattr(_ProxyBroker, "made", [])
    monkeypatch.setattr(_ProxyBroker, "whole", True)
    client, store = _make_client()
    return client, store, fake


@pytest.fixture
def mac_git(vault_key: str, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Run the router as the Mac app, with the Mac's own git method set to ``gh`` and no real git.

    Args:
        vault_key: Fixture that configures the vault key.
        monkeypatch: Pytest fixture.

    Returns:
        The Mac client and store.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(git_access, "method_for", lambda provider: "gh")
    return _make_client()


def test_the_mac_lists_github_repositories_with_its_own_git(mac_git: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Mac picker lists and reads GitHub with the Mac's git, never a token (SKY-1265)."""
    client, store = mac_git
    ConnectorVault(store.engine).save("alice", "github", access_token="old", auth_method="token", account_label=None)
    calls: list[tuple[str, str, str]] = []

    def repositories(method: str, search: str) -> list[dict[str, Any]]:
        """Record the listing and return one repository whose visibility git cannot tell.

        Args:
            method: The git method.
            search: The search words.

        Returns:
            One repository.
        """
        calls.append(("repos", method, search))
        return [{"full_name": "acme/app", "private": None, "default_branch": "main"}]

    def branches(method: str, repo: str) -> dict[str, Any]:
        """Record the branch listing.

        Args:
            method: The git method.
            repo: The repository.

        Returns:
            The branches.
        """
        calls.append(("branches", method, repo))
        return {"default_branch": "main", "branches": ["main"]}

    monkeypatch.setattr(git_access, "list_repositories", repositories)
    monkeypatch.setattr(git_access, "list_branches", branches)

    listed = client.get("/connectors/github/repos", params={"search": "acme/app"})
    branched = client.get("/connectors/github/branches", params={"repo": "acme/app"})

    assert listed.status_code == 200, listed.text
    assert listed.json() == {"repositories": [{"full_name": "acme/app", "private": None, "default_branch": "main"}]}
    assert branched.json() == {"default_branch": "main", "branches": ["main"]}
    assert calls == [("repos", "gh", "acme/app"), ("branches", "gh", "acme/app")]


def test_a_mac_git_failure_in_the_picker_is_a_502(mac_git: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A git or gh failure in the Mac picker answers 502 with the git advice."""
    client, _ = mac_git

    def refuse(*_: Any) -> Any:
        """Fail the way a signed-out gh fails.

        Args:
            *_: Ignored arguments.

        Raises:
            RepoFetchError: Always.
        """
        raise RepoFetchError("gh is not signed in. Run gh auth login.")

    monkeypatch.setattr(git_access, "list_repositories", refuse)
    monkeypatch.setattr(git_access, "list_branches", refuse)

    for path, params in [("/connectors/github/repos", {}), ("/connectors/github/branches", {"repo": "acme/app"})]:
        response = client.get(path, params=params)
        assert response.status_code == 502
        assert "gh auth login" in response.json()["detail"]


@pytest.mark.parametrize("provider", ["github", "gitlab"])
def test_the_mac_refuses_and_hides_a_repository_host_token(
    provider: str, mac_git: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Mac saves no repository host token, shows an old one as unlinked and never reads it (SKY-1265)."""
    client, store = mac_git
    ConnectorVault(store.engine).save("alice", provider, access_token="old", auth_method="token", account_label="me")

    saved = client.put(f"/connectors/{provider}/credentials", json={"fields": {"token": "new"}})
    started = client.post(f"/connectors/{provider}/oauth/start")
    listed = client.get("/connectors")
    tree = client.get(f"/connectors/{provider}/tree", params={"repo": "acme/app"})
    _with_mcp_routes(client)
    pasted = client.post(
        "/mcp/connections", json={"kind": "dataset", "preset": provider, "credentials": {"token": "new"}}
    )
    signed_in = client.post("/mcp/connections", json={"kind": "dataset", "preset": provider, "client": "mac"})

    assert (saved.status_code, saved.json()["code"]) == (409, "connectors.mac_uses_git")
    assert (started.status_code, started.json()["code"]) == (409, "connectors.mac_uses_git")
    # GitHub and GitLab data now come from their MCP presets, so a dataset link is not a valid preset (SKY-1321).
    refusal = (422, "mcp_connection.invalid_preset")
    assert (pasted.status_code, pasted.json()["code"]) == refusal
    assert (signed_in.status_code, signed_in.json()["code"]) == refusal
    assert _connection_kinds(store) == []
    status = next(entry for entry in listed.json()["connectors"] if entry["provider"] == provider)
    assert status["connected"] is False
    if provider != "github":
        assert (tree.status_code, tree.json()["code"]) == (409, "connectors.mac_uses_git")
    secret = ConnectorVault(store.engine).resolve("alice", provider)
    assert secret is not None
    assert secret.access_token == "old"


def test_a_saved_token_of_a_retired_host_does_not_break_the_list(vault_key: str) -> None:
    """A vault row for Bitbucket, a host Skynet no longer supports, stays stored but never lists."""
    client, store = _make_client()
    ConnectorVault(store.engine).save("alice", "bitbucket", access_token="old", auth_method="oauth", account_label="me")

    listed = client.get("/connectors")

    assert listed.status_code == 200, listed.text
    assert "bitbucket" not in [entry["provider"] for entry in listed.json()["connectors"]]


def test_the_list_reads_all_links_of_the_caller_with_one_query(vault_key: str) -> None:
    """One read gives each link its own data, in provider order, and leaves the ciphertext in the database."""
    client, store = _make_client()
    vault = ConnectorVault(store.engine)
    vault.save("alice", "notion", access_token="n", auth_method="oauth", account_label="notion-me", scopes="read")
    vault.save("alice", "huggingface", access_token="h", auth_method="token", account_label="hf-me")
    vault.mark_invalid("alice", "huggingface")
    vault.save("bob", "langfuse", access_token="b", auth_method="token", account_label="bob")
    statements: list[str] = []
    event.listen(store.engine, "before_cursor_execute", lambda _c, _cur, sql, *_rest: statements.append(sql))

    entries = client.get("/connectors").json()["connectors"]

    assert len(statements) == 1
    assert "ciphertext" not in statements[0]
    assert [entry["provider"] for entry in entries] == ["huggingface", *registry.PROVIDERS]
    linked = {
        entry["provider"]: (entry["status"], entry["account_label"], entry["auth_method"])
        for entry in entries
        if entry["connected"]
    }
    assert linked == {
        "huggingface": ("invalid", "hf-me", "token"),
        "notion": ("connected", "notion-me", "oauth"),
    }
    assert vault.views("alice") == {name: vault.get("alice", name) for name in ("huggingface", "notion")}


def test_the_web_still_saves_a_repository_host_token(vault_key: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Outside the Mac app, a pasted GitLab token is checked and saved as before."""
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(
        registry.PROVIDERS["gitlab"],
        "verify_credentials",
        lambda fields: Credential(secret=fields["token"], auth_method="token", account_label="me"),
    )
    client, store = _make_client()

    saved = client.put("/connectors/gitlab/credentials", json={"fields": {"token": "glpat"}})

    assert saved.status_code == 200, saved.text
    secret = ConnectorVault(store.engine).resolve("alice", "gitlab")
    assert secret is not None
    assert secret.access_token == "glpat"


@pytest.mark.parametrize(
    ("local_mode", "code"), [(True, "connectors.mac_private_repo"), (False, "connectors.not_found")]
)
def test_a_run_file_view_on_the_mac_explains_a_private_repository(
    local_mode: bool, code: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On the Mac, a run's file view that cannot see the repository says why, not a bare not-found (SKY-1265).

    Args:
        local_mode: Whether the server is the Mac app.
        code: The error code the view must answer.
        monkeypatch: Pytest fixture.
    """
    monkeypatch.setattr(settings, "local_mode", local_mode)

    def read(token: str | None) -> Any:
        """Fail the anonymous read the way a host hides a private repository.

        Args:
            token: The read token.

        Raises:
            DomainError: Always.
        """
        assert token is None
        raise DomainError("connectors.not_found", status=404, provider="GitLab")

    with pytest.raises(DomainError) as raised:
        repository_router._read_as_owner(None, "alice", read, "gitlab")

    assert (raised.value.code, raised.value.status_code, raised.value.params["provider"]) == (code, 404, "GitLab")


def test_the_mac_reads_a_dataset_through_the_hosted_proxy(mac: Any) -> None:
    """Browse, preview and import on the Mac call the hosted connection's tools (SKY-1240)."""
    client, store, fake = mac
    browse = client.get("/connectors/kaggle/browse", params={"location": "owner/", "search": "x"})
    preview = client.get("/connectors/kaggle/preview", params={"ref": "owner/data.csv"})
    saved = client.post("/connectors/kaggle/import", json={"ref": "owner/data.csv"})

    assert browse.status_code == 200, browse.text
    assert browse.json() == {
        "entries": [{"ref": "owner/data.csv", "name": "data.csv", "kind": "file", "size": 3, "modified": None}],
        "location_url": None,
        "truncated": False,
    }
    assert preview.json() == {"columns": [{"name": "a", "type": "int"}], "rows": [{"a": 0}], "num_rows_total": 250}
    assert saved.status_code == 200, saved.text
    assert (saved.json()["dataset"]["name"], saved.json()["dataset"]["row_count"]) == ("data", 250)
    record = DatasetLibraryStore(store.engine, PostgresDatasetBlobStore(store.engine)).list_datasets("alice")[0]
    assert record.source == "kaggle"
    brokers = _ProxyBroker.made
    assert {broker.url for broker in brokers} == {"https://hosted.test/v1/mcp/c-kaggle"}
    assert brokers[0].token_source() == "desktop-token"
    assert [broker.calls[0]["name"] for broker in brokers] == ["dataset_browse", "dataset_preview", "dataset_read"]
    assert brokers[2].calls[0]["arguments"] == {"ref": "owner/data.csv", "offset": 0, "all": True}
    # Only the import sends the header that lets hosted answer a whole read.
    marker = {dataset_mcp.WHOLE_READ_HEADER: dataset_mcp.WHOLE_READ_VALUE}
    assert [broker.headers for broker in brokers] == [None, None, marker]
    # 250 rows are three read pages, but one import is one provider read.
    assert fake.reads == 1
    assert set(fake.tokens) == {"kaggle-key"}
    assert ConnectorVault(store.engine).resolve("alice", "kaggle") is None
    assert "kaggle-key" not in browse.text + preview.text + saved.text


def test_a_mac_import_pages_when_hosted_has_no_whole_reads(mac: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A hosted server that ignores ``all`` answers one page; the import reads the next pages and saves every row."""
    client, _, _ = mac
    monkeypatch.setattr(_ProxyBroker, "whole", False)

    saved = client.post("/connectors/kaggle/import", json={"ref": "owner/data.csv"})

    assert saved.status_code == 200, saved.text
    assert saved.json()["dataset"]["row_count"] == 250
    assert [broker.calls[0]["arguments"]["offset"] for broker in _ProxyBroker.made] == [0, 100, 200]
    assert [broker.headers is None for broker in _ProxyBroker.made] == [False, True, True]


def test_a_mac_browse_through_hosted_keeps_the_location_link(mac: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hosted browse keeps the provider's web link to the level, as the in-process browse does."""
    client, _, fake = mac
    monkeypatch.setattr(fake, "web_url", lambda _secret, location: f"https://kaggle.test/{location}", raising=False)

    response = client.get("/connectors/kaggle/browse", params={"location": "owner/"})

    assert response.status_code == 200, response.text
    assert response.json()["location_url"] == "https://kaggle.test/owner/"


def test_a_mac_file_import_has_no_row_limit(mac: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A file provider keeps only the byte limit through hosted, as in process: more rows than the record cap import."""
    client, _, _ = mac
    monkeypatch.setattr(settings, "connector_import_max_rows", 100)

    saved = client.post("/connectors/kaggle/import", json={"ref": "owner/data.csv"})

    assert saved.status_code == 200, saved.text
    assert saved.json()["dataset"]["row_count"] == 250


def test_the_mac_raises_the_hosted_tool_error_as_its_own(mac: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A provider failure on hosted reaches the Mac route with the same code, status and params."""
    client, _, fake = mac

    def refuse(_secret: Any, _ref: str) -> dict[str, Any]:
        """Refuse the ref as a provider does.

        Args:
            _secret: The stored credential.
            _ref: The file ref.

        Raises:
            DomainError: 404 ``connectors.not_found``.
        """
        raise DomainError("connectors.not_found", status=404, provider="Kaggle")

    monkeypatch.setattr(fake, "preview", refuse)
    response = client.get("/connectors/kaggle/preview", params={"ref": "gone.csv"})
    assert (response.status_code, response.json()["code"]) == (404, "connectors.not_found")
    assert response.json()["params"] == {"provider": "Kaggle"}


@pytest.mark.parametrize(
    ("refusal", "status", "code"),
    [
        (McpToolRefusalError("reauthentication_required", {}), 409, "connectors.expired"),
        (McpToolRefusalError("approval_required", {}), 409, "connectors.tool_not_auto"),
        (McpToolRefusalError("disabled", {}), 409, "mcp_connection.disabled"),
        (McpEndpointAuthError(insufficient_scope=False), 409, "hosted_link.revoked"),
        (McpEndpointAuthError(insufficient_scope=True), 403, "desktop.scope_missing"),
        (ValueError("The selected MCP endpoint could not complete the tool request."), 503, "hosted_link.unreachable"),
    ],
)
def test_the_mac_maps_each_proxy_refusal_to_a_typed_error(
    mac: Any, monkeypatch: pytest.MonkeyPatch, refusal: Exception, status: int, code: str
) -> None:
    """A sign-in, approval, off, link or network refusal of the proxy is one typed route error."""
    client, _, _ = mac
    monkeypatch.setattr(_ProxyBroker, "refusal", refusal)
    response = client.get("/connectors/kaggle/browse")
    assert (response.status_code, response.json()["code"]) == (status, code)


def _proxy_result(result: dict[str, Any]) -> Callable[[Any, dict[str, Any]], ModelHTTPResult]:
    """Build a broker ``dispatch`` that answers with one hosted proxy tool result.

    Args:
        result: The tool result.

    Returns:
        The ``dispatch`` replacement.
    """
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "result": result}).encode()
    return lambda _self, _body: ModelHTTPResult(200, "application/json", body)


# The proxy's own answers to a dead credential and to a tool that needs an approval (SKY-1253).
_PROXY_AUTH_FAILURE = connector_auth_failure(
    "c-1", "Kaggle", "reauthentication_required", "Reconnect.", "dataset.credential_invalid", "https://app.example"
)
_PROXY_APPROVAL = {
    "content": [{"type": "text", "text": "The tool needs an approval, and no person can approve it here."}],
    "isError": True,
    "_meta": approval_required_meta("dataset_browse", "prompt", None),
}


@pytest.mark.parametrize(
    ("result", "code"),
    [(_PROXY_AUTH_FAILURE, "connectors.expired"), (_PROXY_APPROVAL, "connectors.tool_not_auto")],
)
def test_the_mac_maps_each_proxy_tool_result_refusal_to_a_typed_error(
    mac: Any, monkeypatch: pytest.MonkeyPatch, result: dict[str, Any], code: str
) -> None:
    """The proxy answers a sign-in failure or an approval refusal as a tool result, not a 502 provider error."""
    client, _, _ = mac
    monkeypatch.setattr(_ProxyBroker, "dispatch", _proxy_result(result))
    response = client.get("/connectors/kaggle/browse")
    assert (response.status_code, response.json()["code"]) == (409, code)


def test_the_mac_needs_a_hosted_connection_for_the_provider(mac: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """With no hosted connection that serves the provider, the route answers not connected and calls nothing."""
    client, _, _ = mac
    monkeypatch.setattr(hosted_link, "mcp_connections", lambda _engine, _username: [])
    response = client.get("/connectors/kaggle/browse")
    assert (response.status_code, response.json()["code"]) == (409, "connectors.not_connected")
    assert _ProxyBroker.made == []


def test_a_mac_import_refuses_a_row_too_wide_for_a_tool_answer(mac: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The read tool sends a placeholder for a very wide row, so the import stops and names the real limit."""
    client, store, _ = mac
    monkeypatch.setattr(_ProxyBroker, "whole", False)
    monkeypatch.setattr(dataset_mcp, "READ_MAX_CHARS", 5)
    response = client.post("/connectors/kaggle/import", json={"ref": "data.csv"})
    assert (response.status_code, response.json()["code"]) == (413, "connectors.row_too_wide")
    assert response.json()["params"] == {"provider": "Kaggle", "max_chars": 200_000}
    assert DatasetLibraryStore(store.engine, PostgresDatasetBlobStore(store.engine)).list_datasets("alice") == []


def test_a_mac_hub_search_without_a_connection_stays_anonymous(mac: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """With no Hugging Face connection, the Mac searches public Hub datasets in process with no token."""
    client, _, _ = mac
    with patch(
        "core.connectors.huggingface.httpx.get", return_value=_response(200, [{"id": "owner/set", "downloads": 3}])
    ) as get:
        response = client.get("/connectors/huggingface/datasets", params={"search": "set"})
    assert response.status_code == 200, response.text
    assert [d["id"] for d in response.json()["datasets"]] == ["owner/set"]
    assert "Authorization" not in (get.call_args.kwargs.get("headers") or {})
    assert _ProxyBroker.made == []


def test_a_mac_hub_split_list_uses_the_hosted_connection(mac: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The Mac lists a Hub dataset's splits through the hosted Hugging Face connection."""
    client, _, _ = mac
    rows = [{"id": "c-hf", "name": "huggingface", "kind": "dataset", "preset": "huggingface", "status": "connected"}]
    monkeypatch.setattr(hosted_link, "mcp_connections", lambda _engine, _username: rows)
    split = {"ref": "owner/set/default/train", "name": "default / train", "num_rows": 7, "num_bytes": 90}
    page = {"path": "owner/set", "rows": [split]}
    result = {"content": [{"type": "text", "text": json.dumps(page)}], "isError": False}
    answer = ModelHTTPResult(
        200, "application/json", json.dumps({"jsonrpc": "2.0", "id": 1, "result": result}).encode()
    )
    monkeypatch.setattr(_ProxyBroker, "dispatch", lambda self, body: self.calls.append(body["params"]) or answer)
    response = client.get("/connectors/huggingface/datasets/owner/set/splits")
    assert response.json() == {"splits": [{"config": "default", "split": "train", "num_rows": 7, "num_bytes": 90}]}
    assert _ProxyBroker.made[0].url == "https://hosted.test/v1/mcp/c-hf"
    assert _ProxyBroker.made[0].calls == [{"name": "dataset_browse", "arguments": {"path": "owner/set"}}]


def _tool_answer(payload: Any, *, text: str | None = None) -> ModelHTTPResult:
    """Build the hosted proxy's answer to one ``tools/call``.

    Args:
        payload: The tool's JSON payload.
        text: The raw tool text instead of the payload's JSON.

    Returns:
        The JSON-RPC answer.
    """
    result = {"content": [{"type": "text", "text": json.dumps(payload) if text is None else text}], "isError": False}
    return ModelHTTPResult(200, "application/json", json.dumps({"jsonrpc": "2.0", "id": 1, "result": result}).encode())


_HF_ROW = {"id": "c-hf", "name": "huggingface", "kind": "dataset", "preset": "huggingface", "status": "connected"}


def _public_hub(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str | None]]:
    """Fake the in-process Hub reads, and record the token that each read gets.

    Args:
        monkeypatch: Pytest fixture.

    Returns:
        ``(function, token)`` for each read.
    """
    tokens: list[tuple[str, str | None]] = []

    def record(name: str, answer: Any) -> Callable[..., Any]:
        """Build one fake Hub read.

        Args:
            name: The function name.
            answer: What the read returns.

        Returns:
            The fake.
        """

        def read(token: str | None, *_args: Any) -> Any:
            """Record the token and answer.

            Args:
                token: The Hub token, or ``None`` for an anonymous read.
                *_args: The read arguments.

            Returns:
                The answer.
            """
            tokens.append((name, token))
            return answer

        return read

    monkeypatch.setattr(hf, "search_datasets", record("search", [{"id": "owner/set"}]))
    monkeypatch.setattr(hf, "list_splits", record("splits", [{"config": "default", "split": "train"}]))
    monkeypatch.setattr(hf, "preview_rows", record("preview", {"columns": [], "rows": [], "num_rows_total": 1}))
    monkeypatch.setattr(hf, "import_split", record("import", ([{"a": 1}], {"column_order": ["a"]})))
    return tokens


def _read_public_hub(client: TestClient) -> list[int]:
    """Search, list, preview and import one public Hub split.

    Args:
        client: The Mac client.

    Returns:
        The status code of each call.
    """
    base = "/connectors/huggingface/datasets"
    split = {"config": "default", "split": "train"}
    return [
        client.get(base, params={"search": "set"}).status_code,
        client.get(f"{base}/owner/set/splits").status_code,
        client.get(f"{base}/owner/set/preview", params=split).status_code,
        client.post("/connectors/huggingface/import", json={"repo_id": "owner/set", **split}).status_code,
    ]


def test_a_mac_with_its_own_credential_reads_in_process(mac: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A credential in the Mac's own vault wins: no proxy call, and a very wide row still imports."""
    client, store, fake = mac
    ConnectorVault(store.engine).save(
        "alice", "kaggle", access_token="mac-key", auth_method="token", account_label=None
    )
    monkeypatch.setattr(dataset_mcp, "READ_MAX_CHARS", 5)

    browse = client.get("/connectors/kaggle/browse")
    preview = client.get("/connectors/kaggle/preview", params={"ref": "data.csv"})
    saved = client.post("/connectors/kaggle/import", json={"ref": "data.csv"})

    assert [browse.status_code, preview.status_code, saved.status_code] == [200, 200, 200], saved.text
    assert saved.json()["dataset"]["row_count"] == 250
    assert _ProxyBroker.made == []
    assert set(fake.tokens) == {"mac-key"}


@pytest.mark.parametrize("code", ["hosted_link.not_linked", "hosted_link.not_configured"])
def test_a_mac_without_a_hosted_link_reads_in_process(mac: Any, monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    """With no hosted link, the Mac answers as it did before the proxy: not connected, and no proxy call."""
    client, _, _ = mac

    def refuse(_engine: Any, _username: str) -> list[dict[str, Any]]:
        """Refuse as hosted_link does with no link.

        Args:
            _engine: The engine.
            _username: The user.

        Raises:
            DomainError: Always.
        """
        raise DomainError(code, status=409)

    monkeypatch.setattr(hosted_link, "mcp_connections", refuse)
    response = client.get("/connectors/kaggle/browse")
    assert (response.status_code, response.json()["code"]) == (409, "connectors.not_connected")
    assert _ProxyBroker.made == []


@pytest.mark.parametrize("hosted", ["not_linked", "unreachable", "remote_row_without_the_tools"])
def test_a_mac_reads_the_public_hub_without_a_hosted_dataset_link(
    mac: Any, monkeypatch: pytest.MonkeyPatch, hosted: str
) -> None:
    """Public Hub search, splits, preview and import keep working anonymously when hosted cannot serve them."""
    client, _, _ = mac
    tokens = _public_hub(monkeypatch)
    if hosted == "remote_row_without_the_tools":
        remote = {**_HF_ROW, "id": "c-hf-mcp", "name": "hf-mcp", "kind": "remote"}
        monkeypatch.setattr(hosted_link, "mcp_connections", lambda _engine, _username: [remote])

        def dispatch(self: _ProxyBroker, body: dict[str, Any]) -> ModelHTTPResult:
            """Refuse the dataset tool as a remote roster without it does.

            Args:
                self: The broker.
                body: The JSON-RPC request.

            Raises:
                ValueError: Always.
            """
            self._tool_names = {"hub_search"}
            raise ValueError("The selected MCP endpoint does not offer that tool.")

        monkeypatch.setattr(_ProxyBroker, "dispatch", dispatch)
    else:

        def refuse(_engine: Any, _username: str) -> list[dict[str, Any]]:
            """Refuse as hosted_link does.

            Args:
                _engine: The engine.
                _username: The user.

            Raises:
                DomainError: Always.
            """
            raise DomainError(f"hosted_link.{hosted}", status=409)

        monkeypatch.setattr(hosted_link, "mcp_connections", refuse)

    assert _read_public_hub(client) == [200, 200, 200, 200]
    assert tokens == [("search", None), ("splits", None), ("preview", None), ("import", None)]


def test_a_public_hub_split_too_big_for_the_proxy_imports_anonymously(
    mac: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Hub split over a hosted import limit still imports in process with no token, as before."""
    client, _, _ = mac
    tokens = _public_hub(monkeypatch)
    monkeypatch.setattr(hosted_link, "mcp_connections", lambda _engine, _username: [_HF_ROW])
    monkeypatch.setattr(connectors_router, "HOSTED_IMPORT_SECONDS", -1.0)
    split = {"repo_id": "owner/set", "config": "default", "split": "train"}

    response = client.post("/connectors/huggingface/import", json=split)

    assert response.status_code == 200, response.text
    assert tokens == [("import", None)]


@pytest.mark.parametrize("whole", [True, False])
def test_a_non_ascii_import_has_the_same_size_cap_on_both_sides(
    mac: Any, monkeypatch: pytest.MonkeyPatch, whole: bool
) -> None:
    """Measure the size cap in UTF-8 bytes on hosted and on the Mac, so non-ASCII rows under the cap import."""
    client, _, fake = mac
    monkeypatch.setattr(_ProxyBroker, "whole", whole)
    rows = [{"a": "\u05e9" * 20} for _ in range(_HostedKaggle.ROWS)]
    monkeypatch.setattr(fake, "import_ref", lambda _secret, _ref: (rows, {"column_order": ["a"]}, "data"))
    utf8 = len(json.dumps(rows, ensure_ascii=False).encode())
    # Escaped JSON is about 2.5 times larger, so a cap between the two tells them apart.
    assert len(json.dumps(rows)) > 2 * utf8
    monkeypatch.setattr(settings, "dataset_max_file_bytes", utf8 + 100)

    saved = client.post("/connectors/kaggle/import", json={"ref": "owner/data.csv"})

    assert saved.status_code == 200, saved.text
    assert saved.json()["dataset"]["row_count"] == _HostedKaggle.ROWS
    assert len(_ProxyBroker.made) == (1 if whole else 3)


@pytest.mark.parametrize(
    ("limit", "status", "code", "params"),
    [
        ("rows", 413, "connectors.import_too_many_rows", {"max_rows": 100}),
        ("bytes", 413, "connectors.import_too_large", {"max_mb": 0.0}),
        ("time", 504, "connectors.import_too_slow", {"provider": "Kaggle", "max_seconds": -1}),
        ("changed", 409, "connectors.import_changed", {"provider": "Kaggle"}),
    ],
)
def test_a_mac_paged_import_keeps_the_library_limits(
    mac: Any, monkeypatch: pytest.MonkeyPatch, limit: str, status: int, code: str, params: dict[str, Any]
) -> None:
    """Refuse a paged hosted import over the row, byte or time limit, or that changes between pages; save nothing."""
    client, store, fake = mac
    if limit == "rows":
        monkeypatch.setattr(settings, "connector_import_max_rows", 100)
        monkeypatch.setattr(connectors_router, "RECORD_PROVIDERS", frozenset({"kaggle"}))
    elif limit == "bytes":
        # Hosted refuses a whole read over the cap itself (test_dataset_mcp); here the Mac checks the pages.
        monkeypatch.setattr(_ProxyBroker, "whole", False)
        monkeypatch.setattr(settings, "dataset_max_file_bytes", 100)
    elif limit == "time":
        monkeypatch.setattr(connectors_router, "HOSTED_IMPORT_SECONDS", -1.0)
    else:
        monkeypatch.setattr(_ProxyBroker, "whole", False)
        reads = iter(range(10))
        rows = [{"a": i} for i in range(_HostedKaggle.ROWS)]
        monkeypatch.setattr(
            fake, "import_ref", lambda _secret, _ref: ([*rows[next(reads) :]], {"column_order": ["a"]}, "data")
        )

    response = client.post("/connectors/kaggle/import", json={"ref": "data.csv"})

    assert (response.status_code, response.json()["code"]) == (status, code)
    assert response.json()["params"] == params
    assert DatasetLibraryStore(store.engine, PostgresDatasetBlobStore(store.engine)).list_datasets("alice") == []
    if limit == "rows":
        # The first page reports the total, so the import stops before it reads more pages.
        assert len(_ProxyBroker.made) == 1


@pytest.mark.parametrize(("pages", "count", "truncated"), [(20, 250, False), (2, 200, True)])
def test_a_mac_browse_lists_every_page_or_says_it_cut_the_list(
    mac: Any, monkeypatch: pytest.MonkeyPatch, pages: int, count: int, truncated: bool
) -> None:
    """Join the hosted browse pages; past the page cap, the answer says that the list is cut."""
    client, _, fake = mac
    entries = [Entry(ref=f"f{index}.csv", name=f"f{index}.csv", kind="file") for index in range(250)]
    monkeypatch.setattr(fake, "browse", lambda _secret, _location, _search: entries)
    monkeypatch.setattr(connectors_router, "HOSTED_BROWSE_MAX_PAGES", pages)

    response = client.get("/connectors/kaggle/browse")

    assert response.status_code == 200, response.text
    assert [entry["ref"] for entry in response.json()["entries"]] == [f"f{index}.csv" for index in range(count)]
    assert response.json()["truncated"] is truncated


@pytest.mark.parametrize("text", ["not json", "[1, 2]"])
def test_a_mac_refuses_a_tool_answer_that_is_not_a_json_object(
    mac: Any, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    """A tool answer that is not a JSON object is a typed provider error, not a server crash."""
    client, _, _ = mac
    monkeypatch.setattr(_ProxyBroker, "dispatch", lambda self, body: _tool_answer(None, text=text))
    response = client.get("/connectors/kaggle/preview", params={"ref": "data.csv"})
    assert (response.status_code, response.json()["code"]) == (502, "connectors.provider_error")


@pytest.mark.parametrize(("limit", "sent"), [(5, 5), (100, 100)])
def test_a_mac_hub_search_sends_the_limit(mac: Any, monkeypatch: pytest.MonkeyPatch, limit: int, sent: int) -> None:
    """The Mac passes the route's search limit to the hosted browse tool, as the in-process search uses it."""
    client, _, _ = mac
    monkeypatch.setattr(hosted_link, "mcp_connections", lambda _engine, _username: [_HF_ROW])
    page = {"rows": [{"ref": f"o/s{index}"} for index in range(sent)]}
    monkeypatch.setattr(
        _ProxyBroker, "dispatch", lambda self, body: self.calls.append(body["params"]) or _tool_answer(page)
    )
    response = client.get("/connectors/huggingface/datasets", params={"search": "s", "limit": limit})
    assert len(response.json()["datasets"]) == sent
    assert _ProxyBroker.made[0].calls == [{"name": "dataset_browse", "arguments": {"query": "s", "limit": sent}}]


def test_a_mac_hub_search_keeps_the_dataset_details(mac: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hosted Hub search keeps the author, downloads and likes that the in-process search returns."""
    client, _, _ = mac
    monkeypatch.setattr(hosted_link, "mcp_connections", lambda _engine, _username: [_HF_ROW])
    row = {"ref": "o/s", "name": "o/s", "kind": "folder", "author": "o", "downloads": 12, "likes": 3, "gated": False}
    monkeypatch.setattr(_ProxyBroker, "dispatch", lambda self, body: _tool_answer({"rows": [row]}))

    response = client.get("/connectors/huggingface/datasets", params={"search": "s"})

    dataset = response.json()["datasets"][0]
    assert (dataset["id"], dataset["author"], dataset["downloads"], dataset["likes"]) == ("o/s", "o", 12, 3)
    assert dataset["gated"] is False


@pytest.mark.parametrize(
    "refusal",
    [
        McpToolRefusalError("approval_required", {}),
        McpToolRefusalError("disabled", {}),
        McpEndpointAuthError(insufficient_scope=True),
        "provider_error",
    ],
)
def test_a_mac_reads_the_public_hub_when_hosted_refuses(
    mac: Any, monkeypatch: pytest.MonkeyPatch, refusal: Exception | str
) -> None:
    """Public Hub search, splits, preview and import fall back to an anonymous read when hosted refuses them."""
    client, _, _ = mac
    tokens = _public_hub(monkeypatch)
    monkeypatch.setattr(hosted_link, "mcp_connections", lambda _engine, _username: [_HF_ROW])
    if isinstance(refusal, Exception):
        monkeypatch.setattr(_ProxyBroker, "refusal", refusal)
    else:
        monkeypatch.setattr(_ProxyBroker, "dispatch", lambda self, body: _tool_answer(None, text="not json"))

    assert _read_public_hub(client) == [200, 200, 200, 200]
    assert tokens == [("search", None), ("splits", None), ("preview", None), ("import", None)]


def test_a_dead_hosted_hub_credential_never_falls_back_to_an_anonymous_read(
    mac: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dead Hugging Face credential on hosted asks for a reconnect; the Mac does not read the Hub without it."""
    client, _, _ = mac
    tokens = _public_hub(monkeypatch)
    monkeypatch.setattr(hosted_link, "mcp_connections", lambda _engine, _username: [_HF_ROW])
    monkeypatch.setattr(_ProxyBroker, "dispatch", _proxy_result(_PROXY_AUTH_FAILURE))

    assert _read_public_hub(client) == [409, 409, 409, 409]
    assert tokens == []


def test_a_private_hub_split_keeps_the_hosted_refusal(mac: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """When the anonymous read fails too, as for a private split, the Mac gets the hosted refusal."""
    client, _, _ = mac
    monkeypatch.setattr(hosted_link, "mcp_connections", lambda _engine, _username: [_HF_ROW])
    monkeypatch.setattr(_ProxyBroker, "refusal", McpToolRefusalError("approval_required", {}))

    def private(_token: str | None, *_args: Any) -> Any:
        """Refuse an anonymous read as the Hub does for a private dataset.

        Args:
            _token: The Hub token.
            *_args: The read arguments.

        Raises:
            DomainError: Always.
        """
        raise DomainError("connectors.not_found", status=404, provider="Hugging Face")

    for name in ("search_datasets", "list_splits", "preview_rows", "import_split"):
        monkeypatch.setattr(hf, name, private)
    base = "/connectors/huggingface/datasets"
    split = {"config": "default", "split": "train"}

    responses = [
        client.get(f"{base}/owner/set/splits"),
        client.get(f"{base}/owner/set/preview", params=split),
        client.post("/connectors/huggingface/import", json={"repo_id": "owner/set", **split}),
    ]

    assert [(r.status_code, r.json()["code"]) for r in responses] == [(409, "connectors.tool_not_auto")] * 3


def test_a_name_conflict_stores_no_pasted_credential(bound_store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse a dataset link whose name another server holds before the check and the save; keep nothing."""
    client, store = bound_store
    _with_mcp_routes(client)
    with Session(store.engine) as session:
        session.add(
            McpServerConnectionModel(
                username="alice",
                name="langfuse",
                title="langfuse",
                server_url="https://mcp.example/mcp",
                status="connected",
                tool_approvals={},
            )
        )
        session.commit()
    checked: list[dict[str, str]] = []
    monkeypatch.setattr(langfuse, "verify_credentials", checked.append)
    body = {
        "kind": "dataset",
        "preset": "langfuse",
        "credentials": {"public_key": "pk-lf-1", "secret_key": "kg-secret"},
    }

    response = client.post("/mcp/connections", json=body)

    assert (response.status_code, response.json()["code"]) == (409, "mcp_connection.name_reserved")
    assert checked == []
    assert ConnectorVault(store.engine).get("alice", "langfuse") is None


def _start_notion(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    """Start a Notion dataset sign-in from the Mac and run the provider callback.

    Args:
        client: The client with the MCP routes.
        monkeypatch: Pytest fixture.

    Returns:
        The connection id and the one-time handle.
    """
    monkeypatch.setattr(settings, "notion_oauth_client_id", "notion-client")
    monkeypatch.setattr(settings, "notion_oauth_redirect_uri", "https://api.example/connectors/notion/oauth/callback")
    started = client.post("/mcp/connections", json={"kind": "dataset", "preset": "notion", "client": "mac"})
    state = parse_qs(urlparse(started.json()["authorize_url"]).query)["state"][0]
    callback = client.get(
        "/connectors/notion/oauth/callback", params={"code": "c", "state": state}, follow_redirects=False
    )
    answer = parse_qs(urlparse(callback.headers["location"]).query)
    return answer["connection"][0], answer["handle"][0]


def test_a_name_conflict_at_the_finish_stores_no_token(bound_store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse the finish when another server took the provider's name, before the token exchange; keep nothing."""
    client, store = bound_store
    _with_mcp_routes(client)
    connection_id, handle = _start_notion(client, monkeypatch)
    with Session(store.engine) as session:
        pending = session.get(McpServerConnectionModel, connection_id)
        assert pending is not None
        pending.name = "notion-old"
        session.add(
            McpServerConnectionModel(
                username="alice",
                name="notion",
                title="notion",
                server_url="https://mcp.example/mcp",
                status="connected",
                tool_approvals={},
            )
        )
        session.commit()

    with patch.object(generic_oauth, "exchange_code") as exchange:
        response = client.post(f"/mcp/connections/{connection_id}/finish", json={"handle": handle})

    assert (response.status_code, response.json()["code"]) == (409, "mcp_connection.name_reserved")
    exchange.assert_not_called()
    assert ConnectorVault(store.engine).get("alice", "notion") is None
    assert _connection_kinds(store) == [("notion", "remote", None)]


def test_a_failed_exchange_leaves_no_pending_dataset_row(bound_store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Delete the new pending dataset row when the provider refuses the code, so no dead row stays."""
    client, store = bound_store
    _with_mcp_routes(client)
    connection_id, handle = _start_notion(client, monkeypatch)
    assert _connection_kinds(store) == [("notion", "dataset", "notion")]

    refused = DomainError("connectors.oauth_exchange_failed", status=400, provider="Notion")
    with patch.object(generic_oauth, "exchange_code", side_effect=refused):
        response = client.post(f"/mcp/connections/{connection_id}/finish", json={"handle": handle})

    assert response.status_code == 400
    assert _connection_kinds(store) == []
    assert ConnectorVault(store.engine).get("alice", "notion") is None


def test_a_credential_value_has_a_length_cap(bound_store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse a pasted credential value over the cap before any provider check."""
    client, _ = bound_store
    _with_mcp_routes(client)
    checked: list[dict[str, str]] = []
    monkeypatch.setattr(langfuse, "verify_credentials", checked.append)
    body = {
        "kind": "dataset",
        "preset": "langfuse",
        "credentials": {"public_key": "pk-lf-1", "secret_key": "k" * 16385},
    }

    response = client.post("/mcp/connections", json=body)

    assert response.status_code == 422
    assert checked == []


_BOB = AuthenticatedUser(username="bob", role="user", groups=())
_PHONES = {"production": ("ios", "skynet-ios"), "staging": ("ios-staging", "skynet-ios-staging")}


@pytest.fixture
def github_on(vault_key: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Register a GitHub OAuth app on a staging deployment."""
    monkeypatch.setattr(settings, "github_app_client_id", None)
    monkeypatch.setattr(settings, "github_oauth_client_id", "gh-client")
    monkeypatch.setattr(settings, "github_oauth_client_secret", SecretStr("gh-secret"))
    monkeypatch.setattr(settings, "github_oauth_redirect_uri", None)
    monkeypatch.setattr(settings, "app_public_url", "https://app.example")
    monkeypatch.setattr(settings, "app_environment", "staging")


def _phone_state(client: TestClient, phone: str = "ios-staging") -> str:
    """Start a GitHub sign-in from a phone and return the state.

    Args:
        client: The test client.
        phone: The phone app that starts it.

    Returns:
        The encrypted state from the authorize URL.
    """
    start = client.post("/connectors/github/oauth/start", json={"client": phone})
    assert start.status_code == 200, start.text
    return parse_qs(urlparse(start.json()["authorize_url"]).query)["state"][0]


def _github_callback(client: TestClient, **params: str) -> str:
    """Call the GitHub callback and return where it sends the browser.

    Args:
        client: The test client.
        **params: The query that GitHub sends.

    Returns:
        The redirect target.
    """
    callback = client.get("/connectors/github/oauth/callback", params=params, follow_redirects=False)
    assert callback.status_code == 303
    return callback.headers["location"]


def _phone_finish(client: TestClient, state: str, on_exchange: Callable[[], None] | None = None) -> tuple[Any, Any]:
    """Finish a GitHub sign-in with GitHub mocked.

    Args:
        client: The test client.
        state: The state from the callback.
        on_exchange: Runs while the server trades the code.

    Returns:
        The finish response and the mock of the code trade.
    """

    def exchange(*_args: Any) -> generic_oauth.TokenSet:
        """Give the tokens of the linked account."""
        if on_exchange:
            on_exchange()
        return generic_oauth.TokenSet("gho_access", "ghr_refresh", datetime.now(UTC) + timedelta(hours=8), "repo")

    with (
        patch.object(generic_oauth, "exchange_code", side_effect=exchange) as post,
        patch.object(github, "fetch_account_label", return_value="octo"),
    ):
        return client.post("/connectors/github/oauth/finish", json={"state": state, "code": "c-1"}), post


@pytest.mark.usefixtures("github_on")
@pytest.mark.parametrize("environment", ["production", "staging"])
def test_a_phone_connect_returns_only_to_the_app_of_its_environment(
    environment: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The callback sends the state and code, encoded, to the one fixed app URL (SKY-1704)."""
    monkeypatch.setattr(settings, "app_environment", environment)
    phone, scheme = _PHONES[environment]
    client, _ = _make_client()
    state = _phone_state(client, phone)
    code = "c 1+2&error=x#f/é"

    location = _github_callback(client, state=state, code=code, installation_id="42", setup_action="install")

    assert location.startswith(f"{scheme}://connectors/callback?")
    assert "+" not in location
    assert "#" not in location
    assert parse_qs(urlparse(location).query, strict_parsing=True) == {"state": [state], "code": [code]}


@pytest.mark.usefixtures("github_on")
@pytest.mark.parametrize(
    ("environment", "phone"),
    [("production", "ios-staging"), ("staging", "ios"), ("", "ios"), ("", "ios-staging"), ("app-pr-7", "ios-staging")],
)
def test_a_phone_app_of_another_environment_is_refused(
    environment: str, phone: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Start, callback and finish all refuse an app that the deployment does not serve."""
    client, _ = _make_client()
    home = next(name for name, (app, _scheme) in _PHONES.items() if app == phone)
    monkeypatch.setattr(settings, "app_environment", home)
    state = _phone_state(client, phone)
    monkeypatch.setattr(settings, "app_environment", environment)

    start = client.post("/connectors/github/oauth/start", json={"client": phone})
    assert (start.status_code, start.json()["code"]) == (400, "connectors.phone_client_refused")
    assert _github_callback(client, state=state, code="c-1") == (
        "https://app.example/?settings=connectors&connector_error=connectors.oauth_failed"
    )
    finish, post = _phone_finish(client, state)
    assert (finish.status_code, finish.json()["code"]) == (400, "connectors.oauth_state_invalid")
    post.assert_not_called()


@pytest.mark.usefixtures("github_on")
@pytest.mark.parametrize("params", [{"error": "access_denied", "error_description": "secret"}, {}, {"code": ""}])
def test_a_failed_phone_connect_returns_only_an_error_code(params: dict[str, str]) -> None:
    """The app URL never repeats GitHub's own error text."""
    client, _ = _make_client()
    location = _github_callback(client, state=_phone_state(client), **params)
    assert location == "skynet-ios-staging://connectors/callback?error=connectors.oauth_failed"


@pytest.mark.usefixtures("github_on")
@pytest.mark.parametrize("field", ["redirect_uri", "return_url", "callback"])
def test_a_start_with_a_return_url_is_refused(field: str) -> None:
    """A client cannot name where a sign-in returns, in the body or in the query."""
    client, store = _make_client()
    url = "https://evil.example"
    for body in ({"client": "ios-staging", field: url}, {field: url}, {"client": url}):
        assert client.post("/connectors/github/oauth/start", json=body).status_code == 422
    query = client.post("/connectors/github/oauth/start", params={field: url}, json={"client": "ios-staging"})
    assert query.status_code == 400
    with Session(store.engine) as session:
        assert session.scalars(select(WebAuthnChallengeModel)).all() == []


@pytest.mark.usefixtures("github_on")
def test_a_phone_connects_only_github(monkeypatch: pytest.MonkeyPatch) -> None:
    """Another OAuth provider refuses the phone app."""
    monkeypatch.setattr(settings, "notion_oauth_client_id", "notion-client")
    client, _ = _make_client()
    start = client.post("/connectors/notion/oauth/start", json={"client": "ios-staging"})
    assert (start.status_code, start.json()["code"]) == (404, "connectors.unknown_provider")


@pytest.mark.usefixtures("github_on")
def test_a_phone_state_works_one_time_and_only_for_its_person() -> None:
    """Another person's try fails and does not use up the state; the second own use fails."""
    client, store = _make_client()
    state = _phone_state(client)

    _as(client, _BOB)
    other, post = _phone_finish(client, state)
    assert (other.status_code, other.json()["code"]) == (403, "connectors.oauth_state_invalid")
    post.assert_not_called()

    _as(client, _ALICE)
    first, _ = _phone_finish(client, state)
    assert first.status_code == 200, first.text
    again, post = _phone_finish(client, state)
    assert (again.status_code, again.json()["code"]) == (400, "connectors.oauth_state_invalid")
    post.assert_not_called()
    assert ConnectorVault(store.engine).resolve("bob", "github") is None


@pytest.mark.usefixtures("github_on")
def test_a_second_finish_during_the_code_trade_is_refused() -> None:
    """The state is used up before the code trade, so a request that overlaps it cannot use it."""
    client, _ = _make_client()
    state = _phone_state(client)
    overlapping: list[int] = []

    first, post = _phone_finish(
        client,
        state,
        lambda: overlapping.append(
            client.post("/connectors/github/oauth/finish", json={"state": state, "code": "c-1"}).status_code
        ),
    )

    assert (first.status_code, overlapping) == (200, [400])
    assert post.call_count == 1


@pytest.mark.usefixtures("github_on")
def test_an_old_phone_state_returns_to_the_app_and_fails_at_finish() -> None:
    """An expired state still ends in the app, where the finish refuses it."""
    client, _ = _make_client()
    state = _phone_state(client)
    with patch("cryptography.fernet.time.time", return_value=time.time() + generic_oauth.STATE_TTL_SECONDS + 5):
        location = _github_callback(client, state=state, code="c-1")
        finish, post = _phone_finish(client, state)
    assert location.startswith("skynet-ios-staging://connectors/callback?state=")
    assert (finish.status_code, finish.json()["code"]) == (400, "connectors.oauth_state_invalid")
    post.assert_not_called()


@pytest.mark.usefixtures("github_on")
@pytest.mark.parametrize("sent", [{}, {"json": {}}, {"json": {"client": None}}])
def test_a_web_connect_is_unchanged(sent: dict[str, Any]) -> None:
    """Without a phone app the state, the callback and the finish are as before, and no row is stored."""
    client, store = _make_client()
    start = client.post("/connectors/github/oauth/start", **sent)
    assert start.status_code == 200, start.text
    assert list(start.json()) == ["authorize_url"]
    state = parse_qs(urlparse(start.json()["authorize_url"]).query)["state"][0]
    assert set(generic_oauth.parse_state(github.oauth_app(), state)) == {"p", "u", "v", "r"}
    with Session(store.engine) as session:
        assert session.scalars(select(WebAuthnChallengeModel)).all() == []

    location = _github_callback(client, state=state, code="c-1")
    assert location.startswith("https://app.example/?settings=connectors#")
    assert parse_qs(urlparse(location).fragment) == {
        "oauth_flow": ["connector:github"],
        "oauth_state": [state],
        "oauth_code": ["c-1"],
    }
    # The web state has no one-time value: GitHub refuses a used code, as before.
    assert [_phone_finish(client, state)[0].status_code for _ in range(2)] == [200, 200]


@pytest.mark.usefixtures("github_on")
def test_a_person_disconnects_only_their_own_github_and_no_answer_holds_a_token() -> None:
    """Alice's disconnect keeps Bob's link, and no answer of the flow holds a token."""
    client, store = _make_client()
    vault = ConnectorVault(store.engine)
    vault.save("bob", "github", access_token="gho_bob", auth_method="oauth", account_label="bob")

    finish, _ = _phone_finish(client, _phone_state(client))
    listed = client.get("/connectors")
    removed = client.delete("/connectors/github")

    assert [answer.status_code for answer in (finish, listed, removed)] == [200, 200, 200]
    for answer in (finish, listed, removed):
        assert not any(secret in answer.text for secret in ("gho_", "ghr_", "gh-secret"))
    assert vault.resolve("alice", "github") is None
    kept = vault.resolve("bob", "github")
    assert kept is not None
    assert kept.access_token == "gho_bob"
