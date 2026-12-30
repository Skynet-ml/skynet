"""Checks of the arguments that the page sends to the workflows of the chat engine."""

import re
from typing import Any

from .client import T3EngineError

# The engine's own rule for a file directly in its workflows folder.
_FILE_NAME = re.compile(r"[A-Za-z0-9_][\w.-]{0,199}\.(ts|mts|js|mjs)", re.ASCII)
_LONGEST_NAME = 500
_LONGEST_REASON = 20_000
# The engine takes at most 1 MiB for a call, and JSON can double the size of a text.
_LONGEST_SOURCE = 400_000


def _is_text(value: Any, longest: int = _LONGEST_NAME) -> bool:
    """Tell whether a value is a text with content.

    Args:
        value: The value from the request.
        longest: The most characters.

    Returns:
        ``True`` for a text that fits.
    """
    return isinstance(value, str) and bool(value.strip()) and len(value) <= longest


def _is_file_name(value: Any) -> bool:
    """Tell whether a value names a workflow file, and not a path.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for a name like ``review.ts``.
    """
    return isinstance(value, str) and _FILE_NAME.fullmatch(value) is not None


def check_workflow(group: str, method: str, args: list[Any]) -> None:
    """Refuse wrong arguments of the workflows. Other groups pass.

    Args:
        group: The method's group.
        method: The method.
        args: The arguments from the request.

    Raises:
        T3EngineError: ``invalid`` when they do not fit.
    """
    match method, args:
        case _ if group != "workflows":
            return
        case ("enabled", [] | [bool()]) | ("files", []):
            return
        case "run" | "runOfChat" | "resume" | "cancel", [name] if _is_text(name):
            return
        case "answer", [run, name, choice, *reason] if all(map(_is_text, (run, name, choice))):
            if not reason or (len(reason) == 1 and _is_text(reason[0], _LONGEST_REASON)):
                return
        case "saveFile", [name, str(source)] if _is_file_name(name) and len(source) <= _LONGEST_SOURCE:
            return
        case "deleteFile", [name] if _is_file_name(name):
            return
    raise T3EngineError("invalid", "The arguments do not fit this method.")
