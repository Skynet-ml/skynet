"""Tests that the web agent's wallet tool sends the balance and only the newest usage rows (SKY-798)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastmcp import Client
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...config import settings
from ...storage.models import Base, BillingCustomerModel, WalletLedgerModel
from .. import mcp_mount
from ..auth import AuthenticatedUser, get_authenticated_user
from ..routers.billing import AGENT_WALLET_USAGE_ROWS, create_billing_router

_USER = "agent-wallet@example.com"
_ROWS = 6


def _engine_with_ledger() -> Engine:
    """Build a wallet with a balance and more ledger rows than the agent gets.

    Returns:
        An in-memory engine whose ledger row ``i`` is ``i`` minutes old, so row 0 is the newest.
    """
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    now = datetime.now(UTC)
    with Session(engine) as session:
        session.add(
            BillingCustomerModel(username=_USER, stripe_customer_id="cus_x", balance_cents=700, grant_remaining=300)
        )
        for i in range(_ROWS):
            session.add(
                WalletLedgerModel(
                    username=_USER,
                    delta_cents=-(i + 1),
                    kind="run",
                    description=f"run {i}",
                    created_at=now - timedelta(minutes=i),
                )
            )
        session.commit()
    return engine


def _app(monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    """Build a hosted app with only the billing router, signed in as the test user.

    Args:
        monkeypatch: Pytest fixture used to turn local mode off.

    Returns:
        The app.
    """
    monkeypatch.setattr(settings, "local_mode", False)
    app = FastAPI()
    app.include_router(create_billing_router(job_store=SimpleNamespace(engine=_engine_with_ledger())))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(_USER, "user", ())
    return app


def test_agent_wallet_sends_the_balance_and_the_newest_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The agent route sends one balance and only the three newest ledger rows."""
    response = TestClient(_app(monkeypatch)).get("/billing/wallet/agent")
    assert response.status_code == 200
    body = response.json()
    assert AGENT_WALLET_USAGE_ROWS == 3
    assert body["balance_cents"] == 1000
    assert [row["label"] for row in body["usage"]] == ["run 0", "run 1", "run 2"]


def test_web_wallet_keeps_the_full_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """The web wallet page's route still sends every ledger row."""
    body = TestClient(_app(monkeypatch)).get("/billing/wallet").json()
    assert body["balance_cents"] == 1000
    assert [row["label"] for row in body["usage"]] == [f"run {i}" for i in range(_ROWS)]


async def test_mcp_tool_reads_the_agent_route(monkeypatch: pytest.MonkeyPatch) -> None:
    """The MCP mount serves get_wallet_for_agent from the short agent route."""
    built: list[mcp_mount.FastMCP] = []
    real = mcp_mount.FastMCP.from_openapi

    def record(**kwargs: Any) -> mcp_mount.FastMCP:
        """Keep the FastMCP server that the mount builds."""
        server = real(**kwargs)
        built.append(server)
        return server

    monkeypatch.setattr(mcp_mount.FastMCP, "from_openapi", record)
    app = _app(monkeypatch)
    mcp_mount.mount_mcp_on_app(app)
    async with Client(built[0]) as client:
        names = {tool.name for tool in await client.list_tools()}
        result = await client.call_tool("get_wallet_for_agent", {})
    assert "get_wallet_for_agent" in names
    assert "get_wallet" not in names
    body = result.structured_content or result.data
    assert body["balance_cents"] == 1000
    assert len(body["usage"]) == AGENT_WALLET_USAGE_ROWS
