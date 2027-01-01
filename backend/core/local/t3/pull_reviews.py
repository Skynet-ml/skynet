"""Checks of the arguments that the page sends to the pull request page and its review guides."""

import re
from typing import Any

from .client import T3EngineError

_GROUPS = {"pullReviews", "reviewGuides"}
_LONGEST_NAME = 500
_LONGEST_PATH = 4096
# GitHub's own limit for one comment.
_LONGEST_TEXT = 65_536
_MOST_COMMENTS = 500
_LONGEST_TITLE = 1024
_LONGEST_SEARCH = 100
# GitHub's own limit for one stack is far below this.
_MOST_LAYERS = 200
_COMMIT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def _is_text(value: Any, longest: int = _LONGEST_NAME) -> bool:
    """Tell whether a value is a text with content.

    Args:
        value: The value from the request.
        longest: The most characters.

    Returns:
        ``True`` for a text that fits.
    """
    return isinstance(value, str) and bool(value.strip()) and len(value) <= longest


def is_open_path(value: Any) -> bool:
    """Tell whether a value is the path of a file whose lines the app may show.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for a path below the repository that is not an environment file.
    """
    if not _is_text(value, _LONGEST_PATH) or "\0" in value:
        return False
    parts = value.split("/")
    return not {"", ".", ".."}.intersection(parts) and not any(part.lower().startswith(".env") for part in parts)


def _is_pull(value: Any) -> bool:
    """Tell whether a value is the address of a pull request.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for ``{"project", "host", "repository", "number"}``.
    """
    if not isinstance(value, dict):
        return False
    number = value.get("number")
    return (
        all(_is_text(value.get(key)) for key in ("project", "host", "repository"))
        and isinstance(number, int)
        and not isinstance(number, bool)
        and number > 0
    )


def _is_review(value: Any) -> bool:
    """Tell whether a value is a review with its notes on lines.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when the body and each note fit.
    """
    if not isinstance(value, dict):
        return False
    body, comments = value.get("body"), value.get("comments")
    return (
        isinstance(body, str)
        and len(body) <= _LONGEST_TEXT
        and isinstance(comments, list)
        and len(comments) <= _MOST_COMMENTS
        and all(
            isinstance(comment, dict)
            and _is_text(comment.get("path"), _LONGEST_PATH)
            and _is_text(comment.get("body"), _LONGEST_TEXT)
            for comment in comments
        )
    )


def _is_edit(value: Any) -> bool:
    """Tell whether a value is a new title, a new description or both.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when at least one is there and each fits. The description can be empty.
    """
    if not isinstance(value, dict) or not value or not value.keys() <= {"title", "body"}:
        return False
    body = value.get("body", "")
    return (
        ("title" not in value or _is_text(value["title"], _LONGEST_TITLE))
        and isinstance(body, str)
        and len(body) <= _LONGEST_TEXT
    )


def _is_stack_action(value: Any) -> bool:
    """Tell whether a value is an action on a stack, with the stack as the page showed it.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when the action has a name and the stack has a number and layers.
    """
    stack = value.get("stack") if isinstance(value, dict) else None
    if not isinstance(stack, dict) or not _is_text(value.get("action")):
        return False
    layers = stack.get("layers")
    return (
        type(stack.get("number")) is int
        and isinstance(layers, list)
        and len(layers) <= _MOST_LAYERS
        and all(isinstance(layer, dict) and type(layer.get("number")) is int for layer in layers)
    )


def _fits(method: str, args: list[Any]) -> bool:
    """Tell whether the arguments fit a method. The engine checks the names of actions and verdicts.

    Args:
        method: The method.
        args: The arguments from the request.

    Returns:
        ``True`` when they fit.
    """
    match method, args:
        case "list" | "settings", []:
            return True
        case "changeSettings", [dict()]:
            return True
        case "locate" | "glance" | "summary", [url, *chat] if len(chat) <= 1:
            return _is_text(url, _LONGEST_PATH) and all(item is None or _is_text(item) for item in chat)
        case "get", [pull] | [pull, None | bool()]:
            return _is_pull(pull)
        case "write" | "checks", [pull]:
            return _is_pull(pull)
        case "merge" | "run", [pull, dict()]:
            return _is_pull(pull)
        case "comment", [pull, body]:
            return _is_pull(pull) and _is_text(body, _LONGEST_TEXT)
        case "reply", [pull, thread, body]:
            return _is_pull(pull) and _is_text(thread) and _is_text(body, _LONGEST_TEXT)
        case "setResolved", [pull, thread, bool()]:
            return _is_pull(pull) and _is_text(thread)
        case "setViewed", [pull, path, bool()]:
            return _is_pull(pull) and _is_text(path, _LONGEST_PATH)
        case "submitReview", [pull, review]:
            return _is_pull(pull) and _is_review(review)
        case "react", [pull, {"content": content, "on": bool(), **rest}]:
            return _is_pull(pull) and _is_text(content) and ("comment" not in rest or _is_text(rest["comment"]))
        case "edit", [pull, change]:
            return _is_pull(pull) and _is_edit(change)
        case "editComment", [pull, {"id": comment, "as": kind}, body]:
            return _is_pull(pull) and _is_text(comment) and _is_text(kind) and _is_text(body, _LONGEST_TEXT)
        case "labels" | "stack" | "reviewers", [pull]:
            return _is_pull(pull)
        case "reviewers", [pull, str(query)]:
            return _is_pull(pull) and len(query) <= _LONGEST_SEARCH
        case "setLabel", [pull, name, bool()]:
            return _is_pull(pull) and _is_text(name)
        case "requestReviewer", [pull, {"id": reviewer, "kind": "user" | "team"}, bool()]:
            return _is_pull(pull) and _is_text(reviewer)
        case "runStack", [pull, action]:
            return _is_pull(pull) and _is_stack_action(action)
        case "filterOptions", [{"kind": "labels" | "authors", **rest}]:
            query = rest.get("query", "")
            return isinstance(query, str) and len(query) <= _LONGEST_SEARCH
        case "breakdown" | "chats", [pull]:
            return _is_pull(pull)
        case "omittedPatch", [pull, path]:
            return _is_pull(pull) and is_open_path(path)
        case "commitPatch", [pull, str(sha)]:
            return _is_pull(pull) and bool(_COMMIT_ID.fullmatch(sha))
        case "fileContents", [pull, {"change": "edited" | "added" | "removed" | "renamed", "oldPath": old, "path": path}]:
            return _is_pull(pull) and is_open_path(old) and is_open_path(path)
        case "artifacts", [pull, {"page": int(page)}]:
            return _is_pull(pull) and 0 < page <= 10_000
    return False


def check_pull_review(group: str, method: str, args: list[Any]) -> None:
    """Refuse wrong arguments of the pull request page and its guides. Other methods pass.

    Args:
        group: The method's group.
        method: The method.
        args: The arguments from the request.

    Raises:
        T3EngineError: ``invalid`` when they do not fit.
    """
    if group in _GROUPS and not _fits(method, args):
        raise T3EngineError("invalid", "The arguments do not fit this method.")
