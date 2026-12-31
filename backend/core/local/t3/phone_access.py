"""Check of the values that change who can reach the chat engine from another device."""

from typing import Any
from urllib.parse import urlsplit

from .client import T3EngineError

_LONGEST_TEXT = 256


def is_text(value: Any) -> bool:
    """Tell whether the value is a short text that is not empty.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when it fits.
    """
    return isinstance(value, str) and len(value.strip()) > 0 and len(value) <= _LONGEST_TEXT


def is_address(value: Any) -> bool:
    """Tell whether the value is a web address with a host.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when it fits.
    """
    if not is_text(value):
        return False
    try:
        parts = urlsplit(value)
    except ValueError:
        return False
    return parts.scheme in {"http", "https"} and bool(parts.hostname)


def _fits(method: str, args: list[Any]) -> bool:
    """Tell whether the arguments fit the method of the ``phoneAccess`` group.

    Args:
        method: The method.
        args: The arguments from the request.

    Returns:
        ``True`` when it fits.
    """
    match method, args:
        case "setNetworkAccess", [bool()]:
            return True
        case "setTailscale", [{"enabled": bool(), **rest}]:
            port = rest.pop("port", 443)
            return not rest and type(port) is int and 1 <= port <= 65535
        case "createLink", [{"address": address, **rest}]:
            label = rest.pop("label", "phone")
            return not rest and is_address(address) and is_text(label)
        case "cancelLink" | "revokeDevice", [target]:
            return is_text(target)
        case "revokeAllDevices", []:
            return True
    return False


def check_phone_access(group: str, method: str, args: list[Any]) -> None:
    """Refuse a ``phoneAccess`` call whose arguments do not fit. Other calls pass.

    Args:
        group: The method's group.
        method: The method.
        args: The arguments from the request.

    Raises:
        T3EngineError: ``invalid`` when the arguments do not fit.
    """
    if group == "phoneAccess" and not _fits(method, args):
        raise T3EngineError("invalid", "The phone access call is not valid.")
