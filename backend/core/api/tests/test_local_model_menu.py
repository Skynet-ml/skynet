"""Tests: the Mac app chat agent lists and meters the composer's Local menu models.

The bug: in the Mac app the chat agent's ``list_models_for_agent`` read the
server catalogue, not the composer's menu, so it said its list was empty.
Every source here is a fake: no CLI, key, account or network.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from core.api import local_model_menu
from core.api.model_catalog import CatalogModel
from core.api.routers import _helpers as helpers_module
from core.api.routers import models as models_module
from core.api.tests.conftest import bypass_auth
from core.config import settings
from core.constants import TOKEN_SOURCE_BYOK, TOKEN_SOURCE_MANAGED

_CLI_ROW = {
    "value": "claude-code/sonnet",
    "label": "Sonnet",
    "provider": "claude-code",
    "provider_label": "Claude Code",
    "reasoning_efforts": ["low", "high"],
    "capabilities": [],
}
_MANAGED = [
    CatalogModel(value="openrouter/a/managed", label="Managed", provider="openrouter"),
    CatalogModel(value="anthropic/claude-direct", label="Direct", provider="anthropic"),
]
_KEYED = [
    CatalogModel(value="openrouter/a/managed", label="Keyed", provider="openrouter", byok_provider="openrouter"),
    CatalogModel(value="anthropic/claude-k", label="Claude", provider="anthropic", byok_provider="anthropic"),
]


@pytest.fixture
def engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    """Give each test an empty SQLite engine and a temp HOME, with nothing real to read.

    Args:
        tmp_path: Pytest's per-test folder.
        monkeypatch: Pytest's monkeypatch fixture.

    Yields:
        The engine.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    db = create_engine(f"sqlite:///{tmp_path / 'local.db'}", connect_args={"check_same_thread": False})
    yield db
    db.dispose()


def _menu_sources(monkeypatch: pytest.MonkeyPatch, link: list[bool]) -> None:
    """Fake the menu's three sources: one host CLI, two saved keys and the account link.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        link: One flag, read on each call, that says whether an account is linked.
    """

    async def host_cli_models() -> list[dict[str, Any]]:
        """Return one CLI row, as an installed Claude Code gives.

        Returns:
            The rows.
        """
        return [_CLI_ROW]

    monkeypatch.setattr(local_model_menu.registry, "host_cli_models", host_cli_models)
    monkeypatch.setattr(local_model_menu, "byok_catalog_for_user", lambda vault, user: SimpleNamespace(models=_KEYED))
    monkeypatch.setattr(local_model_menu, "get_byok_catalog_cached", lambda: SimpleNamespace(models=_MANAGED))
    monkeypatch.setattr(local_model_menu.hosted_link, "link_status", lambda engine, user: object() if link[0] else None)


def _client(engine: Engine) -> TestClient:
    """Mount the models router as the app does, with the menu read over ``engine``.

    Args:
        engine: The local database.

    Returns:
        A client whose caller is the test user.
    """
    app = FastAPI()
    app.include_router(
        models_module.create_models_router(local_menu=partial(local_model_menu.local_menu_models, engine))
    )
    bypass_auth(app)
    return TestClient(app)


def test_mac_agent_lists_the_composer_menu_read_at_call_time(monkeypatch: pytest.MonkeyPatch, engine: Engine) -> None:
    """The Mac app's model list is the composer menu, and an account linked mid-chat shows on the next call.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        engine: The test database.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(models_module, "get_catalog_cached", lambda: SimpleNamespace(models=[]))
    link = [False]
    _menu_sources(monkeypatch, link)
    client = _client(engine)

    before = client.get("/models/for-agent").json()["models"]
    link[0] = True
    after = client.get("/models/for-agent").json()["models"]

    assert [(row["name"], row["source"]) for row in before] == [
        ("claude-code/sonnet", "cli"),
        ("openrouter::openrouter/a/managed", "key"),
        ("anthropic/claude-k", "key"),
    ]
    assert [(row["name"], row["source"]) for row in after] == [
        ("claude-code/sonnet", "cli"),
        ("openrouter::openrouter/a/managed", "key"),
        ("anthropic/claude-k", "key"),
        ("openrouter/a/managed", "managed"),
    ]
    assert after[0]["supports_thinking"] is True


def test_mac_agent_query_filters_the_menu(monkeypatch: pytest.MonkeyPatch, engine: Engine) -> None:
    """A query narrows the Mac app's menu list by name.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        engine: The test database.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    _menu_sources(monkeypatch, [True])

    rows = _client(engine).get("/models/for-agent", params={"query": "claude"}).json()["models"]

    assert [row["name"] for row in rows] == ["claude-code/sonnet", "anthropic/claude-k"]


def test_server_agent_still_lists_the_server_catalogue(monkeypatch: pytest.MonkeyPatch, engine: Engine) -> None:
    """On the server the list stays the platform catalogue and reads no menu source.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        engine: The test database.
    """
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(models_module, "get_catalog_cached", lambda: SimpleNamespace(models=_MANAGED))

    async def no_menu(username: str) -> list[Any]:
        """Fail: the server reads no menu.

        Args:
            username: Ignored.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError("read the Mac menu")

    app = FastAPI()
    app.include_router(models_module.create_models_router(local_menu=no_menu))
    bypass_auth(app)

    rows = TestClient(app).get("/models/for-agent").json()["models"]

    assert [(row["name"], row["source"]) for row in rows] == [
        ("openrouter/a/managed", None),
        ("anthropic/claude-direct", None),
    ]


class _LM:
    """A metered LM stub with a billing source of its own, or none."""

    def __init__(self, token_source: str | None) -> None:
        """Hold the source.

        Args:
            token_source: The LM's own billing source, or ``None`` to bill as the turn.
        """
        self.token_source = token_source
        self.history: list[dict[str, Any]] = []


def test_a_turn_meters_each_subagent_under_its_own_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """A managed chat with a saved-key subagent meters the key's LM as BYOK and the rest as managed.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    parent, keyed, managed = _LM(None), _LM(TOKEN_SOURCE_BYOK), _LM(TOKEN_SOURCE_MANAGED)
    metered: list[tuple[str, list[Any]]] = []
    monkeypatch.setattr(
        helpers_module,
        "meter_llm_run",
        lambda engine, user, lms, *, description, token_source: metered.append((token_source, lms)),
    )

    async def events() -> AsyncIterator[dict[str, Any]]:
        """Yield nothing: the turn ends at once.

        Yields:
            No events.
        """
        for event in ():
            yield event

    async def drain() -> None:
        """Run the metered stream to its end."""
        stream = helpers_module.stream_with_llm_metering(
            events(),
            job_store=SimpleNamespace(engine=object()),
            username="u",
            description="Agent chat",
            usage_sink=[parent, keyed, managed],
            token_source=TOKEN_SOURCE_MANAGED,
        )
        async for _event in stream:
            pass

    asyncio.run(drain())

    assert metered == [(TOKEN_SOURCE_MANAGED, [parent, managed]), (TOKEN_SOURCE_BYOK, [keyed])]
