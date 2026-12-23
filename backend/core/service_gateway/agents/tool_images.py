"""Carry screenshots from a tool result to the model as images.

A browser or computer-use tool returns text and images. The tool result stays a
string, so every path that reads only text keeps working. ``ToolImageResult``
also carries the images, and a route that can send images to the model (the Pi
harness for a vision model, and the MCP server of a host CLI) attaches them.

Each image must be at most ``MAX_IMAGE_SIDE`` pixels on its long side. The
desktop app bounds its screenshots to that size; this module checks the image
header and drops a larger or unknown image, so the model never gets an image
that costs more than planned. The text always names the saved file.
"""

from __future__ import annotations

import base64
import binascii
import logging
import struct

import litellm

from ..language_models import canonical_model_id

logger = logging.getLogger(__name__)

MAX_IMAGE_SIDE = 1280
# A batch can end with several screenshots; only the newest ones go to the model.
MAX_IMAGES_PER_RESULT = 3
_MIMES = frozenset({"image/png", "image/jpeg"})

Image = tuple[str, str]


class ToolImageResult(str):
    """A tool's result text that also carries the images to show the model."""

    images: tuple[Image, ...]

    def __new__(cls, text: str, images: tuple[Image, ...] | list[Image] = ()) -> ToolImageResult:
        """Make the result.

        Args:
            text: The result text.
            images: Each image as (MIME type, base64 data).

        Returns:
            The result.
        """
        result = super().__new__(cls, text)
        result.images = tuple(images)
        return result


def result_images(value: object) -> tuple[Image, ...]:
    """Return the images that a tool result carries.

    Args:
        value: The tool's return value.

    Returns:
        Each image as (MIME type, base64 data); empty for any other value.
    """
    return value.images if isinstance(value, ToolImageResult) else ()


def _image_size(raw: bytes) -> tuple[int, int] | None:
    """Read the width and height from a PNG or JPEG header.

    Args:
        raw: The image bytes.

    Returns:
        (width, height), or None when the format is not known.
    """
    if raw[:8] == b"\x89PNG\r\n\x1a\n" and len(raw) >= 24:
        width, height = struct.unpack(">II", raw[16:24])
        return width, height
    if raw[:2] != b"\xff\xd8":
        return None
    index = 2
    while index + 9 < len(raw):
        if raw[index] != 0xFF:
            return None
        marker = raw[index + 1]
        (length,) = struct.unpack(">H", raw[index + 2 : index + 4])
        # SOF0-SOF15 hold the frame size, except DHT (C4), JPG (C8) and DAC (CC).
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack(">HH", raw[index + 5 : index + 9])
            return width, height
        index += 2 + length
    return None


def model_image(mime: str, data: str) -> Image | None:
    """Check one image before it goes to the model.

    Args:
        mime: The image's MIME type.
        data: The image as base64.

    Returns:
        (MIME type, base64 data), or None when the format is not known or the
        image is larger than ``MAX_IMAGE_SIDE`` on its long side.
    """
    if mime not in _MIMES:
        return None
    try:
        size = _image_size(base64.b64decode(data, validate=True))
    except (binascii.Error, ValueError, struct.error):
        return None
    if size is None or max(size) > MAX_IMAGE_SIDE or min(size) < 1:
        logger.info("Kept a tool image from the model: size %s is not known or too large", size)
        return None
    return mime, data


def model_takes_images(model: str) -> bool:
    """Say whether a model reads images in its input.

    LiteLLM's capability map has no ``litellm_proxy/`` entries, and the managed
    proxy fronts OpenRouter, so a managed model is judged by its OpenRouter id.
    A model that LiteLLM does not know gets text only.

    Args:
        model: The model id as the LM reports it.

    Returns:
        True when the model takes image input.
    """
    if not model:
        return False
    name = f"openrouter/{canonical_model_id(model)}" if model.startswith("litellm_proxy/") else model
    # LiteLLM prints its "Provider List" banner to stdout for a model with no
    # known provider (SKY-1330), so such a model skips the lookup.
    if name.split("/", 1)[0] not in litellm.provider_list and name not in litellm.model_cost:
        return False
    # An unknown model or provider means no images, never a failed turn.
    try:
        return bool(litellm.supports_vision(model=name))
    except Exception:
        return False
