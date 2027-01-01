"""Checks of the arguments that the page sends to the visuals of the chat engine."""

import json
import re
from typing import Any

from .client import T3EngineError

_LONGEST_NAME = 500
_LONGEST_URI = 8_000
# The frame of an app sends at most 256 KB in one message.
_LONGEST_INPUT = 300_000
# The limits of the chat engine itself (packages/contracts/src/preview.ts).
_MOST_COLORS = 48
_LONGEST_COLOR = 96
_COLOR_NAME = re.compile(r"--[a-z0-9-]{1,40}")
_COLOR = re.compile(
    r"#[\da-f]{3,8}|[a-z]+|(?:rgba?|hsla?|oklch|oklab|lch|lab|hwb|color)\([a-z\d.,%+ /-]+\)",
    re.IGNORECASE | re.ASCII,
)


def _is_text(value: Any, longest: int = _LONGEST_NAME) -> bool:
    """Tell whether a value is a text with content.

    Args:
        value: The value from the request.
        longest: The most characters.

    Returns:
        ``True`` for a text that fits.
    """
    return isinstance(value, str) and bool(value.strip()) and len(value) <= longest


def _is_input(value: Any) -> bool:
    """Tell whether a value is an object that an app can send.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for an object that is not too large.
    """
    return isinstance(value, dict) and len(json.dumps(value, ensure_ascii=False)) <= _LONGEST_INPUT


def _is_context(value: Any) -> bool:
    """Tell whether a value is what an app tells the model.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for an object with only the two known parts.
    """
    if not _is_input(value) or value.keys() - {"content", "structuredContent"}:
        return False
    return isinstance(value.get("content", []), list) and isinstance(value.get("structuredContent", {}), dict)


def _is_theme(value: Any) -> bool:
    """Tell whether a value is the engine's ``VisualTheme``.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for an appearance with colors that the engine accepts.
    """
    match value:
        case {"appearance": "dark" | "light", "colors": dict(colors), **rest} if not rest:
            return len(colors) <= _MOST_COLORS and all(
                _COLOR_NAME.fullmatch(name)
                and isinstance(color, str)
                and len(color) <= _LONGEST_COLOR
                and _COLOR.fullmatch(color)
                for name, color in colors.items()
            )
    return False


def check_visual(group: str, method: str, args: list[Any]) -> None:
    """Refuse wrong arguments of the visuals. Other groups pass.

    Args:
        group: The method's group.
        method: The method.
        args: The arguments from the request.

    Raises:
        T3EngineError: ``invalid`` when they do not fit.
    """
    if group != "visuals":
        return
    if method == "watchTheme" and len(args) == 2 and _is_text(args[0]) and _is_theme(args[1]):
        return
    if len(args) >= 2 and _is_text(args[0]) and _is_text(args[1]):
        match method, args[2:]:
            case "open", [] | [bool()]:
                return
            case "toolInfo", [name] if _is_text(name):
                return
            case "callTool", [name, value] if _is_text(name) and _is_input(value):
                return
            case "readResource", [uri] if _is_text(uri, _LONGEST_URI):
                return
            case "updateModelContext", [context] if _is_context(context):
                return
    raise T3EngineError("invalid", "The arguments do not fit this method.")
