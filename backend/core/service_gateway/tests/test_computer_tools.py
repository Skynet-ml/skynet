"""Tests for the chat agent's computer-use tools: schemas, approval policy, control file and calls."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import struct
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from core.config import settings
from core.local.chat_providers.base import ChatMode
from core.service_gateway.agents import browser_tools as bt
from core.service_gateway.agents import computer_tools as ct
from core.service_gateway.agents.generalist import chat_instructions
from core.service_gateway.agents.tool_images import result_images

# A PNG header of a 640x400 image: enough for the size check that guards what the model sees.
_PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n\0\0\0\x0dIHDR" + struct.pack(">II", 640, 400)).decode()


def _write_control(state: Path, url: str, token: str = "secret") -> None:
    """Write a computer-use control file as the desktop app does.

    Args:
        state: The local state folder.
        url: The channel address.
        token: The channel token.
    """
    info = {"url": url, "token": token, "pid": os.getpid()}
    (state / ct.CONTROL_FILE).write_text(json.dumps(info), encoding="utf-8")


@pytest.fixture
def fake_desktop(tmp_path: Path) -> Iterator[tuple[Path, list[dict[str, Any]]]]:
    """Serve a fake computer-use channel on 127.0.0.1 and write its control file.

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
            elif body["name"] == "app_screenshot":
                reply = {
                    "content": [
                        {"type": "image", "data": _PNG, "mimeType": "image/png"},
                        {"type": "text", "text": '[1] AXButton "New Note" (25,25)'},
                    ]
                }
                status = 200
            elif body["name"] == "app_type":
                reply = {"content": [{"type": "text", "text": "Terminal is click only"}], "isError": True}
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


def _tool(state: Path, name: str, chat: str = "conv-1") -> Any:
    """Find one computer-use tool by name.

    Args:
        state: The local state folder.
        name: The tool's name.
        chat: The chat's id.

    Returns:
        The tool.
    """
    return next(tool for tool in ct.computer_tools(str(state), chat) if tool.name == name)


def test_tools_have_the_expected_names_and_required_args(tmp_path: Path) -> None:
    """Each tool lists only its own required arguments, and no name clashes with the browser tools."""
    tools = {
        tool.name: tool.format_as_litellm_function_call()["function"] for tool in ct.computer_tools(str(tmp_path), "c")
    }
    assert set(tools) == ct.COMPUTER_TOOLS
    assert not ct.COMPUTER_TOOLS & bt.BROWSER_TOOLS
    assert tools["request_access"]["parameters"]["required"] == ["apps", "reason"]
    assert tools["app_click"]["parameters"]["required"] == ["app"]
    assert tools["app_batch"]["parameters"]["required"] == ["app", "actions"]
    assert tools["list_granted_applications"]["parameters"]["required"] == []
    assert tools["request_full_control"]["parameters"]["required"] == ["reason"]
    assert tools["left_click"]["parameters"]["required"] == ["coordinate"]
    assert tools["write_clipboard"]["parameters"]["required"] == ["text"]


@pytest.mark.parametrize(
    ("tool", "mode", "expected"),
    [
        ("app_screenshot", ChatMode.SUPERVISED, False),
        ("request_access", ChatMode.SUPERVISED, False),
        ("app_click", ChatMode.SUPERVISED, True),
        ("app_type", ChatMode.AUTO_ACCEPT_EDITS, True),
        ("app_batch", ChatMode.AUTO_ACCEPT_EDITS, True),
        ("open_application", ChatMode.SUPERVISED, True),
        ("app_click", ChatMode.AUTO, False),
        ("app_key", ChatMode.FULL_ACCESS, False),
        ("request_full_control", ChatMode.SUPERVISED, False),
        ("screenshot", ChatMode.SUPERVISED, False),
        ("read_clipboard", ChatMode.SUPERVISED, False),
        ("left_click", ChatMode.SUPERVISED, True),
        ("type", ChatMode.AUTO_ACCEPT_EDITS, True),
        ("write_clipboard", ChatMode.SUPERVISED, True),
        ("left_click_drag", ChatMode.AUTO, False),
    ],
)
def test_approval_policy(tool: str, mode: ChatMode, expected: bool) -> None:
    """Looking never asks; actions ask in supervised and auto-accept edits.

    Args:
        tool: The tool's name.
        mode: The chat mode.
        expected: Whether the call waits for approval.
    """
    assert ct.computer_needs_approval(tool, mode.value) is expected


def test_descriptions_state_the_limits_the_desktop_app_enforces(tmp_path: Path) -> None:
    """Pointer tools name the check under each point, and the turn ends control and clipboard access.

    Args:
        tmp_path: The local state folder.
    """
    desc = {str(tool.name): str(tool.desc) for tool in ct.computer_tools(str(tmp_path), "conv-1")}
    for name in ("left_click", "scroll", "left_click_drag"):
        assert "under each point" in desc[name]
    for name in ("type", "key"):
        assert "app in front must be allowed" in desc[name]
        assert "under each point" not in desc[name]
    assert "ends when your turn ends" in desc["request_full_control"]
    for name in ("read_clipboard", "write_clipboard"):
        assert "in a turn" in desc[name]


def test_availability_reads_its_own_control_file(tmp_path: Path) -> None:
    """The browser's control file does not turn on computer use, and a remote url is refused."""
    info = {"url": "http://127.0.0.1:1", "token": "t", "pid": os.getpid()}
    (tmp_path / bt.CONTROL_FILE).write_text(json.dumps(info), encoding="utf-8")
    assert not ct.computer_available(str(tmp_path))
    _write_control(tmp_path, "http://example.com:1")
    assert not ct.computer_available(str(tmp_path))
    _write_control(tmp_path, "http://127.0.0.1:1")
    assert ct.computer_available(str(tmp_path))
    assert not ct.computer_available("")


async def test_call_sends_chat_token_and_drops_unset_args(fake_desktop: tuple[Path, list[dict[str, Any]]]) -> None:
    """A call posts the tool name, its set arguments, the chat's id and the token."""
    state, calls = fake_desktop
    text = await _tool(state, "app_click").acall(app="com.apple.Notes", element_index=1)
    assert text == "ran app_click"
    assert calls == [
        {
            "auth": "Bearer secret",
            "name": "app_click",
            "input": {"app": "com.apple.Notes", "element_index": 1},
            "chat": "conv-1",
        }
    ]


async def test_screenshot_saves_a_private_file_and_keeps_the_element_list(
    fake_desktop: tuple[Path, list[dict[str, Any]]],
) -> None:
    """The image goes to the shots folder and to the model, and the element list stays in the text."""
    state, _ = fake_desktop
    text = await _tool(state, "app_screenshot").acall(app="Notes")
    first, second = text.splitlines()
    path = Path(first.removeprefix("Saved the image to "))
    assert path.parent == state / ct.SHOTS_DIR
    data, mode = await asyncio.to_thread(lambda: (path.read_bytes(), path.stat().st_mode))
    assert data == base64.b64decode(_PNG)
    assert mode & 0o777 == 0o600
    assert second == '[1] AXButton "New Note" (25,25)'
    assert result_images(text) == (("image/png", _PNG),)


async def test_error_result_raises(fake_desktop: tuple[Path, list[dict[str, Any]]]) -> None:
    """The desktop app's error becomes a failed call."""
    state, _ = fake_desktop
    with pytest.raises(ValueError, match="click only"):
        await _tool(state, "app_type").acall(app="Terminal", text="ls")


async def test_wrong_token_and_no_desktop_raise(fake_desktop: tuple[Path, list[dict[str, Any]]]) -> None:
    """A refused call and a missing desktop app both fail with a clear message."""
    state, _ = fake_desktop
    url = json.loads((state / ct.CONTROL_FILE).read_text())["url"]
    _write_control(state, url, token="wrong")
    with pytest.raises(ValueError, match="HTTP 401"):
        await _tool(state, "list_apps").acall()
    (state / ct.CONTROL_FILE).unlink()
    with pytest.raises(ValueError, match="not running"):
        await _tool(state, "list_apps").acall()


def test_the_prompt_rule_comes_only_with_the_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    """A Mac turn that offers computer use gets its rule; other turns and the web do not."""
    monkeypatch.setattr(settings, "local_mode", True)
    assert "Computer use: you can operate native Mac apps" in chat_instructions(set(ct.COMPUTER_TOOLS))
    assert "Computer use: you can operate native Mac apps" not in chat_instructions(set())
    monkeypatch.setattr(settings, "local_mode", False)
    assert "Computer use: you can operate native Mac apps" not in chat_instructions(set(ct.COMPUTER_TOOLS))
