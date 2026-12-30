"""Checks of the arguments that the page sends to the parts of the chat engine that act outside one chat."""

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from .client import T3EngineError

_LONGEST_TEXT = 100
_LONGEST_ID = 200
_LONGEST_REQUEST = 20_000
_CHECKED = frozenset({"diagnostics", "wrapped", "handoff", "homeWidgets"})
# The largest process id of Linux. macOS has a lower one.
_LARGEST_PID = 2**22


def _is_time(value: Any) -> bool:
    """Tell whether a value is a time with its zone.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for an ISO time.
    """
    if not isinstance(value, str) or len(value) > _LONGEST_TEXT:
        return False
    try:
        return datetime.fromisoformat(value).tzinfo is not None
    except ValueError:
        return False


def _is_time_zone(value: Any) -> bool:
    """Tell whether a value names a time zone.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for a name like ``Europe/Paris``.
    """
    if not isinstance(value, str) or not value or len(value) > _LONGEST_TEXT:
        return False
    try:
        ZoneInfo(value)
    except (KeyError, ValueError, OSError):
        return False
    return True


def _are_ids(*values: Any) -> bool:
    """Tell whether each value can be an id of the engine.

    Args:
        *values: The values from the request.

    Returns:
        ``True`` when all are texts of a normal length.
    """
    return all(isinstance(value, str) and bool(value.strip()) and len(value) <= _LONGEST_ID for value in values)


def _is_request(value: Any) -> bool:
    """Tell whether a value is a message for an agent.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for a text that is not empty and not too long.
    """
    return isinstance(value, str) and bool(value.strip()) and len(value) <= _LONGEST_REQUEST


def _is_widget_request(value: Any) -> bool:
    """Tell whether a value is the engine's ``HomeWidgetRequest``.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when a new widget has no id and each other request has one.
    """
    match value:
        case {"kind": "new", "chatId": chat_id, "request": request, **rest} if not rest:
            return _are_ids(chat_id) and _is_request(request)
        case {
            "kind": "changing" | "refreshing",
            "chatId": chat_id,
            "request": request,
            "widgetId": widget_id,
            **rest,
        } if not rest:
            return _are_ids(chat_id, widget_id) and _is_request(request)
    return False


def check_arguments(group: str, method: str, args: list[Any]) -> None:
    """Refuse wrong arguments of the groups in ``_CHECKED``. Other methods pass.

    Args:
        group: The method's group.
        method: The method.
        args: The arguments from the request.

    Raises:
        T3EngineError: ``invalid`` when they do not fit.
    """
    match group, method, args:
        case "diagnostics", "read", [] | [bool()]:
            return
        case "diagnostics", "openLogs", []:
            return
        case "diagnostics", "stopProcess", [int(pid), started_at] if not isinstance(pid, bool):
            # 0 and negative ids mean a group of processes, and 1 is the system.
            if 1 < pid <= _LARGEST_PID and _is_time(started_at):
                return
        case "wrapped", "read", [time_zone] if _is_time_zone(time_zone):
            return
        case "handoff", "linked", []:
            return
        case "handoff", "start", [chat_id, computer, *project] if len(project) <= 1 and _are_ids(
            chat_id, computer, *project
        ):
            return
        case "handoff", "options" | "retry" | "cancel", [chat_id] if _are_ids(chat_id):
            return
        case "homeWidgets", "track", [request] if _is_widget_request(request):
            return
        case "homeWidgets", "refresh", [widget_id, chat_id, text] if _are_ids(widget_id, chat_id) and _is_request(text):
            return
        case "homeWidgets", "dismiss" | "remove", [one] if _are_ids(one):
            return
        case _ if group not in _CHECKED:
            return
    raise T3EngineError("invalid", "The arguments do not fit this method.")
