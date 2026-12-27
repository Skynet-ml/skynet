"""Live-Postgres test for the one-call approvals of connector tools.

PostgreSQL refuses a NUL in a text and SQLite does not, so only a real
PostgreSQL shows an approval request that ends in HTTP 500.

It is gated on ``APP_TEST_DB_URL``, as ``core/local/tests/test_hosted_link_postgres.py``
is, and creates and drops its own schema::

    APP_TEST_DB_URL=postgresql://skynet:skynet@localhost:5432/testdb \\
        pytest backend/core/api/tests/test_mcp_proxy_postgres.py
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from core.billing.mcp_call_approvals import APPROVAL_HEADER, CHAT_HEADER, arguments_hash
from core.billing.mcp_oauth_client import KIND_DATASET, configure_mcp_connections
from core.storage.models import Base, McpCallApprovalModel, McpServerConnectionModel

from ...config import app_env
from .conftest import TEST_USER
from .test_mcp_proxy import _mac

TEST_DB_URL = app_env("APP_TEST_DB_URL")
_ID = "11111111-1111-1111-1111-111111111111"

pytestmark = pytest.mark.skipif(
    not TEST_DB_URL or not TEST_DB_URL.startswith("postgresql"),
    reason="APP_TEST_DB_URL not set to a postgresql:// URL; only PostgreSQL refuses a NUL.",
)


@pytest.fixture
def mac() -> Iterator[TestClient]:
    """Open a Mac client on a throwaway schema with one dataset connection that asks first.

    Yields:
        The client; it reports a server error as an HTTP 500.
    """
    assert TEST_DB_URL is not None
    schema = f"mcp_proxy_{uuid.uuid4().hex[:12]}"
    admin = create_engine(TEST_DB_URL)
    with admin.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(TEST_DB_URL, connect_args={"options": f"-csearch_path={schema}"})
    tables = [Base.metadata.tables[model.__tablename__] for model in (McpServerConnectionModel, McpCallApprovalModel)]
    Base.metadata.create_all(engine, tables=tables)
    with Session(engine) as session:
        session.add(
            McpServerConnectionModel(
                id=_ID,
                username=TEST_USER.username,
                name="kaggle",
                kind=KIND_DATASET,
                preset="kaggle",
                server_url="",
                status="connected",
                enabled=True,
                tool_approvals={"*": "prompt"},
            )
        )
        session.commit()
    configure_mcp_connections(engine)
    try:
        yield TestClient(_mac().app, raise_server_exceptions=False)
    finally:
        configure_mcp_connections(None)
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _post(mac: TestClient, path: str, body: dict[str, Any], headers: dict[str, str] | None = None) -> Any:
    """Send a body as ASCII JSON, so that it can hold a lone surrogate.

    Args:
        mac: The client.
        path: The path.
        body: The body.
        headers: Extra headers.

    Returns:
        The response.
    """
    return mac.post(
        path, content=json.dumps(body).encode(), headers={"Content-Type": "application/json", **(headers or {})}
    )


@pytest.mark.parametrize("field", ["tool", "conversation_id"])
def test_a_nul_in_an_approval_request_is_no_server_error(mac: TestClient, field: str) -> None:
    """The approve route takes the text; the request model already refuses a lone surrogate."""
    body = {"conversation_id": "chat-1", "tool": "dataset_read", "arguments_hash": arguments_hash({}), field: "a\0b"}

    answer = _post(mac, f"/desktop/v1/connectors/{_ID}/approvals", body)

    assert answer.status_code == 200, answer.text


def test_a_nul_in_the_connection_id_is_an_unknown_connection(mac: TestClient) -> None:
    """Both routes that read the id from the path answer 404."""
    body = {"conversation_id": "chat-1", "tool": "dataset_read", "arguments_hash": arguments_hash({})}

    assert _post(mac, "/desktop/v1/connectors/a%00b/approvals", body).status_code == 404
    assert _post(mac, "/v1/mcp/a%00b", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 404


@pytest.mark.parametrize("bad", ["a\0b", "\ud800"], ids=["nul", "lone-surrogate"])
def test_a_bad_tool_name_with_an_approval_reads_as_one_without(mac: TestClient, bad: str) -> None:
    """The approval of another tool changes nothing in the answer to a tool name that no server has."""
    body = {"conversation_id": "chat-1", "tool": "dataset_read", "arguments_hash": arguments_hash({})}
    secret = _post(mac, f"/desktop/v1/connectors/{_ID}/approvals", body).json()["approval"]
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": bad, "arguments": {}}}

    plain = _post(mac, f"/v1/mcp/{_ID}", call)
    approved = _post(mac, f"/v1/mcp/{_ID}", call, {APPROVAL_HEADER: secret, CHAT_HEADER: "chat-1"})

    assert (approved.status_code, approved.json()) == (200, plain.json())
