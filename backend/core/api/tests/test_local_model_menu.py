"""Tests: the Mac app chat's subagents list and meter the composer's Local menu models.

The subagent catalogue reads the host CLIs, the saved keys and the linked
account's Managed models as the composer does; run setup keeps the run
catalogue. Every source
here is a fake: no key, account or network.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import litellm
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from core.api import local_model_menu, model_catalog
from core.api.errors import DomainError
from core.api.model_catalog import CatalogModel
from core.api.routers import _helpers as helpers_module
from core.api.routers import models as models_module
from core.api.tests.conftest import bypass_auth
from core.config import settings
from core.constants import TOKEN_SOURCE_BYOK, TOKEN_SOURCE_MANAGED

_HOSTED = [
    CatalogModel(value="openrouter/a/managed", label="Managed", provider="openrouter", available=True),
    CatalogModel(value="openrouter/b/off", label="Off", provider="openrouter", available=False),
    CatalogModel(
        value="openrouter/c/keyed", label="Keyed", provider="openrouter", byok_provider="openrouter", available=True
    ),
    CatalogModel(value="anthropic/claude-direct", label="Direct", provider="anthropic", available=True),
    CatalogModel(value="claude-code/sonnet", label="Sonnet", provider="claude-code", available=True),
]
_KEYED = [
    CatalogModel(value="openrouter/a/managed", label="Keyed", provider="openrouter", byok_provider="openrouter"),
    CatalogModel(value="anthropic/claude-k", label="Claude", provider="anthropic", byok_provider="anthropic"),
]


@pytest.fixture(autouse=True)
def _no_cached_cli_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start each test with no host CLI rows, no background listing and no known menu, so no test leaks them.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    monkeypatch.setattr(local_model_menu, "_last_cli_rows", None)
    monkeypatch.setattr(local_model_menu, "_cli_warmup", None)
    monkeypatch.setattr(local_model_menu, "_vision", {})
    monkeypatch.setattr(model_catalog, "_openrouter_images", {})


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


def _menu_sources(monkeypatch: pytest.MonkeyPatch, *, linked: bool, hosted: Callable[[str], dict[str, Any]]) -> None:
    """Fake the menu's sources: two saved keys, the account link and the hosted ``/models`` read.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        linked: Whether an account is linked.
        hosted: Answers a hosted path, or raises as hosted does.
    """
    monkeypatch.setattr(local_model_menu, "byok_catalog_for_user", lambda vault, user: SimpleNamespace(models=_KEYED))
    monkeypatch.setattr(local_model_menu.hosted_link, "link_status", lambda engine, user: object() if linked else None)
    monkeypatch.setattr(local_model_menu.hosted_link, "hosted_get", lambda engine, user, path: hosted(path))


def _hosted_catalog(path: str) -> dict[str, Any]:
    """Answer the hosted ``/models`` read with the test catalogue.

    Args:
        path: The hosted path.

    Returns:
        The hosted catalogue, with one row that is not a model.
    """
    assert path == "/models"
    return {"models": [*(row.model_dump() for row in _HOSTED), {"value": 3}]}


def test_managed_lists_the_hosted_catalogue_as_the_composer_does(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Managed is the linked account's ``/models``: available OpenRouter rows with no key, as the composer keeps.

    Before, Managed read the bundled LiteLLM registry, so it listed models the
    account does not offer and missed the ones it does.

    Args:
        engine: The test database.
        monkeypatch: Pytest's monkeypatch fixture.
    """
    _menu_sources(monkeypatch, linked=True, hosted=_hosted_catalog)

    rows = local_model_menu.key_and_managed_models(engine, "u")

    assert [row.value for row in rows] == [
        "openrouter::openrouter/a/managed",
        "anthropic/claude-k",
        "openrouter/a/managed",
    ]


def test_the_last_menu_says_which_models_see_images(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each read replaces the answers, "sees images" wins between two rows, and an own endpoint gives none.

    Args:
        engine: The test database.
        monkeypatch: Pytest's monkeypatch fixture.
    """
    monkeypatch.setattr(local_model_menu, "_vision", {"openrouter/old/model": False})
    _menu_sources(monkeypatch, linked=True, hosted=_hosted_catalog)
    keyed = [
        _KEYED[0].model_copy(update={"supports_vision": True}),
        CatalogModel(value="lab::openai/local-1", label="Local", provider="lab", byok_provider="lab"),
    ]
    monkeypatch.setattr(local_model_menu, "byok_catalog_for_user", lambda vault, user: SimpleNamespace(models=keyed))

    local_model_menu.key_and_managed_models(engine, "u")

    assert local_model_menu._vision == {"openrouter/a/managed": True}
    assert local_model_menu.menu_sees_images("openrouter/old/model") is None


@pytest.mark.parametrize(
    ("meta", "flag", "sees"),
    [
        ({}, False, None),
        ({"supports_vision": None}, False, None),
        ({"supported_modalities": ["text", "image"]}, False, True),
        ({"supported_modalities": ["text"]}, False, None),
        ({"supports_vision": False}, False, False),
        ({"supports_vision": True}, True, True),
        (None, False, False),
        (None, True, True),
    ],
)
@pytest.mark.parametrize("named", ["openrouter/a/m", "a/m"])
def test_a_missing_flag_is_unknown_and_not_no(
    engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    meta: dict[str, Any] | None,
    flag: bool,
    sees: bool | None,
    named: str,
) -> None:
    """LiteLLM can say nothing about images. A model that only a live listing has declares its flag.

    Args:
        engine: The test database.
        monkeypatch: Pytest's monkeypatch fixture.
        meta: LiteLLM's entry, or ``None`` for no entry.
        flag: The flag of the row.
        sees: The expected answer.
        named: LiteLLM's name of the model, with or without the provider.
    """
    monkeypatch.setattr(litellm, "model_cost", {} if meta is None else {named: meta})
    row = _KEYED[0].model_copy(update={"value": "openrouter/a/m", "supports_vision": flag})
    _menu_sources(monkeypatch, linked=False, hosted=_hosted_catalog)
    monkeypatch.setattr(local_model_menu, "byok_catalog_for_user", lambda vault, user: SimpleNamespace(models=[row]))

    [listed] = local_model_menu.key_and_managed_models(engine, "u")

    assert local_model_menu.menu_sees_images("openrouter/a/m") is sees
    # The phone's list reads the row with the name of its key in front.
    assert listed.value == "openrouter::openrouter/a/m"
    assert local_model_menu.row_sees_images(listed) is sees


@pytest.mark.parametrize("known_first", [True, False])
def test_an_unknown_row_wins_over_a_no(engine: Engine, monkeypatch: pytest.MonkeyPatch, known_first: bool) -> None:
    """Two rows of one model differ: one source says no and the other says nothing, so the answer is unknown.

    Args:
        engine: The test database.
        monkeypatch: Pytest's monkeypatch fixture.
        known_first: Whether the row that says no is the first one.
    """
    _menu_sources(monkeypatch, linked=True, hosted=_hosted_catalog)
    answers = iter([False, None] if known_first else [None, False])
    monkeypatch.setattr(
        local_model_menu,
        "row_sees_images",
        lambda row: next(answers) if row.value == "openrouter/a/managed" else False,
    )

    local_model_menu.key_and_managed_models(engine, "u")

    assert local_model_menu._vision == {"openrouter/a/managed": None, "anthropic/claude-k": False}


def test_the_live_listing_wins_over_litellm(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """LiteLLM can lag OpenRouter. The menu takes what the listing of the key declares, and the rows stay the same.

    Args:
        engine: The test database.
        monkeypatch: Pytest's monkeypatch fixture.
    """
    old = {"supports_vision": False}
    names = ("a/sees", "a/blind", "a/silent")
    monkeypatch.setattr(litellm, "model_cost", {f"openrouter/{name}": old for name in names})
    listing = {
        "a/sees": {"architecture": {"input_modalities": ["text", "image"]}},
        "a/blind": {"architecture": {"input_modalities": ["text"]}},
        "a/silent": {},
    }
    monkeypatch.setattr(model_catalog, "_fetch_models_index", lambda *_: listing)
    monkeypatch.setattr(model_catalog, "_read_hosted_hidden", lambda: None)
    model_catalog.probe_byok_provider_models("openrouter", "fake")
    rows = [
        _KEYED[0].model_copy(update={"value": f"openrouter/{name}", "supports_vision": name == "a/blind"})
        for name in names
    ]
    _menu_sources(monkeypatch, linked=False, hosted=_hosted_catalog)
    monkeypatch.setattr(local_model_menu, "byok_catalog_for_user", lambda vault, user: SimpleNamespace(models=rows))

    listed = local_model_menu.key_and_managed_models(engine, "u")

    assert local_model_menu._vision == {
        "openrouter/a/sees": True,
        "openrouter/a/blind": False,
        "openrouter/a/silent": False,
    }
    assert [row.supports_vision for row in listed] == [False, True, False]


def test_a_hosted_failure_leaves_managed_empty(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """When hosted does not answer, Managed is empty and the saved keys still list.

    Args:
        engine: The test database.
        monkeypatch: Pytest's monkeypatch fixture.
    """

    def down(path: str) -> dict[str, Any]:
        """Fail as an unreachable hosted does.

        Args:
            path: Ignored.

        Raises:
            DomainError: Always.
        """
        raise DomainError("hosted_link.unreachable", status=503)

    _menu_sources(monkeypatch, linked=True, hosted=down)

    rows = local_model_menu.key_and_managed_models(engine, "u")

    assert [row.value for row in rows] == ["openrouter::openrouter/a/managed", "anthropic/claude-k"]


def test_no_link_reads_no_hosted_catalogue(engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    """With no linked account there is no Managed group, and hosted is not called.

    Args:
        engine: The test database.
        monkeypatch: Pytest's monkeypatch fixture.
    """

    def no_call(path: str) -> dict[str, Any]:
        """Fail: an unlinked Mac does not call hosted.

        Args:
            path: Ignored.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError("called hosted")

    _menu_sources(monkeypatch, linked=False, hosted=no_call)

    rows = local_model_menu.key_and_managed_models(engine, "u")

    assert [row.value for row in rows] == ["openrouter::openrouter/a/managed", "anthropic/claude-k"]


def test_mac_run_setup_lists_only_the_run_catalogue(monkeypatch: pytest.MonkeyPatch) -> None:
    """In the Mac app ``/models/for-agent`` still lists the run catalogue, with no CLI or keyed id.

    The setup agent copies a listed ``name`` into a run's model config, and
    no run path accepts a host CLI, keyed or custom-endpoint id.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(models_module, "get_catalog_cached", lambda: SimpleNamespace(models=_HOSTED[:1]))
    app = FastAPI()
    app.include_router(models_module.create_models_router())
    bypass_auth(app)

    rows = TestClient(app).get("/models/for-agent").json()["models"]

    assert [row["name"] for row in rows] == ["openrouter/a/managed"]
    assert "source" not in rows[0]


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


async def test_the_local_menu_lists_the_host_clis_first_then_the_keys_then_managed(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The subagent catalogue reads the picker's three sources in the picker's order (SKY-1373).

    Before, it read only the keys and Managed, so a host CLI model in the
    picker was not a subagent model. A CLI that lists capabilities without
    ``effort`` takes no effort level, as ``hostCliCatalog`` in the frontend.

    Args:
        engine: The test database.
        monkeypatch: Pytest's monkeypatch fixture.
    """
    _menu_sources(monkeypatch, linked=True, hosted=_hosted_catalog)

    async def host_cli_models(accounts: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
        """List two signed-in CLI models, one with no effort control.

        Args:
            accounts: The chat's accounts.

        Returns:
            The rows.
        """
        return [
            {
                "value": "claude-code/sonnet",
                "label": "Sonnet",
                "provider": "claude-code",
                "reasoning_efforts": ["high"],
            },
            {
                "value": "codex-cli/gpt-5",
                "label": "GPT-5",
                "provider": "codex-cli",
                "reasoning_efforts": ["low"],
                "capabilities": ["images"],
            },
        ]

    monkeypatch.setattr(local_model_menu.registry, "host_cli_models", host_cli_models)

    rows = await local_model_menu.local_menu_models(engine, "u")

    assert [(row.value, row.reasoning_efforts) for row in rows] == [
        ("claude-code/sonnet", ["high"]),
        ("codex-cli/gpt-5", []),
        ("openrouter::openrouter/a/managed", None),
        ("anthropic/claude-k", None),
        ("openrouter/a/managed", None),
    ]


_CLI_ROW = {"value": "claude-code/sonnet", "label": "Sonnet", "provider": "claude-code", "reasoning_efforts": ["low"]}


async def test_the_first_turn_start_lists_the_clis_once_in_the_background(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn start before any listing starts one background listing and does not wait for it.

    Before, the turn-start hint had no host CLI rows until the first subagent call (SKY-1373).

    Args:
        engine: The test database.
        monkeypatch: Pytest's monkeypatch fixture.
    """
    _menu_sources(monkeypatch, linked=False, hosted=_hosted_catalog)
    release = asyncio.Event()
    calls: list[int] = []

    async def host_cli_models(accounts: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
        """List one CLI model after the test releases the listing.

        Args:
            accounts: The chat's accounts.

        Returns:
            The rows.
        """
        calls.append(1)
        await release.wait()
        return [_CLI_ROW]

    monkeypatch.setattr(local_model_menu.registry, "host_cli_models", host_cli_models)

    first = await asyncio.wait_for(local_model_menu.local_menu_models(engine, "u", fresh_cli=False), 5)
    second = await asyncio.wait_for(local_model_menu.local_menu_models(engine, "u", fresh_cli=False), 5)
    await asyncio.sleep(0)

    assert calls == [1]
    assert not [row for row in [*first, *second] if row.value == "claude-code/sonnet"]

    release.set()
    warmup = local_model_menu._cli_warmup
    assert warmup is not None
    await warmup
    after = await local_model_menu.local_menu_models(engine, "u", fresh_cli=False)

    assert [row.value for row in after][:1] == ["claude-code/sonnet"]
    assert calls == [1]


async def test_a_failed_background_listing_keeps_the_cache_and_never_reaches_the_turn(
    engine: Engine, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A background listing that fails logs a warning, leaves the cache empty, and the turn goes on.

    Args:
        engine: The test database.
        monkeypatch: Pytest's monkeypatch fixture.
        caplog: Pytest's log capture fixture.
    """
    _menu_sources(monkeypatch, linked=False, hosted=_hosted_catalog)

    async def host_cli_models(accounts: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
        """Fail as a broken CLI would.

        Args:
            accounts: The chat's accounts.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("the CLI broke")

    monkeypatch.setattr(local_model_menu.registry, "host_cli_models", host_cli_models)

    rows = await local_model_menu.local_menu_models(engine, "u", fresh_cli=False)
    warmup = local_model_menu._cli_warmup
    assert warmup is not None
    await asyncio.wait([warmup])
    await asyncio.sleep(0)

    assert local_model_menu._last_cli_rows is None
    assert not [row for row in rows if row.provider == "codex-cli"]
    assert "Could not list the host CLIs" in caplog.text


async def test_a_chats_account_list_leaves_the_default_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the default account's rows are kept for the next turn starts."""

    async def models(accounts: Mapping[str, str] | None) -> list[dict[str, Any]]:
        """Name the row after the account."""
        return [{"id": (accounts or {}).get("codex-cli", "default")}]

    monkeypatch.setattr(local_model_menu.registry, "host_cli_models", models)
    await local_model_menu._list_host_clis()
    assert await local_model_menu._list_host_clis({"codex-cli": "work"}) == [{"id": "work"}]
    assert local_model_menu._last_cli_rows == [{"id": "default"}]
    # A chat that names the default account gets the same rows, so they are kept too.
    assert await local_model_menu._list_host_clis({"codex-cli": "first"}) == [{"id": "first"}]
    assert local_model_menu._last_cli_rows == [{"id": "first"}]
