"""Checks of the arguments that the page sends for reactions, templates and issue trackers."""

from typing import Any

from .client import T3EngineError

_LONGEST_ID = 2_000
_REACTIONS = {"thumbs-up", "thumbs-down", "laugh", "hooray", "confused", "heart", "rocket", "eyes"}
# The engine's own limits for a tracker.
_LONGEST_KEY = 4_096
_LONGEST_FIELD = 512
_MOST_FIELDS = 20
_MOST_SCOPES = 251


def _is_text(value: Any, longest: int = _LONGEST_ID) -> bool:
    """Tell whether a value is a text with content.

    Args:
        value: The value from the request.
        longest: The most characters.

    Returns:
        ``True`` for a text that fits.
    """
    return isinstance(value, str) and bool(value.strip()) and len(value) <= longest


def _is_reaction(value: dict[str, Any]) -> bool:
    """Tell whether an object is one reaction to an issue or to a comment.

    Args:
        value: The object from the request.

    Returns:
        ``True`` when it fits.
    """
    match value:
        case {"content": str(content), "on": bool(), **rest}:
            return content in _REACTIONS and set(rest) <= {"comment"} and all(map(_is_text, rest.values()))
    return False


def _is_fields(value: Any) -> bool:
    """Tell whether a value holds the texts that a tracker needs beside its key.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when it fits.
    """
    return (
        isinstance(value, dict)
        and len(value) <= _MOST_FIELDS
        and all(_is_text(name) and _is_text(text, _LONGEST_FIELD) for name, text in value.items())
    )


def _is_tracker_call(method: str, value: dict[str, Any]) -> bool:
    """Tell whether an object fits one change of an issue tracker.

    Args:
        method: The method.
        value: The object from the request.

    Returns:
        ``True`` when it fits.
    """
    if not _is_text(value.get("tracker")) or not _is_text(value.get("accountId", "first")):
        return False
    rest = {name: part for name, part in value.items() if name not in {"tracker", "accountId"}}
    match method, rest:
        case "disconnect", {**nothing} if not nothing:
            return True
        case "connect", {"key": key, **more} if _is_text(key, _LONGEST_KEY) and set(more) <= {"add", "fields"}:
            return isinstance(more.get("add", False), bool) and _is_fields(more.get("fields", {}))
        case "bind", {"folder": folder, "scopes": list(scopes), **more} if not more:
            return _is_text(folder) and len(scopes) <= _MOST_SCOPES and all(map(_is_text, scopes))
    return False


def check_issue(group: str, method: str, args: list[Any]) -> None:
    """Refuse wrong arguments of reactions, templates and trackers. Other calls pass.

    The error never repeats an argument, because one of them is a key.

    Args:
        group: The method's group.
        method: The method.
        args: The arguments from the request.

    Raises:
        T3EngineError: ``invalid`` when they do not fit.
    """
    match group, method, args:
        case "issues", "react", [issue, dict(reaction)] if _is_text(issue) and _is_reaction(reaction):
            return
        case "issues", "templates", [repository] if _is_text(repository):
            return
        case "issueTrackers", "list", []:
            return
        case "issueTrackers", _, [dict(value)] if _is_tracker_call(method, value):
            return
        case _ if group != "issueTrackers" and (group, method) not in {("issues", "react"), ("issues", "templates")}:
            return
    raise T3EngineError("invalid", "The arguments do not fit this method.")
