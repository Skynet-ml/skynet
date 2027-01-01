"""Checks of the arguments that the page sends about the services that keep repositories."""

import re
from typing import Any

from .client import T3EngineError
from .secret_sources import is_secret_reference

_KIND = re.compile(r"[a-z][a-z0-9-]{0,63}")
_NAME = re.compile(r"[^/\s]+(?:/[^/\s]+)+")
_METHODS = {"merge", "squash", "rebase", "fast-forward"}
_LONGEST = 500
_LONGEST_TOKEN = 16_384


def _is_text(value: Any) -> bool:
    """Tell whether a value is a short text with content.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for a text that fits.
    """
    return isinstance(value, str) and bool(value.strip()) and len(value) <= _LONGEST


def _is_kind(value: Any) -> bool:
    """Tell whether a value can be the name of a service.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for a name such as ``github``.
    """
    return isinstance(value, str) and _KIND.fullmatch(value) is not None


def _is_new_repository(value: Any) -> bool:
    """Tell whether a value describes a repository to create.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when the service, the name, the visibility and the host fit.
    """
    if not isinstance(value, dict):
        return False
    name, host = value.get("name"), value.get("host")
    return (
        _is_kind(value.get("kind"))
        and _is_text(name)
        and _NAME.fullmatch(name.strip()) is not None
        and value.get("visibility") in ("private", "public")
        and (host is None or _is_text(host))
    )


def _fits(method: str, args: list[Any]) -> bool:
    """Tell whether the arguments fit a method. The route checks the path of a repository.

    Args:
        method: The method.
        args: The arguments from the request.

    Returns:
        ``True`` when they fit.
    """
    match method, args:
        case "discover" | "mergeMethod", []:
            return True
        case "mergeMethod", [project]:
            return _is_text(project)
        case "publishHost", [chat, kind] | [chat, kind, _]:
            return _is_text(chat) and _is_kind(kind)
        case "publish", [chat, repository]:
            return _is_text(chat) and _is_new_repository(repository)
        case "setMergeMethod", [{"method": choice, **rest}]:
            return (choice is None or (isinstance(choice, str) and choice in _METHODS)) and (
                "project" not in rest or _is_text(rest["project"])
            )
        case "setOffered", [{"kind": kind, "on": bool()}]:
            return _is_kind(kind)
        case "setAccount", [{"kind": kind, "host": host, "account": account, **rest}]:
            match rest.get("rule"):
                case None:
                    fits = True
                case {"kind": "owner" | "repository", "name": name}:
                    fits = _is_text(name)
                case _:
                    fits = False
            return fits and _is_kind(kind) and _is_text(host) and (account is None or _is_text(account))
        case "setHostOn", [{"kind": kind, "host": host, "on": bool()}]:
            return _is_kind(kind) and _is_text(host)
        case "saveLogin", [{"kind": kind, "field": field, "value": value, **rest}]:
            typed = isinstance(value, str) and bool(value.strip()) and len(value) <= _LONGEST_TOKEN
            return not rest and _is_kind(kind) and _is_text(field) and (value is None or typed or is_secret_reference(value))
        case "startAppSignIn" | "appSignInState" | "cancelAppSignIn" | "appSignOut", [{"kind": kind, "host": host, **rest}]:
            return not rest and _is_kind(kind) and _is_text(host)
        case "appAccess", [{"kind": kind, "host": host, "repository": repository}]:
            return _is_kind(kind) and _is_text(host) and _is_text(repository)
        case "starred" | "star", []:
            return True
    return False


def check_source_control(group: str, method: str, args: list[Any]) -> None:
    """Refuse wrong arguments of the source control methods. Other groups pass.

    Args:
        group: The method's group.
        method: The method.
        args: The arguments from the request.

    Raises:
        T3EngineError: ``invalid`` when they do not fit.
    """
    if group == "sourceControl" and not _fits(method, args):
        raise T3EngineError("invalid", "The arguments do not fit this method.")
