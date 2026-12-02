"""Build the file tools of a chat with no environment.

A Claude Code session without a folder works in a scratch folder with its
full file tools. A Skynet chat with no folder or repository works the same
way in its scratch files, which :class:`core.storage.scratch_files.ScratchFiles`
keeps in the database. When the user picks a folder, the files move there.
"""

from __future__ import annotations

import asyncio
from typing import Any, Protocol

import dspy

from ...models.blackbox import clean_draft_path

LIST_SCRATCH_TOOL = "list_scratch_files"
READ_SCRATCH_TOOL = "read_scratch_file"
WRITE_SCRATCH_TOOL = "write_scratch_file"
EDIT_SCRATCH_TOOL = "edit_scratch_file"
SCRATCH_TOOLS = frozenset({LIST_SCRATCH_TOOL, READ_SCRATCH_TOOL, WRITE_SCRATCH_TOOL, EDIT_SCRATCH_TOOL})

SCRATCH_PROMPT = (
    f"This chat has no environment yet, so it works in its own scratch files, as a coding agent works in a "
    f"scratch folder. Write files there with {WRITE_SCRATCH_TOOL} and {EDIT_SCRATCH_TOOL}, and read them with "
    f"{LIST_SCRATCH_TOOL} and {READ_SCRATCH_TOOL}. They stay with this chat. When the user picks a folder on "
    f"this computer, the app copies them into it and keeps each file the folder already has."
)


class ScratchStore(Protocol):
    """The scratch files of one chat; :class:`core.storage.scratch_files.ScratchFiles` is the real one."""

    def files(self) -> list[tuple[str, int]]:
        """List each file's path and size."""
        ...

    def read(self, path: str) -> str | None:
        """Read one file, or ``None`` when it is missing."""
        ...

    def write(self, path: str, text: str) -> str | None:
        """Write one file whole; return the refusal reason, or ``None``."""
        ...


def _clean(path: str) -> str | dict[str, str]:
    """Check one path the agent names.

    Args:
        path: The path the agent sent.

    Returns:
        The clean relative path, or ``{"error": reason}``.
    """
    try:
        return clean_draft_path(path.strip().lstrip("/"))
    except ValueError as error:
        return {"error": str(error)}


def scratch_tools(store: ScratchStore) -> list[dspy.Tool]:
    """Build the four scratch file tools of one chat.

    Args:
        store: The chat's scratch files.

    Returns:
        The list, read, write and edit tools, unwrapped.
    """

    async def list_scratch_files() -> dict[str, Any]:
        """List the chat's scratch files.

        Returns:
            ``{"files": [{"path", "chars"}]}``; an empty list when there are none.
        """
        files = await asyncio.to_thread(store.files)
        return {"files": [{"path": path, "chars": size} for path, size in files]}

    async def read_scratch_file(path: str) -> dict[str, Any]:
        """Read one scratch file.

        Args:
            path: The file path.

        Returns:
            ``{"path", "text"}``, or ``{"error": ...}`` for a refused or missing path.
        """
        clean = _clean(path)
        if isinstance(clean, dict):
            return clean
        text = await asyncio.to_thread(store.read, clean)
        if text is None:
            return {"error": f"The scratch files have no {clean}. List them with {LIST_SCRATCH_TOOL}."}
        return {"path": clean, "text": text}

    async def write_scratch_file(path: str, text: str) -> dict[str, Any]:
        """Write one scratch file whole.

        Args:
            path: The file path.
            text: The whole file text.

        Returns:
            ``{"path", "chars"}``, or ``{"error": ...}`` for a refused path or file.
        """
        clean = _clean(path)
        if isinstance(clean, dict):
            return clean
        if not text.strip():
            return {"error": "Empty file: send the whole file text."}
        if refusal := await asyncio.to_thread(store.write, clean, text):
            return {"error": refusal}
        return {"path": clean, "chars": len(text)}

    async def edit_scratch_file(path: str, old_text: str, new_text: str) -> dict[str, Any]:
        """Replace one exact part of one scratch file.

        Args:
            path: The file path.
            old_text: Text that is in the file exactly once.
            new_text: The text that replaces it.

        Returns:
            ``{"path", "chars"}``, or ``{"error": ...}`` for a refused or missing
            path, an ``old_text`` that is not in the file exactly once, or an
            edit that leaves the file empty.
        """
        clean = _clean(path)
        if isinstance(clean, dict):
            return clean
        if not old_text:
            return {"error": "Empty old_text: send the exact text to replace, or write the whole file instead."}
        current = await asyncio.to_thread(store.read, clean)
        if current is None:
            return {"error": f"The scratch files have no {clean}. Write it with {WRITE_SCRATCH_TOOL}."}
        count = current.count(old_text)
        if count != 1:
            where = "is not in" if count == 0 else f"is {count} times in"
            return {"error": f"old_text {where} {clean}. Send text that is in the file exactly once."}
        edited = current.replace(old_text, new_text, 1)
        if not edited.strip():
            return {"error": "The edit leaves the file empty: send the whole file text instead."}
        if refusal := await asyncio.to_thread(store.write, clean, edited):
            return {"error": refusal}
        return {"path": clean, "chars": len(edited)}

    return [
        dspy.Tool(
            list_scratch_files,
            name=LIST_SCRATCH_TOOL,
            desc="List this chat's scratch files with their sizes.",
        ),
        dspy.Tool(
            read_scratch_file,
            name=READ_SCRATCH_TOOL,
            desc="Read one of this chat's scratch files.",
            arg_desc={"path": "The file path, as the list shows it."},
        ),
        dspy.Tool(
            write_scratch_file,
            name=WRITE_SCRATCH_TOOL,
            desc="Create or replace one of this chat's scratch files with its whole text.",
            arg_desc={"path": "A relative file path, for example notes/plan.md.", "text": "The whole file text."},
        ),
        dspy.Tool(
            edit_scratch_file,
            name=EDIT_SCRATCH_TOOL,
            desc="Replace one exact part of one of this chat's scratch files.",
            arg_desc={
                "path": "The file path.",
                "old_text": "Text that is in the file exactly once.",
                "new_text": "The text that replaces it.",
            },
        ),
    ]
