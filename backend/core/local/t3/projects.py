"""Check of the calls that clone a repository, or change what the chat engine keeps for a project."""

import re
from typing import Any

from .client import T3EngineError

_LONGEST_ID = 200
_LONGEST_PATH = 4096
_LONGEST_ADDRESS = 2048
_LONGEST_COMMAND = 4000
_LONGEST_NAME = 80
_ACTION_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,23}")


def _is_text(value: Any, longest: int) -> bool:
    """Tell whether the value is a text that is not empty.

    Args:
        value: The value from the request.
        longest: The most characters it may have.

    Returns:
        ``True`` when it fits.
    """
    return isinstance(value, str) and bool(value.strip()) and len(value) <= longest and "\0" not in value


def _is_source(source: dict[str, Any]) -> bool:
    """Tell whether the value is the engine's ``CloneSource``. The route checks its folder.

    Args:
        source: The object from the request.

    Returns:
        ``True`` when it fits.
    """
    return (
        {"folder", "url"} <= source.keys() <= {"folder", "url", "service", "repository", "name"}
        and _is_text(source["folder"], _LONGEST_PATH)
        and all(_is_text(source[name], _LONGEST_ADDRESS) for name in source.keys() - {"folder"})
    )


def _is_action(action: Any) -> bool:
    """Tell whether the value is a command that the engine runs for a chat, or none.

    Args:
        action: The value from the request.

    Returns:
        ``True`` when it fits.
    """
    return action is None or (
        isinstance(action, dict)
        and action.keys() == {"id", "name", "command"}
        and isinstance(action["id"], str)
        and _ACTION_ID.fullmatch(action["id"]) is not None
        and _is_text(action["name"], _LONGEST_NAME)
        and _is_text(action["command"], _LONGEST_COMMAND)
    )


def is_model(model: Any) -> bool:
    """Tell whether the value is the engine's ``ModelChoice``, or none.

    Args:
        model: The value from the request.

    Returns:
        ``True`` when it fits.
    """
    return model is None or (
        isinstance(model, dict)
        and {"account", "model"} <= model.keys() <= {"account", "model", "options"}
        and _is_text(model["account"], _LONGEST_ID)
        and _is_text(model["model"], _LONGEST_ID)
        and isinstance(model.get("options", {}), dict)
        and all(isinstance(option, str | bool) for option in model.get("options", {}).values())
    )


def _fits(method: str, args: list[Any]) -> bool:
    """Tell whether the arguments fit the method.

    Args:
        method: The method.
        args: The arguments from the request.

    Returns:
        ``True`` when it fits.
    """
    match method, args:
        case "cloneSettings", []:
            return True
        case "lookupRepository", [{"service": service, "repository": repository, **rest}]:
            return not rest and _is_text(service, _LONGEST_ID) and _is_text(repository, _LONGEST_ADDRESS)
        case "changeCloneSettings", [dict(change)]:
            return (
                bool(change)
                and change.keys() <= {"folder", "byOwner"}
                and isinstance(change.get("folder", ""), str)
                and isinstance(change.get("byOwner", False), bool)
            )
        case "cloneFolder" | "clone", [dict(source)]:
            return _is_source(source)
        case "cancelClone" | "retryClone" | "removeClone" | "addableToWorktree", [target]:
            return _is_text(target, _LONGEST_ID)
        case "repositories" | "suggestedRepositories" | "settleActions" | "setupActions" | "defaultModel", [str()]:
            return True
        case "addRepository" | "removeRepository", [str(), path]:
            return _is_text(path, _LONGEST_PATH)
        case "addToWorktree", [chat_id, path]:
            return _is_text(chat_id, _LONGEST_ID) and _is_text(path, _LONGEST_PATH)
        case "setSettleAction", [{"action": action, **rest}]:
            return rest.keys() <= {"folder"} and isinstance(rest.get("folder", ""), str) and _is_action(action)
        case "setSetupAction", [{"action": action, **rest}]:
            if isinstance(action, dict):
                action = dict(action)
                if not isinstance(action.pop("waits", None), bool):
                    return False
            return rest.keys() <= {"folder"} and isinstance(rest.get("folder", ""), str) and _is_action(action)
        case "setDefaultModel", [{"folder": str(), "model": model, **rest}]:
            return not rest and is_model(model)
    return False


def check_project(group: str, method: str, args: list[Any]) -> None:
    """Refuse a project call whose arguments do not fit. Other groups pass.

    Args:
        group: The method's group.
        method: The method.
        args: The arguments from the request.

    Raises:
        T3EngineError: ``invalid`` when the arguments do not fit. An address can carry a key, so the message has no value.
    """
    if group == "projects" and not _fits(method, args):
        raise T3EngineError("invalid", "The call for the project is not valid.")
