"""The project actions of the Mac app: commands with a name that the user runs in the Terminal tab.

An action comes from two places. The user saves one in the app, for one project folder or for all. The
list of a project replaces the list for all projects, as in T3 Code
(``packages/shared/src/projectScripts.ts``, ``resolveProjectScripts``). The first change in a project
starts its list from a copy of the list for all projects. A
repository can also list some in its ``t3.json`` file, in T3 Code's format (MIT,
``packages/contracts/src/t3ProjectFile.ts``). The flags in that file that run a command without
a click are ignored.

Anyone who can change the repository can change its file. So a command from the file has no
line to type until the user trusts its exact text for this project. A changed text is a new one.
When the command also opens a web address, the trust covers that address too.

This module runs nothing. The saved actions and the trust are in ``project-actions.json`` in the
app's local state folder.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shlex
import threading
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..safe_paths import open_below, replace_file
from . import wsl_engine, wsl_files
from .app_terminal import check_line

ACTIONS_FILE = "project-actions.json"
PROJECT_FILE = "t3.json"
MAX_ACTIONS = 50
# The part of the file for all projects. A project is an absolute path, so it is never this.
_EVERYWHERE = "*"
ICONS = frozenset({"play", "test", "lint", "configure", "build", "debug"})
_MAX_NAME = 80
_MAX_COMMAND = 4096
_MAX_URL = 2048
# Fifty commands of the longest length fit.
_MAX_FILE_BYTES = 512 * 1024
# After these, a part of the command would run even when ``cd`` fails.
_BREAKS_CHAIN = re.compile(r"[;#]|\|\||(?<!&)&(?!&)")
_lock = threading.Lock()


def _load(state_dir: str) -> dict[str, Any]:
    """Read the saved actions and the trust of every project.

    Args:
        state_dir: The app's local state folder.

    Returns:
        ``{project: {saved: [...], trusted: [...], own}}``; empty when there is no readable file.
    """
    try:
        data = json.loads((Path(state_dir) / ACTIONS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _entry(data: dict[str, Any], project: str) -> dict[str, Any]:
    """Return one project's part of the file, and make it when it is missing.

    Args:
        data: The whole file.
        project: The project folder, or ``_EVERYWHERE``.

    Returns:
        The part, inside ``data``.
    """
    entry = data.setdefault(project if project == _EVERYWHERE else wsl_engine.project_key(project), {})
    entry.setdefault("saved", [])
    entry.setdefault("trusted", [])
    return entry


def _has_own_list(entry: dict[str, Any]) -> bool:
    """Tell whether a project's list replaces the list for all projects.

    Args:
        entry: The project's part of the file.

    Returns:
        True after a change in the project, also when its list is empty now. A file from before the
        ``own`` mark counts only when its list has actions.
    """
    return bool(entry.get("own", entry["saved"]))


def has_own_list(project: str, state_dir: str) -> bool:
    """Tell whether a project's list replaces the list for all projects.

    Args:
        project: The project folder.
        state_dir: The app's local state folder.

    Returns:
        False while the project follows the list for all projects.
    """
    return _has_own_list(_entry(_load(state_dir), project))


def _store(data: dict[str, Any], state_dir: str) -> None:
    """Replace the file in one step.

    Args:
        data: The whole file.
        state_dir: The app's local state folder.
    """
    file = Path(state_dir) / ACTIONS_FILE
    tmp = file.with_name(f"{file.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    replace_file(tmp, file)


def _digest(command: str, opens: str | None = None) -> str:
    """Name a command by its exact text and the address that it opens.

    Args:
        command: The command.
        opens: The web address that opens after the command starts, if one does.

    Returns:
        The text's SHA-256 in hex, with the address's after it when there is one.
    """
    texts = [command] if opens is None else [command, opens]
    return " ".join(hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest() for text in texts)


def preview_address(text: Any) -> str | None:
    """Read the web address that an action opens after its command starts.

    Args:
        text: What the user or the repository wrote, for example ``localhost:3000``.

    Returns:
        The full ``http`` or ``https`` address, or ``None`` when the text is not one.
    """
    if not isinstance(text, str) or not (text := text.strip()) or len(text) > _MAX_URL:
        return None
    if not text.isprintable() or " " in text:
        return None
    try:
        parts = urlsplit(text if "://" in text else f"//{text}")
        host, _port = parts.hostname, parts.port
    except ValueError:
        return None
    if not host or parts.username is not None or parts.scheme not in {"", "http", "https"}:
        return None
    if parts.scheme:
        return text
    # A server on this computer has no certificate.
    local = host in {"127.0.0.1", "0.0.0.0", "::1"} or host == "localhost" or host.endswith(".localhost")
    return f"{'http' if local else 'https'}://{text}"


def shell_line(folder: str, command: str) -> str | None:
    """Build the line that runs a command in the project folder, because the shell can be anywhere.

    Args:
        folder: The folder where the chat works.
        command: The command.

    Returns:
        The line, or ``None`` when the terminal does not take it, for example a command with a
        line break or a folder with a name that is not ASCII.
    """
    if check_line(command):
        return None
    run = f"eval {shlex.quote(command)}" if _BREAKS_CHAIN.search(command) else command
    line = f"cd {shlex.quote(folder)} && {run}"
    return None if check_line(line) else line


def _repo_actions(folder: str) -> list[dict[str, Any]]:
    """Read the actions that the repository lists.

    Args:
        folder: The folder where the chat works.

    Returns:
        ``{name, command, icon, preview, open_preview, stop_on_settle}`` for each valid entry; empty when there is no readable file.
    """
    try:
        if wsl_engine.is_on():
            raw = wsl_files.read_file(f"{folder}/{PROJECT_FILE}", _MAX_FILE_BYTES)[1]
        else:
            with open_below(folder, PROJECT_FILE) as file:
                raw = file.read(_MAX_FILE_BYTES + 1)
        data = json.loads(raw) if len(raw) <= _MAX_FILE_BYTES else None
    except (OSError, ValueError, RecursionError):
        return []
    scripts = data.get("scripts") if isinstance(data, dict) else None
    found = []
    for script in scripts[:MAX_ACTIONS] if isinstance(scripts, list) else []:
        if not isinstance(script, dict):
            continue
        name, command, icon = script.get("name"), script.get("command"), script.get("icon")
        if not isinstance(name, str) or not isinstance(command, str):
            continue
        name, command = name.strip()[:_MAX_NAME], command.strip()
        if name and command and len(command) <= _MAX_COMMAND:
            known = isinstance(icon, str) and icon in ICONS
            preview = preview_address(script.get("previewUrl"))
            found.append(
                {
                    "name": name,
                    "command": command,
                    "icon": icon if known else "play",
                    "preview": preview,
                    "open_preview": preview is not None and script.get("autoOpenPreview") is True,
                    "stop_on_settle": script.get("stopOnSettle") is True,
                }
            )
    return found


def list_actions(project: str, folder: str, state_dir: str) -> list[dict[str, Any]]:
    """List a project's actions: its own list or the one for all projects, then the repository's.

    Args:
        project: The project folder, which holds the saved actions and the trust.
        folder: The folder where the chat works: the project folder or a worktree of it.
        state_dir: The app's local state folder.

    Returns:
        ``{id, source, name, command, icon, preview, open_preview, stop_on_settle, everywhere, trusted, runnable, line}``
        for each action. ``id`` is
        ``None`` for the repository's. ``line`` is what the terminal types; it is ``None`` until the
        command is trusted, and when it is not ``runnable``.
    """
    data = _load(state_dir)
    entry = _entry(data, project)
    everywhere = not _has_own_list(entry)
    saved = (_entry(data, _EVERYWHERE) if everywhere else entry)["saved"]
    # A saved action hides the repository's action with its name or command, as T3 Code does.
    names = {action["name"].casefold() for action in saved}
    commands = {action["command"] for action in saved}
    # An action from before these settings has none of them.
    plain = {"icon": "play", "preview": None, "open_preview": False, "stop_on_settle": False}
    rows: list[dict[str, Any]] = [
        {**plain, **action, "source": "saved", "everywhere": everywhere, "trusted": True} for action in saved
    ]
    rows += [
        {
            **action,
            "id": None,
            "source": "repo",
            "everywhere": False,
            "trusted": _digest(action["command"], action["preview"] if action["open_preview"] else None)
            in entry["trusted"],
        }
        for action in _repo_actions(folder)
        if action["name"].casefold() not in names and action["command"] not in commands
    ]
    for row in rows:
        line = shell_line(folder, row["command"])
        row["runnable"] = line is not None
        row["line"] = line if row["trusted"] else None
    return rows


def _start_own_list(data: dict[str, Any], project: str) -> dict[str, Any]:
    """Give a project its own list, a copy of the list for all projects, when it has none.

    Args:
        data: The whole file.
        project: The project folder.

    Returns:
        The project's part of the file, inside ``data``.
    """
    entry = _entry(data, project)
    if not _has_own_list(entry):
        entry["saved"] = copy.deepcopy(_entry(data, _EVERYWHERE)["saved"])
    entry["own"] = True
    return entry


def save_action(
    project: str,
    state_dir: str,
    *,
    name: str,
    command: str,
    action_id: str | None = None,
    preview: str | None = None,
    open_preview: bool = False,
    stop_on_settle: bool = False,
    everywhere: bool = False,
) -> bool:
    """Add an action that the user wrote, or change one.

    Args:
        project: The project folder.
        state_dir: The app's local state folder.
        name: The action's name.
        command: The command.
        action_id: The action to change; ``None`` adds a new one.
        preview: The web address that the command serves, from :func:`preview_address`.
        open_preview: Open that address when the command starts.
        stop_on_settle: Stop the command when the chat becomes done.
        everywhere: Save the action in the list for all projects. A project with its own list also
            gets the change there, so that the user sees what they saved.

    Returns:
        False when the action to change does not exist, or a list has the most actions already.
    """
    fields = {
        "name": name,
        "command": command,
        "preview": preview,
        "open_preview": preview is not None and open_preview,
        "stop_on_settle": stop_on_settle,
    }
    with _lock:
        data = _load(state_dir)
        targets = [_entry(data, _EVERYWHERE)["saved"]] if everywhere else []
        if not everywhere or _has_own_list(_entry(data, project)):
            targets.append(_start_own_list(data, project)["saved"])
        before: dict[str, Any] | None = {"id": uuid.uuid4().hex}
        if action_id is not None:
            # The last list is the one that the user sees.
            before = next((each for each in targets[-1] if each["id"] == action_id), None)
            if before is None:
                return False
        action = {**before, **fields}
        for target in targets:
            index = next((i for i, each in enumerate(target) if each["id"] == action["id"]), None)
            if index is not None:
                target[index] = action
            elif len(target) < MAX_ACTIONS:
                target.append(action)
            else:
                return False
        _store(data, state_dir)
    return True


def delete_action(project: str, state_dir: str, action_id: str, *, everywhere: bool = False) -> None:
    """Remove a saved action from the project's list.

    Args:
        project: The project folder.
        state_dir: The app's local state folder.
        action_id: The action.
        everywhere: Remove it from the list for all projects, and from the project's own list when
            there is one. Without this, the other projects keep the action.
    """
    with _lock:
        data = _load(state_dir)
        entries = [_entry(data, _EVERYWHERE)] if everywhere else []
        if not everywhere or _has_own_list(_entry(data, project)):
            entries.append(_start_own_list(data, project))
        for entry in entries:
            entry["saved"] = [action for action in entry["saved"] if action["id"] != action_id]
        _store(data, state_dir)


def reset_actions(project: str, state_dir: str) -> None:
    """Remove the project's own list, so that the project follows the list for all projects.

    Args:
        project: The project folder.
        state_dir: The app's local state folder.
    """
    with _lock:
        data = _load(state_dir)
        entry = _entry(data, project)
        entry["saved"] = []
        entry["own"] = False
        _store(data, state_dir)


def trust_command(project: str, state_dir: str, command: str, opens: str | None = None) -> None:
    """Remember that the user read a repository command and trusts this exact text in this project.

    Args:
        project: The project folder.
        state_dir: The app's local state folder.
        command: The full text that the user saw.
        opens: The web address that the user saw, when the command opens one.
    """
    with _lock:
        data = _load(state_dir)
        trusted = _entry(data, project)["trusted"]
        digest = _digest(command, opens)
        if digest not in trusted:
            trusted.append(digest)
            _store(data, state_dir)
