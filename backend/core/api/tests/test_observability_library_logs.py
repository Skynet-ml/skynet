"""Tests for the library log lines that ``configure_logging`` drops."""

from __future__ import annotations

import asyncio
import json
import logging
import warnings
from collections.abc import Iterator

import pytest
from mcp.server.lowlevel import Server
from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import TextContent, Tool

from core.api import observability


@pytest.fixture(autouse=True)
def _restore_loggers() -> Iterator[None]:
    """Restore the levels, handlers and filters that ``configure_logging`` changes.

    Yields:
        ``None`` while the test runs.
    """
    names = ("", "LiteLLM", "LiteLLM Router", "LiteLLM Proxy", "mcp.server.lowlevel.server")
    loggers = [logging.getLogger(name) for name in names]
    saved = [(item, item.level, list(item.handlers), list(item.filters)) for item in loggers]
    yield
    for item, level, handlers, filters in saved:
        item.setLevel(level)
        item.handlers[:] = handlers
        item.filters[:] = filters


@pytest.mark.parametrize(
    ("log_level", "kept"),
    [
        ("DEBUG", ["DEBUG", "INFO", "WARNING", "ERROR"]),
        ("INFO", ["WARNING", "ERROR"]),
        ("WARNING", ["WARNING", "ERROR"]),
        ("ERROR", ["ERROR"]),
    ],
)
@pytest.mark.parametrize("name", ["LiteLLM", "LiteLLM Router", "LiteLLM Proxy"])
def test_configure_logging_silences_only_litellm_info(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    log_level: str,
    kept: list[str],
) -> None:
    """LiteLLM ``INFO`` lines need ``LOG_LEVEL=DEBUG``; its warnings, errors and handlers stay.

    Args:
        monkeypatch: pytest fixture used to set ``LOG_FORMAT`` and ``LOG_LEVEL``.
        capsys: pytest fixture capturing the JSON lines written to stderr.
        name: The LiteLLM logger under test.
        log_level: Value of ``LOG_LEVEL``.
        kept: Levels that must reach the root handler.
    """
    monkeypatch.setenv("LOG_FORMAT", "json")
    monkeypatch.setenv("LOG_LEVEL", log_level)
    lib = logging.getLogger(name)
    lib.setLevel(logging.NOTSET)
    handlers = list(lib.handlers)
    assert handlers

    observability.configure_logging()
    for level in (logging.DEBUG, logging.INFO, logging.WARNING, logging.ERROR):
        lib.log(level, "probe")

    lines = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")]
    assert [line["level"] for line in lines if line["logger"] == name] == kept
    assert lib.handlers == handlers


def test_configure_logging_drops_only_the_mcp_request_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A real MCP tool call logs its Python warning and no per-request line.

    Args:
        monkeypatch: pytest fixture used to set ``LOG_FORMAT`` and ``LOG_LEVEL``.
        capsys: pytest fixture capturing the JSON lines written to stderr.
    """
    monkeypatch.setenv("LOG_FORMAT", "json")
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    server: Server = Server("probe")

    @server.list_tools()
    async def list_tools() -> list[Tool]:
        """List the one probe tool.

        Returns:
            The probe tool.
        """
        return [Tool(name="probe", inputSchema={"type": "object"})]

    @server.call_tool()
    async def call_tool(name: str, arguments: dict) -> list[TextContent]:
        """Raise a Python warning, as a library inside a tool can do.

        Args:
            name: Tool name.
            arguments: Tool arguments.

        Returns:
            One text block.
        """
        warnings.warn("probe python warning", UserWarning, stacklevel=1)
        return [TextContent(type="text", text="ok")]

    async def call_probe() -> None:
        """Call the probe tool once over an in-memory MCP session."""
        async with create_connected_server_and_client_session(server) as session:
            await session.call_tool("probe", {})

    observability.configure_logging()
    asyncio.run(call_probe())

    lines = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")]
    messages = [line["message"] for line in lines if line["logger"] == "mcp.server.lowlevel.server"]
    assert messages == ["Warning: UserWarning: probe python warning"]


def test_configure_logging_twice_adds_one_mcp_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    """A second ``configure_logging`` call does not stack another MCP filter.

    Args:
        monkeypatch: pytest fixture used to set ``LOG_LEVEL``.
    """
    monkeypatch.setenv("LOG_LEVEL", "INFO")
    lib = logging.getLogger("mcp.server.lowlevel.server")
    observability.configure_logging()
    before = list(lib.filters)
    observability.configure_logging()
    assert lib.filters == before
