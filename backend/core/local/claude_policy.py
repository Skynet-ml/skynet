"""Read the settings that an organization deploys for Claude Code.

They come from two places here: the copy of the server-managed settings in the account's folder, then the
files in the system folder. The rules are those of https://code.claude.com/docs/en/managed-settings.
A policy of the device management of macOS or of the Windows registry is not read.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from functools import reduce
from pathlib import Path
from typing import Any

from core.platform_compat import IS_WINDOWS

if IS_WINDOWS:
    MANAGED_FOLDER = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "ClaudeCode"
elif sys.platform == "darwin":
    MANAGED_FOLDER = Path("/Library/Application Support/ClaudeCode")
else:
    MANAGED_FOLDER = Path("/etc/claude-code")

_LOCK = "allowManagedMcpServersOnly"
# A source with only these keys delivers no policy.
_CONTROL_KEYS = {"managedSourcesBehavior", "wslInheritsWindowsSettings"}


def policy_files(folder: Path, config_dir: Path) -> list[Path]:
    """List the files of the organization's settings.

    Args:
        folder: The system folder of Claude Code.
        config_dir: The account's Claude Code folder.

    Returns:
        The main file, the files next to it in the order in which they merge, and the copy of the
        server-managed settings. Some may not exist.
    """
    parts = (folder / "managed-settings.d").glob("*.json")
    return [
        folder / "managed-settings.json",
        *sorted(path for path in parts if not path.name.startswith(".")),
        config_dir / "remote-settings.json",
    ]


def merge(first: object, second: object) -> object:
    """Merge two settings as Claude Code does: tables merge, lists join, and else the later one wins.

    Args:
        first: The earlier setting.
        second: The later setting.

    Returns:
        The merged setting.
    """
    if isinstance(first, dict) and isinstance(second, dict):
        return {**first, **{key: merge(first[key], value) if key in first else value for key, value in second.items()}}
    return [*first, *second] if isinstance(first, list) and isinstance(second, list) else second


def _combine(sources: list[dict[str, Any]]) -> dict[str, Any]:
    """Combine the managed sources.

    Args:
        sources: The settings of each source, the highest one first.

    Returns:
        The settings of the first source with a policy, or of all of them when it asks for that. The denied
        servers, the lock of the allowed ones and the variables come from every source in both cases.
    """
    ranked = [{key: value for key, value in source.items() if value is not None} for source in sources]
    ranked = [source for source in ranked if source]
    if not ranked:
        return {}
    joined: dict[str, Any] = reduce(lambda low, high: _table(merge(low, high)), reversed(ranked), {})
    together = ranked[0].get("managedSourcesBehavior") == "merge"
    chosen = next((source for source in ranked if source.keys() - _CONTROL_KEYS), {})
    policy = joined if together else dict(chosen)
    policy |= {key: joined[key] for key in ("deniedMcpServers", "env") if key in joined}
    # A lock that cannot be read counts as a lock.
    locked = any(source.get(_LOCK) not in (None, False, "false") for source in ranked)
    policy[_LOCK] = locked
    # A list of allowed servers never grows by the list of a lower source.
    allowed = [source["allowedMcpServers"] for source in ranked if "allowedMcpServers" in source]
    if (together or locked) and allowed:
        policy["allowedMcpServers"] = allowed[0]
    return policy


def _table(value: object) -> dict[str, Any]:
    """Keep a table.

    Args:
        value: Any setting.

    Returns:
        The table; empty when the value is something else.
    """
    return value if isinstance(value, dict) else {}


def managed_settings(folder: Path, config_dir: Path) -> tuple[Mapping[str, Any], bool]:
    """Read the organization's settings.

    Args:
        folder: The system folder of Claude Code.
        config_dir: The account's Claude Code folder.

    Returns:
        The settings that apply, and whether every file could be read.
    """
    parts = folder / "managed-settings.d"
    # The list of a closed folder is empty, as if the organization had no rule there.
    complete = not parts.is_dir() or os.access(parts, os.R_OK | os.X_OK)
    *files, remote = policy_files(folder, config_dir)
    read: dict[Path, dict[str, Any]] = {}
    for path in (*files, remote):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig").strip() or "{}")
        except FileNotFoundError:
            continue
        except (OSError, ValueError, RecursionError):
            data = None
        if isinstance(data, dict):
            read[path] = data
        else:
            complete = False
    system = reduce(lambda first, path: _table(merge(first, read.get(path, {}))), files, {})
    return _combine([read.get(remote, {}), system]), complete
