"""Tests for tool-result images: size checks, vision detection, and each route that carries them."""

from __future__ import annotations

import base64
import json
import struct
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import dspy
import httpx
import pytest
from mcp import types

from core import safe_paths
from core.local import tool_images
from core.service_gateway.agents import browser_tools as bt
from core.service_gateway.agents import cli_turn
from core.service_gateway.agents import tool_images as ti
from core.service_gateway.agents.agent_program import AgentProgram
from core.service_gateway.agents.pi_bridge import PiEventTranslator, ToolOutcome, _BridgeApp, _write_agent_dir
from core.service_gateway.agents.pi_react import ReactOnPi
from core.tests.windows_paths import make_server_link

_TOKEN = "turn-token"


def _png(width: int, height: int) -> str:
    """Build the base64 of a PNG header with the given size.

    Args:
        width: The width in pixels.
        height: The height in pixels.

    Returns:
        The base64 data.
    """
    raw = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", width, height) + b"\x08\x06\0\0\0"
    return base64.b64encode(raw).decode()


def _jpeg(width: int, height: int) -> str:
    """Build the base64 of a JPEG header (an APP0 segment, then SOF0) with the given size.

    Args:
        width: The width in pixels.
        height: The height in pixels.

    Returns:
        The base64 data.
    """
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\0" + b"\0" * 9
    sof0 = b"\xff\xc0" + struct.pack(">HBHH", 17, 8, height, width) + b"\0" * 10
    return base64.b64encode(b"\xff\xd8" + app0 + sof0).decode()


def test_model_image_keeps_only_bounded_known_images() -> None:
    """A PNG or JPEG up to the limit passes; a larger, unknown or broken image does not."""
    assert ti.model_image("image/png", _png(1280, 800)) == ("image/png", _png(1280, 800))
    assert ti.model_image("image/jpeg", _jpeg(500, 300)) == ("image/jpeg", _jpeg(500, 300))
    assert ti.model_image("image/png", _png(1281, 10)) is None
    assert ti.model_image("image/png", _png(10, 2000)) is None
    assert ti.model_image("image/gif", _png(10, 10)) is None
    assert ti.model_image("image/png", base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()) is None
    assert ti.model_image("image/png", "not base64!") is None


def test_tool_image_result_is_still_its_text() -> None:
    """The result reads as plain text everywhere, and only it carries images."""
    result = ti.ToolImageResult("Saved the image to /x.png", [("image/png", "AA")])
    assert result == "Saved the image to /x.png"
    assert json.dumps({"text": result}) == '{"text": "Saved the image to /x.png"}'
    assert ti.result_images(result) == (("image/png", "AA"),)
    assert ti.result_images("plain") == ()
    assert ti.result_images({"a": 1}) == ()


def test_model_takes_images_maps_managed_ids_and_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A managed id is judged by its OpenRouter id, and an unknown model gets text only."""
    asked: list[str] = []

    def supports_vision(*, model: str) -> bool:
        """Answer from a fixed list.

        Args:
            model: The model id.

        Returns:
            True for the vision model.

        Raises:
            ValueError: For an unknown model, as LiteLLM can.
        """
        asked.append(model)
        if model == "openai/unknown":
            raise ValueError("unknown")
        return model == "openrouter/anthropic/claude-sonnet-4.5"

    monkeypatch.setattr(ti.litellm, "supports_vision", supports_vision)
    assert ti.model_takes_images("litellm_proxy/anthropic/claude-sonnet-4.5")
    assert not ti.model_takes_images("openai/text-only")
    assert not ti.model_takes_images("openai/unknown")
    # LiteLLM prints a banner for an unknown provider, so it is never asked.
    assert not ti.model_takes_images("unknown/model")
    assert not ti.model_takes_images("")
    assert asked == ["openrouter/anthropic/claude-sonnet-4.5", "openai/text-only", "openai/unknown"]


def test_browser_result_text_carries_the_newest_bounded_images(tmp_path: Path) -> None:
    """The text still names each saved file; only bounded images, the newest three, go along."""
    shots = [_png(100 + i, 100) for i in range(4)]
    content = [{"type": "image", "data": shot, "mimeType": "image/png"} for shot in shots]
    content.append({"type": "image", "data": _png(4000, 3000), "mimeType": "image/png"})
    content.append({"type": "text", "text": "done"})
    result = bt.result_text(str(tmp_path), {"content": content})
    assert isinstance(result, ti.ToolImageResult)
    assert result.count("Saved the image to ") == 5
    assert result.endswith("done")
    assert ti.result_images(result) == tuple(("image/png", shot) for shot in shots[1:])


def test_pi_model_file_offers_images_only_for_a_vision_model(tmp_path: Path) -> None:
    """Pi's model entry lists image input only when the turn model takes images."""
    (tmp_path / "text").mkdir()
    (tmp_path / "vision").mkdir()
    text_dir = _write_agent_dir(tmp_path / "text", "http://127.0.0.1:1/v1")
    vision_dir = _write_agent_dir(tmp_path / "vision", "http://127.0.0.1:1/v1", image_input=True)

    def model_input(agent_dir: Path) -> list[str]:
        """Read the bridged model's input kinds.

        Args:
            agent_dir: Pi's agent directory.

        Returns:
            The ``input`` list.
        """
        models = json.loads((agent_dir / "models.json").read_text())
        return next(iter(models["providers"].values()))["models"][0]["input"]

    assert model_input(text_dir) == ["text"]
    assert model_input(vision_dir) == ["text", "image"]


class _ImageHandlers:
    """Bridge handlers whose one tool answers with an image."""

    def tool_specs(self) -> list[dict[str, Any]]:
        """Return the one tool.

        Returns:
            The tool specs.
        """
        return [{"name": "shot", "description": "Shot.", "parameters": {"type": "object", "properties": {}}}]

    async def call_tool(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        """Answer with text and one image.

        Args:
            name: The tool name.
            args: The call's arguments.

        Returns:
            The outcome.
        """
        return ToolOutcome("Saved the image to /x.png", images=(("image/png", "AA"),))

    async def complete(self, body: dict[str, Any]) -> AsyncIterator[str]:
        """Never called here.

        Args:
            body: Pi's request.

        Yields:
            Nothing.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError("no model call")
        yield ""


async def test_pi_call_reply_carries_images() -> None:
    """The bridge's /call reply adds the images for the Pi extension."""
    app = _BridgeApp(_ImageHandlers(), _TOKEN)
    transport = httpx.ASGITransport(app=app.app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://bridge", headers={"authorization": f"Bearer {_TOKEN}"}
    ) as client:
        reply = json.loads((await client.post("/call", json={"tool": "shot", "args": {}})).text)
    assert reply == {
        "ok": True,
        "text": "Saved the image to /x.png",
        "terminate": False,
        "images": [{"mimeType": "image/png", "data": "AA"}],
    }


def _shot() -> str:
    """Return a screenshot result with one image.

    Returns:
        The result.
    """
    return ti.ToolImageResult("Saved the image to /x.png", [("image/png", _png(10, 10))])


@pytest.mark.parametrize(("vision", "expected"), [(True, (("image/png", _png(10, 10)),)), (False, ())])
async def test_pi_turn_attaches_images_only_for_a_vision_model(
    monkeypatch: pytest.MonkeyPatch, vision: bool, expected: tuple[tuple[str, str], ...]
) -> None:
    """A text-only model gets the text that names the file; a vision model also gets the image.

    Args:
        monkeypatch: Pytest's monkeypatch.
        vision: Whether the turn model takes images.
        expected: The images the outcome carries.
    """
    monkeypatch.setattr("core.service_gateway.agents.pi_react.model_takes_images", lambda model: vision)
    program = AgentProgram("user_message: str -> reply: str", tools=[_shot])
    translator = PiEventTranslator(
        lambda _event: None, reply_tool="submit", reply_arg="reply", pending_skip=frozenset()
    )
    handlers = ReactOnPi(
        program, {"user_message": "hi"}, dspy.LM("openai/gpt-4o"), translator=translator, output_field="reply"
    )
    assert handlers.image_input is vision
    outcome = await handlers._run("_shot", program.tools["_shot"], {})
    assert outcome.text == "Saved the image to /x.png"
    assert outcome.images == expected


def test_cli_result_adds_mcp_image_content() -> None:
    """A host CLI gets the text first, then each image as MCP image content."""
    result = cli_turn._result("Saved the image to /x.png", images=(("image/png", "AA"),))
    assert result.content == [
        types.TextContent(type="text", text="Saved the image to /x.png"),
        types.ImageContent(type="image", data="AA", mimeType="image/png"),
    ]
    assert not result.isError
    assert cli_turn._result("plain").content == [types.TextContent(type="text", text="plain")]


def test_an_image_on_a_network_path_is_not_looked_at(monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse a server and a device path before the first look, because a look sends the user's login.

    Args:
        monkeypatch: Pytest's patcher.
    """
    monkeypatch.setattr(safe_paths, "IS_WINDOWS", True)
    monkeypatch.setattr(tool_images.Path, "is_absolute", lambda _path: True)
    monkeypatch.setattr(tool_images, "open_below", lambda *_: pytest.fail("the disk was touched"))
    for path in ("\\\\server\\share\\a.png", "//server/share/a.png", "\\\\.\\pipe\\a", "\\\\?\\C:\\a.png", "C:a.png"):
        image = tool_images.file_image(path)
        assert image is not None
        assert image.problem == "unreadable"


@pytest.mark.windows
def test_an_image_below_a_link_to_a_server_is_not_looked_at(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse the image before ``realpath`` follows the link.

    Args:
        tmp_path: The scratch folder.
        monkeypatch: Pytest's patcher.
    """
    make_server_link(monkeypatch, tmp_path / "door", tool_images)
    for path in (tmp_path / "door" / "a.png", tmp_path / "door" / "sub" / "a.png"):
        image = tool_images.file_image(str(path))
        assert image is not None
        assert image.problem == "unreadable"
