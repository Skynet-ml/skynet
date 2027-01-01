"""Check of the upkeep calls: worktree settings, clean-up, background activity, own prices and usage sources."""

import math
from typing import Any

from .client import T3EngineError

_LONGEST_PATH = 4096
_LONGEST_COMMAND = 4096
_LONGEST_MODEL = 200
_MOST_DAYS = 3650
# One day. A longer wait would stop the work, and the engine has a level for that.
_MOST_SECONDS = 86_400
_LONGEST_WINDOW_ID = 128
_LONGEST_SOURCE_ID = 200
_LONGEST_SOURCE_NAME = 64
_LONGEST_SOURCE_ADDRESS = 2048
_LONGEST_SOURCE_KEY = 4096
_HIGHEST_PRICE = 1_000_000
_KEEP_WHEN = {"any-local-files", "uncommitted-changes", "tracked-changes"}
_POLICIES = {"balanced", "performance", "battery-saver"}
_SUBMODULES = {"recursive", "top-level", "none", None}
_SWITCHES = {"worktreeOnMerge", "worktreeOnDelete", "worktreeUnchanged", "oldToolCalls"}
# The fewest days of each clean-up rule. A chat that is done can lose its worktree at once.
_DAYS = {"worktreeAfterDays": 1, "worktreeSettledAfterDays": 0, "browserFilesAfterDays": 1, "logsAfterDays": 1}
# The shortest wait of each kind of background work. No Git refresh at all is a choice, so it can be 0.
_PAUSES = {"pauseWhenLocked", "pauseOnLowPower", "pauseOnClientLowPower", "pauseOnBattery"}
_SECONDS = {"gitFetchSeconds": 0, "accountCheckSeconds": 10, "powerCheckSeconds": 5, "idlePowerCheckSeconds": 5}


def _is_whole(value: Any, least: int, most: int) -> bool:
    """Tell whether the value is a whole number in the range. ``True`` is not a number here.

    Args:
        value: The value from the request.
        least: The smallest number.
        most: The largest number.

    Returns:
        ``True`` when it fits.
    """
    return type(value) is int and least <= value <= most


def _is_text(value: Any, longest: int) -> bool:
    """Tell whether the value is a text with a letter and of a normal length.

    Args:
        value: The value from the request.
        longest: The most characters it may have.

    Returns:
        ``True`` when it fits.
    """
    return isinstance(value, str) and bool(value.strip()) and len(value) <= longest


def _is_usage_source(value: dict[str, Any]) -> bool:
    """Tell whether the value is the engine's ``UsageSourceInput``. The engine checks the address itself."""
    name, key = value.get("name", ""), value.get("key", "")
    return (
        value.keys() <= {"id", "name", "kind", "url", "key"}
        and ("id" not in value or _is_text(value["id"], _LONGEST_SOURCE_ID))
        and isinstance(name, str)
        and len(name) <= _LONGEST_SOURCE_NAME
        and value.get("kind") in ("http", "cliproxy")
        and _is_text(value.get("url"), _LONGEST_SOURCE_ADDRESS)
        and isinstance(key, str)
        and len(key) <= _LONGEST_SOURCE_KEY
    )


def _is_folder(value: Any) -> bool:
    """Tell whether the value is a full folder path, or empty for the engine's own folder.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when it fits.
    """
    if value == "":
        return True
    return _is_text(value, _LONGEST_PATH) and value.startswith(("/", "~/")) and value.isprintable()


def _is_price(value: Any) -> bool:
    """Tell whether the value is a model price in USD per million tokens.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when it fits.
    """
    if not isinstance(value, dict) or value.keys() != {"input", "output", "cacheRead", "cacheWrite"}:
        return False
    return all(
        (rate is None and name.startswith("cache"))
        or (type(rate) in {int, float} and math.isfinite(rate) and 0 <= rate <= _HIGHEST_PRICE)
        for name, rate in value.items()
    )


def _is_worktree_change(change: dict[str, Any]) -> bool:
    """Tell whether the value is a part of the engine's ``WorktreeSettings``.

    Args:
        change: The object from the request.

    Returns:
        ``True`` when it fits.
    """
    return (
        change.keys() <= {"directory", "startFromRemote", "submodules"}
        and _is_folder(change.get("directory", ""))
        and isinstance(change.get("startFromRemote", False), bool)
        and change.get("submodules") in _SUBMODULES
    )


def _is_cleanup_change(change: dict[str, Any]) -> bool:
    """Tell whether the value is a part of the engine's ``CleanupRules``.

    Args:
        change: The object from the request.

    Returns:
        ``True`` when it fits.
    """
    return (
        change.keys() <= {"keepWhen", *_SWITCHES, *_DAYS}
        and change.get("keepWhen", "any-local-files") in _KEEP_WHEN
        and all(isinstance(change.get(name, False), bool) for name in _SWITCHES)
        and all(
            change.get(name) is None or _is_whole(change[name], least, _MOST_DAYS) for name, least in _DAYS.items()
        )
    )


def _is_activity(choice: dict[str, Any]) -> bool:
    """Tell whether the value is a level of background activity, or the user's own times.

    Args:
        choice: The object from the request.

    Returns:
        ``True`` when it fits.
    """
    if choice.get("level") != "custom":
        return choice.keys() == {"level"} and choice["level"] in _POLICIES
    return (
        choice.keys() == {"level", "policy", *_SECONDS, *_PAUSES}
        and choice["policy"] in _POLICIES
        and all(_is_whole(choice[name], least, _MOST_SECONDS) for name, least in _SECONDS.items())
        and all(isinstance(choice[name], bool) for name in _PAUSES)
    )


def _fits(group: str, method: str, args: list[Any]) -> bool:
    """Tell whether the arguments fit the method.

    Args:
        group: The method's group.
        method: The method.
        args: The arguments from the request.

    Returns:
        ``True`` when it fits.
    """
    match group, method, args:
        case (
            ("worktrees", "settings", [])
            | ("keepAwake", "activity" | "lastFreeze" | "load", [])
            | ("usage", "prices", [])
            | ("usageSources", "list" | "refresh", [])
            | ("storage", "cleanup" | "runCleanup" | "lastCleanup" | "database" | "shrinkDatabase", [])
        ):
            return True
        case "worktrees", "changeSettings", [dict(change)]:
            return _is_worktree_change(change)
        case "worktrees", "newChatMode" | "layoutCommands", [folder]:
            return _is_text(folder, _LONGEST_PATH)
        case "worktrees", "approveLayoutCommand", [{"folder": folder, "kind": kind, "command": command, **rest}]:
            return (
                not rest
                and _is_text(folder, _LONGEST_PATH)
                and kind in ("create", "remove")
                and (command is None or _is_text(command, _LONGEST_COMMAND))
            )
        case "keepAwake", "setActivity", [dict(choice)]:
            return _is_activity(choice)
        case "keepAwake", "seen", [{"window": window, "visible": bool(), "focused": bool(), "active": bool(), **rest}]:
            low_power = rest.pop("lowPower", False)
            return not rest and isinstance(low_power, bool) and _is_text(window, _LONGEST_WINDOW_ID)
        case "usage", "setPrice", [{"model": model, "price": price, **rest}]:
            return not rest and _is_text(model, _LONGEST_MODEL) and (price is None or _is_price(price))
        case "usage", "setName", [{"model": model, "countAs": name, **rest}]:
            return not rest and _is_text(model, _LONGEST_MODEL) and (name is None or _is_text(name, _LONGEST_MODEL))
        case "usageSources", "save", [dict(source)]:
            return _is_usage_source(source)
        case "usageSources", "setEnabled", [source, bool()]:
            return _is_text(source, _LONGEST_SOURCE_ID)
        case "usageSources", "remove", [source]:
            return _is_text(source, _LONGEST_SOURCE_ID)
        case "usageSources", "redeemReset", [source, account, credit]:
            return all(_is_text(value, _LONGEST_SOURCE_ID) for value in (source, account, credit))
        case "storage", "changeCleanup", [dict(change)]:
            return _is_cleanup_change(change)
    return False


_CHECKED = {
    ("worktrees", "settings"),
    ("worktrees", "changeSettings"),
    ("worktrees", "newChatMode"),
    ("worktrees", "layoutCommands"),
    ("worktrees", "approveLayoutCommand"),
    ("usage", "prices"),
    ("usage", "setPrice"),
    ("usage", "setName"),
}


def check_upkeep(group: str, method: str, args: list[Any]) -> None:
    """Refuse an upkeep call whose arguments do not fit. Other calls pass.

    Args:
        group: The method's group.
        method: The method.
        args: The arguments from the request.

    Raises:
        T3EngineError: ``invalid`` when the arguments do not fit.
    """
    if group not in {"keepAwake", "storage", "usageSources"} and (group, method) not in _CHECKED:
        return
    try:
        fits = _fits(group, method, args)
    except TypeError:
        # A list or an object in the place of a name is not hashable.
        fits = False
    if not fits:
        raise T3EngineError("invalid", "The arguments do not fit this method.")
