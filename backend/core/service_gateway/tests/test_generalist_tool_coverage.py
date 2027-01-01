"""Tests that keep the generalist agent's tool lists in step with the app's agent routes."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from core.api.app import create_app
from core.config import settings
from core.registry.core import ServiceRegistry
from core.service_gateway.agents.artifact_manage import DELETE_ARTIFACTS_TOOL
from core.service_gateway.agents.connector_tools import DATASET_IMPORT_TOOLS
from core.service_gateway.agents.generalist import (
    _ALWAYS_TOOLS,
    _ARTIFACT_TOOLS,
    _DATASET_READY_TOOLS,
    _DESTRUCTIVE_TOOLS,
    _POST_SUBMIT_TOOLS,
    _SAFE_MUTATIONS,
    DATASET_ROWS_TOOL,
)
from core.service_gateway.agents.mcp_connector_tools import SEPARATOR, tool_name
from core.service_gateway.agents.other_chats import OTHER_CHAT_TOOLS
from core.service_gateway.agents.pull_request_watch import WATCH_TOOLS
from core.service_gateway.agents.schedule_tools import SCHEDULE_TOOLS

# Agent-tagged routes the generalist deliberately does not see. Each one has a
# reason; a new agent route must be added to a generalist list or here.
_HIDDEN_FROM_GENERALIST = {
    # Every run optimizes a repository, and the wizard's own Run button submits it (SKY-316).
    "submit_unified_run_optimize_post",
    # Needs a black-box run ordinal the agent has no listing for, and returns a full transcript.
    "get_agent_run_optimizations",
    # The per-run cost breakdown is its own feature; this list keeps it out
    # until that change gives it to the generalist.
    "get_usage_optimizations",
    # Metric hardening is a new feature; the generalist gets hardening tools in a later change.
    "create_hardening_job",
    "get_hardening_job",
    "get_latest_hardening_job",
    "set_hardening_exploit_verdict",
    "decide_hardening_fix",
    "retry_hardening_job",
    "stop_hardening_job",
    # The run record is owner-only debug data; the generalist gets it in a later change.
    "list_run_calls_optimizations",
    "list_run_candidates_optimizations",
    # The step log is the same owner-only debug data, read by the step viewer (SKY-726).
    "list_steps_optimizations",
    # The tree diff is the same owner-only debug data, read by the candidate replay (SKY-1022).
    "diff_trees_optimizations",
    # The chat agent writes and reads the newest artifact (SKY-1047); the version history and
    # delete and rename stay with the user's artifact pane.
    "list_artifact_versions",
    "get_artifact_version",
    "delete_artifact",
    "rename_artifact",
}

# Tools that ``tools_for`` adds only on one wizard screen, so no phase list holds them.
_SCREEN_ONLY_TOOLS = {DATASET_ROWS_TOOL}


@pytest.fixture(scope="module")
def agent_tool_names() -> set[str]:
    """Return the MCP tool names the full app projects from its agent-tagged routes.

    FastMCP names each tool by the operation id cut at its first ``__``.

    Returns:
        The set of tool names the generalist's MCP session can list.
    """
    # Local mode lists the Mac app's terminal routes too, so their tool names are checked as well.
    with (
        patch("core.api.app.get_job_store"),
        patch("core.api.app.get_worker"),
        patch.object(settings, "local_mode", True),
    ):
        app = create_app(registry=ServiceRegistry())
    names: set[str] = set()
    for operations in app.openapi()["paths"].values():
        for operation in operations.values():
            if "agent" in (operation.get("tags") or []):
                names.add(operation["operationId"].split("__")[0])
    return names


def test_every_generalist_tool_name_matches_an_agent_route(agent_tool_names: set[str]) -> None:
    """A tool name with no agent route would silently drop out of the agent's tool list."""
    listed = _ALWAYS_TOOLS | _DATASET_READY_TOOLS | _POST_SUBMIT_TOOLS | _SCREEN_ONLY_TOOLS | _ARTIFACT_TOOLS
    assert sorted(listed - agent_tool_names) == []


def test_every_gated_tool_name_matches_an_agent_route(agent_tool_names: set[str]) -> None:
    """A stale approval entry means a renamed tool lost its approval card."""
    # The bulk delete, the schedule, the watch and the chat tools are local tools that run in the agent, not routes.
    local = {DELETE_ARTIFACTS_TOOL} | SCHEDULE_TOOLS | WATCH_TOOLS | OTHER_CHAT_TOOLS
    assert sorted((_DESTRUCTIVE_TOOLS | _SAFE_MUTATIONS) - agent_tool_names - local) == []


def test_every_agent_route_is_exposed_or_deliberately_hidden(agent_tool_names: set[str]) -> None:
    """A new agent route must be given to the generalist or listed with a reason it is hidden."""
    listed = _ALWAYS_TOOLS | _DATASET_READY_TOOLS | _POST_SUBMIT_TOOLS | _SCREEN_ONLY_TOOLS | _ARTIFACT_TOOLS
    assert sorted(agent_tool_names - listed - _HIDDEN_FROM_GENERALIST) == []
    assert sorted(_HIDDEN_FROM_GENERALIST - agent_tool_names) == []


def test_chat_tab_tools_are_agent_routes(agent_tool_names: set[str]) -> None:
    """The chat's tab tools of SKY-1149 reach the agent as MCP tools."""
    assert {"open_tab", "start_optimization", "launch_optimization"} <= agent_tool_names


def test_connector_tool_names_cannot_shadow_an_agent_route(agent_tool_names: set[str]) -> None:
    """The account's MCP connector tools (SKY-1242) are the chat's second tool source, beside the agent routes.

    ``mcp_connector_tools.account_connector_tools`` serves ``<connection>__<tool>``
    and, for a dataset connection, ``<provider>_import``. The separator keeps
    the first apart; the second must not reuse an agent route name.
    """
    assert tool_name("linear", "list_issues") == f"linear{SEPARATOR}list_issues"
    assert sorted(name for name in agent_tool_names if SEPARATOR in name) == []
    assert sorted(DATASET_IMPORT_TOOLS & agent_tool_names) == []
