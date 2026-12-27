"""Tests for the chat agent's browser tools: schemas, approval policy, control file and calls."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import dspy
import pytest

from core.service_gateway.agents import browser_tools as bt
from core.service_gateway.agents import cli_turn, command_groups, pi_react
from core.service_gateway.agents.agent_program import AgentProgram
from core.service_gateway.agents.generalist import (
    ApprovalRegistry,
    TrustMode,
    _TurnAuthoringFlag,
    _wrap_tool_with_approval,
    approval_key,
)

_PNG = base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()


def _write_control(state: Path, url: str, token: str = "secret", pid: int | None = None) -> None:
    """Write a control file as the desktop app does.

    Args:
        state: The local state folder.
        url: The channel address.
        token: The channel token.
        pid: The desktop app's process id; this process when omitted.
    """
    info = {"url": url, "token": token, "pid": os.getpid() if pid is None else pid}
    (state / bt.CONTROL_FILE).write_text(json.dumps(info), encoding="utf-8")


@pytest.fixture
def fake_browser(tmp_path: Path) -> Iterator[tuple[Path, list[dict[str, Any]]]]:
    """Serve a fake control channel on 127.0.0.1 and write its control file.

    Args:
        tmp_path: The test's folder, used as the local state folder.

    Yields:
        The state folder, and the list of calls the channel got.
    """
    calls: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        """Answer each tool call as the desktop app does."""

        def do_POST(self) -> None:
            """Record the call and answer it."""
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append({"auth": self.headers.get("Authorization"), **body})
            if self.headers.get("Authorization") != "Bearer secret":
                reply: dict[str, Any] = {"error": "unauthorized"}
                status = 401
            elif body["name"] == "computer" and body["input"].get("action") == "screenshot":
                reply = {"content": [{"type": "text", "text": "Screenshot"}, {"type": "image", "data": _PNG}]}
                status = 200
            elif body["name"] == "navigate" and body["input"]["url"].startswith("file:"):
                reply = {"content": [{"type": "text", "text": "only http and https"}], "isError": True}
                status = 200
            else:
                reply = {"content": [{"type": "text", "text": f"ran {body['name']}"}]}
                status = 200
            data = json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:
            """Keep the test output quiet.

            Args:
                format: The log line's format.
                *args: The log line's parts.
            """

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    _write_control(tmp_path, f"http://127.0.0.1:{server.server_address[1]}")
    try:
        yield tmp_path, calls
    finally:
        server.shutdown()
        server.server_close()


def _tool(state: Path, name: str) -> Any:
    """Find one browser tool by name.

    Args:
        state: The local state folder.
        name: The tool's name.

    Returns:
        The tool.
    """
    return next(tool for tool in bt.browser_tools(str(state), "chat-1") if tool.name == name)


def test_tools_have_the_expected_names_and_required_args(tmp_path: Path) -> None:
    """Each tool lists only its own required arguments."""
    tools = {tool.name: tool.format_as_litellm_function_call()["function"] for tool in bt.browser_tools(str(tmp_path))}
    assert set(tools) == bt.BROWSER_TOOLS
    assert tools["navigate"]["parameters"]["required"] == ["url"]
    assert tools["computer"]["parameters"]["required"] == ["action"]
    assert tools["form_input"]["parameters"]["required"] == ["ref", "value"]
    assert tools["read_page"]["parameters"]["required"] == []
    assert "screenshot" in tools["computer"]["parameters"]["properties"]["action"]["enum"]
    assert all(tool["description"] for tool in tools.values())


def test_approval_policy() -> None:
    """Reads never ask; Supervised asks for actions; Auto-accept edits asks only for code and response bodies."""
    assert not bt.browser_needs_approval("read_page", "supervised")
    assert not bt.browser_needs_approval("tabs_context", "supervised")
    assert bt.browser_needs_approval("computer", "supervised")
    assert bt.browser_needs_approval("navigate", "supervised")
    assert not bt.browser_needs_approval("computer", "auto_accept_edits")
    assert bt.browser_needs_approval("javascript_tool", "auto_accept_edits")
    assert bt.browser_needs_approval("read_network_requests", "supervised")
    assert bt.browser_needs_approval("read_network_requests", "auto_accept_edits")
    assert not bt.browser_needs_approval("read_network_requests", "full_access")
    assert not bt.browser_needs_approval("javascript_tool", "full_access")
    assert not bt.browser_needs_approval("browser_batch", "auto")


def test_read_control_refuses_missing_stale_and_remote_files(tmp_path: Path) -> None:
    """Only a live desktop app's loopback channel counts."""
    assert bt.read_control(str(tmp_path)) is None
    assert bt.read_control("") is None
    _write_control(tmp_path, "http://127.0.0.1:5000")
    assert bt.read_control(str(tmp_path)) == ("http://127.0.0.1:5000", "secret")
    _write_control(tmp_path, "http://example.com:5000")
    assert bt.read_control(str(tmp_path)) is None
    _write_control(tmp_path, "http://127.0.0.1:5000", pid=2**22 + 12345)
    assert bt.read_control(str(tmp_path)) is None
    (tmp_path / bt.CONTROL_FILE).write_text("not json", encoding="utf-8")
    assert bt.read_control(str(tmp_path)) is None


def test_read_control_sends_no_signal_on_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """On Windows the check opens the desktop app's process, because ``os.kill(pid, 0)`` sends Ctrl+C there."""
    signals: list[tuple[int, int]] = []
    kernel32 = SimpleNamespace(
        OpenProcess=lambda *_: 7,
        WaitForSingleObject=lambda *_: command_groups._WAIT_TIMEOUT,
        CloseHandle=lambda _: 1,
    )
    monkeypatch.setattr(command_groups, "IS_WINDOWS", True)
    monkeypatch.setattr(command_groups, "_kernel32", kernel32)
    monkeypatch.setattr(os, "kill", lambda pid, number: signals.append((pid, number)))
    _write_control(tmp_path, "http://127.0.0.1:5000", pid=4321)

    assert bt.read_control(str(tmp_path)) == ("http://127.0.0.1:5000", "secret")
    assert signals == []


async def test_call_sends_token_and_drops_unset_args(fake_browser: tuple[Path, list[dict[str, Any]]]) -> None:
    """A call posts the tool name, its set arguments and the token."""
    state, calls = fake_browser
    text = await _tool(state, "navigate").acall(url="http://127.0.0.1:9/")
    assert text == "ran navigate"
    assert calls == [
        {"auth": "Bearer secret", "name": "navigate", "input": {"url": "http://127.0.0.1:9/"}, "chat": "chat-1"}
    ]


async def test_screenshot_is_saved_as_a_private_file(fake_browser: tuple[Path, list[dict[str, Any]]]) -> None:
    """An image part becomes a PNG file in the shots folder, and the text names it."""
    state, _ = fake_browser
    text = await _tool(state, "computer").acall(action="screenshot")
    path = Path(text.splitlines()[-1].removeprefix("Saved the image to "))
    assert path.parent == state / bt.SHOTS_DIR
    data, mode = await asyncio.to_thread(lambda: (path.read_bytes(), path.stat().st_mode))
    assert data == base64.b64decode(_PNG)
    assert mode & 0o777 == 0o600


async def test_error_result_raises(fake_browser: tuple[Path, list[dict[str, Any]]]) -> None:
    """The desktop app's error becomes a failed call."""
    state, _ = fake_browser
    with pytest.raises(ValueError, match="only http and https"):
        await _tool(state, "navigate").acall(url="file:///etc/hosts")


async def test_wrong_token_and_no_browser_raise(fake_browser: tuple[Path, list[dict[str, Any]]]) -> None:
    """A refused call and a missing browser both fail with a clear message."""
    state, _ = fake_browser
    url = json.loads((state / bt.CONTROL_FILE).read_text())["url"]
    _write_control(state, url, token="wrong")
    with pytest.raises(ValueError, match="HTTP 401"):
        await _tool(state, "tabs_context").acall()
    (state / bt.CONTROL_FILE).unlink()
    with pytest.raises(ValueError, match="not running"):
        await _tool(state, "tabs_context").acall()


def test_old_shots_are_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the newest shots stay."""
    monkeypatch.setattr(bt, "_MAX_SHOTS", 2)
    for _ in range(4):
        bt.result_text(str(tmp_path), {"content": [{"type": "image", "data": _PNG}]})
    assert len(list((tmp_path / bt.SHOTS_DIR).glob("shot-*.png"))) == 2


def test_a_shot_that_another_chat_removed_is_no_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A shot that goes away during the cleanup does not fail the new shot."""
    monkeypatch.setattr(bt, "_MAX_SHOTS", 2)
    folder = tmp_path / bt.SHOTS_DIR
    folder.mkdir()
    for name in ("gone", "one", "two"):
        (folder / f"shot-{name}.png").write_bytes(b"x")
    real_stat = Path.stat

    def stat(path: Path, **kwargs: Any) -> os.stat_result:
        """Fail for the shot that another thread removed.

        Args:
            path: The file.
            **kwargs: The options of ``Path.stat``.

        Returns:
            The file's real status.
        """
        if path.name == "shot-gone.png":
            raise FileNotFoundError(path)
        return real_stat(path, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    assert bt._save_image(str(tmp_path), _PNG).read_bytes() == base64.b64decode(_PNG)


async def test_a_new_tab_can_open_an_address(fake_browser: tuple[Path, list[dict[str, Any]]]) -> None:
    """``tabs_create`` takes the address of its page, so five pages are five calls and not ten.

    Args:
        fake_browser: The state folder and the recorded calls.
    """
    state, calls = fake_browser
    tool = _tool(state, "tabs_create")
    assert "url" in tool.args
    assert tool.required == []
    await tool.func(url="https://example.com")
    assert calls[-1]["input"] == {"url": "https://example.com"}


async def test_the_turn_note_holds_the_changes_and_never_fails(
    fake_browser: tuple[Path, list[dict[str, Any]]], tmp_path_factory: pytest.TempPathFactory
) -> None:
    """The start of a turn gets the browser's changes, or nothing when the browser cannot tell them.

    Args:
        fake_browser: The state folder and the recorded calls.
        tmp_path_factory: Makes a state folder with no browser.
    """
    state, calls = fake_browser
    assert await bt.browser_turn_note(str(state), "chat-1") == "ran tabs_changes\n\n"
    assert (calls[-1]["name"], calls[-1]["chat"]) == ("tabs_changes", "chat-1")
    assert await bt.browser_turn_note(str(tmp_path_factory.mktemp("none")), "chat-1") == ""
    # The channel refuses the token.
    control = bt.read_control(str(state))
    assert control is not None
    _write_control(state, control[0], token="wrong")
    assert await bt.browser_turn_note(str(state), "chat-1") == ""


@pytest.mark.parametrize(
    ("name", "args", "mode", "asks"),
    [
        ("tabs_create", {"url": "https://example.com"}, "supervised", True),
        ("tabs_create", {}, "supervised", False),
        ("tabs_create", {"url": "https://example.com"}, "auto_accept_edits", False),
        ("navigate", {"url": "https://example.com"}, "supervised", True),
    ],
)
async def test_a_new_tab_with_an_address_asks_as_navigate_does(
    name: str, args: dict[str, Any], mode: TrustMode, asks: bool
) -> None:
    """A new tab with an address loads a page, so it cannot go around the approval of ``navigate``.

    Args:
        name: The tool's name.
        args: The call's arguments.
        mode: The chat mode.
        asks: Whether the call waits for the user.
    """
    events: list[dict[str, Any]] = []
    ran: list[dict[str, Any]] = []
    registry = ApprovalRegistry()

    async def run(**kwargs: Any) -> str:
        """Record the call.

        Args:
            **kwargs: The call's arguments.

        Returns:
            A constant.
        """
        ran.append(kwargs)
        return "opened"

    def emit(event: dict[str, Any]) -> None:
        """Record an event, and decline each approval.

        Args:
            event: The chat event.
        """
        events.append(event)
        if event["event"] == "pending_approval":
            loop.call_soon_threadsafe(registry.resolve, approval_key(event["data"]["id"], "alice"), False)

    loop = asyncio.get_running_loop()
    tool = _wrap_tool_with_approval(
        dspy.Tool(func=run, name=name, desc="d", args={"url": {"type": "string"}}, arg_types={"url": Any}),
        trust_mode=mode,
        registry=registry,
        emit=emit,
        outer_loop=loop,
        authoring_flag=_TurnAuthoringFlag(),
        needs_approval=bt.browser_needs_approval,
        approval_owner="alice",
    )
    await asyncio.to_thread(tool.func, **args)
    assert ("pending_approval" in [event["event"] for event in events]) is asks
    assert ran == ([] if asks else [args])


def test_pi_runs_only_the_calls_that_need_no_order_side_by_side() -> None:
    """New tabs and page reads can run at the same time; a click, a typed text or a load keeps its place."""
    assert {"tabs_create", *bt.READ_TOOLS} == pi_react.CONCURRENT_TOOLS & bt.BROWSER_TOOLS


async def test_cli_calls_that_need_no_order_run_together_and_the_others_keep_their_place(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A CLI's reads of two tabs overlap. A click waits for the reads before it, and a read after it waits for it.

    Args:
        monkeypatch: Takes the place of the MCP request, which names the caller.
    """
    log: list[str] = []
    both = threading.Barrier(2, timeout=5)

    def make(name: str) -> dspy.Tool:
        """Build a tool that logs its start and end.

        Args:
            name: The tool's name.

        Returns:
            The tool.
        """

        def run(tab: str) -> str:
            """Log the call; the first two reads meet.

            Args:
                tab: The tab's name.

            Returns:
                The tab's name.
            """
            log.append(f"start {tab}")
            if tab in {"a", "b"}:
                both.wait()
            time.sleep(0.05)
            log.append(f"end {tab}")
            return tab

        return dspy.Tool(func=run, name=name, desc="d", args={"tab": {"type": "string"}}, arg_types={"tab": str})

    tools = {name: make(name) for name in ("get_page_text", "computer")}
    server = cli_turn._ToolServer(cast(AgentProgram, SimpleNamespace(tools=tools)), "token")
    monkeypatch.setattr(server, "_subagent", lambda: None)
    results = await asyncio.gather(
        *(
            server._run_tool(name, {"tab": tab})
            for name, tab in (("get_page_text", "a"), ("get_page_text", "b"), ("computer", "c"), ("get_page_text", "d"))
        )
    )
    assert not [result for result in results if result.isError]
    assert set(log[:2]) == {"start a", "start b"}
    assert log[4:] == ["start c", "end c", "start d", "end d"]
