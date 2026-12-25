"""Read the images that a local CLI makes or shows in its tool results.

The adapters only read here. The chat's turn stores the images with the chat's other files.
"""

from __future__ import annotations

import base64
import os
import stat
from pathlib import Path
from typing import Any

from core.local.chat_providers.base import MAX_TOOL_IMAGE_BYTES, ToolImage


def encoded_image(value: Any) -> ToolImage | None:
    """Read a base64 image from a CLI's event.

    Args:
        value: The base64 text, or a ``data:`` URL.

    Returns:
        The image, or ``None`` when the value holds no encoded data.
    """
    if not isinstance(value, str):
        return None
    if value.startswith("data:"):
        head, _, value = value.partition(",")
        if not head.endswith(";base64"):
            return None
    elif "://" in value[:32]:
        return None
    if not value:
        return None
    if len(value) > MAX_TOOL_IMAGE_BYTES * 3 // 2:
        return ToolImage(problem="too_large")
    try:
        return ToolImage(base64.b64decode(value))
    except ValueError:
        return ToolImage(problem="unreadable")


def part_images(parts: Any) -> tuple[ToolImage, ...]:
    """Read the images among the content parts of a CLI's tool result.

    Args:
        parts: The parts in the MCP, ACP, Claude, Codex or OpenCode form. Another value holds no image.

    Returns:
        The images, in their order.
    """
    images = []
    for entry in parts if isinstance(parts, list) else []:
        part = entry.get("content") if isinstance(entry, dict) and entry.get("type") == "content" else entry
        if not isinstance(part, dict):
            continue
        source = part.get("source")
        if part.get("type") == "image":
            images.append(encoded_image(source.get("data") if isinstance(source, dict) else part.get("data")))
        elif part.get("type") == "inputImage":
            images.append(encoded_image(part.get("imageUrl")))
        elif part.get("type") == "file" and str(part.get("mime") or "image/").startswith("image/"):
            images.append(encoded_image(part.get("url") or part.get("uri")))
    return tuple(image for image in images if image is not None)


def file_image(path: Any) -> ToolImage | None:
    """Read an image file that a CLI names.

    The path is not trusted: only a normal file of a limited size is read. The store checks its type.

    Args:
        path: The absolute file path.

    Returns:
        The image, or ``None`` when the value is not an absolute path.
    """
    if not isinstance(path, str) or not Path(path).is_absolute():
        return None
    try:
        # A named pipe would block the open without O_NONBLOCK.
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode):
                return ToolImage(problem="unreadable")
            if info.st_size > MAX_TOOL_IMAGE_BYTES:
                return ToolImage(problem="too_large")
            return ToolImage(file.read(MAX_TOOL_IMAGE_BYTES + 1))
    except (OSError, ValueError):
        return ToolImage(problem="unreadable")
