"""Tests for the tool search that keeps large tool lists out of the prompt."""

from __future__ import annotations

import json
from typing import Any

import pytest

from core.service_gateway.agents import deferred_tools
from core.service_gateway.agents.deferred_tools import (
    CALL_TOOL,
    CORE_TOOLS,
    SEARCH_TOOL,
    DeferredTools,
    call_tool_spec,
    proxied_call,
    search_text,
)


def _spec(name: str, description: str = "Does a thing.") -> dict[str, Any]:
    """Build a function spec.

    Args:
        name: The tool name.
        description: The tool description.

    Returns:
        The spec.
    """
    return {"name": name, "description": description, "parameters": {"type": "object", "properties": {}}}


_SPECS = [
    _spec("share_plan"),
    _spec("list_jobs", "List the runs."),
    _spec("cancel_job", "Stop a run."),
    _spec("send_mail", "Send a message about jobs."),
]


@pytest.fixture
def tools(monkeypatch: pytest.MonkeyPatch) -> DeferredTools:
    """Defer every tool outside the core set, whatever the size.

    Args:
        monkeypatch: Lowers the size limit.

    Returns:
        The split tools.
    """
    monkeypatch.setattr(deferred_tools, "_LIMIT_CHARS", 0)
    return DeferredTools(_SPECS)


def test_a_small_list_loads_whole() -> None:
    """A list under the limit defers nothing."""
    small = DeferredTools(_SPECS)

    assert not small
    assert not small.waiting("list_jobs")


def test_a_large_list_keeps_only_the_core_loaded() -> None:
    """A list over the limit defers all tools outside the core set."""
    large = DeferredTools([*_SPECS, _spec("big", "x" * 50_000)])

    assert large
    assert "share_plan" in CORE_TOOLS
    assert not large.waiting("share_plan")
    assert large.waiting("list_jobs")
    assert large.waiting("big")


def test_the_search_spec_names_the_deferred_tools(tools: DeferredTools) -> None:
    """The model reads each deferred name, except the names that the caller may not use.

    Args:
        tools: The split tools.
    """
    spec = tools.search_spec(hidden={"cancel_job"})

    assert spec["name"] == SEARCH_TOOL
    assert spec["description"].endswith("Tools to load: list_jobs, send_mail")


def test_exact_names_load_in_order(tools: DeferredTools) -> None:
    """The select form loads each named tool once and ignores unknown names.

    Args:
        tools: The split tools.
    """
    found = tools.search({"query": "select:send_mail, list_jobs,send_mail,nope"})

    assert [spec["name"] for spec in found] == ["send_mail", "list_jobs"]
    assert not tools.waiting("send_mail")
    assert tools.waiting("cancel_job")


def test_words_rank_a_name_above_a_description(tools: DeferredTools) -> None:
    """A word search puts name matches first and obeys ``max_results``.

    Args:
        tools: The split tools.
    """
    assert [spec["name"] for spec in tools.search({"query": "jobs"})] == ["list_jobs", "send_mail"]
    assert [spec["name"] for spec in tools.search({"query": "jobs", "max_results": 1})] == ["list_jobs"]
    assert tools.search({"query": "weather"}) == []
    assert tools.search({}) == []


def test_a_hidden_tool_is_not_found(tools: DeferredTools) -> None:
    """A search never loads a tool that the caller may not use.

    Args:
        tools: The split tools.
    """
    assert tools.search({"query": "select:cancel_job"}, hidden={"cancel_job"}) == []
    assert tools.waiting("cancel_job")


def test_load_skips_the_search(tools: DeferredTools) -> None:
    """Names from an earlier turn load at once; other names change nothing.

    Args:
        tools: The split tools.
    """
    tools.load({"list_jobs", "share_plan", "nope"})

    assert not tools.waiting("list_jobs")
    assert tools.waiting("cancel_job")


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ({"name": "list_jobs", "arguments": {"limit": 2}}, ("list_jobs", {"limit": 2})),
        ({"name": "list_jobs", "arguments": '{"limit": 2}'}, ("list_jobs", {"limit": 2})),
        ({"name": "list_jobs", "arguments": "not json"}, ("list_jobs", {})),
        ({"name": "list_jobs", "arguments": "[1]"}, ("list_jobs", {})),
        ({}, ("", {})),
    ],
)
def test_proxied_call_reads_the_real_call(args: dict[str, Any], expected: tuple[str, dict[str, Any]]) -> None:
    """The proxy accepts an object or its JSON text.

    Args:
        args: The proxy call's arguments.
        expected: The tool and its arguments.
    """
    assert call_tool_spec()["name"] == CALL_TOOL
    assert proxied_call(args) == expected


def test_search_text_tells_the_model_what_to_do_next() -> None:
    """The result names the loaded tools, or carries their schemas for the proxy."""
    assert search_text([], schemas=True).startswith("No tool matches.")
    assert search_text(_SPECS[1:3], schemas=False) == "Loaded: list_jobs, cancel_job. Call them now."
    first, *rest = search_text(_SPECS[1:3], schemas=True).splitlines()
    assert first == "Run these with call_tool."
    assert [json.loads(line) for line in rest] == _SPECS[1:3]
