"""Check of the device, and of the source of devices, that the page names in a call to the chat engine."""

import re
from pathlib import PurePosixPath
from typing import Any

from .client import T3EngineError
from .secret_sources import is_secret_reference

_METHODS = {"start", "stop", "picture", "openScreen"}
_HOST_ID = r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}"
# T3 passes the id to ``adb`` and ``xcrun``, so it must not look like an option of them.
# A device of another host has the id of its host in front.
_DEVICE_ID = re.compile(rf"(?:{_HOST_ID}/)?[A-Za-z0-9_][A-Za-z0-9_.:@()\[\] -]{{0,255}}")
_SOURCE_ID = re.compile(_HOST_ID)
# T3 passes the address to ``ssh``, which reads a first ``-`` as an option.
_SSH_ADDRESS = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.@:%\[\]-]{0,254}")
_GATEWAY = re.compile(r"https?://[^\s/@]{1,255}/?")
_MAX_TOKEN = 4096


def check_device(group: str, method: str, args: list[Any]) -> None:
    """Refuse a call for a device that is not one id of one platform. Other calls pass.

    Args:
        group: The method's group.
        method: The method.
        args: The arguments from the request.

    Raises:
        T3EngineError: ``invalid`` when the device does not fit.
    """
    if group != "deviceTools" and (group != "devices" or method not in _METHODS):
        return
    match args:
        case [{"platform": "ios" | "android", "deviceId": str(device_id)}, *_] if _DEVICE_ID.fullmatch(device_id):
            return
    raise T3EngineError("invalid", "The device is not valid.")


def _wrong_field(source: Any) -> str | None:
    """Name the first field of a source that a tool on this computer must not get.

    Args:
        source: The source from the page.

    Returns:
        The name of the field, or None when the source fits.
    """
    if not isinstance(source, dict) or source.get("kind") not in ("ssh", "expo", "simlock"):
        return "kind"
    kind, address, key_file, token = (source.get(name) for name in ("kind", "address", "keyFile", "token"))
    if not isinstance(source.get("id"), str) or not _SOURCE_ID.fullmatch(source["id"]):
        return "id"
    if kind != "expo":
        rule = _SSH_ADDRESS if kind == "ssh" else _GATEWAY
        if not isinstance(address, str) or not rule.fullmatch(address):
            return "address"
    if key_file is not None and (
        not isinstance(key_file, str)
        or "\0" in key_file
        or not (PurePosixPath(key_file).is_absolute() or key_file.startswith("~/"))
    ):
        return "keyFile"
    if token is not None and not is_secret_reference(token) and (not isinstance(token, str) or len(token) > _MAX_TOKEN):
        return "token"
    return None


def check_device_host(group: str, method: str, args: list[Any]) -> None:
    """Refuse a source of devices with an address, a key file or a token that does not fit. Other calls pass.

    Args:
        group: The method's group.
        method: The method.
        args: The arguments from the request.

    Raises:
        T3EngineError: ``invalid`` with the name of the wrong field.
    """
    if group != "deviceHosts":
        return
    wrong = None
    if method == "save":
        wrong = _wrong_field(args[0]) if len(args) == 1 else "kind"
    elif method == "check":
        # A token that is checked belongs to no saved source yet.
        source = args[0] if len(args) == 1 and isinstance(args[0], dict) else {}
        wrong = "kind" if source.get("kind") == "ssh" else _wrong_field({**source, "id": "new"})
    elif method == "testComputer":
        source = args[0] if len(args) == 1 and isinstance(args[0], dict) else {}
        wrong = _wrong_field(source) if source.get("kind") == "ssh" else "kind"
    elif method in ("remove", "retry"):
        wrong = None if len(args) == 1 and isinstance(args[0], str) and _SOURCE_ID.fullmatch(args[0]) else "id"
    elif method == "updateTool":
        wrong = None if args in (["hub"], ["agent"]) else "tool"
    if wrong:
        raise T3EngineError("invalid", "The device source is not valid.", reason=wrong)
