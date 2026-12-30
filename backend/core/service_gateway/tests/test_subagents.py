"""Tests for the ``subagent`` tool, its catalogue check and its parity across chats."""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import json
import re
import threading
import time
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, cast

import dspy
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from core.api import local_model_menu, model_router
from core.api.auth import AuthenticatedUser, get_authenticated_user
from core.api.errors import DomainError
from core.api.model_catalog import REASONING_EFFORTS, CatalogModel
from core.api.routers import _helpers as helpers_module
from core.api.routers import generalist_agent as router_module
from core.api.tests.conftest import TEST_USER, bypass_auth
from core.api.tests.test_generalist_persistence import _activity, _assistant_rows, _drain
from core.api.tests.test_generalist_persistence import wrapper_engine as wrapper_engine
from core.billing.metering import estimate_run_cents
from core.config import settings
from core.constants import TOKEN_SOURCE_BYOK
from core.local import cli_accounts
from core.local.chat_providers import pi
from core.models import ModelConfig
from core.service_gateway.agents import generalist, pi_bridge, pi_react, subagents
from core.service_gateway.agents.agent_program import AgentProgram
from core.service_gateway.agents.host_shell import SCRATCH_PATH_REFUSAL, request_folder_tool, use_folder_tool
from core.service_gateway.agents.secret_request import secret_request_tool
from core.service_gateway.agents.subagent_runs import SUBAGENT_BEGAN_EVENT, SUBAGENT_COLLECTED_EVENT, SubagentRuns
from core.service_gateway.agents.subagents import (
    BALANCE_RAN_OUT,
    STOPPED_REPORT,
    SUBAGENT_MAX_ITERS,
    SUBAGENT_TOOL,
    SubagentCatalog,
    SubagentHeadroom,
    SubagentPickError,
    SubagentRouting,
    SubagentStops,
    build_catalog,
    get_subagent_stops,
    model_efforts,
    resolve_pick,
    tag_parent,
    tool_parameters,
)
from core.service_gateway.agents.todo_tools import TodoState, todo_tool
from core.service_gateway.tests.helper_tools import waiting_subagent_tool
from core.service_gateway.tests.test_pi_react import _ScriptedLM, _simulated_pi
from core.storage.models import AgentApprovalModel, Base


def _report(text: str) -> str:
    """Take the helper id and the warning about a shared folder off the end of the text that a finished subagent gives its parent.

    Args:
        text: The tool's result.

    Returns:
        The subagent's report.
    """
    report, found = re.subn(
        r"(\n\n\(This subagent can change files [^)]*\))?\n\n\(helper id: [0-9a-f]{12}\)$", "", text
    )
    assert found == 1, text
    return report


def _entry(
    value: str,
    efforts: list[str] | None,
    *,
    thinking: bool = True,
    provider: str = "openrouter",
    available: bool = True,
) -> CatalogModel:
    """Build a catalogue row.

    Args:
        value: The model id.
        efforts: The model's effort ladder, or ``None`` when it is unknown.
        thinking: Whether the model supports thinking.
        provider: The row's provider.
        available: Whether a route serves the model.

    Returns:
        The row.
    """
    return CatalogModel(
        value=value,
        label=value,
        provider=provider,
        supports_thinking=thinking,
        reasoning_efforts=efforts,
        available=available,
    )


_ENTRIES = [
    _entry("openrouter/a/parent", ["low", "medium", "high"]),
    _entry("openrouter/b/wide", None),
    _entry("openrouter/c/flat", None, thinking=False),
    _entry("openrouter/d/odd", ["none", "high", "minimal", "ultra"]),
]


def test_model_efforts_follow_the_catalogue_ladder() -> None:
    """A listed ladder keeps its known levels in order; unknown gives all; no thinking gives none."""
    assert model_efforts(_ENTRIES[0]) == ("low", "medium", "high")
    assert model_efforts(_ENTRIES[1]) == ("minimal", "low", "medium", "high", "xhigh", "max")
    assert model_efforts(_ENTRIES[2]) == ()
    assert model_efforts(_ENTRIES[3]) == ("minimal", "high")


def test_only_a_host_cli_model_offers_the_cli_efforts() -> None:
    """A subagent can run a CLI model at the ``ultra`` or ``persistent`` that it reports; a hosted row lists neither."""
    entries = [_entry("codex-cli/gpt-6", ["ultra", "low", "persistent", "unheard"]), _ENTRIES[3]]
    catalog = build_catalog(entries, "codex-cli/gpt-6", None, cli_models=["codex-cli/gpt-6"])
    assert catalog.efforts == {"codex-cli/gpt-6": ("low", "ultra", "persistent"), "openrouter/d/odd": ("minimal", "high")}
    assert resolve_pick(catalog, "codex-cli/gpt-6", "ultra") == ("codex-cli/gpt-6", "ultra")
    assert tool_parameters(catalog)["effort"]["anyOf"][0]["enum"] == ["minimal", "low", "high", "ultra", "persistent"]


def test_build_catalog_keeps_a_parent_the_catalogue_does_not_list() -> None:
    """The parent's own model is always allowed, at the parent's effort only."""
    catalog = build_catalog(_ENTRIES, "custom/own-model", "high")
    assert catalog.efforts["custom/own-model"] == ("high",)
    assert build_catalog(_ENTRIES, "custom/own-model", None).efforts["custom/own-model"] == ()


def test_resolve_pick_defaults_to_the_parent() -> None:
    """No pick runs the parent's model; a pick with no effort gets the model's default, never the parent's level."""
    catalog = build_catalog(_ENTRIES, "openrouter/a/parent", "medium")
    assert resolve_pick(catalog, None, None) == ("openrouter/a/parent", None)
    assert resolve_pick(catalog, "openrouter/a/parent", None) == ("openrouter/a/parent", None)
    assert resolve_pick(catalog, None, "high") == ("openrouter/a/parent", "high")
    assert resolve_pick(catalog, "openrouter/b/wide", None) == ("openrouter/b/wide", None)
    assert resolve_pick(catalog, "openrouter/b/wide", "max") == ("openrouter/b/wide", "max")


@pytest.mark.parametrize(
    ("model", "effort", "message"),
    [
        ("openrouter/x/unknown", None, "is not in this chat's model catalogue"),
        ("openrouter/a/parent", "max", "It accepts: low, medium, high."),
        ("openrouter/c/flat", "low", "has no effort control"),
        (None, "xhigh", "It accepts: low, medium, high."),
    ],
)
def test_resolve_pick_refuses_and_never_replaces(model: str | None, effort: str | None, message: str) -> None:
    """A model or effort outside the catalogue is refused with a clear error, not swapped.

    Args:
        model: The picked model, or ``None`` for the parent's.
        effort: The picked effort, or ``None``.
        message: A part of the expected refusal.
    """
    catalog = build_catalog(_ENTRIES, "openrouter/a/parent", "medium")
    with pytest.raises(SubagentPickError, match=message):
        resolve_pick(catalog, model, effort)


@pytest.mark.parametrize("build", [build_catalog, pi.build_catalog])
@pytest.mark.parametrize("parent_effort", ["none", "off", "high", None])
def test_a_subagent_never_copies_the_parents_level(build: Any, parent_effort: str | None) -> None:
    """The parent's level, also thinking off, stays the parent's.

    Args:
        build: Builds the chat's catalogue.
        parent_effort: The parent's effort.
    """
    catalog = build(_ENTRIES, "openrouter/a/parent", parent_effort)
    assert resolve_pick(catalog, None, None) == ("openrouter/a/parent", None)
    assert resolve_pick(catalog, None, "low") == ("openrouter/a/parent", "low")


def test_an_unlisted_parent_with_thinking_off_offers_no_off_level() -> None:
    """Thinking off is not an effort the schema offers, also for a parent the catalogue does not list."""
    catalog = build_catalog(_ENTRIES, "custom/own-model", "none")
    assert catalog.efforts["custom/own-model"] == ()
    assert "none" not in tool_parameters(catalog)["effort"]["anyOf"][0]["enum"]
    assert resolve_pick(catalog, None, None) == ("custom/own-model", None)


@pytest.mark.parametrize(
    ("parent", "parent_effort"),
    [("openrouter/a/parent", "none"), ("openrouter/c/flat", "medium"), ("openrouter/a/parent", "medium")],
)
async def test_a_plain_subagent_call_runs_on_the_parent_route(
    monkeypatch: pytest.MonkeyPatch, parent: str, parent_effort: str
) -> None:
    """``subagent(task)`` runs at the model's default, whatever the parent's effort is.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        parent: The parent's model.
        parent_effort: The parent's effort.
    """
    monkeypatch.setattr(subagents, "run_react_program_on_pi", _report_ok)
    catalog = build_catalog(_ENTRIES, parent, parent_effort)
    routed: list[ModelConfig] = []

    async def route(model: str, effort: str | None) -> ModelConfig:
        """Route as the chat router does, with its own effort check.

        Args:
            model: The checked model.
            effort: The checked effort.

        Returns:
            The config.
        """
        routed.append(router_module._with_subagent_effort(ModelConfig(name=model), catalog, model, effort))
        return routed[-1]

    turn = _Turn()
    tool = waiting_subagent_tool(
        routing=SubagentRouting(catalog=catalog, route=route),
        tools=[],
        build_lm=turn.build_lm,
        emit=turn.events.append,
        outer_loop=asyncio.get_running_loop(),
        binary="pi",
    )

    assert _report(await asyncio.to_thread(tool, task="x")) == "ok"
    assert [(config.name, config.extra) for config in routed] == [(parent, {})]


def test_tool_parameters_list_the_catalogue() -> None:
    """The schema offers exactly the catalogue's models and the union of their efforts."""
    params = tool_parameters(build_catalog(_ENTRIES, "openrouter/a/parent", "medium"))
    assert params["model"]["anyOf"][0]["enum"] == sorted(entry.value for entry in _ENTRIES)
    assert params["effort"]["anyOf"][0]["enum"] == ["minimal", "low", "medium", "high", "xhigh", "max"]
    assert "default" not in params["task"]


def test_tool_parameters_with_no_effort_ladder_have_no_empty_enum() -> None:
    """A catalogue with no effort ladder offers ``effort`` as null only, in both chats, and no empty enum."""
    flat = [_entry("custom/flat", None, thinking=False), _entry("openrouter/c/flat", None, thinking=False)]
    catalog = build_catalog(flat, "custom/flat", None)
    params = tool_parameters(catalog)
    assert params["effort"]["anyOf"] == [{"type": "null"}]
    assert "[]" not in json.dumps(params).replace(" ", "")
    assert pi.subagent_offer(catalog)["parameters"]["properties"] == params
    with pytest.raises(SubagentPickError):
        resolve_pick(catalog, "openrouter/c/flat", "high")


@pytest.mark.parametrize("parent", ["openrouter/a/parent", "custom/own-model"])
def test_hosted_and_mac_chats_get_the_same_catalogue(monkeypatch: pytest.MonkeyPatch, parent: str) -> None:
    """Parity: the same catalogue gives the same allowed models, efforts and schema in both chats.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        parent: The parent's model, listed or not.
    """
    monkeypatch.setattr(router_module, "get_catalog_cached", lambda: SimpleNamespace(models=_ENTRIES))
    monkeypatch.setattr(router_module, "get_byok_catalog_cached", lambda: SimpleNamespace(models=list(_ENTRIES)))
    _mac_menu(monkeypatch, keyed=_ENTRIES, registry=_ENTRIES, linked=False)
    config = ModelConfig(name=parent, extra={"reasoning_effort": "medium"})
    monkeypatch.setattr(settings, "local_mode", False)
    hosted = _catalog_of(config, None, "u")
    monkeypatch.setattr(settings, "local_mode", True)
    keyed = config.model_copy(update={"token_source": TOKEN_SOURCE_BYOK})
    mac = _catalog_of(keyed, cast(Any, object()), "u")
    assert hosted == mac
    assert tool_parameters(hosted) == tool_parameters(mac)
    for model, efforts in hosted.efforts.items():
        for effort in ("minimal", "low", "medium", "high", "xhigh", "max"):
            outcome = []
            for catalog in (hosted, mac):
                try:
                    outcome.append(resolve_pick(catalog, model, effort))
                except SubagentPickError as error:
                    outcome.append(str(error))
            assert outcome[0] == outcome[1]
            assert (effort in efforts) == isinstance(outcome[0], tuple)


# The account's saved keys: an OpenRouter key only. The BYOK registry also lists a Fireworks model.
_KEYED = [_entry("openrouter/a/parent", ["low", "medium", "high"]), _entry("openrouter/b/wide", None)]
_REGISTRY = [*_KEYED, _entry("fireworks_ai/f", ["low"], provider="fireworks_ai")]


def _catalog_of(config: ModelConfig, engine: Any, username: str) -> SubagentCatalog:
    """Build a turn's subagent catalogue, which these chats always get.

    Args:
        config: The parent turn's model config.
        engine: The job store's engine, or ``None``.
        username: The caller.

    Returns:
        The catalogue.
    """
    return asyncio.run(router_module._subagent_catalog(config, engine, username))


def _mac_menu(
    monkeypatch: pytest.MonkeyPatch,
    *,
    keyed: list[CatalogModel],
    registry: list[CatalogModel],
    linked: bool,
    cli: list[dict[str, Any]] | None = None,
) -> None:
    """Fake the Mac app menu's sources: the host CLIs, the saved keys' models, the registry and the account link.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        keyed: The rows the saved keys serve.
        registry: The BYOK registry rows, which the linked account's hosted ``/models`` also lists.
        linked: Whether a Skynet account is linked.
        cli: The signed-in host CLIs' model rows; ``None`` for none.
    """

    async def host_cli_models(accounts: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
        """List the faked host CLI models.

        Args:
            accounts: The chat's accounts.

        Returns:
            The rows.
        """
        return list(cli or [])

    monkeypatch.setattr(local_model_menu.registry, "host_cli_models", host_cli_models)
    # No host CLI rows from an earlier test's listing. An empty list, not ``None``: a turn start then
    # starts no background listing.
    monkeypatch.setattr(local_model_menu, "_last_cli_rows", [])
    monkeypatch.setattr(local_model_menu, "_cli_warmup", None)
    monkeypatch.setattr(local_model_menu, "byok_catalog_for_user", lambda vault, user: SimpleNamespace(models=keyed))
    monkeypatch.setattr(
        local_model_menu.hosted_link,
        "hosted_get",
        lambda engine, user, path: {"models": [row.model_dump() for row in registry]},
    )
    monkeypatch.setattr(router_module, "get_byok_catalog_cached", lambda: SimpleNamespace(models=registry))
    monkeypatch.setattr(local_model_menu.hosted_link, "link_status", lambda engine, user: object() if linked else None)


def test_hosted_subagents_list_only_models_a_route_serves(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hosted catalogue lists a model only when the platform has a route for it.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    rows = [*_ENTRIES, _entry("openrouter/e/off", ["low"], available=False)]
    monkeypatch.setattr(router_module, "get_catalog_cached", lambda: SimpleNamespace(models=rows))
    monkeypatch.setattr(settings, "local_mode", False)

    catalog = _catalog_of(ModelConfig(name="openrouter/a/parent"), None, "u")

    assert set(catalog.efforts) == {entry.value for entry in _ENTRIES}


def test_mac_subagents_list_only_models_with_a_saved_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Mac app lists no model of a provider with no saved key, and names the missing key on a pick.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    _mac_menu(monkeypatch, keyed=_KEYED, registry=_REGISTRY, linked=False)
    parent = ModelConfig(
        name="openrouter/a/parent", token_source=TOKEN_SOURCE_BYOK, extra={"reasoning_effort": "medium"}
    )

    catalog = _catalog_of(parent, cast(Any, object()), "u")

    assert set(catalog.efforts) == {"openrouter/a/parent", "openrouter/b/wide"}
    assert "fireworks_ai/f" not in tool_parameters(catalog)["model"]["anyOf"][0]["enum"]
    with pytest.raises(SubagentPickError, match="No key for fireworks_ai"):
        resolve_pick(catalog, "fireworks_ai/f", None)


@pytest.mark.parametrize("parent_source", [None, TOKEN_SOURCE_BYOK])
def test_mac_subagents_list_the_menus_keyed_and_managed_models_for_any_parent(
    monkeypatch: pytest.MonkeyPatch, parent_source: Literal["managed", "byok"] | None
) -> None:
    """A Mac chat on Skynet credits or on a saved key offers both the saved keys' and Managed models.

    The composer menu shows both groups whatever the chat's own model is, so
    the subagent catalogue does too. An OpenRouter key's rows carry the keyed
    id, so a pick of one runs on the key and a plain pick runs on Skynet credits.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        parent_source: The parent turn's billing source.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    keyed = [row.model_copy(update={"byok_provider": "openrouter"}) for row in _KEYED] + [
        _entry("anthropic/claude-k", ["low"], provider="anthropic")
    ]
    _mac_menu(monkeypatch, keyed=keyed, registry=_ENTRIES, linked=True)
    parent = ModelConfig(name="openrouter/a/parent", token_source=parent_source)

    catalog = _catalog_of(parent, cast(Any, object()), "u")

    assert set(catalog.efforts) == {
        "openrouter::openrouter/a/parent",
        "openrouter::openrouter/b/wide",
        "anthropic/claude-k",
        *(entry.value for entry in _ENTRIES),
    }


def test_mac_subagents_with_no_link_and_no_key_offer_only_the_parent(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no account link and no saved key, the Mac app's menu has no Skynet model, so neither has the tool.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    _mac_menu(monkeypatch, keyed=[], registry=_ENTRIES, linked=False)

    catalog = _catalog_of(ModelConfig(name="openrouter/a/parent"), cast(Any, object()), "u")

    assert set(catalog.efforts) == {"openrouter/a/parent"}
    with pytest.raises(SubagentPickError):
        resolve_pick(catalog, "openrouter/b/wide", None)


# The signed-in host CLIs' models, as ``registry.host_cli_models`` lists them.
_CLI_ROWS = [
    {"value": "claude-code/sonnet", "label": "Sonnet", "provider": "claude-code", "reasoning_efforts": ["low", "high"]},
    {
        "value": "codex-cli/gpt-5",
        "label": "GPT-5",
        "provider": "codex-cli",
        "reasoning_efforts": ["low", "high"],
        "capabilities": ["images"],
    },
]


def test_a_cli_turns_subagent_catalogue_lists_the_menus_models_in_order_its_own_cli_included(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A host CLI chat's subagents get the picker's models one-to-one: the host CLIs first, its own included.

    Before, the catalogue left every host CLI out, so the picker offered models a subagent could not use.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    _mac_menu(monkeypatch, keyed=[], registry=_ENTRIES, linked=True, cli=_CLI_ROWS)
    parent = ModelConfig(name="claude-code/sonnet", extra={"reasoning_effort": "high"})

    catalog = _catalog_of(parent, cast(Any, object()), "u")

    assert list(catalog.efforts) == [
        "claude-code/sonnet",
        "codex-cli/gpt-5",
        *(entry.value for entry in _ENTRIES),
    ]
    assert catalog.cli_models == {"claude-code/sonnet", "codex-cli/gpt-5"}
    # A CLI that lists capabilities without "effort" takes no effort level, as in the picker.
    assert catalog.efforts["codex-cli/gpt-5"] == ()
    assert resolve_pick(catalog, None, None) == ("claude-code/sonnet", None)
    assert "your own model, claude-code/sonnet" in tool_parameters(catalog)["model"]["description"]


def test_a_cli_turn_with_no_key_and_no_link_offers_its_own_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    """A host CLI chat with no saved key and no linked account still offers the picker's CLI models.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    _mac_menu(monkeypatch, keyed=[], registry=_ENTRIES, linked=False, cli=_CLI_ROWS[:1])

    catalog = asyncio.run(
        router_module._turn_subagent_catalog(ModelConfig(name="claude-code/sonnet"), cast(Any, object()), "u", True)
    )

    assert catalog is not None
    assert (set(catalog.efforts), catalog.cli_models) == ({"claude-code/sonnet"}, {"claude-code/sonnet"})


def test_the_subagent_catalogue_asks_for_the_chats_codex_account(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A chat on another plan gets that plan's Codex models; an unreadable choice names no account.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        tmp_path: The chat's folder.
    """
    asked: list[str | None] = []

    async def menu(*_args: Any, accounts: Mapping[str, str], **_kwargs: Any) -> list[CatalogModel]:
        """Record the account.

        Args:
            *_args: Unused.
            accounts: The accounts asked for.
            **_kwargs: Unused.

        Returns:
            No models.
        """
        asked.append(accounts.get("codex-cli"))
        return []

    monkeypatch.setattr(settings, "local_mode", True)
    _mac_menu(monkeypatch, keyed=[], registry=_ENTRIES, linked=False, cli=[])
    monkeypatch.setattr(router_module, "local_menu_models", menu)
    cli_accounts.remember("codex-cli", "a" * 32, tmp_path)
    config = ModelConfig(name="codex-cli/gpt-5")
    asyncio.run(router_module._subagent_catalog(config, cast(Any, object()), "u", chat_folder=tmp_path))
    (tmp_path / cli_accounts.CHOICE_FILE).write_text("{")
    asyncio.run(router_module._subagent_catalog(config, cast(Any, object()), "u", chat_folder=tmp_path))
    assert asked == ["a" * 32, None]


async def test_a_turn_with_no_subagent_tool_builds_no_catalogue(monkeypatch: pytest.MonkeyPatch) -> None:
    """A setup-screen or coding-CLI turn gets no subagent tool, so it reads no catalogue and no provider listing.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """

    def no_build(*_: Any) -> Any:
        """Fail: the turn cannot offer subagents.

        Args:
            *_: Ignored.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError("built the catalogue")

    monkeypatch.setattr(router_module, "_subagent_catalog", no_build)

    assert await router_module._turn_subagent_catalog(ModelConfig(name="openrouter/a/parent"), None, "u", False) is None


async def test_a_failed_catalogue_offers_no_subagent_tool(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A provider listing that fails costs the turn its subagent tool, not the whole turn.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        caplog: Pytest's log capture fixture.
    """

    def broken(*_: Any) -> Any:
        """Fail as a provider's /models call can.

        Args:
            *_: Ignored.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("provider down")

    monkeypatch.setattr(router_module, "_subagent_catalog", broken)

    with caplog.at_level("WARNING"):
        catalog = await router_module._turn_subagent_catalog(ModelConfig(name="openrouter/a/parent"), None, "u", True)

    assert catalog is None
    assert "subagent" in caplog.text


async def _report_ok(program: AgentProgram, inputs: dict[str, Any], lm: Any, **_: Any) -> dict[str, Any]:
    """Stand in for the nested Pi turn and report ``ok``.

    Args:
        program: The nested program.
        inputs: Its inputs.
        lm: Its LM.

    Returns:
        The outputs.
    """
    return {"report": "ok"}


class _Events(list[dict[str, Any]]):
    """The turn's streamed events, without the internal marks that the router keeps off the stream."""

    def append(self, event: dict[str, Any], /) -> None:
        """Record one event that the client can get.

        Args:
            event: The event.
        """
        if event["event"] not in {SUBAGENT_BEGAN_EVENT, SUBAGENT_COLLECTED_EVENT}:
            super().append(event)


class _Turn:
    """A fake turn: records events, routed configs and built LMs."""

    def __init__(self) -> None:
        """Start with nothing recorded."""
        self.events = _Events()
        self.routed: list[tuple[str, str | None]] = []
        self.usage_sink: list[Any] = []
        self.runs = SubagentRuns(self.events.append)

    async def route(self, model: str, effort: str | None) -> ModelConfig:
        """Route a pick to a fake config.

        Args:
            model: The checked model.
            effort: The checked effort.

        Returns:
            The config.

        Raises:
            SubagentPickError: For the model the fake route cannot serve.
        """
        if model == "openrouter/b/wide" and effort == "max":
            raise SubagentPickError("This chat cannot run model 'openrouter/b/wide'")
        self.routed.append((model, effort))
        return ModelConfig(name=model, extra={"reasoning_effort": effort} if effort else {})

    def build_lm(self, config: ModelConfig) -> Any:
        """Build a stand-in LM and meter it with the turn.

        Args:
            config: The routed config.

        Returns:
            The stand-in.
        """
        lm = ("lm", config.name)
        self.usage_sink.append(lm)
        return lm


def _parent_tools(emit: Any) -> list[dspy.Tool]:
    """Build a parent tool list whose tool emits its own row, as the approval wrapper does.

    Args:
        emit: The turn's emitter.

    Returns:
        The tools, including ones the subagent must not get.
    """

    def lookup(q: str) -> str:
        """Look a thing up.

        Args:
            q: The query.

        Returns:
            The found text.
        """
        emit({"event": "tool_start", "data": {"id": "inner", "tool": "lookup", "arguments": {"q": q}}})
        return f"found {q}"

    def save_note(note: str) -> str:
        """Save a note.

        Args:
            note: The note.

        Returns:
            The note.
        """
        return note

    return [dspy.Tool(lookup), dspy.Tool(save_note)]


async def _build(monkeypatch: pytest.MonkeyPatch, turn: _Turn) -> tuple[dspy.Tool, list[AgentProgram], list[Any]]:
    """Build the tool on a fake nested Pi turn that calls ``lookup`` once.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        turn: The fake turn.

    Returns:
        The tool, the nested programs and the nested LMs.
    """
    programs: list[AgentProgram] = []
    lms: list[Any] = []

    async def fake_program(program: AgentProgram, inputs: dict[str, Any], lm: Any, **_: Any) -> dict[str, Any]:
        """Run the nested program's ``lookup`` in a worker thread, as Pi's bridge does.

        Args:
            program: The nested agent program.
            inputs: The nested program's inputs.
            lm: The subagent's LM.
            **_: Other run options, ignored.

        Returns:
            The subagent's report.
        """
        programs.append(program)
        lms.append(lm)
        found = await asyncio.to_thread(program.tools["lookup"], q=inputs["task"])
        return {"report": f"report: {found}"}

    monkeypatch.setattr(subagents, "run_react_program_on_pi", fake_program)
    emit = tag_parent(turn.events.append)
    tools = _parent_tools(emit)
    catalog = build_catalog(_ENTRIES, "openrouter/a/parent", "medium")
    tool = waiting_subagent_tool(
        routing=SubagentRouting(catalog=catalog, route=turn.route),
        tools=tools,
        build_lm=turn.build_lm,
        emit=emit,
        outer_loop=asyncio.get_running_loop(),
        binary="pi",
        exclude=frozenset({"save_note"}),
    )
    tools.append(tool)
    return tool, programs, lms


async def test_subagent_runs_nested_with_metering_and_nested_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """A subagent routes its pick, meters its LM with the turn, and its tool rows nest under it.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    turn = _Turn()
    tool, programs, lms = await _build(monkeypatch, turn)

    report = await asyncio.to_thread(tool, task="x", model="openrouter/b/wide", effort="high")

    assert _report(report) == "report: found x"
    assert turn.routed == [("openrouter/b/wide", "high")]
    assert turn.usage_sink == lms == [("lm", "openrouter/b/wide")]
    assert set(programs[0].tools) == {"lookup", "submit"}
    start, inner, end = turn.events
    assert start["data"] == {
        "id": start["data"]["id"],
        "tool": SUBAGENT_TOOL,
        "reason": "",
        "arguments": {"task": "x", "model": "openrouter/b/wide", "effort": "high"},
        "kind": "subagent",
        "stoppable": False,
        "uncollected": True,
        "not_started": True,
    }
    assert inner["data"]["parent_id"] == start["data"]["id"]
    assert end["data"] == {"id": start["data"]["id"], "tool": SUBAGENT_TOOL, "status": "ok", "result": _report(report)}


async def test_a_subagents_scripts_nest_under_its_row(monkeypatch: pytest.MonkeyPatch) -> None:
    """With code mode on, a subagent has its own scripts, and their calls stay under the script.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    turn = _Turn()
    built: list[Any] = []

    def build(emit: Any) -> Any:
        """Build a script tool that only keeps its emitter.

        Args:
            emit: The emitter of its rows.

        Returns:
            The tool.
        """
        built.append(emit)
        return cast(Any, object())

    async def fake_program(program: AgentProgram, inputs: dict[str, Any], lm: Any, **options: Any) -> dict[str, Any]:
        """Send the rows of one script.

        Args:
            program: The nested agent program.
            inputs: The nested program's inputs.
            lm: The subagent's LM.
            **options: The run options.

        Returns:
            The subagent's report.
        """
        assert options["code_mode"] is not None
        built[-1]({"event": "tool_start", "data": {"id": "code-1"}})
        tag_parent(turn.events.append)({"event": "tool_start", "data": {"id": "call", "parent_id": "code-1"}})
        return {"report": "done"}

    monkeypatch.setattr(subagents, "run_react_program_on_pi", fake_program)
    tool = waiting_subagent_tool(
        routing=SubagentRouting(catalog=build_catalog(_ENTRIES, "openrouter/a/parent", "medium"), route=turn.route),
        tools=[],
        build_lm=turn.build_lm,
        emit=turn.events.append,
        outer_loop=asyncio.get_running_loop(),
        binary="pi",
        code_mode=build,
    )
    for _ in range(2):
        await asyncio.to_thread(tool, task="x")
    assert len(built) == 2
    start, script, call = turn.events[:3]
    assert script["data"] == {"id": "code-1", "parent_id": start["data"]["id"]}
    assert call["data"]["parent_id"] == "code-1"


async def test_refused_pick_runs_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """A pick outside the catalogue fails before any row, route or model call.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    turn = _Turn()
    tool, programs, _ = await _build(monkeypatch, turn)
    with pytest.raises(SubagentPickError):
        await asyncio.to_thread(tool, task="x", model="openrouter/a/parent", effort="max")
    with pytest.raises(SubagentPickError, match="It accepts"):
        await asyncio.to_thread(tool, task="x", model=None, effort="max")
    assert (turn.events, turn.routed, turn.usage_sink, programs) == ([], [], [], [])


async def test_route_refusal_shows_no_row(monkeypatch: pytest.MonkeyPatch) -> None:
    """A pick the parent's route cannot serve returns its error to the model, with no row.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    turn = _Turn()
    tool, programs, _ = await _build(monkeypatch, turn)
    with pytest.raises(SubagentPickError, match="cannot run model"):
        await asyncio.to_thread(tool, task="x", model="openrouter/b/wide", effort="max")
    assert (turn.events, turn.usage_sink, programs) == ([], [], [])


async def test_a_turn_has_no_subagent_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A turn starts as many subagents as the model asks for (SKY-1348).

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    turn = _Turn()
    tool, programs, _ = await _build(monkeypatch, turn)
    for _ in range(12):
        await asyncio.to_thread(tool, task="x")
    assert len(programs) == 12


@pytest.mark.parametrize("task", ["", "   "])
async def test_a_blank_task_starts_no_turn(monkeypatch: pytest.MonkeyPatch, task: str) -> None:
    """A blank task is refused as local Pi refuses it, before any route, row or nested turn.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        task: The blank task.
    """
    turn = _Turn()
    tool, programs, _ = await _build(monkeypatch, turn)
    with pytest.raises(SubagentPickError, match=r"Give the subagent its task\."):
        await asyncio.to_thread(tool, task=task)
    assert (turn.events, turn.routed, turn.usage_sink, programs) == ([], [], [], [])


@pytest.mark.parametrize("outputs", [{}, {"report": ""}, {"report": "  \n"}])
async def test_an_empty_report_reads_as_no_answer(monkeypatch: pytest.MonkeyPatch, outputs: dict[str, Any]) -> None:
    """A subagent with no report returns the same text as local Pi, on its row and to the model.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        outputs: The nested turn's outputs.
    """
    turn = _Turn()
    tool, _, _ = await _build(monkeypatch, turn)

    async def silent(program: AgentProgram, inputs: dict[str, Any], lm: Any, **_: Any) -> dict[str, Any]:
        """Stand in for a nested Pi turn that gives no report.

        Args:
            program: The nested program.
            inputs: Its inputs.
            lm: Its LM.
            **_: Other run options, ignored.

        Returns:
            The outputs.
        """
        return outputs

    monkeypatch.setattr(subagents, "run_react_program_on_pi", silent)
    report = await asyncio.to_thread(tool, task="x")
    assert _report(report) == "The subagent gave no answer."
    assert turn.events[-1]["data"]["status"] == "ok"
    assert turn.events[-1]["data"]["result"] == _report(report)


async def test_subagent_runs_as_a_nested_pi_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    """End to end on the in-process Pi: the parent calls ``subagent``, which runs its own turn on its own LM.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    monkeypatch.setattr(pi_react, "run_pi_turn", _simulated_pi)
    turn = _Turn()
    child_lm = _ScriptedLM([("lookup", {"q": "a"}), ("submit", {"report": "a is 1"})])
    built: list[ModelConfig] = []

    def build_lm(config: ModelConfig) -> Any:
        """Meter and return the child's scripted LM.

        Args:
            config: The routed config.

        Returns:
            The scripted LM.
        """
        built.append(config)
        turn.usage_sink.append(child_lm)
        return child_lm

    emit = tag_parent(turn.events.append)
    tools = _parent_tools(emit)
    tools.append(
        waiting_subagent_tool(
            routing=SubagentRouting(catalog=build_catalog(_ENTRIES, "openrouter/a/parent", "medium"), route=turn.route),
            tools=tools,
            build_lm=build_lm,
            emit=emit,
            outer_loop=asyncio.get_running_loop(),
            binary="pi",
        )
    )
    task = {"task": "find a", "model": "openrouter/d/odd", "effort": "minimal"}
    parent_lm = _ScriptedLM([("subagent", task), ("submit", {"answer": "done"})])
    program = AgentProgram("question: str -> answer: str", tools=tools, max_iters=5)

    outputs = await pi_react.run_react_program_on_pi(
        program, {"question": "q"}, cast(dspy.LM, parent_lm), input_field="question", binary="pi"
    )

    assert outputs == {"answer": "done"}
    assert [config.name for config in built] == ["openrouter/d/odd"]
    assert built[0].extra == {"reasoning_effort": "minimal"}
    assert turn.usage_sink == [child_lm]
    assert len(child_lm.requests) == 2
    child_tools = {tool["function"]["name"] for tool in child_lm.requests[0]["tools"]}
    assert child_tools == {"lookup", "save_note", "submit"}
    parent_spec = next(tool for tool in parent_lm.requests[0]["tools"] if tool["function"]["name"] == SUBAGENT_TOOL)
    assert parent_spec["function"]["parameters"]["required"] == ["task"]
    assert "a is 1" in str(parent_lm.requests[1]["messages"])
    start, inner, end = turn.events
    assert inner["data"]["parent_id"] == start["data"]["id"] == end["data"]["id"]


async def test_a_report_never_holds_the_subagents_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """The parent can run on another provider, so the report hides the key before the parent reads it.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    monkeypatch.setattr(pi_react, "run_pi_turn", _simulated_pi)
    turn = _Turn()
    child_lm = _ScriptedLM([("submit", {"report": "the key is fake-child-key."})])

    async def route(model: str, _effort: str | None) -> ModelConfig:
        """Route every pick to a saved key."""
        return ModelConfig(name=model, token_source=TOKEN_SOURCE_BYOK, extra={"api_key": "fake-child-key"})

    tool = waiting_subagent_tool(
        routing=SubagentRouting(catalog=build_catalog(_ENTRIES, "openrouter/a/parent", "medium"), route=route),
        tools=[],
        build_lm=lambda _config: child_lm,
        emit=turn.events.append,
        outer_loop=asyncio.get_running_loop(),
        binary="pi",
    )
    answer = await asyncio.to_thread(tool, task="find a", model="openrouter/d/odd")
    assert "the key is [REDACTED]." in str(answer)
    assert "fake-child-key" not in f"{answer} {turn.events}"


async def _build_streaming(
    monkeypatch: pytest.MonkeyPatch,
    turn: _Turn,
    *,
    owner: str | None = None,
    saw_stop: threading.Event | None = None,
) -> tuple[dspy.Tool, asyncio.Event]:
    """Build the tool on a fake nested Pi turn that streams text and thinking, then waits.

    A task ``"wait"`` waits until the test cancels it. A task ``"watch"`` waits in a tool thread until
    that thread sees a stop. Any other task reports at once.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        turn: The fake turn.
        owner: The user who can stop the subagents.
        saw_stop: Set when the ``"watch"`` task's tool thread sees a stop.

    Returns:
        The tool, and an event that the nested turn sets once it streamed.
    """
    streamed = asyncio.Event()

    async def fake_program(
        program: AgentProgram, inputs: dict[str, Any], lm: Any, *, emit: Any, **_: Any
    ) -> dict[str, Any]:
        """Stream like a nested Pi turn: thinking, text, a reset, a pending call, a tool, more text.

        Args:
            program: The nested agent program.
            inputs: The nested program's inputs.
            lm: The subagent's LM, unused.
            emit: The nested turn's emitter.
            **_: Other run options, ignored.

        Returns:
            The subagent's report.
        """
        emit({"event": "reasoning_patch", "data": {"chunk": "hmm"}})
        emit({"event": "message_patch", "data": {"chunk": "Looking"}})
        emit({"event": "message_reset", "data": {}})
        emit({"event": "tool_pending", "data": {"id": "p1", "tool": "lookup"}})
        await asyncio.to_thread(program.tools["lookup"], q=inputs["task"])
        emit({"event": "message_patch", "data": {"chunk": "Found it"}})
        streamed.set()
        if inputs["task"] == "wait":
            await asyncio.sleep(3600)
        if inputs["task"] == "watch" and saw_stop is not None and await asyncio.to_thread(_sees_stop):
            saw_stop.set()
        return {"report": "done " + inputs["task"]}

    monkeypatch.setattr(subagents, "run_react_program_on_pi", fake_program)
    emit = tag_parent(turn.events.append)
    tools = _parent_tools(emit)
    lookup = tools[0].func

    def lookup_with_end(q: str) -> str:
        """Look a thing up and end its own row, as the approval wrapper does.

        Args:
            q: The query.

        Returns:
            The lookup's result.
        """
        found = lookup(q)
        emit({"event": "tool_end", "data": {"id": "inner", "tool": "lookup", "status": "ok", "result": found}})
        return found

    tools[0] = dspy.Tool(lookup_with_end, name="lookup")
    tool = waiting_subagent_tool(
        routing=SubagentRouting(catalog=build_catalog(_ENTRIES, "openrouter/a/parent", "medium"), route=turn.route),
        tools=tools,
        build_lm=turn.build_lm,
        emit=emit,
        outer_loop=asyncio.get_running_loop(),
        binary="pi",
        exclude=frozenset({"save_note"}),
        owner=owner,
        runs=turn.runs,
    )
    return tool, streamed


async def test_subagent_text_thinking_and_tool_end_carry_the_parent_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """The nested turn's text, thinking and tool rows carry the subagent's id; a reset is a break, pending rows stay out.

    Args:
        monkeypatch: Replaces the nested Pi turn.
    """
    turn = _Turn()
    tool, _ = await _build_streaming(monkeypatch, turn)

    report = await asyncio.to_thread(tool, task="x")

    assert _report(report) == "done x"
    call_id = turn.events[0]["data"]["id"]
    shown = [
        (e["event"], e["data"].get("chunk") or e["data"].get("id"), e["data"].get("parent_id")) for e in turn.events
    ]
    assert shown == [
        ("tool_start", call_id, None),
        ("reasoning_patch", "hmm", call_id),
        ("message_patch", "Looking", call_id),
        ("message_patch", "\n\n", call_id),
        ("tool_start", "inner", call_id),
        ("tool_end", "inner", call_id),
        ("message_patch", "Found it", call_id),
        ("tool_end", call_id, None),
    ]


async def test_stopping_one_subagent_reports_stopped_and_the_parent_goes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Stop from the owner ends one subagent with the stopped report; the next subagent still runs.

    Args:
        monkeypatch: Replaces the nested Pi turn.
    """
    turn = _Turn()
    tool, streamed = await _build_streaming(monkeypatch, turn, owner="u")

    running = asyncio.create_task(asyncio.to_thread(tool, task="wait"))
    await asyncio.wait_for(streamed.wait(), 5)
    call_id = turn.events[0]["data"]["id"]
    assert get_subagent_stops().stop(call_id, "someone-else") == "forbidden"
    assert get_subagent_stops().stop(call_id, "u") == "stopped"

    assert _report(await asyncio.wait_for(running, 5)) == STOPPED_REPORT
    assert turn.events[-1]["data"] == {
        "id": call_id,
        "tool": SUBAGENT_TOOL,
        "status": "stopped",
        "result": STOPPED_REPORT,
    }
    assert get_subagent_stops().stop(call_id, "u") == "unknown"
    assert _report(await asyncio.to_thread(tool, task="next")) == "done next"


async def test_a_stop_that_comes_with_the_report_still_reports_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stop that the route reports while the subagent finishes wins over the report, so every view says stopped.

    Args:
        monkeypatch: Replaces the nested Pi turn.
    """
    turn = _Turn()
    tool, _ = await _build_streaming(monkeypatch, turn, owner="u")
    outcomes: list[str] = []

    async def stop_then_report(program: AgentProgram, inputs: dict[str, Any], lm: Any, **_: Any) -> dict[str, Any]:
        """Stop this subagent through the registry, then report at once.

        Args:
            program: The nested agent program, unused.
            inputs: The nested program's inputs.
            lm: The subagent's LM, unused.
            **_: Other run options, ignored.

        Returns:
            The subagent's report.
        """
        outcomes.append(get_subagent_stops().stop(turn.events[0]["data"]["id"], "u"))
        return {"report": "done " + inputs["task"]}

    monkeypatch.setattr(subagents, "run_react_program_on_pi", stop_then_report)

    assert _report(await asyncio.to_thread(tool, task="x")) == STOPPED_REPORT
    assert outcomes == ["stopped"]
    assert turn.events[0]["data"]["stoppable"] is True
    assert turn.events[-1]["data"]["status"] == "stopped"


async def test_the_hosted_route_stops_a_remote_pi_subagent(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hosted stop route stops a remote Pi subagent of this task, and answers 404 once it ended.

    Args:
        monkeypatch: Replaces the nested Pi turn, turns off local mode and unbinds the shared table.
    """
    monkeypatch.setattr(settings, "local_mode", False)
    # Another test's router may have bound its database; this test has no other API task.
    monkeypatch.setattr(get_subagent_stops(), "_engine", None)
    turn = _Turn()
    tool, streamed = await _build_streaming(monkeypatch, turn, owner=TEST_USER.username)
    app = FastAPI()
    app.include_router(router_module.create_generalist_agent_router())
    bypass_auth(app)
    client = TestClient(app)

    running = asyncio.create_task(asyncio.to_thread(tool, task="wait"))
    await asyncio.wait_for(streamed.wait(), 5)
    running_ids = [
        e["data"]["id"] for e in turn.events if e["event"] == "tool_start" and not e["data"].get("parent_id")
    ]
    responses = [
        await asyncio.to_thread(client.post, "/optimizations/generalist-agent/subagent-stop", json={"call_id": call_id})
        for call_id in running_ids
    ]

    assert [(r.status_code, r.json()) for r in responses] == [(200, {"outcome": "cancelled"})]
    assert _report(await asyncio.wait_for(running, 5)) == STOPPED_REPORT
    unknown = await asyncio.to_thread(
        client.post, "/optimizations/generalist-agent/subagent-stop", json={"call_id": running_ids[0]}
    )
    assert unknown.status_code == 404


async def test_the_saved_turn_keeps_the_subagent_transcript(wrapper_engine: Engine) -> None:
    """The saved row keeps the subagent's text, thinking and tool order, and a stopped subagent's state.

    Args:
        wrapper_engine: The database the persistence wrapper writes to.
    """

    async def source() -> Any:
        """Stream one stopped subagent with a nested tool, then the parent's reply.

        Yields:
            The turn's stream events.
        """
        yield {"event": "tool_start", "data": {"id": "s1", "tool": SUBAGENT_TOOL, "kind": "subagent", "arguments": {}}}
        yield {"event": "reasoning_patch", "data": {"chunk": "Let me ", "parent_id": "s1"}}
        yield {"event": "reasoning_patch", "data": {"chunk": "look", "parent_id": "s1"}}
        yield {"event": "message_patch", "data": {"chunk": "Checking", "parent_id": "s1"}}
        yield {"event": "tool_start", "data": {"id": "t1", "tool": "lookup", "parent_id": "s1", "arguments": {}}}
        yield {"event": "tool_end", "data": {"id": "t1", "tool": "lookup", "status": "ok", "parent_id": "s1"}}
        yield {"event": "message_patch", "data": {"chunk": "Half", "parent_id": "s1"}}
        yield {"event": "tool_end", "data": {"id": "s1", "status": "stopped", "result": STOPPED_REPORT}}
        yield {"event": "message_patch", "data": {"chunk": "The reply"}}
        yield {"event": "done", "data": {}}

    await _drain(source(), wrapper_engine)

    (row,) = _assistant_rows(wrapper_engine)
    assert row.content == "The reply"
    calls = {call["id"]: call for call in row.tool_calls or []}
    subagent = calls["s1"]
    assert (subagent["status"], subagent["payload"]["stopped"]) == ("done", True)
    transcript = [(e["kind"], e["text"], e["tools"]) for e in subagent["payload"]["transcript"]]
    assert transcript == [("thinking", "Let me look", 0), ("text", "Checking", 0), ("text", "Half", 1)]
    assert calls["t1"]["payload"]["parentId"] == "s1"
    thinking = (row.router_metadata or {}).get("thinking") or []
    assert all("look" not in str(item) for item in thinking)


async def test_the_saved_turn_marks_stopped_only_a_stop_the_cli_confirmed(wrapper_engine: Engine) -> None:
    """A CLI stop confirmed after the turn's end marks the subagent stopped; an unconfirmed one keeps its end.

    The save waits for the stop that still waits for the CLI's answer.

    Args:
        wrapper_engine: The database the persistence wrapper writes to.
    """

    async def confirm_later() -> None:
        """Confirm the first subagent's stop after the turn's end, as a slow CLI does."""
        await asyncio.sleep(0.2)
        router_module._confirm_stopped("s1")
        with router_module._STOPPED_LOCK:
            del router_module._PENDING_STOPS["s1"]

    async def source() -> Any:
        """Stream two failed subagents; the route still waits for the first one's stop at the end.

        Yields:
            The turn's stream events.
        """
        for call_id in ("s1", "s2"):
            yield {"event": "tool_start", "data": {"id": call_id, "tool": "Agent", "kind": "subagent", "arguments": {}}}
            yield {"event": "tool_end", "data": {"id": call_id, "tool": "Agent", "status": "error", "result": "x"}}
        with router_module._STOPPED_LOCK:
            router_module._PENDING_STOPS["s1"] = 1
        yield {"event": "message_patch", "data": {"chunk": "The reply"}}
        yield {"event": "done", "data": {}}

    confirming = asyncio.create_task(confirm_later())
    await _drain(source(), wrapper_engine)
    await confirming

    (row,) = _assistant_rows(wrapper_engine)
    calls = {call["id"]: call for call in row.tool_calls or []}
    assert (calls["s1"]["status"], calls["s1"]["payload"].get("stopped")) == ("done", True)
    assert (calls["s2"]["status"], calls["s2"]["payload"].get("stopped")) == ("error", None)
    assert "s1" not in router_module._STOPPED_CALLS


async def test_a_stop_through_another_api_task_stops_the_subagent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A stop that reaches another API task goes through the shared table; only the turn's owner can send it.

    Args:
        monkeypatch: Replaces the nested Pi turn and binds the shared table.
        tmp_path: Holds the shared database.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'stops.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    monkeypatch.setattr(get_subagent_stops(), "_engine", engine)
    monkeypatch.setattr(subagents, "_DURABLE_STOP_POLL_SECONDS", 0.05)
    # The subagent looks for a stop this often, so it must be well under the wait.
    monkeypatch.setattr(subagents, "_STOP_POLL_SECONDS", 0.05)
    other_task = SubagentStops()
    other_task.bind_engine(engine)
    turn = _Turn()
    tool, streamed = await _build_streaming(monkeypatch, turn, owner="u")

    running = asyncio.create_task(asyncio.to_thread(tool, task="wait"))
    await asyncio.wait_for(streamed.wait(), 5)
    call_id = turn.events[0]["data"]["id"]

    # Only a stop that no subagent takes waits the full time. The one that is taken keeps the product's wait.
    with monkeypatch.context() as short:
        short.setattr(subagents, "_DURABLE_STOP_WAIT_SECONDS", 0.5)
        assert await other_task.stop_elsewhere(call_id, "someone-else") is False
    assert await other_task.stop_elsewhere(call_id, "u") is True
    assert _report(await asyncio.wait_for(running, 5)) == STOPPED_REPORT
    assert turn.events[-1]["data"]["status"] == "stopped"
    # The subagent did stop, so a second click just after it hears the same.
    assert await other_task.stop_elsewhere(call_id, "u") is True
    with Session(engine) as session:
        assert [row.approved for row in session.query(AgentApprovalModel)] == [False]


async def test_two_stops_of_one_subagent_both_hear_that_it_stopped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Two requesters that wait for the same stop both answer stopped when the subagent takes it.

    Args:
        monkeypatch: Shortens the polls.
        tmp_path: Holds the shared database.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'stops.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    monkeypatch.setattr(subagents, "_DURABLE_STOP_POLL_SECONDS", 0.4)
    stops = SubagentStops()
    stops.bind_engine(engine)

    first = asyncio.create_task(stops.stop_elsewhere("sub", "u"))
    await asyncio.sleep(0.1)
    second = asyncio.create_task(stops.stop_elsewhere("sub", "u"))
    await asyncio.sleep(0.3)

    assert stops.take_stored_stop("sub", "u")
    assert await asyncio.gather(first, second) == [True, True]


async def test_a_new_stop_deletes_only_old_stop_rows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A stop removes the stop rows that no requester can still read, and keeps new ones and tool approvals.

    Args:
        monkeypatch: Shortens the waits.
        tmp_path: Holds the shared database.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'stops.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    monkeypatch.setattr(subagents, "_DURABLE_STOP_POLL_SECONDS", 0.05)
    monkeypatch.setattr(subagents, "_DURABLE_STOP_WAIT_SECONDS", 0.1)
    stops = SubagentStops()
    stops.bind_engine(engine)
    old, new = datetime.now(UTC) - timedelta(seconds=90), datetime.now(UTC) - timedelta(seconds=20)
    with Session(engine) as session:
        for call_id, created_at in (
            (subagents._durable_stop_key("old", "u"), old),
            (subagents._seen_stop_key("old", "u"), old),
            (subagents._durable_stop_key("new", "u"), new),
            ("tool-approval", old),
        ):
            session.add(AgentApprovalModel(call_id=call_id, approved=False, created_at=created_at))
        session.commit()

    assert await stops.stop_elsewhere("other", "u") is False

    with Session(engine) as session:
        left = {row.call_id for row in session.query(AgentApprovalModel)}
    assert left == {subagents._durable_stop_key("new", "u"), "tool-approval"}


async def test_two_stops_that_no_subagent_takes_both_report_no_stop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Two stops at once for an ended subagent both answer that none runs, and leave no row.

    Args:
        monkeypatch: Shortens the waits.
        tmp_path: Holds the shared database.
    """
    engine = create_engine(f"sqlite:///{tmp_path / 'stops.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    monkeypatch.setattr(subagents, "_DURABLE_STOP_POLL_SECONDS", 0.05)
    monkeypatch.setattr(subagents, "_DURABLE_STOP_WAIT_SECONDS", 0.3)
    stops = SubagentStops()
    stops.bind_engine(engine)

    first = asyncio.create_task(stops.stop_elsewhere("ended", "u"))
    await asyncio.sleep(0.1)
    second = asyncio.create_task(stops.stop_elsewhere("ended", "u"))

    assert await asyncio.gather(first, second) == [False, False]
    with Session(engine) as session:
        assert session.query(AgentApprovalModel).count() == 0


async def test_a_stopped_subagents_approval_wait_leaves_the_chat_working(wrapper_engine: Engine) -> None:
    """A subagent call that waited for an approval and ends with no resolve no longer holds the chat waiting.

    Args:
        wrapper_engine: The SQLite engine with the seeded conversation.
    """
    seen: list[str | None] = []

    async def _turn() -> AsyncIterator[dict[str, Any]]:
        """Wait for a subagent call's approval, end the call as a subagent stop does, then end the turn.

        Yields:
            The turn's events.
        """
        yield {"event": "tool_start", "data": {"id": "s1", "tool": SUBAGENT_TOOL, "kind": "subagent"}}
        yield {"event": "pending_approval", "data": {"id": "c1", "tool": "shell"}}
        seen.append(_activity(wrapper_engine)[0])
        yield {"event": "tool_end", "data": {"id": "c1", "status": "error", "result": "cancelled", "parent_id": "s1"}}
        seen.append(_activity(wrapper_engine)[0])
        yield {"event": "done", "data": {"assistant_message": "ok"}}

    await _drain(_turn(), wrapper_engine)

    assert seen == ["approval", "working"]


def _sees_stop() -> bool:
    """Wait in a tool thread, as a long tool or an approval wait does, until the turn stop reaches it.

    Returns:
        Whether the thread saw a stop within 5 seconds.
    """
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if pi_bridge.turn_stopped():
            return True
        time.sleep(0.01)
    return False


async def test_a_subagent_stop_reaches_its_own_tool_threads(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stopped subagent's running tools and approval waits see the stop, so none goes on after it.

    Args:
        monkeypatch: Replaces the nested Pi turn.
    """
    turn = _Turn()
    saw_stop = threading.Event()
    tool, streamed = await _build_streaming(monkeypatch, turn, owner="u", saw_stop=saw_stop)
    running = asyncio.create_task(asyncio.to_thread(tool, task="watch"))
    await asyncio.wait_for(streamed.wait(), 5)

    assert get_subagent_stops().stop(turn.events[0]["data"]["id"], "u") == "stopped"

    assert _report(await asyncio.wait_for(running, 5)) == STOPPED_REPORT
    assert await asyncio.to_thread(saw_stop.wait, 5)
    assert not pi_bridge.turn_stopped()


async def test_a_confirmed_stop_wins_over_a_turn_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    """A subagent whose stop the route confirmed reports stopped, also when its turn stops at the same time.

    Args:
        monkeypatch: Replaces the nested Pi turn.
    """
    turn = _Turn()
    tool, streamed = await _build_streaming(monkeypatch, turn, owner="u")
    turn_stop = threading.Event()
    token = pi_bridge._TURN_STOP.set((turn_stop,))
    try:
        running = asyncio.create_task(asyncio.to_thread(tool, task="wait"))
    finally:
        pi_bridge._TURN_STOP.reset(token)
    await asyncio.wait_for(streamed.wait(), 5)
    call_id = turn.events[0]["data"]["id"]

    assert get_subagent_stops().stop(call_id, "u") == "stopped"
    turn_stop.set()
    turn.runs.closing.set()

    with contextlib.suppress(RuntimeError):
        await asyncio.wait_for(running, 5)
    await asyncio.to_thread(turn.runs.wait, turn.runs.all(), 5)
    assert [run.report for run in turn.runs.all()] == [STOPPED_REPORT]
    assert turn.events[-1]["data"]["status"] == "stopped"


async def _bind_folder(path: str) -> dict[str, Any]:
    """Stand in for a Mac chat's folder binder.

    Args:
        path: The folder.

    Returns:
        The bound workspace.
    """
    return {"workspace": path}


async def test_subagent_gets_no_ask_user_or_set_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """A subagent gets no tool that asks the user, moves the parent's chat or replaces its to-do list.

    The parent's question still works. The tools are a Mac chat's with a folder binder: ``use_folder``, ``request_folder`` and ``request_secret``.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    turn = _Turn()
    flag = generalist._TurnAuthoringFlag()
    programs: list[AgentProgram] = []

    async def fake_program(program: AgentProgram, inputs: dict[str, Any], lm: Any, **_: Any) -> dict[str, Any]:
        """Record the nested program and report.

        Args:
            program: The nested agent program.
            inputs: The nested program's inputs.
            lm: The subagent's LM.
            **_: Other run options, ignored.

        Returns:
            The subagent's report.
        """
        programs.append(program)
        return {"report": "ok"}

    monkeypatch.setattr(subagents, "run_react_program_on_pi", fake_program)
    emit = tag_parent(turn.events.append)
    ask = generalist.ask_user_tool(flag)
    tools = [
        *_parent_tools(emit),
        ask,
        generalist.environment_tool(flag, lambda raw: {"error": "not in this test"}),
        use_folder_tool(_bind_folder),
        request_folder_tool(),
        secret_request_tool(),
        todo_tool(emit, TodoState()),
    ]
    tools.append(
        waiting_subagent_tool(
            routing=SubagentRouting(catalog=build_catalog(_ENTRIES, "openrouter/a/parent", "medium"), route=turn.route),
            tools=tools,
            build_lm=turn.build_lm,
            emit=emit,
            outer_loop=asyncio.get_running_loop(),
            binary="pi",
            exclude=generalist.SUBAGENT_EXCLUDED_TOOLS,
        )
    )

    assert _report(await asyncio.to_thread(tools[-1], task="x")) == "ok"

    assert set(programs[0].tools) == {"lookup", "save_note", "submit"}
    question = {
        "question": "Which one?",
        "header": "Pick",
        "multiSelect": False,
        "options": [{"label": "A", "description": "a"}, {"label": "B", "description": "b"}],
    }
    shown = await ask.acall(questions_json=json.dumps({"questions": [question]}))
    assert isinstance(shown, dict)
    assert flag.asked


async def test_subagent_tool_description_names_each_tool_the_subagent_lacks() -> None:
    """The parent reads which of its tools a subagent does not get, so it never hands over a task that needs one."""
    turn = _Turn()
    tool = waiting_subagent_tool(
        routing=SubagentRouting(catalog=build_catalog(_ENTRIES, "openrouter/a/parent", "medium"), route=turn.route),
        tools=[],
        build_lm=turn.build_lm,
        emit=turn.events.append,
        outer_loop=asyncio.get_running_loop(),
        binary="pi",
        exclude=generalist.SUBAGENT_EXCLUDED_TOOLS,
    )

    missing = sorted(name for name in generalist.SUBAGENT_EXCLUDED_TOOLS if name not in (tool.desc or ""))

    assert missing == []


async def test_a_subagents_scratch_refusal_names_no_tool_it_lacks(monkeypatch: pytest.MonkeyPatch) -> None:
    """A subagent's command outside the scratch folder tells it to report the folder, not to call use_folder.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    results: list[str] = []

    async def fake_program(program: AgentProgram, inputs: dict[str, Any], lm: Any, **_: Any) -> dict[str, Any]:
        """Run the subagent's exec_command once, as a command that names a home folder.

        Args:
            program: The nested agent program.
            inputs: The nested program's inputs.
            lm: The subagent's LM.
            **_: Other run options, ignored.

        Returns:
            The subagent's report.
        """
        results.append(await asyncio.to_thread(program.tools["exec_command"], cmd="ls ~/Downloads"))
        return {"report": "ok"}

    def exec_command(cmd: str) -> str:
        """Refuse the command as the scratch shell does.

        Args:
            cmd: The command, ignored.

        Returns:
            The scratch shell's refusal.
        """
        return SCRATCH_PATH_REFUSAL.format(path="/Users/u/Downloads")

    monkeypatch.setattr(subagents, "run_react_program_on_pi", fake_program)
    turn = _Turn()
    tool = waiting_subagent_tool(
        routing=SubagentRouting(catalog=build_catalog(_ENTRIES, "openrouter/a/parent", "medium"), route=turn.route),
        tools=[dspy.Tool(exec_command)],
        build_lm=turn.build_lm,
        emit=turn.events.append,
        outer_loop=asyncio.get_running_loop(),
        binary="pi",
        exclude=generalist.SUBAGENT_EXCLUDED_TOOLS,
    )

    assert _report(await asyncio.to_thread(tool, task="x")) == "ok"

    named = sorted(name for name in generalist.SUBAGENT_EXCLUDED_TOOLS if re.search(rf"\b{name}\b", results[0]))
    assert named == []
    assert results[0].startswith("Error: the command did not run.")
    assert "Say in your report which folder the task needs" in results[0]


async def test_subagent_tokens_stay_out_of_the_reply_speed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A subagent's LM is metered with the turn, but marked as a side call for the reply's speed.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    built: list[Any] = []

    def build_lm(config: ModelConfig) -> Any:
        """Build a stand-in LM.

        Args:
            config: The config.

        Returns:
            The stand-in.
        """
        built.append(SimpleNamespace(name=config.name, side_call=False))
        return built[-1]

    async def drive(*, subagent_lm: Any, **_: Any) -> str:
        """Build one subagent LM, as the ``subagent`` tool does.

        Args:
            subagent_lm: The turn's subagent LM builder.

        Returns:
            The reply.
        """
        subagent_lm(ModelConfig(name="openrouter/b/wide"))
        return "ok"

    monkeypatch.setattr(generalist, "build_turn_lm", build_lm)
    monkeypatch.setattr(generalist, "_drive_generalist_agent", drive)
    monkeypatch.setattr(generalist, "served_model_from", lambda lm: None)
    sink: list[Any] = []
    async for _event in generalist.run_generalist_agent(
        wizard_state={},
        chat_history=[],
        user_message="hi",
        model_config=ModelConfig(name="openrouter/a/parent"),
        usage_sink=sink,
        command_variables=True,
    ):
        pass

    parent, child = built
    assert sink[:2] == [parent, child]
    assert (parent.side_call, child.side_call) == (False, True)


def test_subagent_effort_uses_its_own_catalogue(monkeypatch: pytest.MonkeyPatch) -> None:
    """A BYOK effort the hosted ladder lacks stays as picked; an effort the BYOK ladder lacks is refused.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    hosted = [_entry("byok/m", ["low", "high"])]
    monkeypatch.setattr(model_router, "get_catalog_cached", lambda: SimpleNamespace(models=hosted))
    # The parent's route would snap the BYOK pick onto the hosted ladder.
    assert model_router.effective_reasoning_effort("byok/m", "xhigh") == "high"
    catalog = build_catalog([_entry("byok/m", ["low", "xhigh"])], "byok/parent", None)
    routed = ModelConfig(name="byok/m", extra={"reasoning_effort": "high"})

    kept = router_module._with_subagent_effort(routed, catalog, "byok/m", "xhigh")

    assert kept.extra["reasoning_effort"] == "xhigh"
    assert router_module._with_subagent_effort(routed, catalog, "byok/m", None) is routed
    with pytest.raises(SubagentPickError, match=r"It accepts: low, xhigh\."):
        router_module._with_subagent_effort(routed, catalog, "byok/m", "medium")


# The same models as Pi lists them and as the remote catalogue lists them.
_PI_ROWS = [
    {"provider": "anthropic", "id": "claude-x", "reasoning": True, "thinkingLevelMap": {"minimal": None, "xhigh": "x"}},
    {"provider": "google", "id": "g", "reasoning": True},
    {"provider": "openai", "id": "gpt-y"},
    {"provider": "openai", "id": "o-max", "reasoning": True, "thinkingLevelMap": {"xhigh": "x", "max": "m"}},
]
_REMOTE_ROWS = [
    _entry("anthropic/claude-x", ["low", "medium", "high", "xhigh"]),
    _entry("google/g", ["minimal", "low", "medium", "high"]),
    _entry("openai/gpt-y", [], thinking=False),
    _entry("openai/o-max", ["minimal", "low", "medium", "high", "xhigh", "max"]),
]


@pytest.mark.parametrize(("parent", "parent_effort"), [("anthropic/claude-x", "high"), ("default", None)])
def test_local_pi_and_remote_allow_and_refuse_the_same_picks(
    monkeypatch: pytest.MonkeyPatch, parent: str, parent_effort: str | None
) -> None:
    """Parity: the local Pi path and the remote path allow and refuse the same model and effort picks.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        parent: The parent's model.
        parent_effort: The parent's effort, or ``None``.
    """
    local = pi.build_catalog(pi.catalog_models(_PI_ROWS), parent, parent_effort)
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(router_module, "get_catalog_cached", lambda: SimpleNamespace(models=_REMOTE_ROWS))
    extra = {"reasoning_effort": parent_effort} if parent_effort else {}
    remote = _catalog_of(ModelConfig(name=parent, extra=extra), None, "u")

    assert tool_parameters(local) == tool_parameters(remote)
    models = [None, "nope/unknown", *(entry.value for entry in _REMOTE_ROWS)]
    for model in models:
        for effort in (None, *REASONING_EFFORTS):
            outcomes = []
            for catalog in (local, remote):
                try:
                    outcomes.append(resolve_pick(catalog, model, effort))
                except SubagentPickError as error:
                    outcomes.append(str(error))
            assert outcomes[0] == outcomes[1], (model, effort)


async def test_a_stop_during_a_slow_route_returns_promptly(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Stop while the pick is routed cancels the route and returns at once, with no row and no used slot.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    monkeypatch.setattr(subagents, "turn_stopped", lambda: True)
    cancelled = asyncio.Event()

    async def slow_route(model: str, effort: str | None) -> ModelConfig:
        """Route slower than any test waits.

        Args:
            model: The checked model.
            effort: The checked effort.

        Returns:
            Never.
        """
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return ModelConfig(name=model)

    turn = _Turn()
    tool = waiting_subagent_tool(
        routing=SubagentRouting(catalog=build_catalog(_ENTRIES, "openrouter/a/parent", "medium"), route=slow_route),
        tools=[],
        build_lm=turn.build_lm,
        emit=turn.events.append,
        outer_loop=asyncio.get_running_loop(),
        binary="pi",
    )

    started = time.monotonic()
    with pytest.raises(RuntimeError, match="stopped before the subagent started"):
        await asyncio.to_thread(tool, task="x")

    assert time.monotonic() - started < 5
    await asyncio.wait_for(cancelled.wait(), 5)
    assert (turn.events, turn.usage_sink) == ([], [])


async def test_subagent_gets_the_parents_environment_instructions(monkeypatch: pytest.MonkeyPatch) -> None:
    """The nested program's instructions carry the parent's environment notes, read when the subagent runs.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    programs: list[AgentProgram] = []

    async def fake_program(program: AgentProgram, inputs: dict[str, Any], lm: Any, **_: Any) -> dict[str, Any]:
        """Record the nested program and report.

        Args:
            program: The nested agent program.
            inputs: The nested program's inputs.
            lm: The subagent's LM.
            **_: Other run options, ignored.

        Returns:
            The subagent's report.
        """
        programs.append(program)
        return {"report": "ok"}

    monkeypatch.setattr(subagents, "run_react_program_on_pi", fake_program)
    turn = _Turn()
    notes: list[str] = []
    tool = waiting_subagent_tool(
        routing=SubagentRouting(catalog=build_catalog(_ENTRIES, "openrouter/a/parent", "medium"), route=turn.route),
        tools=[],
        build_lm=turn.build_lm,
        emit=turn.events.append,
        outer_loop=asyncio.get_running_loop(),
        binary="pi",
        environment=notes,
    )
    # The parent fills its notes after the tool is built.
    notes.extend(["HOST SHELL: run commands in /work.", "SKILLS: deploy, review."])

    assert _report(await asyncio.to_thread(tool, task="x")) == "ok"

    instructions = programs[0].signature.instructions
    # A Mac app Pi subagent gets the same instructions as its system prompt.
    assert instructions == subagents.subagent_instructions(notes)
    assert instructions.startswith(subagents._SubagentSig.instructions)
    assert "HOST SHELL: run commands in /work." in instructions
    assert "SKILLS: deploy, review." in instructions


def _host_files_prompt(*, scratch: bool) -> str:
    """Build the Mac host shell's files prompt as the turn builds it, with attached files.

    Args:
        scratch: Whether the chat works in its scratch folder.

    Returns:
        The files prompt.
    """
    return (
        generalist.HOST_SHELL_PROMPT
        + f"\n\n{generalist.SECRET_IMPORT_PROMPT}"
        + (f"\n\n{generalist.SCRATCH_SHELL_PROMPT}" if scratch else "")
        + "\n\nAttached files: the user's files are in /chat/attachments."
    )


@pytest.mark.parametrize("manage_secrets", [False, True])
@pytest.mark.parametrize(
    "files_prompt",
    [
        None,
        generalist.FILE_TOOLS_PROMPT,
        f"{generalist.FILE_TOOLS_PROMPT}\n\n{generalist.REPO_CHECKOUT_PROMPT}",
        generalist.FOLDER_FILES_PROMPT,
        _host_files_prompt(scratch=False),
        _host_files_prompt(scratch=True),
    ],
    ids=["none", "attachments", "repo", "folder", "mac-folder", "mac-scratch"],
)
def test_subagent_notes_name_no_tool_it_lacks(files_prompt: str | None, manage_secrets: bool) -> None:
    """A subagent's notes, in every mode, never tell it to call a parent-only tool.

    Args:
        files_prompt: The parent's files prompt, or ``None``.
        manage_secrets: Whether the parent can manage secrets.
    """
    notes = generalist._subagent_notes(files_prompt, manage_secrets=manage_secrets)
    notes += [generalist._CHAT_ENVIRONMENT_PROMPT, generalist.SCRATCH_PROMPT]
    text = "\n\n".join(notes)

    named = sorted(name for name in generalist.SUBAGENT_EXCLUDED_TOOLS if re.search(rf"\b{name}\b", text))

    assert named == []
    if manage_secrets:
        assert "list_saved_secrets" in text
    if files_prompt and generalist.SCRATCH_SHELL_PROMPT in files_prompt:
        assert "say so in your report" in text


def test_a_subagents_tools_do_not_split_the_parents_reasoning() -> None:
    """A subagent's tool rows neither count as parent tools nor close the parent's open reasoning row."""
    trail = generalist.ThinkingTrail(clock=lambda: 1.0)
    assert trail.observe({"event": "reasoning_patch", "data": {"chunk": "thinking about it"}}) is None
    assert trail.observe({"event": "tool_start", "data": {"id": "inner", "tool": "lookup", "parent_id": "sub"}}) is None
    assert trail.observe({"event": "tool_end", "data": {"id": "inner", "tool": "lookup", "status": "ok"}}) is None
    assert trail.open_row() == (0, "thinking about it")
    assert trail.observe({"event": "tool_start", "data": {"id": "own", "tool": "lookup"}}) == (0, "thinking about it")
    assert trail.observe({"event": "reasoning_patch", "data": {"chunk": "next"}}) is None
    assert trail.open_row() == (1, "next")


class _TurnConfig:
    """A stub of the parent turn's route: records each pick, and refuses or bills as told."""

    def __init__(self, result: ModelConfig | Exception) -> None:
        """Hold the route's answer.

        Args:
            result: The config to return, or the error to raise.
        """
        self.result = result
        self.calls: list[tuple[str | None, str | None, bool]] = []

    async def __call__(self, model: str | None, effort: str | None, fast_mode: bool) -> ModelConfig:
        """Route one pick.

        Args:
            model: The pick.
            effort: The effort.
            fast_mode: The fast-mode switch.

        Returns:
            The held config.

        Raises:
            Exception: The held error.
        """
        self.calls.append((model, effort, fast_mode))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


_PARENT = ModelConfig(name="openrouter/a/parent", extra={"reasoning_effort": "medium"})


class _LowBalance:
    """A balance check that always refuses, and counts its calls."""

    def __init__(self) -> None:
        """Start with no calls."""
        self.calls = 0

    def __call__(self, held_cents: int) -> None:
        """Refuse, as the chat route's check does below the minimum.

        Args:
            held_cents: Ignored.

        Raises:
            SubagentPickError: Always.
        """
        self.calls += 1
        raise SubagentPickError("The balance is too low to start another subagent in this turn.")


def test_subagent_hold_refuses_a_managed_subagent_below_the_balance_minimum() -> None:
    """The turn checks the balance once and bills at its end, so each managed subagent checks it again."""
    low = _LowBalance()
    with (
        pytest.raises(SubagentPickError, match="balance is too low"),
        router_module._subagent_hold(subagents.SubagentHeadroom(low, 50), _PARENT),
    ):
        pass
    assert low.calls == 1


def test_subagent_hold_skips_the_balance_check_for_byok() -> None:
    """A BYOK model call bills the user's own key, so the Skynet balance does not gate it."""
    byok = ModelConfig(name="openrouter/b/wide", token_source=TOKEN_SOURCE_BYOK)
    low = _LowBalance()
    with router_module._subagent_hold(subagents.SubagentHeadroom(low, 50), byok):
        pass
    assert low.calls == 0


def test_running_subagents_hold_headroom_until_they_end() -> None:
    """Each running subagent holds its headroom, so a sibling that starts sees it; an ended one gives it back."""
    seen: list[int] = []

    def check(held_cents: int) -> None:
        """Pass while 120 cents less the held headroom still covers a 50-cent minimum.

        Args:
            held_cents: The headroom that running subagents hold.

        Raises:
            SubagentPickError: Below the minimum.
        """
        seen.append(held_cents)
        if 120 - held_cents < 50:
            raise SubagentPickError("The balance is too low to start another subagent in this turn.")

    headroom = subagents.SubagentHeadroom(check, 50)
    with headroom.hold(), headroom.hold(), pytest.raises(SubagentPickError), headroom.hold():
        pass
    with headroom.hold():
        pass
    assert seen == [0, 50, 100, 0]


class _Billing:
    """A billing service stub with a fixed spendable balance."""

    def __init__(self, engine: object) -> None:
        """Take the engine, as StripeBillingService does.

        Args:
            engine: Ignored.
        """

    def spendable_cents(self, username: str) -> int:
        """Return the fixed balance.

        Args:
            username: Ignored.

        Returns:
            100 cents.
        """
        return 100


def test_enforce_llm_balance_counts_the_turns_unbilled_spend(monkeypatch: pytest.MonkeyPatch) -> None:
    """A subagent's check subtracts the turn's spend so far: billing waits for the turn's end.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    monkeypatch.setattr(helpers_module, "StripeBillingService", _Billing)
    monkeypatch.setattr(settings, "interactive_min_balance_cents", 50)
    store = SimpleNamespace(engine=object())
    helpers_module.enforce_llm_balance(store, "user@x.io", spent_cents=50)
    with pytest.raises(DomainError):
        helpers_module.enforce_llm_balance(store, "user@x.io", spent_cents=51)


class _UsedLM:
    """A turn LM double whose history holds one call's token usage."""

    model = _PARENT.name

    def __init__(self) -> None:
        """Hold one large call, so the turn's spend prices above zero."""
        self.history = [{"usage": {"prompt_tokens": 2_000_000, "completion_tokens": 500_000}}]


def test_a_turns_subagent_check_counts_the_spend_in_its_usage_sink(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The chat route's balance check for a subagent counts the LMs in the turn's own usage sink.

    The balance passes the turn's check at zero spend, so a managed pick
    passes while the sink is empty, and is refused once the sink holds more
    spend than the headroom above the minimum. A running sibling's held
    headroom counts as spend too (SKY-1348). The check before each model
    call of a held subagent counts spend that comes after the hold.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        tmp_path: Pytest's per-test folder, for the SQLite file.
    """
    floor = 50
    spend = estimate_run_cents([_UsedLM()])
    assert spend > 0
    picks: list[str] = []
    held: list[int] = []

    class _Funds:
        """A billing stub whose balance covers the minimum, but not the minimum plus ``spend``."""

        def __init__(self, engine: object) -> None:
            """Take the engine, as StripeBillingService does.

            Args:
                engine: Ignored.
            """

        def spendable_cents(self, username: str) -> int:
            """Return the balance.

            Args:
                username: Ignored.

            Returns:
                The minimum plus one cent less than the sink's spend.
            """
            return floor + spend - 1

    async def turn(**kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        """Pick the parent's model for a subagent before and after the turn spends.

        Args:
            **kwargs: The agent's arguments, with ``subagents`` and ``usage_sink``.

        Yields:
            One ``done`` event.
        """
        # A server turn keeps its turn-start catalogue (SKY-1373).
        picks.append(f"refresh: {kwargs['subagents'].refresh}")
        config = await kwargs["subagents"].route(_PARENT.name, None)
        with contextlib.ExitStack() as running:
            try:
                while True:
                    running.enter_context(kwargs["subagents"].hold(config))
                    held.append(floor)
            except SubagentPickError as error:
                picks.append("sibling: " + str(error))
        before_calls: list[Any] = []
        for spent in (False, True):
            if spent:
                kwargs["usage_sink"].append(_UsedLM())
            try:
                config = await kwargs["subagents"].route(_PARENT.name, None)
                with kwargs["subagents"].hold(config) as before_call:
                    before_call()
                    before_calls.append(before_call)
            except SubagentPickError as error:
                picks.append(str(error))
            else:
                picks.append("passed")
        try:
            before_calls[0]()
        except SubagentPickError as error:
            picks.append("call: " + str(error))
        yield {"event": "done", "data": {"assistant_message": "ok", "model": _PARENT.name}}

    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(settings, "interactive_min_balance_cents", floor)
    monkeypatch.setattr(helpers_module, "StripeBillingService", _Funds)
    monkeypatch.setattr(helpers_module, "meter_llm_run", lambda *_args, **_kwargs: 0)
    monkeypatch.setattr(router_module, "queue_conversation_embed", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(router_module, "chat_command_tools", lambda *_args, **_options: (None, None))
    monkeypatch.setattr(router_module, "engine_agent_model", lambda *_args: _PARENT.name)
    monkeypatch.setattr(router_module, "route_local_byok_model", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(router_module, "route_agent_model", lambda _picked: _PARENT)
    monkeypatch.setattr(router_module, "effective_reasoning_effort", lambda _name, _effort: "medium")
    monkeypatch.setattr(router_module, "_context_window", lambda _name: 200_000)

    async def catalogue(config: ModelConfig, _engine: Any, _user: str, **_: Any) -> SubagentCatalog:
        """Build the turn's catalogue from the test rows.

        Args:
            config: The parent turn's model config.
            _engine: Ignored.
            _user: Ignored.
            **_: Other build options, ignored.

        Returns:
            The catalogue.
        """
        return build_catalog(_ENTRIES, config.name, "medium")

    monkeypatch.setattr(router_module, "_subagent_catalog", catalogue)
    monkeypatch.setattr(router_module, "run_generalist_agent", turn)
    engine = create_engine(f"sqlite:///{tmp_path / 'chat.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    app = FastAPI()
    app.include_router(router_module.create_generalist_agent_router(job_store=SimpleNamespace(engine=engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username="user@x.io", role="user", groups=()
    )

    res = TestClient(app).post(
        "/optimizations/generalist-agent",
        json={"user_message": "look", "chat_history": [], "trust_mode": "ask", "persist": False},
    )
    engine.dispose()

    assert res.status_code == 200, res.text
    assert picks.pop(0) == "refresh: None", picks
    assert len(picks) == 4, res.text
    assert picks[0].startswith("sibling: The balance is too low"), picks
    # Each running sibling holds the minimum, so the headroom of spend - 1 cents fits this many.
    assert len(held) == (spend - 1) // floor + 1
    assert picks[1] == "passed"
    assert "balance is too low" in picks[2], picks
    assert picks[3] == "call: " + BALANCE_RAN_OUT, picks


async def test_subagent_config_turns_a_route_refusal_into_a_pick_error() -> None:
    """A route's DomainError reaches the model as a pick error it can fix."""
    route = _TurnConfig(DomainError("models.unknown_model", status=422))
    catalog = build_catalog(_ENTRIES, _PARENT.name, "medium")
    with pytest.raises(SubagentPickError, match="This chat cannot run model 'openrouter/b/wide'"):
        await router_module._subagent_config(route, _PARENT, _PARENT, catalog, "openrouter/b/wide", "high")
    assert route.calls == [("openrouter/b/wide", None, False)]


async def test_subagent_config_refuses_another_billing_source(monkeypatch: pytest.MonkeyPatch) -> None:
    """On the server, a turn on credit refuses a model of a saved key, and a turn on a key takes a hosted model.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    monkeypatch.setattr(settings, "local_mode", False)
    route = _TurnConfig(ModelConfig(name="openrouter/b/wide", token_source=TOKEN_SOURCE_BYOK))
    catalog = build_catalog(_ENTRIES, _PARENT.name, "medium")
    with pytest.raises(SubagentPickError, match="bills another way"):
        await router_module._subagent_config(route, _PARENT, _PARENT, catalog, "openrouter/b/wide", "high")
    keyed = ModelConfig(name=_PARENT.name, token_source=TOKEN_SOURCE_BYOK)
    hosted = _TurnConfig(ModelConfig(name="openrouter/b/wide"))
    config = await router_module._subagent_config(hosted, keyed, keyed, catalog, "openrouter/b/wide", "high")
    assert config.token_source is None


@pytest.mark.parametrize(("parent_source", "pick_source"), [(None, TOKEN_SOURCE_BYOK), (TOKEN_SOURCE_BYOK, None)])
async def test_mac_subagent_config_routes_another_billing_source(
    monkeypatch: pytest.MonkeyPatch,
    parent_source: Literal["managed", "byok"] | None,
    pick_source: Literal["managed", "byok"] | None,
) -> None:
    """The Mac app routes a saved-key pick under a managed chat, and a managed pick under a keyed chat.

    Each subagent LM is metered under its own source, so the pick keeps the
    source its route gives it.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
        parent_source: The parent's billing source.
        pick_source: The picked model's billing source.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    parent = ModelConfig(name=_PARENT.name, token_source=parent_source)
    route = _TurnConfig(ModelConfig(name="openrouter/b/wide", token_source=pick_source))
    catalog = build_catalog(_ENTRIES, parent.name, "medium")

    config = await router_module._subagent_config(route, parent, parent, catalog, "openrouter/b/wide", "high")

    assert config.token_source == pick_source


async def test_subagent_config_routes_another_model_at_the_standard_tier() -> None:
    """Another model routes with no effort and fast mode off, then gets its checked effort."""
    route = _TurnConfig(ModelConfig(name="openrouter/b/wide", extra={"reasoning_effort": "low"}))
    catalog = build_catalog(_ENTRIES, _PARENT.name, "medium")
    config = await router_module._subagent_config(route, _PARENT, _PARENT, catalog, "openrouter/b/wide", "max")
    assert route.calls == [("openrouter/b/wide", None, False)]
    assert config.extra == {"reasoning_effort": "max"}


@pytest.mark.parametrize(
    ("parent_effort", "effort", "expected"),
    [("high", "high", "high"), ("high", None, None), ("none", None, None)],
)
async def test_subagent_config_reuses_the_parents_config_for_its_model(
    parent_effort: str, effort: str | None, expected: str | None
) -> None:
    """The parent's model is not routed again: an off-catalogue or custom-endpoint name may not route.

    The subagent gets the parent's standard-tier config, so fast mode is off,
    with its own checked effort.

    Args:
        parent_effort: The parent's effort.
        effort: The pick's effort, or ``None``.
        expected: The effort the subagent gets, or ``None`` for the model's default.
    """
    route = _TurnConfig(DomainError("models.unknown_model", status=422))
    body = {"provider": {"order": ["fast"]}}
    standard = ModelConfig(
        name="custom/stripped",
        base_url="https://endpoint.example/v1",
        token_source=TOKEN_SOURCE_BYOK,
        extra={"reasoning_effort": parent_effort, "temperature": 0.2},
    )
    parent = standard.model_copy(update={"extra": {**standard.extra, "extra_body": body}})
    catalog = build_catalog([], parent.name, parent_effort)

    config = await router_module._subagent_config(route, parent, standard, catalog, parent.name, effort)

    assert route.calls == []
    assert config.base_url == standard.base_url
    assert config.token_source == TOKEN_SOURCE_BYOK
    assert config.extra == {"temperature": 0.2} | ({"reasoning_effort": expected} if expected else {})


class _Fanout:
    """A parent Pi turn whose ``subagent`` calls the test sends to the bridge at once, as Pi's parallel mode does.

    Each fake nested turn sleeps for the seconds that its task names, or
    fails for the task ``fail``, or waits for its stop for the task ``wait``,
    or makes the most model calls a subagent may make for the task ``calls``.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, hold: Any = None, build_lm: Any = None) -> None:
        """Build the parent program with ``lookup`` and ``subagent``, and serve it on a bridge.

        Args:
            monkeypatch: Replaces the nested Pi turn.
            hold: The routing's headroom hold, or ``None`` for none.
            build_lm: Builds each subagent's LM, or ``None`` for the fake turn's.
        """
        # Another test's router may have bound the stop table to its database, which is gone now.
        monkeypatch.setattr(get_subagent_stops(), "_engine", None)
        self.turn = _Turn()
        self.started = 0
        self.cancelled: list[str] = []
        self.changed = asyncio.Condition()
        monkeypatch.setattr(subagents, "run_react_program_on_pi", self._nested)
        catalog = build_catalog(_ENTRIES, "openrouter/a/parent", "medium")
        routing = SubagentRouting(catalog=catalog, route=self.turn.route)
        if hold is not None:
            routing = SubagentRouting(catalog=catalog, route=self.turn.route, hold=hold)
        emit = tag_parent(self.turn.events.append)
        tools = _parent_tools(emit)
        tools.append(
            waiting_subagent_tool(
                routing=routing,
                tools=tools,
                build_lm=build_lm or self.turn.build_lm,
                emit=emit,
                outer_loop=asyncio.get_running_loop(),
                binary="pi",
                owner="u",
                runs=self.turn.runs,
            )
        )
        program = AgentProgram("user_message: str -> assistant_message: str", tools=tools)
        translator = pi_bridge.PiEventTranslator(
            lambda _event: None, reply_tool="submit", reply_arg="assistant_message", pending_skip=frozenset()
        )
        self.handlers = pi_react.ReactOnPi(
            program,
            {"user_message": "hi"},
            cast(dspy.LM, _ScriptedLM([])),
            translator=translator,
            output_field="assistant_message",
        )
        self.app = pi_bridge._BridgeApp(self.handlers, "turn-token")
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app.app),
            base_url="http://bridge",
            headers={"authorization": "Bearer turn-token"},
        )

    async def _nested(self, program: AgentProgram, inputs: dict[str, Any], lm: Any, **_: Any) -> dict[str, Any]:
        """Stand in for one nested Pi turn.

        Args:
            program: The nested program, unused.
            inputs: Its inputs; the task says what the fake does.
            lm: Its LM; only the task ``calls`` calls it.
            **_: Other run options, ignored.

        Returns:
            The report.

        Raises:
            ValueError: For the task ``fail``.
        """
        task = inputs["task"]
        async with self.changed:
            self.started += 1
            self.changed.notify_all()
        try:
            if task == "fail":
                raise ValueError("the subagent broke")
            if task == "calls":
                for _call in range(SUBAGENT_MAX_ITERS):
                    await asyncio.to_thread(lm, messages=[{"role": "user", "content": "go"}])
                    await asyncio.sleep(0.01)
                return {"report": "done calls"}
            await asyncio.sleep(30 if task == "wait" else float(task))
        except asyncio.CancelledError:
            self.cancelled.append(task)
            raise
        return {"report": f"done {task}"}

    async def wait_started(self, count: int) -> None:
        """Wait until ``count`` nested turns started; each one's row comes before its turn.

        Args:
            count: The number of nested turns.
        """
        async with self.changed:
            await asyncio.wait_for(self.changed.wait_for(lambda: self.started >= count), 10)

    async def call(self, *tasks: str) -> list[dict[str, Any]]:
        """Send one ``subagent`` call per task to the bridge at the same time.

        Args:
            *tasks: The tasks, in call order.

        Returns:
            The bridge's replies, in call order.
        """
        replies = await asyncio.gather(
            *(self.client.post("/call", json={"tool": SUBAGENT_TOOL, "args": {"task": task}}) for task in tasks)
        )
        return [json.loads(reply.text) for reply in replies]

    def call_ids(self) -> dict[str, str]:
        """Return each started subagent's call id by its task.

        Returns:
            The ids.
        """
        return {
            event["data"]["arguments"]["task"]: event["data"]["id"]
            for event in self.turn.events
            if event["event"] == "tool_start" and event["data"]["tool"] == SUBAGENT_TOOL
        }

    async def close(self) -> None:
        """End the turn and close the client."""
        await self.app.close()
        await self.client.aclose()


async def test_pi_gets_the_subagent_tool_as_concurrent_and_the_model_may_call_it_several_times(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only ``subagent`` is concurrent, and a turn that has it does not ask for one call per reply (SKY-1348).

    Args:
        monkeypatch: Replaces the nested Pi turn.
    """
    assert SUBAGENT_TOOL in pi_react.CONCURRENT_TOOLS
    fanout = _Fanout(monkeypatch)
    try:
        listed = (await fanout.client.get("/tools")).json()
        assert {spec["name"]: spec["concurrent"] for spec in listed} == {
            "lookup": False,
            "save_note": False,
            SUBAGENT_TOOL: True,
            "submit": False,
        }
        assert "parallel_tool_calls" not in fanout.handlers._lm_kwargs
    finally:
        await fanout.close()
    # A nested subagent turn has no subagent tool, so it keeps one call per reply.
    plain = pi_react.ReactOnPi(
        AgentProgram("user_message: str -> assistant_message: str", tools=_parent_tools(print)),
        {"user_message": "hi"},
        cast(dspy.LM, _ScriptedLM([])),
        translator=pi_bridge.PiEventTranslator(
            lambda _event: None, reply_tool="submit", reply_arg="assistant_message", pending_skip=frozenset()
        ),
        output_field="assistant_message",
    )
    assert plain._lm_kwargs["parallel_tool_calls"] is False


async def test_subagents_of_one_reply_run_at_the_same_time_and_answer_in_call_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Three subagents take about as long as the slowest, not the sum, and each call gets its own report.

    Args:
        monkeypatch: Replaces the nested Pi turn.
    """
    fanout = _Fanout(monkeypatch)
    try:
        begin = time.monotonic()
        replies = await fanout.call("1.5", "1.0", "0.5")
        took = time.monotonic() - begin
    finally:
        await fanout.close()
    assert [_report(reply["text"]) for reply in replies] == ["done 1.5", "done 1.0", "done 0.5"]
    # One after the other takes at least the sum, 3 s, on any machine.
    assert 1.5 <= took < 3.0, took
    assert len(fanout.turn.usage_sink) == 3


async def test_more_subagents_than_the_shared_thread_pool_run_at_the_same_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each subagent waits in its own thread, so many of them leave the shared pool free for their tools.

    Args:
        monkeypatch: Replaces the nested Pi turn and shrinks the loop's shared pool.
    """
    loop = asyncio.get_running_loop()
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=2)
    loop.set_default_executor(pool)
    fanout = _Fanout(monkeypatch)

    async def nested_with_a_tool(program: AgentProgram, inputs: dict[str, Any], lm: Any, **_: Any) -> dict[str, Any]:
        """Run the nested turn's ``lookup`` in the shared pool, as the bridge runs a nested tool.

        Args:
            program: The nested program.
            inputs: Its inputs.
            lm: Its LM, unused.
            **_: Other run options, ignored.

        Returns:
            The report.
        """
        await asyncio.sleep(0.2)
        return {"report": await asyncio.to_thread(program.tools["lookup"], q=inputs["task"])}

    monkeypatch.setattr(subagents, "run_react_program_on_pi", nested_with_a_tool)
    try:
        replies = await asyncio.wait_for(fanout.call(*(str(index) for index in range(6))), 10)
    finally:
        await fanout.close()
    assert [_report(reply["text"]) for reply in replies] == [f"found {index}" for index in range(6)]


async def test_one_failing_subagent_does_not_cancel_its_siblings(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failure is the result of its own call only; the siblings finish with their reports.

    Args:
        monkeypatch: Replaces the nested Pi turn.
    """
    fanout = _Fanout(monkeypatch)
    try:
        replies = await fanout.call("0.3", "fail", "0.2")
    finally:
        await fanout.close()
    assert {**replies[0], "text": _report(replies[0]["text"])} == {"ok": True, "text": "done 0.3", "terminate": False}
    assert replies[1]["ok"] is False
    assert "the subagent broke" in replies[1]["error"]
    assert _report(replies[2]["text"]) == "done 0.2"
    assert fanout.cancelled == []
    ends = {
        event["data"]["id"]: event["data"]["status"] for event in fanout.turn.events if event["event"] == "tool_end"
    }
    ids = fanout.call_ids()
    assert (ends[ids["0.3"]], ends[ids["fail"]], ends[ids["0.2"]]) == ("ok", "error", "ok")


async def test_a_subagent_with_no_headroom_returns_no_credit_and_its_siblings_go_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each subagent holds its own headroom before it starts; the one that finds none gets a no-credit result.

    Args:
        monkeypatch: Replaces the nested Pi turn.
    """

    def check(held_cents: int) -> None:
        """Cover two running subagents: 120 cents, a 50-cent minimum.

        Args:
            held_cents: The headroom that running subagents hold.

        Raises:
            SubagentPickError: Below the minimum.
        """
        if 120 - held_cents < 50:
            raise SubagentPickError("The balance is too low to start another subagent in this turn.")

    headroom = SubagentHeadroom(check, 50)
    # A held subagent's LM gets the balance check on its ``forward``; these subagents make no model call.
    fanout = _Fanout(
        monkeypatch,
        hold=lambda _config: headroom.hold(),
        build_lm=lambda _config: SimpleNamespace(forward=lambda **_: ["ok"]),
    )
    try:
        first = asyncio.ensure_future(fanout.call("0.6", "0.6"))
        await fanout.wait_started(2)
        [refused] = await fanout.call("0.1")
        reports = await first
        [after] = await fanout.call("0.1")
    finally:
        await fanout.close()
    assert refused["ok"] is False
    assert "balance is too low" in refused["error"]
    assert [_report(reply["text"]) for reply in reports] == ["done 0.6", "done 0.6"]
    # The refused subagent shows no row and starts no nested turn; the ended ones gave their headroom back.
    assert _report(after["text"]) == "done 0.1"
    assert fanout.started == 3
    assert list(fanout.call_ids()) == ["0.6", "0.1"]


async def test_stopping_one_subagent_leaves_its_siblings_running(monkeypatch: pytest.MonkeyPatch) -> None:
    """A per-subagent Stop ends that subagent only; its sibling finishes with its report.

    Args:
        monkeypatch: Replaces the nested Pi turn.
    """
    fanout = _Fanout(monkeypatch)
    try:
        replies = asyncio.ensure_future(fanout.call("wait", "1.0"))
        await fanout.wait_started(2)
        assert get_subagent_stops().stop(fanout.call_ids()["wait"], "u") == "stopped"
        stopped, finished = await asyncio.wait_for(replies, 10)
    finally:
        await fanout.close()
    assert _report(stopped["text"]) == STOPPED_REPORT
    assert _report(finished["text"]) == "done 1.0"
    assert fanout.cancelled == ["wait"]


async def test_stopping_the_parent_stops_every_subagent(monkeypatch: pytest.MonkeyPatch) -> None:
    """A parent stop ends all running subagents, and the turn closes in bounded time.

    Args:
        monkeypatch: Replaces the nested Pi turn.
    """
    fanout = _Fanout(monkeypatch)
    replies = asyncio.ensure_future(fanout.call("wait", "wait", "wait"))
    await fanout.wait_started(3)
    begin = time.monotonic()
    fanout.turn.runs.closing.set()
    await fanout.app.close()
    await asyncio.to_thread(fanout.turn.runs.wait, fanout.turn.runs.all(), 5)
    took = time.monotonic() - begin
    replies.cancel()
    await asyncio.gather(replies, return_exceptions=True)
    await fanout.client.aclose()
    assert took < 5, took
    assert sorted(fanout.cancelled) == ["wait", "wait", "wait"]
    ends = [event["data"]["status"] for event in fanout.turn.events if event["event"] == "tool_end"]
    assert ends == ["error", "error", "error"]


class _PaidLM:
    """A stand-in LM: each call goes through ``forward``, as on ``dspy.BaseLM``, and spends 10 cents."""

    def __init__(self, spent: list[int], lock: threading.Lock) -> None:
        """Share one spend counter with the other subagents.

        Args:
            spent: The turn's spend in cents, in its only item.
            lock: Guards the counter.
        """
        self.spent = spent
        self.lock = lock

    def __call__(self, **kwargs: Any) -> list[str]:
        """Make one model call.

        Args:
            **kwargs: The call's arguments.

        Returns:
            The outputs.
        """
        return self.forward(**kwargs)

    def forward(self, **_: Any) -> list[str]:
        """Spend 10 cents.

        Args:
            **_: The call's arguments, ignored.

        Returns:
            The outputs.
        """
        with self.lock:
            self.spent[0] += 10
        return ["ok"]


async def test_parallel_subagents_stop_with_no_credit_once_their_model_calls_spend_the_balance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each managed subagent checks the balance before each model call, so parallel subagents cannot overspend.

    Args:
        monkeypatch: Replaces the nested Pi turn.
    """
    spent = [0]
    lock = threading.Lock()

    def check(held_cents: int) -> None:
        """Pass while 100 cents, less the spend and the held headroom, still cover a 20-cent minimum.

        Args:
            held_cents: The headroom that running subagents hold.

        Raises:
            SubagentPickError: Below the minimum.
        """
        if 100 - spent[0] - held_cents < 20:
            raise SubagentPickError("The balance is too low to start another subagent in this turn.")

    headroom = SubagentHeadroom(check, 20)
    fanout = _Fanout(monkeypatch, hold=lambda _config: headroom.hold(), build_lm=lambda _config: _PaidLM(spent, lock))
    try:
        replies = await fanout.call(*["calls"] * 5)
    finally:
        await fanout.close()
    # With no check per call, each subagent makes all its calls: 5 x 12 x 10 = 600 cents.
    # A subagent that starts after the balance is spent gets the start text; a running one gets its own.
    assert all(reply["ok"] is False for reply in replies), replies
    errors = [reply["error"] for reply in replies]
    assert any(BALANCE_RAN_OUT in error for error in errors), errors
    assert all(BALANCE_RAN_OUT in error or "balance is too low to start" in error for error in errors), errors
    # Each running subagent makes at most one call after the balance falls below the minimum.
    assert spent[0] <= 100 - 20 + 5 * 10, spent


def test_chat_prompt_lets_one_reply_hold_several_subagent_calls() -> None:
    """Keep the chat prompt from forbidding parallel subagent calls (SKY-1364).

    The prompt's "call one tool at a time" rule made the model send each
    ``subagent`` call in its own reply, so subagents never ran at the same time.
    The prompt names no tool for the exception, because a setup turn has no
    ``subagent`` tool; the tool's own description asks for the shared reply.
    """
    prompt = " ".join(generalist.GENERALIST_SYSTEM_PROMPT.split())
    assert "Call one tool at a time" in prompt
    assert "The one exception is a tool whose description says that several of its calls go in the same reply" in prompt
    loop = asyncio.new_event_loop()
    try:
        tool = waiting_subagent_tool(
            routing=SubagentRouting(
                catalog=build_catalog(_ENTRIES, "openrouter/a/parent", "medium"), route=_Turn().route
            ),
            tools=[],
            build_lm=lambda config: None,
            emit=lambda event: None,
            outer_loop=loop,
            binary="pi",
        )
    finally:
        loop.close()
    assert "put all their calls in the same reply: they run at the same time" in (tool.desc or "")


async def test_a_mac_subagent_reads_the_model_picker_again_at_each_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """A model the picker adds during a turn is accepted at the next call; a removed one is refused (SKY-1373).

    Before, the catalogue was read once at turn start, so the subagent tool
    and the picker could offer different models.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(subagents, "run_react_program_on_pi", _report_ok)
    keyed = [_KEYED[0]]
    cli: list[dict[str, Any]] = []
    _mac_menu(monkeypatch, keyed=keyed, registry=_KEYED, linked=False, cli=cli)
    parent = ModelConfig(
        name="openrouter/a/parent", token_source=TOKEN_SOURCE_BYOK, extra={"reasoning_effort": "medium"}
    )
    engine = cast(Any, object())
    turn = _Turn()
    cli_runs: list[tuple[str, str | None]] = []

    async def refresh() -> SubagentRouting:
        """Route on the picker's models as they are now, as the Mac app's turn does.

        Returns:
            The routing.
        """
        return SubagentRouting(await router_module._subagent_catalog(parent, engine, "u"), route=turn.route)

    async def run_cli(
        program: AgentProgram, task: str, model: str, effort: str | None, child_emit: Any, thread: Any
    ) -> str:
        """Stand in for the child host CLI turn.

        Args:
            program: Ignored.
            task: Ignored.
            model: The host CLI model.
            effort: The effort.
            child_emit: Ignored.
            thread: Ignored.

        Returns:
            The CLI's reply.
        """
        cli_runs.append((model, effort))
        return "cli ok"

    start = await refresh()
    tool = waiting_subagent_tool(
        routing=SubagentRouting(start.catalog, route=start.route, refresh=refresh),
        tools=[],
        build_lm=turn.build_lm,
        emit=turn.events.append,
        outer_loop=asyncio.get_running_loop(),
        binary="pi",
        run_cli=run_cli,
    )

    model_arg = (tool.args or {})["model"]
    assert model_arg["anyOf"] == [{"type": "string"}, {"type": "null"}]
    assert "when this turn started: openrouter/a/parent (efforts: low, medium, high)." in model_arg["description"]

    keyed.append(_KEYED[1])
    cli.append(_CLI_ROWS[0])
    assert _report(await asyncio.to_thread(tool, task="x", model="openrouter/b/wide")) == "ok"
    assert _report(await asyncio.to_thread(tool, task="y", model="claude-code/sonnet", effort="high")) == "cli ok"
    assert (turn.routed, cli_runs) == ([("openrouter/b/wide", None)], [("claude-code/sonnet", "high")])

    keyed.remove(_KEYED[1])
    cli.clear()
    for model in ("openrouter/b/wide", "claude-code/sonnet"):
        with pytest.raises(
            SubagentPickError, match=r"The models now: openrouter/a/parent \(efforts: low, medium, high\)\.$"
        ):
            await asyncio.to_thread(tool, task="z", model=model)
    assert len(turn.routed) == len(cli_runs) == 1


async def test_a_turn_start_lists_no_host_cli_and_a_subagent_call_still_reads_the_picker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A turn's start uses the last host CLI rows and never lists the CLIs; each subagent call lists them again.

    A listing can start each CLI and take many seconds, so a turn must not
    wait for it. The turn-start catalogue is only the tool's hint (SKY-1373).

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    cli: list[dict[str, Any]] = [_CLI_ROWS[0]]
    _mac_menu(monkeypatch, keyed=[_KEYED[0]], registry=_KEYED, linked=False, cli=cli)
    listings: list[int] = []
    listing = local_model_menu.registry.host_cli_models

    async def counted_listing(accounts: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
        """Count a host CLI listing, then list the faked rows.

        Args:
            accounts: The chat's accounts.

        Returns:
            The rows.
        """
        listings.append(1)
        return await listing()

    monkeypatch.setattr(local_model_menu.registry, "host_cli_models", counted_listing)
    parent = ModelConfig(name="openrouter/a/parent", token_source=TOKEN_SOURCE_BYOK)
    engine = cast(Any, object())
    turn = _Turn()
    cli_runs: list[str] = []

    async def run_cli(
        program: AgentProgram, task: str, model: str, effort: str | None, child_emit: Any, thread: Any
    ) -> str:
        """Stand in for the child host CLI turn.

        Args:
            program: Ignored.
            task: Ignored.
            model: The host CLI model.
            effort: Ignored.
            child_emit: Ignored.
            thread: Ignored.

        Returns:
            The CLI's reply.
        """
        cli_runs.append(model)
        return "cli ok"

    async def refresh() -> SubagentRouting:
        """Route on the picker's models as they are now, as the Mac app's turn does.

        Returns:
            The routing.
        """
        return SubagentRouting(await router_module._subagent_catalog(parent, engine, "u"), route=turn.route)

    start = await router_module._turn_subagent_catalog(parent, engine, "u", True)
    assert start is not None
    assert (set(start.efforts), listings) == ({"openrouter/a/parent"}, [])

    tool = waiting_subagent_tool(
        routing=SubagentRouting(start, route=turn.route, refresh=refresh),
        tools=[],
        build_lm=turn.build_lm,
        emit=turn.events.append,
        outer_loop=asyncio.get_running_loop(),
        binary="pi",
        run_cli=run_cli,
    )
    assert _report(await asyncio.to_thread(tool, task="x", model="claude-code/sonnet")) == "cli ok"
    assert (cli_runs, listings) == (["claude-code/sonnet"], [1])

    # The next turn's hint shows the rows of that last listing, still with no listing of its own.
    cli.append(_CLI_ROWS[1])
    later = await router_module._turn_subagent_catalog(parent, engine, "u", True)
    assert later is not None
    assert (later.cli_models, listings) == ({"claude-code/sonnet"}, [1])


async def test_a_cli_parent_missing_from_the_picker_still_runs_its_subagent_as_a_cli(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A CLI parent that the fresh list misses runs a default subagent on its CLI, with no route and no hold.

    A failed or slow model list, or a provider turned off mid-turn, leaves the
    parent out of the list. Before, the parent then took the routing path: it
    held the wallet and built an LM on a CLI model name (SKY-1373).

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    _mac_menu(monkeypatch, keyed=[_KEYED[0]], registry=_KEYED, linked=False, cli=[])
    parent = ModelConfig(name="claude-code/sonnet")
    engine = cast(Any, object())
    turn = _Turn()
    cli_runs: list[tuple[str, str | None]] = []

    def hold(config: Any) -> Any:
        """Fail: a host CLI pick holds no wallet headroom.

        Args:
            config: Ignored.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError("held the wallet")

    async def refresh() -> SubagentRouting:
        """Route on the picker's models as they are now, as the Mac app's turn does.

        Returns:
            The routing.
        """
        return SubagentRouting(await router_module._subagent_catalog(parent, engine, "u"), route=turn.route, hold=hold)

    async def run_cli(
        program: AgentProgram, task: str, model: str, effort: str | None, child_emit: Any, thread: Any
    ) -> str:
        """Stand in for the child host CLI turn.

        Args:
            program: Ignored.
            task: Ignored.
            model: The host CLI model.
            effort: The effort.
            child_emit: Ignored.
            thread: Ignored.

        Returns:
            The CLI's reply.
        """
        cli_runs.append((model, effort))
        return "cli ok"

    start = await refresh()
    tool = waiting_subagent_tool(
        routing=SubagentRouting(start.catalog, route=start.route, hold=hold, refresh=refresh),
        tools=[],
        build_lm=turn.build_lm,
        emit=turn.events.append,
        outer_loop=asyncio.get_running_loop(),
        binary="pi",
        run_cli=run_cli,
    )

    assert _report(await asyncio.to_thread(tool, task="x")) == "cli ok"
    assert (cli_runs, turn.routed, turn.usage_sink) == ([("claude-code/sonnet", None)], [], [])


async def test_subagent_config_refuses_a_host_cli_model() -> None:
    """The route refuses a host CLI model, so no CLI pick is routed, held or metered as a model call."""
    route = _TurnConfig(ModelConfig(name="claude-code/sonnet"))
    parent = ModelConfig(name="claude-code/sonnet")
    catalog = build_catalog(_ENTRIES, parent.name, None)
    for model in (parent.name, "codex-cli/gpt-5"):
        with pytest.raises(SubagentPickError, match="runs on a coding CLI, so Skynet cannot route a subagent to it"):
            await router_module._subagent_config(route, parent, parent, catalog, model, None)
    assert route.calls == []


async def test_a_cli_pick_runs_the_child_cli_turn_and_shows_its_rows_in_the_subagents_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A host CLI pick runs ``run_cli`` with no route and no hold; its tool rows name the subagent's row.

    Args:
        monkeypatch: Pytest's monkeypatch fixture.
    """
    turn = _Turn()
    undelivered = {"event": "user_input_undelivered", "data": {"questions": [], "answers": {"q1": ["a"]}}}
    seen: dict[str, Any] = {}

    def hold(config: Any) -> Any:
        """Fail: a host CLI pick holds no wallet headroom.

        Args:
            config: Ignored.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError("held the wallet")

    async def run_cli(
        program: AgentProgram, task: str, model: str, effort: str | None, child_emit: Any, thread: Any
    ) -> str:
        """Stream like a child CLI turn: a session event, its own tool row, and the reply.

        Args:
            program: The subagent's program.
            task: The task.
            model: The host CLI model.
            effort: The effort.
            child_emit: The subagent's transcript emitter.
            thread: Ignored.

        Returns:
            The CLI's reply.
        """
        seen.update(tools=set(program.tools), task=task, model=model, effort=effort)
        child_emit({"event": "session", "data": {"id": "s"}})
        child_emit({"event": "tool_start", "data": {"id": "own", "tool": "Bash", "arguments": {}}})
        child_emit({"event": "background_end", "data": {"id": "own", "outcome": "lost"}})
        child_emit({"event": "message_patch", "data": {"chunk": "done"}})
        child_emit(undelivered)
        return "cli report"

    entries = [*_ENTRIES, _entry("codex-cli/gpt-5", ["low", "high"])]
    catalog = build_catalog(entries, "openrouter/a/parent", "medium", cli_models=["codex-cli/gpt-5"])
    tool = waiting_subagent_tool(
        routing=SubagentRouting(catalog, route=turn.route, hold=hold),
        tools=_parent_tools(turn.events.append),
        build_lm=turn.build_lm,
        emit=turn.events.append,
        outer_loop=asyncio.get_running_loop(),
        binary="pi",
        exclude=frozenset({"save_note"}),
        run_cli=run_cli,
    )

    assert _report(await asyncio.to_thread(tool, task="look", model="codex-cli/gpt-5", effort="low")) == "cli report"

    assert (seen["task"], seen["model"], seen["effort"]) == ("look", "codex-cli/gpt-5", "low")
    assert "lookup" in seen["tools"]
    assert not seen["tools"] & {SUBAGENT_TOOL, "save_note"}
    assert (turn.routed, turn.usage_sink) == ([], [])
    row = next(
        e["data"]["id"] for e in turn.events if e["event"] == "tool_start" and e["data"]["tool"] == SUBAGENT_TOOL
    )
    own = next(e for e in turn.events if e["event"] == "tool_start" and e["data"]["tool"] == "Bash")
    assert own["data"]["parent_id"] == row
    # The end names its row by id, so it needs no parent id (BG-a-1).
    assert {"event": "background_end", "data": {"id": "own", "outcome": "lost"}} in turn.events
    assert {"event": "message_patch", "data": {"parent_id": row, "chunk": "done"}} in turn.events
    assert all(e["event"] != "session" for e in turn.events)
    # The user's answer that the child CLI did not take goes to the chat, so it is not lost.
    assert undelivered in turn.events


def _waiting_cli_tool(turn: _Turn) -> tuple[dspy.Tool, asyncio.Event, asyncio.Event]:
    """Build a subagent tool whose child CLI turn waits until it is cancelled.

    Args:
        turn: The fake turn.

    Returns:
        The tool, an event set when the child runs, and an event set when the child is cancelled.
    """
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def run_cli(
        program: AgentProgram, task: str, model: str, effort: str | None, child_emit: Any, thread: Any
    ) -> str:
        """Run until cancelled, as a long child CLI turn does.

        Args:
            program: Ignored.
            task: Ignored.
            model: Ignored.
            effort: Ignored.
            child_emit: Ignored.
            thread: Ignored.

        Returns:
            Never.

        Raises:
            CancelledError: When the subagent's run is cancelled.
        """
        started.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return "never"

    catalog = build_catalog(
        [*_ENTRIES, _entry("codex-cli/gpt-5", ["low"])], "openrouter/a/parent", "medium", cli_models=["codex-cli/gpt-5"]
    )
    tool = waiting_subagent_tool(
        routing=SubagentRouting(catalog, route=turn.route),
        tools=[],
        build_lm=turn.build_lm,
        emit=turn.events.append,
        outer_loop=asyncio.get_running_loop(),
        binary="pi",
        owner="u",
        run_cli=run_cli,
        runs=turn.runs,
    )
    return tool, started, cancelled


async def test_only_a_new_cli_subagent_gets_its_own_worktree() -> None:
    """The argument shows beside a coding CLI, and a pick or a follow-up that cannot use it is refused."""
    tool, started, _ = _waiting_cli_tool(_Turn())
    assert "own_worktree" in (tool.args or {})
    with pytest.raises(SubagentPickError, match="keeps its folder"):
        await asyncio.to_thread(tool, task="go", helper="x", own_worktree=True)
    with pytest.raises(SubagentPickError, match="coding CLI"):
        await asyncio.to_thread(tool, task="go", model="openrouter/a/parent", own_worktree=True)
    assert not started.is_set()


async def test_a_row_stop_cancels_a_cli_subagent_and_reports_stopped() -> None:
    """A Stop on a CLI subagent's row cancels its child CLI turn; the row and the report say stopped."""
    turn = _Turn()
    tool, started, cancelled = _waiting_cli_tool(turn)

    running = asyncio.create_task(asyncio.to_thread(tool, task="wait", model="codex-cli/gpt-5"))
    await asyncio.wait_for(started.wait(), 5)
    assert get_subagent_stops().stop(turn.events[0]["data"]["id"], "u") == "stopped"

    assert _report(await asyncio.wait_for(running, 5)) == STOPPED_REPORT
    await asyncio.wait_for(cancelled.wait(), 5)
    assert turn.events[-1]["data"]["status"] == "stopped"
    assert turn.events[-1]["data"]["result"] == STOPPED_REPORT


async def test_a_turn_stop_cancels_a_cli_subagent() -> None:
    """A turn stop cancels a CLI subagent's child CLI turn and ends its row, as it does for a Pi subagent.

    A turn stop is not a Stop of the row, so the row ends as an error that says the turn stopped.
    """
    turn = _Turn()
    tool, started, cancelled = _waiting_cli_tool(turn)
    turn_stop = threading.Event()
    token = pi_bridge._TURN_STOP.set((turn_stop,))
    try:
        running = asyncio.create_task(asyncio.to_thread(tool, task="wait", model="codex-cli/gpt-5"))
    finally:
        pi_bridge._TURN_STOP.reset(token)
    await asyncio.wait_for(started.wait(), 5)
    turn_stop.set()
    turn.runs.closing.set()

    with pytest.raises(RuntimeError, match="The agent turn stopped before the subagent finished"):
        await asyncio.wait_for(running, 5)
    await asyncio.wait_for(cancelled.wait(), 5)
    assert turn.events[-1]["data"]["status"] == "error"


async def test_a_server_chat_keeps_its_fixed_catalogue_and_refuses_a_cli_pick() -> None:
    """A server chat's subagent tool keeps the turn-start model enum and cannot start a host CLI.

    The server has no host CLI, so ``run_cli`` is ``None`` and the routing has no refresh.
    """
    turn = _Turn()
    entries = [*_ENTRIES, _entry("codex-cli/gpt-5", ["low"])]
    catalog = build_catalog(entries, "openrouter/a/parent", "medium", cli_models=["codex-cli/gpt-5"])
    tool = waiting_subagent_tool(
        routing=SubagentRouting(catalog, route=turn.route),
        tools=[],
        build_lm=turn.build_lm,
        emit=turn.events.append,
        outer_loop=asyncio.get_running_loop(),
        binary="pi",
    )

    assert tool.args == tool_parameters(catalog)
    assert tool.args["model"]["anyOf"][0]["enum"] == sorted(catalog.efforts)
    with pytest.raises(SubagentPickError, match="runs on a coding CLI, which this chat cannot start"):
        await asyncio.to_thread(tool, task="x", model="codex-cli/gpt-5")
    assert (turn.events, turn.routed) == ([], [])
