"""Check of the calls that link another computer, use T3 Connect, let an app or a guest in, or use a chat of another computer."""

import asyncio
import re
from pathlib import PureWindowsPath
from typing import Any

from .client import T3Client, T3EngineError
from .phone_access import is_address, is_text
from .projects import is_model
from .turn_context import plain_text

_ACCESS = frozenset({"read-only", "approval-required", "auto-accept-edits", "auto", "full-access"})
_LONGEST_COMPUTER_NAME = 64
_COMPUTER_KINDS = frozenset({"desktop", "laptop", "mac-mini", "mac-studio", "server", "cloud", "linux"})
_CHECKED = frozenset({"computerLinks", "connect", "guestLinks", "movedChat", "outsideApps", "projectCopies", "sshComputers"})
_LONGEST_CODE = 4096
_LONGEST_NAME = 2048
# T3's own limits for one message.
_LONGEST_MESSAGE = 120_000
_MOST_FILES = 100
_LARGEST_FILE = 2 * 1024**3
_LONGEST_ID = 1_000
_LONGEST_PATH = 4_096
_MOST_COPIED_FILES = 200
_COPY_KEYS = {"folder", "environmentId", "protocol", "destination", "files"}
_HIGHEST_PORT = 65_535
_SSH_NAME = re.compile(r"[^\s-]\S*")
_WSL_NAME = re.compile(r"(?!\.{1,2}$)[\w.](?:[\w .-]*[\w.-])?", re.ASCII)
_LONGEST_SSH_NAME = 511
_LONGEST_SSH_SECRET = 4_096
_MOST_ANSWERS = 100
_GUEST_LINK_SECONDS = 30
_MOST_COMPUTERS = 100
_DECISIONS = frozenset({"accept", "accept_for_session", "accept_always", "decline", "cancel"})


def _is_access(value: Any) -> bool:
    """Tell whether the value is a limit that the engine knows.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when it fits.
    """
    return isinstance(value, str) and value in _ACCESS


def _is_ssh_computer(value: dict[str, Any]) -> bool:
    """Tell whether the value names a computer for SSH, and the user agreed to the install on it.

    ``ssh`` must not read a name as an option, so none starts with a hyphen.
    """
    port = value.get("port", 1)
    return (
        value.keys() <= {"host", "username", "port", "agreed"}
        and value.get("agreed") is True
        and isinstance(value.get("host"), str)
        and all(
            isinstance(name, str) and len(name) <= _LONGEST_SSH_NAME and _SSH_NAME.fullmatch(name)
            for name in (value["host"].strip(), value.get("username", "a"))
        )
        and isinstance(port, int)
        and not isinstance(port, bool)
        and 1 <= port <= _HIGHEST_PORT
    )


def _is_wsl_system(value: dict[str, Any]) -> bool:
    """Tell whether the value names a Linux system in WSL, and the user agreed to the install in it.

    ``wsl.exe`` must not read a name as an option, so none starts with a hyphen.
    """
    distro = value.get("distro")
    return (
        value.keys() == {"distro", "agreed"}
        and value["agreed"] is True
        and isinstance(distro, str)
        and len(distro) <= _LONGEST_SSH_NAME
        and _WSL_NAME.fullmatch(distro) is not None
    )


def _is_message(value: Any) -> bool:
    """Tell whether the value is a text that another computer can get.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when it fits.
    """
    return isinstance(value, str) and bool(value.strip()) and len(value) <= _LONGEST_MESSAGE


def _is_id(value: Any) -> bool:
    """Tell whether the value is the id of a chat or a request. The id of a linked chat holds two ids.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when it fits.
    """
    return isinstance(value, str) and bool(value.strip()) and len(value) <= _LONGEST_ID


def _is_path(value: Any) -> bool:
    """Tell whether the value can be a path.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when it fits.
    """
    return isinstance(value, str) and bool(value.strip()) and len(value) <= _LONGEST_PATH and "\0" not in value


def _is_wsl_folder(value: dict[str, Any]) -> bool:
    """Tell whether the value names a folder for the engine of a Linux system in WSL.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when it fits.
    """
    return (
        {"folder"} <= value.keys() <= {"folder", "environmentId"}
        and _is_path(value["folder"])
        and ("environmentId" not in value or is_text(value["environmentId"]))
    )


def _is_project_copy(value: dict[str, Any]) -> bool:
    """Tell whether the value starts the copy of a project to a linked computer.

    No file outside the project can go, so a path must not be absolute or lead up.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when it fits.
    """
    files = value.get("files")
    return (
        value.keys() == _COPY_KEYS
        and _is_path(value["folder"])
        and is_text(value["environmentId"])
        and value["protocol"] in ("ssh", "https", "other")
        and _is_path(value["destination"])
        and not value["destination"].startswith("-")
        and isinstance(files, list)
        and len(files) <= _MOST_COPIED_FILES
        and all(
            _is_path(path) and not PureWindowsPath(path).anchor and ".." not in PureWindowsPath(path).parts
            for path in files
        )
    )


def _are_files(value: Any) -> bool:
    """Tell whether the value is a list of files for a message.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when it fits.
    """
    return (
        isinstance(value, list)
        and len(value) <= _MOST_FILES
        and all(
            isinstance(file, dict)
            and {"name", "mimeType", "data"} <= file.keys() <= {"name", "mimeType", "data", "source"}
            and all(isinstance(file[key], str) for key in ("name", "mimeType", "data"))
            and isinstance(file.get("source", {}), dict)
            for file in value
        )
    )


def _is_file(value: dict[str, Any]) -> bool:
    """Tell whether the value has the name, the type and the size of a file that T3 takes.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when it fits.
    """
    name, kind, size = value.get("name"), value.get("mimeType"), value.get("sizeBytes")
    return (
        isinstance(name, str)
        and 0 < len(name) <= 255
        and isinstance(kind, str)
        and 0 < len(kind) <= 100
        and type(size) is int
        and 0 < size <= _LARGEST_FILE
    )


def _is_piece(piece: dict[str, Any]) -> bool:
    """Tell whether the value is the engine's ``LinkedFilePiece``, with base64 ``data``.

    Args:
        piece: The object from the request.

    Returns:
        ``True`` when it fits.
    """
    return (
        piece.keys() == {"uploadId", "name", "mimeType", "sizeBytes", "offset", "data"}
        and is_text(piece["uploadId"])
        and _is_file(piece)
        and type(piece["offset"]) is int
        and 0 <= piece["offset"] < piece["sizeBytes"]
        and isinstance(piece["data"], str)
        and bool(piece["data"])
    )


def _are_uploads(value: Any) -> bool:
    """Tell whether the value is a list of files that the other computer stored.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when it fits.
    """
    return isinstance(value, list) and all(
        isinstance(file, dict)
        and file.keys() == {"type", "id", "name", "mimeType", "sizeBytes"}
        and file["type"] == "file"
        and _is_id(file["id"])
        and _is_file(file)
        for file in value
    )


def _is_linked_message(message: dict[str, Any]) -> bool:
    """Tell whether the value is a message for a chat on another computer. Files can come without a text.

    Args:
        message: The object from the request.

    Returns:
        ``True`` when it fits.
    """
    if not {"messageId", "text"} <= message.keys() <= {"messageId", "text", "attachments", "uploads"}:
        return False
    files, uploads = message.get("attachments", []), message.get("uploads", [])
    text = message["text"]
    return (
        is_text(message["messageId"])
        and _are_files(files)
        and _are_uploads(uploads)
        and len(files) + len(uploads) <= _MOST_FILES
        and (_is_message(text) or (bool(files or uploads) and isinstance(text, str) and not text.strip()))
    )


def _is_decision(answer: dict[str, Any]) -> bool:
    """Tell whether the value is an answer to a permission request.

    Args:
        answer: The object from the request.

    Returns:
        ``True`` when it fits.
    """
    return (
        {"requestId", "decision"} <= answer.keys() <= {"requestId", "decision", "feedback"}
        and _is_id(answer["requestId"])
        and isinstance(answer["decision"], str)
        and answer["decision"] in _DECISIONS
        and isinstance(answer.get("feedback", ""), str)
        and len(answer.get("feedback", "")) <= _LONGEST_MESSAGE
    )


def _is_question_answer(answer: dict[str, Any]) -> bool:
    """Tell whether the value holds the answers to the questions of an agent.

    Args:
        answer: The object from the request.

    Returns:
        ``True`` when it fits.
    """
    if not {"requestId", "answers"} <= answer.keys() <= {"requestId", "answers", "attachments", "uploads"}:
        return False
    answers, files, uploads = answer["answers"], answer.get("attachments", {}), answer.get("uploads", {})
    if not all(isinstance(value, dict) and len(value) <= _MOST_ANSWERS for value in (answers, files, uploads)):
        return False
    texts = [text for value in answers.values() for text in (value if isinstance(value, list) else [value])]
    return (
        _is_id(answer["requestId"])
        and all(isinstance(text, str) and len(text) <= _LONGEST_MESSAGE for text in texts)
        and all(_are_files(value) for value in files.values())
        and all(_are_uploads(value) for value in uploads.values())
        and sum(len(value) for value in (*files.values(), *uploads.values())) <= _MOST_FILES
    )


def _are_weights(value: Any) -> bool:
    """Tell whether the value says how much each computer is preferred.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when it fits.
    """
    return (
        isinstance(value, dict)
        and len(value) <= _MOST_COMPUTERS
        and all(is_text(key) and type(weight) in (int, float) and 0 <= weight <= 100 for key, weight in value.items())
    )


def _is_worktree(value: Any) -> bool:
    """Tell whether the value says how to make the new worktree of a chat on another computer.

    Args:
        value: The value from the request.

    Returns:
        ``True`` when it fits.
    """
    return (
        isinstance(value, dict)
        and value.keys() <= {"baseRef", "fromOrigin"}
        and is_text(value.get("baseRef", "main"))
        and len(value.get("baseRef", "")) <= _LONGEST_NAME
        and isinstance(value.get("fromOrigin", False), bool)
    )


def _is_start(start: dict[str, Any]) -> bool:
    """Tell whether the value is the engine's ``LinkedStartInput``.

    Args:
        start: The object from the request.

    Returns:
        ``True`` when it fits.
    """
    needed = {"chatId", "project", "model", "text", "permissionMode"}
    more = {"weights", "computer", "options", "interactionMode", "attachments", "worktree"}
    if not needed <= start.keys() <= needed | more:
        return False
    text, files, options = start["text"], start.get("attachments", []), start.get("options", {})
    return (
        _are_files(files)
        and isinstance(options, dict)
        and all(isinstance(option, str | bool) for option in options.values())
        and start.get("interactionMode", "default") in ("default", "plan")
        and _is_worktree(start.get("worktree", {}))
        and is_text(start["chatId"])
        and _are_weights(start.get("weights", {}))
        and is_text(start.get("computer", "here"))
        and all(isinstance(start[name], str) and 0 < len(start[name]) <= _LONGEST_NAME for name in ("project", "model"))
        and (_is_message(text) or (bool(files) and isinstance(text, str) and not text.strip()))
        and start["permissionMode"] != "read-only"
        and _is_access(start["permissionMode"])
    )


def _is_connect_access(access: dict[str, Any]) -> bool:
    """Tell whether the value is the engine's ``ConnectAccess``."""
    return {"tunnel", "publish"} <= access.keys() <= {"tunnel", "publish", "holdWebhooks", "download"} and all(
        isinstance(choice, bool) for choice in access.values()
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
        case "computerLinks", "list" | "here" | "looks" | "loads" | "ports" | "startOptions", []:
            return True
        case "computerLinks", "changeHere", [{"name": str(name), **rest}]:
            return not rest and len(name) <= _LONGEST_COMPUTER_NAME
        case "computerLinks", "changeHere", [{"kind": str(kind), **rest}]:
            return not rest and kind in _COMPUTER_KINDS
        case "computerLinks", "changeHere", [{"previewTunnel": bool(), **rest}]:
            return not rest
        case "computerLinks", "invite", [{"address": address, "access": access, **rest}]:
            return not rest and is_address(address) and _is_access(access)
        case "computerLinks", "inviteTo", [computer, access]:
            return is_text(computer) and _is_access(access)
        case "computerLinks", "connect", [str(code)]:
            return bool(code.strip()) and len(code) <= _LONGEST_CODE
        case "computerLinks", "openPort" | "closePort", [computer, int(port)]:
            return is_text(computer) and not isinstance(port, bool) and 1 <= port <= _HIGHEST_PORT
        case "computerLinks", "start", [dict(start)]:
            return _is_start(start)
        case "movedChat", "send", [chat_id, dict(message)]:
            return _is_id(chat_id) and _is_linked_message(message)
        case "movedChat", "addFile", [chat_id, dict(piece)]:
            return _is_id(chat_id) and _is_piece(piece)
        case "movedChat", "answerApproval", [chat_id, dict(answer)]:
            return _is_id(chat_id) and _is_decision(answer)
        case "movedChat", "answerQuestion", [chat_id, dict(answer)]:
            return _is_id(chat_id) and _is_question_answer(answer)
        case "movedChat", "dismissQuestion", [chat_id, request_id]:
            return _is_id(chat_id) and _is_id(request_id)
        case "movedChat", "loadEarlier" | "stop" | "forceStop" | "choices" | "servers", [chat_id]:
            return _is_id(chat_id)
        case "movedChat", "setModel", [chat_id, dict(model)]:
            return _is_id(chat_id) and is_model(model)
        case "movedChat", "setPermissionMode", [chat_id, mode]:
            return _is_id(chat_id) and mode != "read-only" and _is_access(mode)
        case "movedChat", "setInteractionMode", [chat_id, "default" | "plan"]:
            return _is_id(chat_id)
        case "movedChat", "openPort" | "closePort", [chat_id, int(port)]:
            return _is_id(chat_id) and not isinstance(port, bool) and 1 <= port <= _HIGHEST_PORT
        case "projectCopies", "browse", [{"environmentId": computer, "path": str(path), **rest}]:
            # An empty path is the home folder of that computer.
            return not rest and is_text(computer) and (not path or _is_path(path))
        case "projectCopies", "prepare", [{"folder": folder, **rest}]:
            return not rest and _is_path(folder)
        case "projectCopies", "files", [{"folder": folder, **rest}]:
            return rest.keys() <= {"query"} and _is_path(folder) and isinstance(rest.get("query", ""), str)
        case "projectCopies", "start", [dict(copy)]:
            return _is_project_copy(copy)
        case "projectCopies", "cancel" | "retry" | "dismiss", [computer, clone]:
            return is_text(computer) and is_text(clone)
        case "sshComputers", "hosts" | "distros" | "cancelAdd", []:
            return True
        case "sshComputers", "add", [dict(computer)]:
            return _is_ssh_computer(computer)
        case "sshComputers", "addWsl", [dict(system)]:
            return _is_wsl_system(system)
        case "sshComputers", "answer", [prompt_id, str(secret)]:
            return is_text(prompt_id) and 0 < len(secret) <= _LONGEST_SSH_SECRET
        case "sshComputers", "openWslFolder", [dict(target)]:
            return _is_wsl_folder(target)
        case "sshComputers", "wslHome" | "dismissPrompt" | "reconnect" | "remove", [target]:
            return is_text(target)
        case "outsideApps" | "guestLinks", "setEnabled", [bool()]:
            return True
        case "connect", "signIn" | "cancelSignIn" | "signOut" | "check", []:
            return True
        case "connect", "setAccess", [dict(access)]:
            return _is_connect_access(access)
        case "connect", "setLiveActivities" | "setDeviceApproval", [bool()]:
            return True
        case "connect", "connectComputer", [computer, access]:
            return is_text(computer) and _is_access(access)
        case "connect", "approveDevice" | "revokeDevice" | "rejectJoin" | "sendEmailCode" | "confirmEmailCode", [target]:
            return is_text(target)
        case "connect", "allowJoin", [request_id, code]:
            return is_text(request_id) and is_text(code)
        case "guestLinks", "overview", []:
            return True
        case "guestLinks", "create", [chat_id]:
            return _is_id(chat_id)
        case "guestLinks", "close" | "send" | "dismiss", [chat_id, target]:
            return _is_id(chat_id) and _is_id(target)
        case "outsideApps", "allow", [request_id, access]:
            return is_text(request_id) and _is_access(access)
        case ("computerLinks", "disconnect" | "chats", [target]) | ("outsideApps", "deny", [target]):
            return is_text(target)
    return False


def check_sharing(group: str, method: str, args: list[Any]) -> None:
    """Refuse a call of these groups whose arguments do not fit. Other calls pass.

    The code of a link and an SSH password never get into the error.

    Args:
        group: The method's group.
        method: The method.
        args: The arguments from the request.

    Raises:
        T3EngineError: ``invalid`` when the arguments do not fit.
    """
    if group in _CHECKED and not _fits(group, method, args):
        raise T3EngineError("invalid", "The call is not valid.")


async def check_guest_message(client: T3Client, chat_id: str, message_id: str) -> None:
    """Refuse a guest's message that could look like Skynet's own notes to the agent.

    T3 builds the message from the name and the text that it stored, so nobody can clean them on the way. A
    guest cannot change a message after it was sent, so the send takes the same text that this check read.

    Args:
        client: The engine's client.
        chat_id: The chat.
        message_id: The waiting message.

    Raises:
        T3EngineError: The message does not wait, holds a tag of Skynet, or the engine did not answer.
    """
    try:
        async with asyncio.timeout(_GUEST_LINK_SECONDS), client.watch("guestLinks", chat_id) as states:
            state = (await anext(aiter(states)))["value"]
    except (TimeoutError, StopAsyncIteration) as error:
        raise T3EngineError("disconnected", "The engine did not show the message of the guest.") from error
    if not state["enabled"]:
        raise T3EngineError("refused", "Guest links are off.", reason="disabled")
    link: dict[str, Any] = state["link"] or {"waiting": []}
    message = next((each for each in link["waiting"] if each["id"] == message_id), None)
    if message is None:
        raise T3EngineError("not_found", "This message of the guest does not wait.")
    texts = [link.get("guestName") or "", message["text"], *(file["name"] for file in message["files"])]
    if any(plain_text(text) != text for text in texts):
        raise T3EngineError("refused", "The message of the guest holds a tag of Skynet.", reason="guest_text")
