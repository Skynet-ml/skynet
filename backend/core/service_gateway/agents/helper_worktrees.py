"""A subagent's own Git worktree, so subagents that write at the same time do not collide.

Ported from T3 Code (``isolation: 'worktree'`` of its ``delegate_task`` tool), MIT License,
Copyright (c) 2026 T3 Tools Inc. The worktree and its branch stay after the subagent ends,
because they hold its work.
"""

from __future__ import annotations

import json
from pathlib import Path

from ...local import worktrees

_RECORD = "worktree.json"


def helper_worktree(folder: Path, helper_folder: Path) -> worktrees.Created | None:
    """Return the worktree that a subagent already has, and check it out again when it was removed.

    Args:
        folder: The chat's folder.
        helper_folder: The folder that keeps the subagent's session.

    Returns:
        The worktree, or ``None`` for a subagent that works in the chat's folder.

    Raises:
        WorktreeError: When the removed worktree cannot come back.
    """
    try:
        saved = json.loads((helper_folder / _RECORD).read_text(encoding="utf-8"))
        found = worktrees.Created(str(folder), saved["path"], saved["branch"])
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as error:
        # Never fall back to the chat's folder: the subagent's work is somewhere else.
        raise worktrees.WorktreeError(
            "agent.worktree.missing", "The record of this subagent's worktree cannot be read. Start a new subagent."
        ) from error
    if worktrees.is_removed(found.path):
        worktrees.recreate(found.project, found.path, found.branch)
    return found


def make_helper_worktree(folder: Path, helper_folder: Path) -> worktrees.Created:
    """Make a new subagent's worktree from the current commit of the chat's folder, and save it.

    Args:
        folder: The chat's folder.
        helper_folder: The folder that keeps the subagent's session.

    Returns:
        The worktree.

    Raises:
        WorktreeError: When the folder is not a Git repository or git refuses.
    """
    if not worktrees.is_repository(folder):
        raise worktrees.WorktreeError(
            "agent.worktree.create_failed",
            "The chat's folder is not a Git repository, so a subagent cannot get its own worktree.",
        )
    made = worktrees.create(str(folder), None, False)
    try:
        helper_folder.mkdir(parents=True, exist_ok=True)
        (helper_folder / _RECORD).write_text(json.dumps({"path": made.path, "branch": made.branch}), encoding="utf-8")
    except OSError as error:
        worktrees.discard(made)
        raise worktrees.WorktreeError("agent.worktree.create_failed", "Could not save the worktree.") from error
    return made


def worktree_note(made: worktrees.Created) -> str:
    """Tell the parent where an isolated subagent's work is.

    Args:
        made: The subagent's worktree.

    Returns:
        The text after its report.
    """
    return (
        f"\n\n(This subagent worked in its own Git worktree {made.path} on the branch {made.branch}. Its changes are "
        "only there, and they may not be committed. Your folder did not change.)"
    )
