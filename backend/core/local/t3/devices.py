"""Check of the device that the page names in a call to the chat engine."""

import re
from typing import Any

from .client import T3EngineError

_METHODS = {"start", "stop", "picture", "openScreen"}
# T3 passes the id to ``adb`` and ``xcrun``, so it must not look like an option of them.
_DEVICE_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:@()\[\] -]{0,255}")


def check_device(group: str, method: str, args: list[Any]) -> None:
    """Refuse a call for a device that is not one id of one platform. Other calls pass.

    Args:
        group: The method's group.
        method: The method.
        args: The arguments from the request.

    Raises:
        T3EngineError: ``invalid`` when the device does not fit.
    """
    if group != "devices" or method not in _METHODS:
        return
    match args:
        case [{"platform": "ios" | "android", "deviceId": str(device_id)}] if _DEVICE_ID.fullmatch(device_id):
            return
    raise T3EngineError("invalid", "The device is not valid.")
