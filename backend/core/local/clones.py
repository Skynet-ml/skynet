"""Find the Mac's local clone of a repository (SKY-873, SKY-875).

A leaf module: :mod:`.workspace` makes the clones with :mod:`.git_access`, and
:mod:`.git_access` reads from a clone once it exists, so both import the folder
rules from here.
"""

from __future__ import annotations

from pathlib import Path

from ..config import settings
from ..connectors.github import REPO_NAME
from ..safe_paths import check_links, check_name, is_redirect

CLONES_FOLDER = "clones"


class WorkspaceError(ValueError):
    """Explain why Skynet does not clone into a folder."""


def clone_folder(state_dir: str, repository: str) -> Path:
    """Return the folder that holds a repository's clone.

    GitHub names ignore case, and so does the Mac's disk, so the folder name is lower case.

    Args:
        state_dir: The desktop app's local state folder.
        repository: ``owner/name`` on github.com.

    Returns:
        ``<state_dir>/clones/<owner>/<name>``.

    Raises:
        WorkspaceError: When the state folder is empty or the repository name is not ``owner/name``.
    """
    if not state_dir:
        raise WorkspaceError("The desktop app gave no local state folder.")
    parts = repository.lower().split("/")
    # REPO_NAME accepts "." and "..", which would move the folder out of the clones folder.
    if not REPO_NAME.fullmatch(repository) or any(part in {".", ".."} for part in parts):
        raise WorkspaceError(f"'{repository}' is not a GitHub repository name (owner/name).")
    try:
        # REPO_NAME also accepts "nul", which is a device on Windows, and "name.", which Windows reads as "name".
        for part in parts:
            check_name(part)
    except OSError as exc:
        raise WorkspaceError(f"Windows cannot keep a folder with the name of '{repository}'.") from exc
    return Path(state_dir) / CLONES_FOLDER / parts[0] / parts[1]


def existing_clone(state_dir: str, repository: str) -> Path | None:
    """Return a repository's clone folder when it exists, without a git command.

    Args:
        state_dir: The desktop app's local state folder.
        repository: ``owner/name`` on github.com.

    Returns:
        The folder, or ``None`` when there is no clone.

    Raises:
        WorkspaceError: As :func:`clone_folder`.
    """
    folder = clone_folder(state_dir, repository)
    try:
        # A chat's command can change the clone. A look through a link to a server would send the user's login there.
        check_links(folder / ".git")
    except OSError:
        return None
    if is_redirect(folder) or not (folder / ".git").is_dir():
        return None
    return folder


def local_clone(repository: str) -> Path | None:
    """Return the Mac app's clone of a repository, when this is local mode and the clone exists.

    Args:
        repository: ``owner/name`` on github.com.

    Returns:
        The clone folder, or ``None``.
    """
    if not settings.local_mode or not settings.local_state_dir:
        return None
    try:
        return existing_clone(settings.local_state_dir, repository)
    except WorkspaceError:
        return None
