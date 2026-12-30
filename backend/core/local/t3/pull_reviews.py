"""Checks of the arguments that the page sends to the pull request page and its review guides."""

from typing import Any

from .client import T3EngineError

_GROUPS = {"pullReviews", "reviewGuides"}
_LONGEST_NAME = 500
_LONGEST_PATH = 4096
# GitHub's own limit for one comment.
_LONGEST_TEXT = 65_536
_MOST_COMMENTS = 500


def _is_text(value: Any, longest: int = _LONGEST_NAME) -> bool:
    """Tell whether a value is a text with content.

    Args:
        value: The value from the request.
        longest: The most characters.

    Returns:
        ``True`` for a text that fits.
    """
    return isinstance(value, str) and bool(value.strip()) and len(value) <= longest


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
        case "locate", [url, *chat] if len(chat) <= 1:
            return _is_text(url, _LONGEST_PATH) and all(item is None or _is_text(item) for item in chat)
        case "get", [pull] | [pull, None | bool()]:
            return _is_pull(pull)
        case "write", [pull]:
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
