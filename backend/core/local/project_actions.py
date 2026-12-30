"""The project actions of the Mac app: commands with a name that the user runs in the Terminal tab.

An action comes from two places. The user saves one in the app, for one project folder. A
repository can also list some in its ``t3.json`` file, in T3 Code's format (MIT,
``packages/contracts/src/t3ProjectFile.ts``). The flags in that file that run a command without
a click are ignored.

Anyone who can change the repository can change its file. So a command from the file has no
line to type until the user trusts its exact text for this project. A changed text is a new one.

This module runs nothing. The saved actions and the trust are in ``project-actions.json`` in the
app's local state folder.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import threading
import uuid
from pathlib import Path
from typing import Any

from ..safe_paths import open_below, replace_file
from .app_terminal import check_line

ACTIONS_FILE = "project-actions.json"
PROJECT_FILE = "t3.json"
MAX_ACTIONS = 50
ICONS = frozenset({"play", "test", "lint", "configure", "build", "debug"})
_MAX_NAME = 80
_MAX_COMMAND = 4096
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
        ``{project: {saved: [...], trusted: [...]}}``; empty when there is no readable file.
    """
    try:
        data = json.loads((Path(state_dir) / ACTIONS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _entry(data: dict[str, Any], project: str) -> dict[str, list[Any]]:
    """Return one project's part of the file, and make it when it is missing.

    Args:
        data: The whole file.
        project: The project folder.

    Returns:
        The part, inside ``data``.
    """
    entry = data.setdefault(str(Path(project).resolve()), {})
    entry.setdefault("saved", [])
    entry.setdefault("trusted", [])
    return entry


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


def _digest(command: str) -> str:
    """Name a command by its exact text.

    Args:
        command: The command.

    Returns:
        The text's SHA-256 in hex.
    """
    return hashlib.sha256(command.encode("utf-8", "surrogatepass")).hexdigest()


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


def _repo_actions(folder: str) -> list[dict[str, str]]:
    """Read the actions that the repository lists.

    Args:
        folder: The folder where the chat works.

    Returns:
        ``{name, command, icon}`` for each valid entry; empty when there is no readable file.
    """
    try:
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
            found.append({"name": name, "command": command, "icon": icon if known else "play"})
    return found


def list_actions(project: str, folder: str, state_dir: str) -> list[dict[str, Any]]:
    """List a project's actions: the saved ones first, then the repository's.

    Args:
        project: The project folder, which holds the saved actions and the trust.
        folder: The folder where the chat works: the project folder or a worktree of it.
        state_dir: The app's local state folder.

    Returns:
        ``{id, source, name, command, icon, trusted, runnable, line}`` for each action. ``id`` is
        ``None`` for the repository's. ``line`` is what the terminal types; it is ``None`` until the
        command is trusted, and when it is not ``runnable``.
    """
    entry = _entry(_load(state_dir), project)
    saved = entry["saved"]
    # As T3 Code does: a saved action hides the repository's one with its name or command.
    names = {action["name"].casefold() for action in saved}
    commands = {action["command"] for action in saved}
    rows: list[dict[str, Any]] = [{**action, "icon": "play", "source": "saved", "trusted": True} for action in saved]
    rows += [
        {**action, "id": None, "source": "repo", "trusted": _digest(action["command"]) in entry["trusted"]}
        for action in _repo_actions(folder)
        if action["name"].casefold() not in names and action["command"] not in commands
    ]
    for row in rows:
        line = shell_line(folder, row["command"])
        row["runnable"] = line is not None
        row["line"] = line if row["trusted"] else None
    return rows


def save_action(project: str, state_dir: str, *, name: str, command: str, action_id: str | None = None) -> bool:
    """Add an action that the user wrote, or change one.

    Args:
        project: The project folder.
        state_dir: The app's local state folder.
        name: The action's name.
        command: The command.
        action_id: The action to change; ``None`` adds a new one.

    Returns:
        False when the action to change does not exist, or the project has the most actions already.
    """
    with _lock:
        data = _load(state_dir)
        saved = _entry(data, project)["saved"]
        if action_id is None:
            if len(saved) >= MAX_ACTIONS:
                return False
            saved.append({"id": uuid.uuid4().hex, "name": name, "command": command})
        else:
            action = next((action for action in saved if action["id"] == action_id), None)
            if action is None:
                return False
            action.update(name=name, command=command)
        _store(data, state_dir)
    return True


def delete_action(project: str, state_dir: str, action_id: str) -> None:
    """Remove a saved action.

    Args:
        project: The project folder.
        state_dir: The app's local state folder.
        action_id: The action.
    """
    with _lock:
        data = _load(state_dir)
        entry = _entry(data, project)
        entry["saved"] = [action for action in entry["saved"] if action["id"] != action_id]
        _store(data, state_dir)


def trust_command(project: str, state_dir: str, command: str) -> None:
    """Remember that the user read a repository command and trusts this exact text in this project.

    Args:
        project: The project folder.
        state_dir: The app's local state folder.
        command: The full text that the user saw.
    """
    with _lock:
        data = _load(state_dir)
        trusted = _entry(data, project)["trusted"]
        if _digest(command) not in trusted:
            trusted.append(_digest(command))
            _store(data, state_dir)
