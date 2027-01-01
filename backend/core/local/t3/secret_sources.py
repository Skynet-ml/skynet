"""Checks of the arguments that the page sends about the password managers that hold the user's secrets."""

import re
from typing import Any

from .client import T3EngineError

_SOURCE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_REFERENCE = re.compile(r"op://[^\r\n]{1,1019}")
_LONGEST_NAME = 256


def is_secret_reference(value: Any) -> bool:
    """Tell whether a value names a secret in a password manager.

    Args:
        value: The value from the request.

    Returns:
        ``True`` for a source and an address such as ``op://vault/item/field``.
    """
    return (
        isinstance(value, dict)
        and value.keys() == {"provider", "reference"}
        and isinstance(value["provider"], str)
        and _SOURCE_ID.fullmatch(value["provider"]) is not None
        and isinstance(value["reference"], str)
        and _REFERENCE.fullmatch(value["reference"].strip()) is not None
    )


def _wrong_field(method: str, args: list[Any]) -> str | None:
    """Name the first field that does not fit. The engine checks the rest of a name and of an account.

    Args:
        method: The method.
        args: The arguments from the request.

    Returns:
        The name of the field, or None when the arguments fit.
    """
    match method, args:
        case "list", []:
            return None
        case "remove", [str(source)] if _SOURCE_ID.fullmatch(source):
            return None
        case "check", [value]:
            return None if is_secret_reference(value) else "reference"
        case "save", [{"name": name, "account": account, **rest}] if rest.keys() <= {"id"}:
            source = rest.get("id")
            if source is not None and (not isinstance(source, str) or not _SOURCE_ID.fullmatch(source)):
                return "id"
            if not isinstance(name, str) or not name.strip() or len(name) > _LONGEST_NAME:
                return "name"
            fits = isinstance(account, str) and bool(account.strip()) and len(account) <= _LONGEST_NAME
            return None if fits else "account"
    return "id"


def check_secret_source(group: str, method: str, args: list[Any]) -> None:
    """Refuse wrong arguments of the methods for password managers. Other groups pass.

    Args:
        group: The method's group.
        method: The method.
        args: The arguments from the request.

    Raises:
        T3EngineError: ``invalid`` with the wrong field. The message never repeats a value, because a user can paste the
            secret itself in place of its address.
    """
    if group == "secretSources" and (wrong := _wrong_field(method, args)):
        raise T3EngineError("invalid", "The secret source is not valid.", reason=wrong)
