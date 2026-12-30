"""Tests of the tools that only a stored Mac app chat gets."""

from __future__ import annotations

from typing import Any

import pytest

from ...billing.mcp_oauth_client import McpOAuthError
from ..agents import generalist, local_chat_tools


class _Manager:
    """Record the servers that the tool adds."""

    def __init__(self) -> None:
        """Start with no server."""
        self.added: list[dict[str, Any]] = []

    def add_server(self, body: dict[str, Any]) -> None:
        """Store one server, or refuse a name that is there.

        Args:
            body: The server.

        Raises:
            McpOAuthError: When the name is taken.
        """
        if any(server["name"] == body["name"] for server in self.added):
            raise McpOAuthError("connectors.mcp_exists", 409)
        self.added.append(body)


async def test_add_mcp_server_stores_a_web_or_a_local_server(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tool passes one clean entry on, and reports a refusal as an error.

    Args:
        monkeypatch: Replaces the server list.
    """
    manager = _Manager()
    monkeypatch.setattr(local_chat_tools.local_mcp, "get_manager", lambda: manager)
    tool = local_chat_tools.add_mcp_server_tool()
    assert (await tool.acall(name="docs", url="https://mcp.example.com"))["added"] == "docs"
    assert (await tool.acall(name="files", command="npx", args=["-y", "files"]))["added"] == "files"
    assert manager.added == [
        {"name": "docs", "type": "http", "url": "https://mcp.example.com"},
        {"name": "files", "type": "stdio", "command": "npx", "args": ["-y", "files"]},
    ]
    assert "connectors.mcp_exists" in (await tool.acall(name="docs", url="https://other.example.com"))["error"]
    for wrong in ({}, {"url": "https://a.example", "command": "npx"}, {"url": "https://a.example", "args": ["x"]}):
        assert "error" in await tool.acall(name="wrong", **wrong)
    assert len(manager.added) == 2


def test_a_new_server_asks_in_every_mode() -> None:
    """No mode, chat rule, script or subagent adds a server without the user's own answer."""
    name = local_chat_tools.ADD_MCP_SERVER_TOOL
    assert name in generalist._ALWAYS_CONFIRM_TOOLS
    assert name in generalist._NO_SCRIPT_TOOLS
    assert name in generalist.SUBAGENT_EXCLUDED_TOOLS
    assert name not in generalist._PLAN_READ_TOOLS


async def test_send_to_user_confirms_a_message() -> None:
    """The chat shows the call's own argument, so the tool only confirms it."""
    tool = local_chat_tools.send_to_user_tool()
    assert await tool.acall(message="# Draft") == "Shown."
    assert "empty" in await tool.acall(message=" ")
    assert tool.name in generalist.SUBAGENT_EXCLUDED_TOOLS
