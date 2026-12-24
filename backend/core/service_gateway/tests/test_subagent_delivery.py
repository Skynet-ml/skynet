"""Tests for a main CLI that stops waiting for a helper: the result is never lost and the helper goes on."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncGenerator, Callable
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from core.service_gateway.agents import cli_turn, subagent_runs
from core.service_gateway.agents.subagent_runs import SUBAGENT_TASKS_TOOL, subagent_tasks_tool
from core.service_gateway.agents.subagents import SUBAGENT_TOOL
from core.service_gateway.tests.test_model_tags import _Helpers

_HEADERS = {"Authorization": "Bearer tok", "Accept": "application/json, text/event-stream"}


class _MainCli:
    """A main CLI's MCP client, which can drop or cancel a call as a real one does."""

    def __init__(self, http: httpx.AsyncClient, url: str) -> None:
        """Bind the client to the turn's tool server.

        Args:
            http: The HTTP client.
            url: The server's URL.
        """
        self._http = http
        self._url = url

    async def call(self, tool: str, request: int = 1, **args: Any) -> dict[str, Any]:
        """Call one tool.

        Args:
            tool: The tool's name.
            request: The JSON-RPC id.
            **args: The arguments.

        Returns:
            The MCP result.
        """
        params = {"name": tool, "arguments": args}
        body = {"jsonrpc": "2.0", "id": request, "method": "tools/call", "params": params}
        reply = await self._http.post(self._url, json=body)
        line = next(line for line in reply.text.splitlines() if line.startswith("data:") and '"result"' in line)
        return json.loads(line[5:])["result"]

    async def text(self, tool: str, **args: Any) -> str:
        """Call one tool and read its text.

        Args:
            tool: The tool's name.
            **args: The arguments.

        Returns:
            The text.
        """
        return (await self.call(tool, **args))["content"][0]["text"]

    async def cancel(self, request: int) -> None:
        """Say that nobody waits for a call any more, and keep its connection open.

        Args:
            request: The JSON-RPC id of the call.
        """
        body = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": request}}
        await self._http.post(self._url, json=body)


@contextlib.asynccontextmanager
async def _main_cli(helpers: _Helpers) -> AsyncGenerator[_MainCli]:
    """Serve the helper tools to a main CLI, as a turn does.

    Args:
        helpers: The turn's helpers.

    Yields:
        The CLI's client.
    """
    tasks = subagent_tasks_tool(helpers.runs, models=str)
    react: Any = SimpleNamespace(tools={SUBAGENT_TOOL: helpers.tool, SUBAGENT_TASKS_TOOL: tasks}, owed=None)
    async with (
        cli_turn._serve(cli_turn._ToolServer(react, "tok")) as url,
        httpx.AsyncClient(headers=_HEADERS, timeout=20) as http,
    ):
        yield _MainCli(http, url)


async def _until(check: Callable[[], Any]) -> None:
    """Wait for a state for a short time.

    Args:
        check: Tells whether the state is there.
    """
    for _ in range(250):
        if check():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the state did not come")


async def _drop(call: asyncio.Task[Any]) -> None:
    """Close a call's connection, as a CLI does at its own time limit.

    Args:
        call: The call.
    """
    call.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await call


async def test_a_result_that_the_main_cli_read_is_collected(monkeypatch: pytest.MonkeyPatch) -> None:
    """The normal call brings the report, and the next message does not repeat it."""
    helpers = _Helpers(monkeypatch)
    async with _main_cli(helpers) as cli:
        assert "did one" in await cli.text(SUBAGENT_TOOL, task="one")
        await _until(lambda: helpers.runs.all()[0].collected)


async def test_a_dropped_call_loses_no_result_and_stops_no_helper(monkeypatch: pytest.MonkeyPatch) -> None:
    """The helper works on after the CLI hangs up, and the next wait of the same turn brings its report."""
    helpers = _Helpers(monkeypatch)
    helpers.release.clear()
    async with _main_cli(helpers) as cli:
        call = asyncio.create_task(cli.call(SUBAGENT_TOOL, task="one"))
        await _until(helpers.started.is_set)
        await _drop(call)
        await asyncio.sleep(0.6)
        run = helpers.runs.all()[0]
        assert run.state == "working"
        helpers.release.set()
        await _until(run.ended.is_set)
        await asyncio.sleep(0.3)
        assert (run.state, run.collected) == ("done", False)
        assert "did one" in await cli.text(SUBAGENT_TASKS_TOOL, action="wait")
        await _until(lambda: run.collected)


async def test_a_dropped_wait_leaves_the_result_for_later(monkeypatch: pytest.MonkeyPatch) -> None:
    """``subagent_tasks`` marks a result as delivered only when the CLI was still there."""
    helpers = _Helpers(monkeypatch)
    helpers.release.clear()
    async with _main_cli(helpers) as cli:
        await cli.text(SUBAGENT_TOOL, task="one", wait=False)
        call = asyncio.create_task(cli.call(SUBAGENT_TASKS_TOOL, action="wait"))
        await asyncio.sleep(0.4)
        await _drop(call)
        helpers.release.set()
        run = helpers.runs.all()[0]
        await _until(run.ended.is_set)
        await asyncio.sleep(0.5)
        assert (run.state, run.collected) == ("done", False)


@pytest.mark.parametrize("tool", [SUBAGENT_TOOL, SUBAGENT_TASKS_TOOL])
async def test_a_cancelled_call_ends_the_wait_and_not_the_helper(monkeypatch: pytest.MonkeyPatch, tool: str) -> None:
    """MCP's cancel comes in its own request, while the first connection stays open."""
    helpers = _Helpers(monkeypatch)
    helpers.release.clear()
    async with _main_cli(helpers) as cli:
        args: dict[str, Any] = {"task": "one"}
        if tool == SUBAGENT_TASKS_TOOL:
            await cli.text(SUBAGENT_TOOL, task="one", wait=False)
            args = {"action": "wait"}
        call = asyncio.create_task(cli.call(tool, request=7, **args))
        await _until(helpers.started.is_set)
        await asyncio.sleep(0.3)
        await cli.cancel(7)
        await asyncio.wait_for(asyncio.wait((call,)), 3)
        assert call.done()
        run = helpers.runs.all()[0]
        assert run.state == "working"
        helpers.release.set()
        await _until(run.ended.is_set)
        await asyncio.sleep(0.3)
        assert (run.state, run.collected) == ("done", False)


async def test_a_long_helper_gives_the_main_cli_its_id_and_state(monkeypatch: pytest.MonkeyPatch) -> None:
    """One call ends before a CLI's own limit, and the helper goes on."""
    monkeypatch.setattr(subagent_runs, "MAX_WAIT_SECONDS", 0.5)
    helpers = _Helpers(monkeypatch)
    helpers.release.clear()
    async with _main_cli(helpers) as cli:
        text = await asyncio.wait_for(cli.text(SUBAGENT_TOOL, task="one", wait=True), 4)
        run = helpers.runs.all()[0]
        assert run.helper in text
        assert "still works" in text
        assert "by itself" in text
        assert (run.state, run.collected) == ("working", False)
        helpers.release.set()
        assert "did one" in await cli.text(SUBAGENT_TASKS_TOOL, action="wait", helpers=[run.helper])


async def test_helpers_that_write_in_one_folder_at_one_time_are_named(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each result names the other helper, on both kinds of host, so the main agent can use an order."""
    helpers = _Helpers(monkeypatch)
    helpers.release.clear()
    async with _main_cli(helpers) as cli:
        assert "run them one after the other" not in await cli.text(SUBAGENT_TOOL, task="one", wait=False)
        second = await cli.text(SUBAGENT_TOOL, task="two", model="codex-cli/gpt", wait=False)
        one, two = helpers.runs.all()
        assert f"these subagents also work there: {one.helper}." in second
        assert second.endswith(f"(helper id: {two.helper})")
        helpers.release.set()
        rows = [json.loads(line) for line in (await cli.text(SUBAGENT_TASKS_TOOL, action="wait")).splitlines()]
        # The first that ended names the other, which worked still. The other then worked alone.
        assert len(rows) == 2
        notes = {row["helper"]: row.get("shared_folder", "") for row in rows}
        assert [two.helper in notes[one.helper], one.helper in notes[two.helper]].count(True) == 1
        assert "one after the other" not in await cli.text(SUBAGENT_TOOL, task="three")


async def test_helpers_of_a_chat_in_plan_mode_only_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """Helpers that cannot change files may work together with no warning."""
    helpers = _Helpers(monkeypatch, plan=True)
    helpers.release.clear()
    async with _main_cli(helpers) as cli:
        await cli.text(SUBAGENT_TOOL, task="one", wait=False)
        assert "one after the other" not in await cli.text(SUBAGENT_TOOL, task="two", wait=False)
        helpers.release.set()


async def test_a_failure_reaches_the_main_cli_as_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """The reason is a delivered end too."""
    helpers = _Helpers(monkeypatch)

    async def crash(*_args: Any, **_options: Any) -> str:
        """Fail as a CLI that is not signed in.

        Args:
            *_args: Ignored.
            **_options: Ignored.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("not signed in")

    monkeypatch.setattr("core.service_gateway.agents.subagents.run_react_program_on_pi", crash)
    async with _main_cli(helpers) as cli:
        result = await cli.call(SUBAGENT_TOOL, task="one")
        assert result["isError"]
        assert "not signed in" in result["content"][0]["text"]
        await _until(lambda: helpers.runs.all()[0].collected)


async def test_a_refused_pick_stays_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing starts, so the call says why at once."""
    helpers = _Helpers(monkeypatch)
    async with _main_cli(helpers) as cli:
        result = await cli.call(SUBAGENT_TOOL, task="one", model="codex-cli/gone")
    assert result["isError"]
    assert helpers.runs.all() == []


async def test_the_end_of_the_parent_chat_still_ends_a_helper_nobody_waits_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dropped call gives a helper no life past its turn."""
    helpers = _Helpers(monkeypatch)
    helpers.release.clear()
    async with _main_cli(helpers) as cli:
        call = asyncio.create_task(cli.call(SUBAGENT_TOOL, task="one"))
        await _until(helpers.started.is_set)
        await _drop(call)
    run = helpers.runs.all()[0]
    await asyncio.sleep(0.5)
    assert run.state == "working"
    await asyncio.to_thread(helpers.runs.close)
    assert run.state == "stopped"
    await _until(lambda: helpers.running == 0)
