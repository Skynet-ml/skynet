"""Tests for the chat agent's browser tools: schemas, approval policy, control file and calls."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from core.service_gateway.agents import browser_tools as bt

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
