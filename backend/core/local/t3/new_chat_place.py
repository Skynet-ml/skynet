"""The one-time copy of the place of new chats to the chat engine.

Before the engine had the choice, ``worktrees.json`` held it. That file still counts while the engine is off.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

from ...config import settings
from ...safe_paths import replace_file
from .. import wsl_engine
from ..worktrees import stored_modes
from .client import T3Client, T3EngineError

COPIED_FILE = "new-chat-place-copied.json"


def _copied() -> dict[str, Any]:
    """Read what the engine already got.

    Returns:
        ``{general, projects}``.
    """
    try:
        stored = json.loads((Path(settings.local_state_dir) / COPIED_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stored = None
    stored = stored if isinstance(stored, dict) else {}
    projects = stored.get("projects")
    return {"general": stored.get("general") is True, "projects": projects if isinstance(projects, list) else []}


def _note(copied: dict[str, Any]) -> None:
    """Store what the engine already got.

    Args:
        copied: ``{general, projects}``.
    """
    path = Path(settings.local_state_dir) / COPIED_FILE
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    draft = path.with_name(f".{COPIED_FILE}.{uuid4().hex}")
    try:
        draft.write_text(json.dumps(copied, ensure_ascii=False), encoding="utf-8")
        replace_file(draft, path)
    finally:
        draft.unlink(missing_ok=True)


async def sync(client: T3Client) -> None:
    """Copy each stored choice to the engine once. A choice that the engine already has stays.

    Args:
        client: The client of the engine.

    Raises:
        T3EngineError: The engine did not take a choice. The next start tries it again.
    """
    # An engine in WSL has settings of its own, as in T3, and these folders are on Windows.
    if wsl_engine.is_on():
        return
    general, projects = await asyncio.to_thread(stored_modes, settings.local_state_dir)
    copied = await asyncio.to_thread(_copied)
    if general and not copied["general"]:
        if (await client.call("worktrees", "settings"))["envMode"] is None:
            await client.call("worktrees", "changeSettings", {"envMode": general})
        copied["general"] = True
        await asyncio.to_thread(_note, copied)
    failure: T3EngineError | None = None
    for folder, mode in projects.items():
        # A folder on a disk that is not there now gets its turn at a later start.
        if folder in copied["projects"] or not await asyncio.to_thread(Path(folder).is_dir):
            continue
        try:
            if "envMode" not in (await client.call("projectRules", "get", folder))["own"]:
                await client.call("projectRules", "change", folder, {"set": {"envMode": mode}})
        except T3EngineError as error:
            failure = error
            continue
        copied["projects"].append(folder)
        await asyncio.to_thread(_note, copied)
    if failure:
        raise failure
