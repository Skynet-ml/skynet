"""Store the scratch files of a chat with no environment.

A Claude Code session without a folder works in a scratch folder, and moves
its files into the folder the user picks later. A Skynet chat works the same
way, but its scratch files live in the database: a web chat runs on servers
with no lasting disk.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..models.blackbox import DRAFT_FILE_BYTES, clean_draft_path
from .artifacts import make_storable
from .models import AgentScratchFileModel

SCRATCH_FILES_MAX = 200


class ScratchFiles:
    """The scratch files of one chat."""

    def __init__(self, engine: Any, conversation_id: str) -> None:
        """Bind the store to one chat.

        Args:
            engine: The SQLAlchemy engine that holds the chat.
            conversation_id: The chat's id.
        """
        self.engine = engine
        self.conversation_id = conversation_id

    def files(self) -> list[tuple[str, int]]:
        """List the chat's scratch files.

        Returns:
            Each file's path and size in characters, sorted by path.
        """
        with Session(self.engine) as session:
            rows = session.execute(
                select(AgentScratchFileModel.path, func.length(AgentScratchFileModel.content))
                .where(AgentScratchFileModel.conversation_id == self.conversation_id)
                .order_by(AgentScratchFileModel.path)
            ).all()
        return [(str(path), int(size or 0)) for path, size in rows]

    def read(self, path: str) -> str | None:
        """Read one scratch file.

        Args:
            path: The clean file path.

        Returns:
            The file text, or ``None`` when the chat has no such file.
        """
        with Session(self.engine) as session:
            row = session.get(AgentScratchFileModel, (self.conversation_id, path))
            return None if row is None else str(row.content)

    def write(self, path: str, text: str) -> str | None:
        """Write one scratch file whole.

        Args:
            path: The clean file path.
            text: The whole file text.

        Returns:
            ``None`` on success, or the reason the write is refused.
        """
        text = make_storable(text)
        if len(text.encode("utf-8")) > DRAFT_FILE_BYTES:
            return f"The file is larger than {DRAFT_FILE_BYTES} bytes. Write a smaller file."
        with Session(self.engine) as session:
            row = session.get(AgentScratchFileModel, (self.conversation_id, path))
            if row is None:
                count = session.scalar(
                    select(func.count()).where(AgentScratchFileModel.conversation_id == self.conversation_id)
                )
                if (count or 0) >= SCRATCH_FILES_MAX:
                    return f"The chat already has {SCRATCH_FILES_MAX} scratch files. Change an existing file."
                session.add(
                    AgentScratchFileModel(
                        conversation_id=self.conversation_id,
                        path=path,
                        content=text,
                        updated_at=datetime.now(UTC),
                    )
                )
            else:
                row.content = text
                row.updated_at = cast(Any, datetime.now(UTC))
            session.commit()
        return None


def carry_scratch_files(engine: Any, conversation_id: str, folder: Path) -> dict[str, int]:
    """Copy a chat's scratch files into the folder the user picked, as Claude Code does.

    A file that the folder already has stays as it is, and its scratch copy
    stays with the chat. A copied file leaves the scratch files.

    Args:
        engine: The SQLAlchemy engine that holds the chat.
        conversation_id: The chat's id.
        folder: The resolved folder that the user picked in the app.

    Returns:
        The counts ``copied``, ``already_there`` and ``failed``.
    """
    counts = {"copied": 0, "already_there": 0, "failed": 0}
    root = folder.resolve()
    with Session(engine) as session:
        rows = session.scalars(
            select(AgentScratchFileModel).where(AgentScratchFileModel.conversation_id == conversation_id)
        ).all()
        copied: list[str] = []
        for row in rows:
            try:
                target = root / clean_draft_path(str(row.path))
                # A link inside the folder must not lead a write out of it, so the
                # nearest folder that exists is checked before mkdir makes the rest.
                existing = target.parent
                while not existing.exists():
                    existing = existing.parent
                if not existing.resolve().is_relative_to(root):
                    raise ValueError(row.path)
                target.parent.mkdir(parents=True, exist_ok=True)
                # "x" never replaces a file that is there, also one made since the check.
                with target.open("x", encoding="utf-8") as handle:
                    handle.write(str(row.content))
            except FileExistsError:
                counts["already_there"] += 1
                continue
            except (OSError, ValueError):
                counts["failed"] += 1
                continue
            counts["copied"] += 1
            copied.append(str(row.path))
        if copied:
            session.execute(
                delete(AgentScratchFileModel).where(
                    AgentScratchFileModel.conversation_id == conversation_id,
                    AgentScratchFileModel.path.in_(copied),
                )
            )
            session.commit()
    return counts


__all__ = ["SCRATCH_FILES_MAX", "ScratchFiles", "carry_scratch_files"]
