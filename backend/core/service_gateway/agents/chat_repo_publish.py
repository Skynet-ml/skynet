"""Send a plain web chat's repository edits to GitHub as a draft pull request (SKY-1403).

The backend takes the files that ``chat_workspace`` saved from the chat's
sandbox, compares them with a fresh copy of the same commit, and builds a
patch. So the edits can leave also when that sandbox is lost. The user approves
exactly that patch in the chat. Then the backend pushes it to a new branch
and opens the draft pull request. The sandbox never gets the GitHub token.

The saved files are untrusted: the agent's code wrote them. The checks here
run on the saved bytes, and the approval card shows the result of git's own comparison.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import os
import posixpath
import re
import tarfile
import tempfile
import tomllib
import unicodedata
from collections.abc import Callable, Iterable
from contextvars import ContextVar
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import Any, cast

import dspy

from ...api.errors import DomainError
from ...connectors.github_follow_up import is_current
from ...connectors.github_publish import (
    BaseGoneError,
    RefusedPathError,
    RepoPublishError,
    find_open_pull_request,
    history_holds,
    open_pull_request,
    push_edits,
    target_branch,
)
from ...connectors.github_repo import (
    RepoFetchError,
    RepoSlowError,
    RepoTooLargeError,
    failure_text,
    git_turn,
    github_token,
    limited_git,
    long_path,
    remove_tree,
    resolve_commit,
    windows_alias,
)
from ...connectors.transport import is_limited
from ...models.blackbox import REPO_COMMIT_PATTERN
from ...platform_compat import IS_WINDOWS
from ...storage.tree_store import encode_blob
from ..optimization.blackbox.repo_constraints import CONSTRAINTS_FILE
from ..optimization.blackbox.repo_tree import MAX_PATCH_BYTES, patch_violations
from .attachment_sandbox import SandboxCommandRunner, held_chat_runner
from .chat_pull_requests import (
    FollowedPull,
    approved_head,
    is_only_turn,
    record_pull_request,
    record_push,
    stop,
)
from .chat_repo import PULL_REQUEST_TOOL
from .chat_workspace import (
    REPO_FOLDER,
    SavedFile,
    SavedWorkspace,
    SaveError,
    WorkspaceStore,
    skipped_text,
    workspace_store,
)
from .repo_browser import RepoCheckoutError, checkout_fetcher, checkout_gaps

logger = logging.getLogger(__name__)

MAX_CHANGED_FILES = 300
MAX_CHANGE_BYTES = 8 * 1024 * 1024
MAX_TITLE_CHARS = 200
MAX_BODY_CHARS = 20_000
# The approval card is one event of the chat stream, so it holds only the first part of a long diff.
MAX_SHOWN_DIFF_BYTES = 60_000

# A normal comparison takes about a second. The user's own rule files can make git work for hours, before any approval.
_READ_SECONDS = 30
_ATTRIBUTE_FILES = (".gitignore", ".gitattributes")
# Every control, format, separator, surrogate, private and unassigned character: they hide or reorder text on
# the card, or show as nothing, as a box or as a common space. Only the common space itself is fine.
_UNSEEN = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp", "Zs"})
# The whole Default_Ignorable_Code_Point property of Unicode 17.0 (DerivedCoreProperties.txt), which Python's
# unicodedata does not have. Some of these count as letters or marks, but a font shows nothing for them.
_IGNORABLE = (
    (0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x115F, 0x1160), (0x17B4, 0x17B5), (0x180B, 0x180F),
    (0x200B, 0x200F), (0x202A, 0x202E), (0x2060, 0x206F), (0x3164, 0x3164), (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF),
    (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8), (0x1BCA0, 0x1BCA3), (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF),
)  # fmt: skip
# Not in that property, but drawn as empty space: blank Braille, two Egyptian blanks, the Khitan filler and the
# null notehead.
_BLANK = frozenset("\u2800\U00013441\U00013442\U00016fe4\U0001d159")
_TOO_LARGE = f"The changed files hold more than {MAX_CHANGE_BYTES // 1024**2} MB. Remove large files and try again."
_GONE = f"This chat holds no edits of the repository and branch that it selects now. Make the edits in {REPO_FOLDER}/ first."
# Somebody rewrote the branch, or another branch became the default one: GitHub does not tell which.
# Selecting the branch again keeps the old commit while the chat has edits, so only a new chat gets the new one.
_NOT_HELD = (
    "The branch '{}' on GitHub does not hold the commit that these edits started from. A pull request would bring "
    "in commits that are not on this branch, so nothing was sent. The edits stay saved in this chat. To send them, "
    "start a new chat on this branch and ask for the same edits there."
)
_MOVING = "Skynet could not read the saved files. Stop running commands and try again."
_FAILED = "Skynet could not prepare the pull request, so nothing was sent. Try again."


FOLLOW_UP_PUSH_TOOL = "push_pull_request_fix"
# GitHub or another CI service runs what these say, often with secrets, and git hooks run on the machines of the
# people who work on the repository. In lower case, because some file systems do not tell the cases apart.
# These are the usual names: a service can also point to a file with any name, or run a script of the repository.
_CI_FOLDERS = frozenset({
    ".github", ".gitlab", ".circleci", ".buildkite", ".travis", ".woodpecker", ".semaphore", ".teamcity",
    ".azure-pipelines", ".drone", ".forgejo", ".gitea", ".harness", ".tekton", ".builds",
})  # fmt: skip
# In any folder, because each package of a repository can have its own.
_HOOK_FOLDERS = frozenset({".husky", ".githooks"})
# In any folder, because a CI service can point to a file in one.
_CI_FILES = (
    *(
        f"{name}.{end}"
        for name in (
            ".travis", ".drone", "appveyor", ".appveyor", "bitbucket-pipelines", ".cirrus", ".woodpecker",
            "*.gitlab-ci", "buildspec*", "cloudbuild*", "codemagic", "bitrise", "wercker", ".buildkite", "buildkite*",
            ".pre-commit-config", ".azure-pipelines*", ".vela", ".build", ".bitrise",
        )
        for end in ("yml", "yaml")
    ),
    *(
        f"{name}.{end}"
        for name in ("lefthook", ".lefthook", "lefthook-local", ".lefthook-local")
        for end in ("yml", "yaml", "toml", "json", "jsonc")
    ),
    "cloudbuild*.json", "buildkite*.json", ".buildkite*.json",
    "jenkinsfile.*", "*.jenkinsfile",
    ".vela.star", ".vela.py", ".cirrus.star", ".drone.star", ".drone.jsonnet", "prek.toml", ".huskyrc*",
)  # fmt: skip
# People give these files many endings, such as Jenkinsfile-v1.2, so a name that starts like one counts,
# except when it is ordinary code or a document, such as JenkinsfileParserTest.java.
_CI_STARTS = ("jenkinsfile", "azure-pipelines")
_ORDINARY_ENDS = (
    ".java", ".kt", ".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rb", ".cs", ".rs", ".md", ".rst",
)  # fmt: skip


class ChangeRefusedError(RuntimeError):
    """The edits cannot become a pull request; the text says why, for the agent and the user."""


class WorkflowRefusedError(ChangeRefusedError):
    """The edits change a GitHub Actions workflow or action."""


@dataclass(frozen=True)
class PreparedChange:
    """The exact change that the approval card shows and an approval sends."""

    repository: str
    commit: str
    base: str
    # A chat on one fixed commit has no branch that must hold it.
    on_branch: bool
    branch: str
    patch: str
    title: str
    body: str
    # What the card shows: the target, each file with its counts and mode, the title, the body and the text diff.
    # Each is a field of its own, because the card wraps lines and one text could pass for the next part.
    card: dict[str, Any]
    # The chat and the branch, tag or commit of its copy, so a later follow-up finds the same files.
    ref: str = ""
    conversation_id: str = ""


# The approval gate sets the change it showed, so the tool can send nothing else.
approved_change: ContextVar[PreparedChange | None] = ContextVar("approved_change", default=None)


def _names(data: bytes) -> set[str]:
    """Read the NUL-separated paths that ``find .`` printed.

    Args:
        data: The output.

    Returns:
        The paths, relative to the repository.
    """
    return {name.decode("utf-8", "surrogateescape").removeprefix("./") for name in data.split(b"\0") if name}


def _base_files(archive: bytes) -> dict[str, tuple[str, str]]:
    """List the files and links of the commit's checkout archive with the ids that the saved ones have.

    Args:
        archive: The gzip tar archive that the sandbox also got.

    Returns:
        Each path's object id and its mode, as :class:`SavedFile` has them.
    """
    files: dict[str, tuple[str, str]] = {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        for member in tar:
            if member.issym():
                target = member.linkname.encode("utf-8", "surrogateescape")
                files[member.name] = (hashlib.sha256(encode_blob(target)).hexdigest(), "symlink")
            elif (source := tar.extractfile(member) if member.isfile() else None) is not None:
                digest = hashlib.file_digest(cast(Any, source), lambda: hashlib.sha256(encode_blob(b"")))
                files[member.name] = (digest.hexdigest(), "exec" if member.mode & 0o100 else "file")
    return files


def _base_contents(archive: bytes, paths: set[str]) -> dict[str, bytes]:
    """Read some files of the checkout archive.

    Args:
        archive: The gzip tar archive.
        paths: The files to read.

    Returns:
        Each file's bytes.

    Raises:
        ChangeRefusedError: When the files together are too large to hold in memory.
    """
    contents: dict[str, bytes] = {}
    total = 0
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        for member in tar:
            # A read of a link would give its target's bytes.
            if not member.isfile() or member.name not in paths or (source := tar.extractfile(member)) is None:
                continue
            total += member.size
            if total > MAX_CHANGE_BYTES:
                raise ChangeRefusedError(_TOO_LARGE)
            contents[member.name] = source.read()
    return contents


def _unseen(char: str) -> bool:
    """Tell whether a reader cannot see a character, or whether it can reorder the text around it.

    Args:
        char: One character.

    Returns:
        Whether the card must not show it as it is.
    """
    if char == " ":
        return False
    return (
        unicodedata.category(char) in _UNSEEN
        or char in _BLANK
        or any(first <= ord(char) <= last for first, last in _IGNORABLE)
    )


def _odd(path: str) -> bool:
    """Tell whether a path holds a character that a reader cannot see, or that a tool reads as an escape.

    Args:
        path: The path.

    Returns:
        Whether Skynet refuses it; letters of every script are fine.
    """
    # Git's own patch header quotes a backslash, and tar reads one in a file list as an escape.
    return "\\" in path or any(_unseen(char) for char in path)


def _visible(text: str) -> str:
    """Write the characters that a reader cannot see as their escapes.

    Args:
        text: Untrusted text for the card.

    Returns:
        The text; line ends and tabs stay.
    """
    return "".join(
        char
        if char in "\n\t" or not _unseen(char)
        # Each line of a Windows file ends with one, so it gets a short sign.
        else "\u240d"
        if char == "\r"
        else f"\\u{ord(char):04x}"
        if ord(char) < 0x10000
        else f"\\U{ord(char):08x}"
        for char in text
    )


def _is_repo_path(value: object) -> bool:
    """Tell whether a value from the repository's rules is a path inside the repository.

    Args:
        value: One entry of the list.

    Returns:
        Whether it is a relative path with no ``..`` part.
    """
    return isinstance(value, str) and bool(value.strip()) and not value.startswith("/") and ".." not in value.split("/")


def _protected_paths(rules: bytes | None, changed: set[str]) -> list[str]:
    """Read the paths that the repository's own rules protect.

    Args:
        rules: The commit's constraints file, or None without one.
        changed: The changed paths.

    Returns:
        The ``[paths] protected`` list.

    Raises:
        ChangeRefusedError: When the list is not readable, unless the change is only to that file.
    """
    if rules is None:
        return []
    # Only this list matters here: a file that is not ready for a run still protects its paths.
    try:
        protected = tomllib.loads(rules.decode("utf-8")).get("paths", {}).get("protected", [])
        if not isinstance(protected, list) or not all(_is_repo_path(path) for path in protected):
            raise ValueError("[paths] protected is not a list of paths in the repository")
        return [posixpath.normpath(path) for path in protected]
    except (ValueError, AttributeError, TypeError) as error:
        if changed == {CONSTRAINTS_FILE}:
            return []
        raise ChangeRefusedError(
            f"Skynet cannot read the protected paths in the repository's {CONSTRAINTS_FILE}. Repair that file first, "
            "in a change of its own."
        ) from error


def _check_path(path: str) -> None:
    """Refuse a changed path that Skynet must not send.

    Args:
        path: The path that the sandbox gave.

    Raises:
        ChangeRefusedError: When the path leaves the repository, is git's own, starts workflows or is not readable.
    """
    if _odd(path):
        raise ChangeRefusedError(f"A changed file has a name that Skynet cannot send: {path!r}. Rename it.")
    parts = path.casefold().split("/")
    if path.startswith("/") or any(part in ("", ".", "..", ".git") for part in parts):
        raise ChangeRefusedError(f"'{path}' is not a path inside the repository.")
    if parts[:2] in ([".github", "workflows"], [".github", "actions"]) or parts[-1] in ("action.yml", "action.yaml"):
        raise WorkflowRefusedError(
            f"'{path}' is part of a GitHub Actions workflow. This chat cannot change workflow or action files, "
            "because GitHub runs them with the repository's own secrets. Undo that change and try again."
        )


def _saved_contents(store: WorkspaceStore, workspace_id: str, files: dict[str, SavedFile]) -> dict[str, bytes]:
    """Read some saved files.

    Args:
        store: The chat's store.
        workspace_id: The saved workspace.
        files: The files, which :func:`_check_path` accepted.

    Returns:
        Each file's bytes.

    Raises:
        ChangeRefusedError: When the content is too large, or a newer save replaced it.
    """
    wanted = {item.object_id for item in files.values()}
    sizes = store.sizes(workspace_id, wanted)
    if set(sizes) != wanted:
        raise ChangeRefusedError(_MOVING)
    if sum(sizes[item.object_id] for item in files.values()) > MAX_CHANGE_BYTES:
        raise ChangeRefusedError(_TOO_LARGE)
    header = len(encode_blob(b""))
    contents = {object_id: stored[header:] for object_id, stored in store.objects(workspace_id, wanted)}
    return {path: contents[item.object_id] for path, item in files.items()}


def _git(
    root: Path,
    *arguments: str,
    stdin: bytes = b"",
    accept: tuple[int, ...] = (0,),
    limit: int = MAX_PATCH_BYTES,
    cut: bool = False,
) -> bytes:
    """Run git in a temporary repository with no configuration of the host or the user.

    Args:
        root: The repository.
        *arguments: Arguments after ``git``.
        stdin: Standard input.
        accept: The exit codes that are not failures.
        limit: The most bytes of output to hold in memory.
        cut: Whether a longer output comes back as its first ``limit`` bytes and one more, not as a refusal.

    Returns:
        Standard output.

    Raises:
        ChangeRefusedError: When git failed, or its output is too large.
    """
    # A Windows disk holds no executable bit, so there ``_stage`` puts it in the index.
    settings = ("core.autocrlf=false", "core.safecrlf=false", f"core.fileMode={'false' if IS_WINDOWS else 'true'}")
    environment = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(root),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CEILING_DIRECTORIES": str(root.parent),
    }
    try:
        return limited_git(
            [*(part for setting in settings for part in ("-c", setting)), *arguments],
            root,
            environment,
            seconds=_READ_SECONDS,
            limit=limit,
            stdin=stdin,
            accept=accept,
            cut=cut,
        )
    except RepoTooLargeError as error:
        raise ChangeRefusedError("The change is too large to compare. Remove large files and try again.") from error
    except RepoSlowError as error:
        raise ChangeRefusedError(
            "The comparison of the edited files took too long. Remove generated files, or make the .gitignore and "
            ".gitattributes files shorter."
        ) from error
    except RepoFetchError as error:
        logger.warning("git %s failed for a chat's change", arguments[0])
        raise ChangeRefusedError("Skynet could not compare the edited files with the repository.") from error


def _write(root: Path, files: dict[str, bytes], executable: set[str]) -> None:
    """Write checked paths into a temporary folder.

    Args:
        root: The folder.
        files: Each path's bytes.
        executable: The paths that get the executable bit.

    Raises:
        ChangeRefusedError: When Windows would write a path to another file, such as git's own configuration.
    """
    for path, data in files.items():
        if windows_alias(root, path):
            raise ChangeRefusedError(f"{path} is not a file name that Windows can keep.")
        target = long_path(root) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(0o755 if path in executable else 0o644)


def _stage(root: Path, files: Iterable[str], executable: set[str], gone: Iterable[str] = ()) -> None:
    """Put the whole folder in the index, with the executable bits that a Windows disk cannot hold.

    Args:
        root: The repository.
        files: The paths that changed on the disk.
        executable: The paths that have the executable bit.
        gone: The paths that are in the index and no longer on the disk.
    """
    if IS_WINDOWS:
        # Git keeps the old name of a file when only the case changes, so a gone name leaves the index first.
        _git(root, "update-index", "--force-remove", "-z", "--stdin", stdin=_nul(gone))
    _git(root, "add", "--force", "--all")
    if IS_WINDOWS:
        paths = set(files)
        for flag, chosen in (("+x", paths & executable), ("-x", paths - executable)):
            _git(root, "update-index", f"--chmod={flag}", "-z", "--stdin", stdin=_nul(sorted(chosen)))


def _nul(paths: Iterable[str]) -> bytes:
    """Join paths for git's NUL-separated input.

    Args:
        paths: The paths.

    Returns:
        The input.
    """
    return b"".join(path.encode("utf-8", "surrogateescape") + b"\0" for path in paths)


def _ignored(rules: dict[str, bytes], paths: set[str]) -> set[str]:
    """Pick the new paths that the repository's ``.gitignore`` files leave out.

    Args:
        rules: The edited copy's ``.gitignore`` files.
        paths: The new paths.

    Returns:
        The ignored paths.
    """
    if not rules or not paths:
        return set()
    root = Path(tempfile.mkdtemp(prefix="skynet-chat-ignore-"))
    try:
        _git(root, "init", "--quiet")
        _write(root, rules, set())
        # Without the "./", git reads a name that starts with a colon as a pattern.
        names = _nul(f"./{path}" for path in paths)
        # Git exits with 1 when it ignores none of them.
        return _names(_git(root, "check-ignore", "-z", "--stdin", "--no-index", stdin=names, accept=(0, 1)))
    finally:
        remove_tree(root)


def _build_patch(
    base: dict[str, bytes], edited: dict[str, bytes], changed: set[str], executable: tuple[set[str], set[str]]
) -> tuple[str, dict[str, Any]]:
    """Build the change's patch, and the parts of the card that show it, with git.

    Args:
        base: The commit's version of the changed files and of every ``.gitattributes`` file.
        edited: The edited version of the files that still exist.
        changed: The changed paths, deleted ones included.
        executable: The executable paths of the commit, and of the edited copy.

    Returns:
        The patch, and the card's ``files``, ``diff`` and ``truncated``, which tells whether the diff stops early.

    Raises:
        ChangeRefusedError: When git sees no change, or a changed file is in Git LFS.
    """
    root = Path(tempfile.mkdtemp(prefix="skynet-chat-change-"))
    try:
        _git(root, "init", "--quiet")
        _write(root, base, executable[0])
        _stage(root, base, executable[0])
        old = _git(root, "write-tree").decode().strip()
        for path in changed & set(base):
            (long_path(root) / path).unlink()
            for parent in PurePosixPath(path).parents:
                # A file can take the place of its old folder.
                folder = long_path(root) / parent
                if parent.name and not any(folder.iterdir()):
                    folder.rmdir()
        _write(root, edited, executable[1])
        _stage(root, edited, executable[1], gone=(changed & set(base)) - set(edited))
        filters = _git(root, "check-attr", "-z", "--stdin", "filter", stdin=_nul(sorted(changed))).split(b"\0")
        if b"lfs" in filters[2::3]:
            raise ChangeRefusedError("A changed file is in Git LFS. This chat cannot change Git LFS files.")
        attributes = root / ".git/info/attributes"
        diff = ("diff", "--cached", "--no-renames", "--no-ext-diff", "--no-textconv")
        # A binary patch names the exact old content, and it is ASCII whatever the files hold.
        attributes.write_text("* -diff\n", encoding="utf-8")
        patch = _git(root, *diff, "--binary", "--full-index", old).decode("ascii")
        if not patch:
            raise ChangeRefusedError(f"There is no change in {REPO_FOLDER}/ to send.")
        status = _git(root, *diff, "--raw", "-z", old).decode().split("\0")
        # What the card shows must not depend on the change's own .gitattributes, which can mark any file as binary.
        attributes.write_text("* !diff\n", encoding="utf-8")
        lines = {
            path: (added, removed)
            for added, removed, path in (
                row.split("\t", 2) for row in _git(root, *diff, "--numstat", "-z", old).decode().split("\0") if row
            )
        }
        text = _git(root, "-c", "core.quotePath=false", *diff, old, limit=MAX_SHOWN_DIFF_BYTES, cut=True)
    finally:
        remove_tree(root)
    shown = []
    for row, path in zip(status[::2], status[1::2], strict=False):
        before, after, _, _, kind = row.removeprefix(":").split(" ")
        added, removed = lines.get(path, ("0", "0"))
        note = "(binary)" if added == "-" else f"+{added} -{removed}"
        if kind[:1] == "M" and before != after:
            note += f"  mode {before} \u2192 {after}"
        elif kind[:1] == "A" and after == "100755":
            note += f"  mode {after}"
        if "mode" in note and after == "100755":
            note += " (executable)"
        shown.append({"change": kind[:1], "path": _visible(path), "note": note})
    return patch, {
        "files": shown,
        "diff": _visible(text[:MAX_SHOWN_DIFF_BYTES].decode("utf-8", "replace")).rstrip("\n"),
        "truncated": len(text) > MAX_SHOWN_DIFF_BYTES,
    }


def _refuse_gaps(changed: set[str], gaps: Iterable[str]) -> None:
    """Refuse a change on a path that the copy does not hold as the commit holds it.

    Without such a path the copy and the commit are the same, so every other change applies.

    Args:
        changed: The changed paths.
        gaps: What :func:`.repo_browser.checkout_gaps` returned.

    Raises:
        ChangeRefusedError: When a changed path is one of them, or in the way of one.
    """
    folders = {parent.as_posix() for path in changed for parent in PurePosixPath(path).parents}
    for gap in gaps:
        if gap in changed or gap in folders or any(p.as_posix() in changed for p in PurePosixPath(gap).parents):
            raise ChangeRefusedError(
                f"'{gap}' is in the commit, but GitHub's archive leaves it out or gives it with other content. So this "
                f"chat cannot change it or put files there. Undo the change at '{gap}'."
            )


def _edited_files(
    store: WorkspaceStore, saved: SavedWorkspace, base: dict[str, tuple[str, str]]
) -> tuple[dict[str, SavedFile], dict[str, tuple[str, str]]]:
    """List the files that the edited copy holds.

    Args:
        store: The chat's store.
        saved: The saved workspace.
        base: The files of its commit, from :func:`_base_files`.

    Returns:
        The saved files of the repository, and all files of the copy with the ids and modes that ``base`` has.
    """
    prefix = f"{REPO_FOLDER}/"
    tree, _ = store.tree(saved)
    overlay = {path.removeprefix(prefix): item for path, item in tree.items() if path.startswith(prefix)}
    removed = {path.removeprefix(prefix) for path in saved.deleted if path.startswith(prefix)}
    # The whole folder can be gone too. The repository can have its own entry with this name.
    everything = REPO_FOLDER in saved.deleted
    files = {
        path: item
        for path, item in base.items()
        if not everything
        and path not in removed
        and not any(parent.as_posix() in removed for parent in PurePosixPath(path).parents)
    }
    return overlay, files | {path: (item.object_id, item.mode) for path, item in overlay.items()}


def _compare(
    store: WorkspaceStore, saved: SavedWorkspace, archive: bytes, gaps: Iterable[str]
) -> tuple[str, dict[str, Any]]:
    """Compare the saved copy with its commit.

    Args:
        store: The chat's store.
        saved: The saved workspace.
        archive: The commit's checkout archive, downloaded again by the backend.
        gaps: The paths where the archive does not hold what the commit holds.

    Returns:
        The patch, and the card's ``files``, ``diff`` and ``truncated``, which tells whether the diff stops early.

    Raises:
        ChangeRefusedError: When the edits cannot be sent.
    """
    base = _base_files(archive)
    overlay, files = _edited_files(store, saved, base)

    def read(paths: set[str]) -> dict[str, bytes]:
        """Read changed files.

        Args:
            paths: The files.

        Returns:
            Their bytes.
        """
        return _saved_contents(store, saved.id, {path: overlay[path] for path in paths})

    edited = {path for path in files if path in base and files[path] != base[path]}
    new = set(files) - set(base)

    def attribute_files(paths: Iterable[str]) -> set[str]:
        """Pick git's own rule files.

        Args:
            paths: Repository paths.

        Returns:
            The ``.gitignore`` and ``.gitattributes`` files.
        """
        return {path for path in paths if path.rsplit("/", 1)[-1] in _ATTRIBUTE_FILES and not _odd(path)}

    def is_link(path: str) -> bool:
        """Tell whether a path is a link now or in the commit.

        Args:
            path: The path.

        Returns:
            True for a link.
        """
        return any(side.get(path, ("", ""))[1] == "symlink" for side in (base, files))

    changed_rules = {path for path in attribute_files(edited | new) if not is_link(path)}
    for path in changed_rules:
        _check_path(path)
    if len(changed_rules) > MAX_CHANGED_FILES:
        raise ChangeRefusedError(f"The change has more than {MAX_CHANGED_FILES} files.")
    base_rules = _base_contents(archive, attribute_files(base))
    kept_rules = {path: data for path, data in base_rules.items() if path in files} | read(changed_rules)
    ignores = {path: data for path, data in kept_rules.items() if path.endswith(".gitignore")}
    new -= _ignored(ignores, new)
    changed = edited | new | (set(base) - set(files))
    if links := sorted(path for path in changed if is_link(path)):
        repair = "Put the link of the commit back." if links[0] in base else "Remove it."
        # A link in place of a CI file or folder ends a follow-up, as each other change of one does.
        refusal = WorkflowRefusedError if any(map(_is_ci_file, links)) else ChangeRefusedError
        raise refusal(f"'{links[0]}' is a link or a special file. This chat can send only regular files. {repair}")
    _refuse_gaps(changed, gaps)
    if not changed:
        raise ChangeRefusedError(f"There is no change in {REPO_FOLDER}/ to send.")
    if len(changed) > MAX_CHANGED_FILES:
        raise ChangeRefusedError(
            f"The change has {len(changed)} files, more than the limit of {MAX_CHANGED_FILES}. "
            "Remove generated files, or add them to .gitignore."
        )
    for path in changed:
        _check_path(path)
    attributes = {path: data for path, data in base_rules.items() if path.endswith(".gitattributes")}
    constraints = _base_contents(archive, {CONSTRAINTS_FILE}).get(CONSTRAINTS_FILE)
    protected = _protected_paths(constraints, changed)
    patch, shown = _build_patch(
        attributes | _base_contents(archive, changed),
        read(changed & set(files)),
        changed,
        (
            {path for path, (_, mode) in base.items() if mode == "exec"},
            {path for path, (_, mode) in files.items() if mode == "exec"},
        ),
    )
    if problems := patch_violations(patch, ["."], protected_paths=protected):
        raise ChangeRefusedError(problems[0])
    return patch, shown


def prepare_change(engine: Any, username: str, conversation_id: str, arguments: dict[str, Any]) -> PreparedChange:
    """Build the change that the approval card shows, from the chat's saved files.

    Args:
        engine: The SQLAlchemy engine.
        username: The chat's owner; only this user's own GitHub connection is used.
        conversation_id: The stored chat.
        arguments: The tool call's title and body, and the repository when it is not the selected one.

    Returns:
        The change to approve.

    Raises:
        ChangeRefusedError: When there is nothing to send, or it cannot be sent.
    """
    title = " ".join(str(arguments.get("title") or "").split())
    body = str(arguments.get("body") or "").strip()
    for field, text in (("title", title), ("body", body)):
        # Git and GitHub refuse or change these, and that would show only after the approval.
        if any(char not in "\n\r\t" and unicodedata.category(char) in ("Cc", "Cs") for char in text):
            raise ChangeRefusedError(f"The {field} holds a control character or a broken one. Write it again without.")
    if all(_unseen(char) for char in title) or len(title) > MAX_TITLE_CHARS or len(body) > MAX_BODY_CHARS:
        raise ChangeRefusedError(
            f"Give a readable title of at most {MAX_TITLE_CHARS} characters and a body of at most {MAX_BODY_CHARS}."
        )
    runner = held_chat_runner(conversation_id)
    folders = runner.repo_folders() if isinstance(runner, SandboxCommandRunner) else {}
    store = workspace_store(engine, username, conversation_id)
    if not isinstance(runner, SandboxCommandRunner) or not folders or store is None:
        raise ChangeRefusedError(_GONE)
    asked = str(arguments.get("repository") or "").strip().lower()
    folder = next(
        (path for path, choice in folders.items() if asked in ("", choice.repository.lower())),
        None,
    )
    if folder is None:
        names = ", ".join(choice.repository for choice in folders.values())
        raise ChangeRefusedError(f"This chat does not hold that repository. It holds {names}.")
    choice = folders[folder]
    try:
        skipped = [path for path in runner.save_workspace() if path == folder or path.startswith(f"{folder}/")]
    except SaveError as error:
        raise ChangeRefusedError(f"The last edits could not be saved, so they cannot be sent: {error}") from error
    if skipped:
        raise ChangeRefusedError(f"The pull request would miss files. {skipped_text(skipped)}")
    checkout = store.load(choice.repository, choice.ref)
    if checkout is None:
        raise ChangeRefusedError(_GONE)
    try:
        token = github_token(engine, username)
        on_branch = re.fullmatch(REPO_COMMIT_PATTERN, checkout.ref) is None
        branch = checkout.ref or None if on_branch else None
        base = target_branch(token, checkout.repository, branch)
        # The branch can be gone since the copy, and GitHub refuses a pull request into it only after the push.
        # The prefix leaves out a tag or commit of this name, which GitHub refuses in the same way.
        tip = resolve_commit(token, checkout.repository, f"heads/{base}")
        archive = checkout_fetcher(lambda: token, checkout.repository, checkout.commit, links=True)()
        gaps = checkout_gaps(archive, token, checkout.repository, checkout.commit, username)
        with git_turn(username):
            try:
                patch, shown = _compare(store, checkout, archive, gaps)
            except ChangeRefusedError as error:
                if folder == REPO_FOLDER:
                    raise
                raise ChangeRefusedError(f"In {folder.removesuffix(f'/{REPO_FOLDER}')}/: {error}") from error
        # The text is part of the name: a branch keeps its first commit message and an open pull request its first
        # text, so another title or body needs a branch of its own to arrive as the card shows it.
        content = json.dumps([checkout.commit, patch, title, body])
        head = f"skynet/chat-{hashlib.sha256(content.encode()).hexdigest()[:12]}"
        opened = find_open_pull_request(token, checkout.repository, head=head, base_branch=base)
        if opened is None and on_branch:
            _check_base(token, checkout.repository, base, tip, checkout.commit)
    except (RepoFetchError, RepoCheckoutError, RepoPublishError) as error:
        raise ChangeRefusedError(str(error)) from error
    except DomainError as error:
        # Only the lookup of the default branch raises GitHub's answer as it is.
        refusal = f"Your GitHub connection cannot read {checkout.repository}."
        raise ChangeRefusedError(failure_text(error, refusal, f"read {checkout.repository}")) from error
    if opened is not None:
        raise ChangeRefusedError(
            f"These edits with this title and body are already in the open pull request {opened.url}."
        )
    return PreparedChange(
        repository=checkout.repository,
        commit=checkout.commit,
        base=base,
        on_branch=on_branch,
        branch=head,
        patch=patch,
        title=title,
        body=body,
        ref=checkout.ref,
        conversation_id=conversation_id,
        card={
            "repository": _visible(checkout.repository),
            "branch": head,
            "base": _visible(base),
            "title": _visible(title),
            "body": _visible(body),
            **shown,
        },
    )


async def prepare_for_approval(
    prepare: Callable[[dict[str, Any]], PreparedChange] | None, arguments: dict[str, Any]
) -> PreparedChange | str:
    """Prepare the change before the approval card opens.

    Args:
        prepare: :func:`prepare_change` with the turn's chat, or None when the turn has no such chat.
        arguments: The tool call's arguments.

    Returns:
        The change, or the reason why there is nothing to approve.
    """
    if prepare is None:
        return _GONE
    try:
        return await asyncio.to_thread(prepare, arguments)
    except ChangeRefusedError as error:
        return str(error)
    except Exception as error:
        # The text of an unknown failure could hold a detail of the request, so only its type is logged.
        logger.warning("Could not prepare a chat's pull request: %s", type(error).__name__)
        return _FAILED


def _check_base(token: str, repository: str, base: str, tip: str, commit: str) -> None:
    """Refuse a change whose commit the base branch does not hold.

    The branch was rewritten, or it became the default branch later. GitHub can
    refuse a push onto such a commit. When another ref holds the commit, GitHub
    takes the push, and the pull request brings in commits that are not on the
    branch, for example a secret that a rewrite removed.

    Args:
        token: GitHub token.
        repository: ``owner/name``.
        base: The base branch.
        tip: Its newest commit.
        commit: The commit that the edits started from.

    Raises:
        ChangeRefusedError: When the branch does not hold the commit, or GitHub does not tell.
        RepoFetchError: When GitHub cannot find ``commit``.
    """
    if tip == commit:
        return
    try:
        held = history_holds(token, repository, tip, commit)
    except RepoPublishError as error:
        cause = error.__cause__
        text = f"GitHub did not say whether the branch '{base}' holds the commit of these edits. Try again later."
        if isinstance(cause, DomainError) and (is_limited(cause) or cause.code == "connectors.rejected"):
            refusal = f"GitHub refused to compare the branch '{base}' with the commit of these edits."
            text = failure_text(cause, refusal, "compare the commits")
        raise ChangeRefusedError(text) from error
    if held is None:
        # When GitHub finds both commits, its 404 can only mean that they have no common history.
        resolve_commit(token, repository, commit)
    if not held:
        raise ChangeRefusedError(_NOT_HELD.format(base))


def _publish(engine: Any, username: str, change: PreparedChange) -> dict[str, Any]:
    """Push an approved change to its new branch and open the draft pull request.

    Args:
        engine: The SQLAlchemy engine of the connector vault.
        username: The chat's owner.
        change: The change that the user approved.

    Returns:
        The pull request's link, number and branch, or an ``error``.
    """
    pushed = False
    try:
        # Read again after the approval: the user can disconnect GitHub while the card waits.
        token = github_token(engine, username)
        if change.on_branch:
            # Again, because the card can wait for a long time.
            tip = resolve_commit(token, change.repository, f"heads/{change.base}")
            _check_base(token, change.repository, change.base, tip, change.commit)
        with git_turn(username):
            head = push_edits(change.repository, change.commit, change.patch, change.branch, change.title, token)
        pushed = True
        pull = open_pull_request(
            token,
            change.repository,
            head=change.branch,
            base_branch=change.base,
            title=change.title,
            body=change.body,
        )
    except BaseGoneError as error:
        return {"error": _NOT_HELD.format(change.base) if change.on_branch else str(error)}
    except (RepoFetchError, RepoPublishError, ChangeRefusedError) as error:
        where = f" The edits are on the branch {change.branch}." if pushed else ""
        return {"error": f"{error}{where}"}
    record_pull_request(engine, change, pull, head)
    return {"url": pull.url, "number": pull.number, "branch": pull.branch, "base": change.base, "draft": pull.draft}


def pull_request_tool(engine: Any, username: str) -> dspy.Tool:
    """Build the tool that sends the chat's edits to GitHub.

    Args:
        engine: The SQLAlchemy engine of the connector vault.
        username: The chat's owner.

    Returns:
        The tool; the approval gate prepares its change and asks in every mode.
    """

    async def open_draft_pull_request(title: str, body: str = "", repository: str = "") -> dict[str, Any]:
        """Send the approved change.

        Args:
            title: Not used here: the approved change holds it.
            body: Not used here: the approved change holds it.
            repository: Not used here: the approved change holds it.

        Returns:
            The pull request, or an ``error``.
        """
        change = approved_change.get()
        if change is None:
            return {"error": "The user did not approve this change, so nothing was sent."}
        return await asyncio.to_thread(_publish, engine, username, change)

    return dspy.Tool(
        open_draft_pull_request,
        name=PULL_REQUEST_TOOL,
        desc=(
            f"Send every change of one repository, {REPO_FOLDER}/ or an added one, to GitHub as a new branch and a draft pull request into the "
            "branch that the user selected for it. The user sees the changed files and must approve first. Files that .gitignore names "
            "stay out. A later call with other edits, or with another title or body, sends all edits as "
            "a new pull request. The earlier one stays open, so tell the user. Returns {url, number, branch, "
            "base, draft}, or {error}."
        ),
        arg_desc={
            "title": "The pull request's title, which is also the commit message.",
            "body": "The pull request's description in Markdown: what changed and why, and how it was tested.",
            "repository": "owner/name of an added repository, to send its changes. Leave it out for repo/.",
        },
    )


def _is_ci_file(path: str) -> bool:
    """Tell whether a CI service or git's hooks read a file as their configuration.

    Args:
        path: The repository path.

    Returns:
        True for such a file.
    """
    parts = unicodedata.normalize("NFC", unicodedata.normalize("NFC", path).casefold()).split("/")
    return (
        parts[0] in _CI_FOLDERS
        or not _HOOK_FOLDERS.isdisjoint(parts)
        or any(fnmatchcase(parts[-1], name) for name in _CI_FILES)
        or (parts[-1].startswith(_CI_STARTS) and not parts[-1].endswith(_ORDINARY_ENDS))
        # Buildkite reads this folder too, and its name alone is an ordinary one.
        or (parts[-2:-1] == ["buildkite"] and fnmatchcase(parts[-1], "pipeline.*"))
    )


def has_unpublished_changes(engine: Any, pull: FollowedPull, token: str) -> bool:
    """Tell whether the chat's copy differs from the pull request's branch, before a follow-up turn starts.

    It builds the content that a push would send now, and pushes nothing.

    Args:
        engine: The SQLAlchemy engine.
        pull: The pull request.
        token: The owner's GitHub token.

    Returns:
        True when the user has edits that they did not send.

    Raises:
        SaveError: When the open sandbox's files cannot be saved.
        ChangeRefusedError: When git could not compare the files.
        RepoFetchError: When GitHub gives no answer.
        RepoCheckoutError: When GitHub gives no copy of the commit.
        RepoPublishError: When git or GitHub fails.
    """
    runner = held_chat_runner(pull.conversation_id)
    if isinstance(runner, SandboxCommandRunner):
        skipped = runner.save_workspace()
        folder = next(
            (
                path
                for path, choice in runner.repo_folders().items()
                if choice.repository.lower() == pull.repository.lower()
            ),
            "",
        )
        # A file of another repository of the chat is not part of this pull request.
        if any(not folder or path == folder or path.startswith(f"{folder}/") for path in skipped):
            return True
    store = workspace_store(engine, pull.username, pull.conversation_id)
    saved = store.load(pull.repository, pull.ref) if store is not None else None
    if store is None or saved is None or saved.commit != pull.commit:
        return True
    archive = checkout_fetcher(lambda: token, pull.repository, pull.commit, links=True)()
    gaps = checkout_gaps(archive, token, pull.repository, pull.commit, pull.username)
    with git_turn(pull.username):
        try:
            patch, _ = _compare(store, saved, archive, gaps)
            push_edits(
                pull.repository,
                pull.commit,
                patch,
                pull.branch,
                "Compare",
                token,
                onto=pull.head_sha,
                refuses=lambda _path: True,
            )
        except RefusedPathError:
            return True
        except ChangeRefusedError as error:
            # A cause is a failure of git. Without one, the edits are not what the pull request holds.
            if error.__cause__ is not None:
                raise
            return True
    return False


def _push_fix(engine: Any, pull: FollowedPull, message: str) -> dict[str, Any]:
    """Push the chat's edits as one more commit on the branch of a followed pull request.

    The user approved pushes to this one branch when they turned follow-up on, so
    everything here comes from the stored pull request, and only the commit
    message from the agent.

    Args:
        engine: The SQLAlchemy engine.
        pull: The pull request of the turn.
        message: The commit message.

    Returns:
        The branch and the new commit, or an ``error``.
    """
    stopped = {"error": "Follow-up is off for this pull request now, so nothing was sent. Stop here."}
    if approved_head(engine, pull) is None:
        return stopped
    try:
        change = prepare_change(
            engine, pull.username, pull.conversation_id, {"title": message, "repository": pull.repository}
        )
        # Asked after the save: a turn stores its message before its first edit.
        if not is_only_turn(engine, pull):
            stop(engine, pull, "unpublished")
            return {
                "error": "The user worked in this chat during this turn, so nothing was sent, and follow-up is off "
                "now. The edits stay in this chat. Stop here."
            }
        if (change.repository.lower(), change.ref, change.commit) != (pull.repository.lower(), pull.ref, pull.commit):
            return {"error": "The chat works on another branch or commit than this pull request. Nothing was sent."}
        token = github_token(engine, pull.username)
        if change.on_branch:
            tip = resolve_commit(token, change.repository, f"heads/{change.base}")
            _check_base(token, change.repository, change.base, tip, change.commit)
        # Read here, because the steps above take time and the user can turn follow-up off at any moment.
        head = approved_head(engine, pull)
        if head is None:
            return stopped
        if not is_current(token, pull.repository, pull.number, pull.branch, head):
            return {"error": "The pull request is closed, or somebody changed its branch. Nothing was sent. Stop here."}
        with git_turn(pull.username):
            pushed = push_edits(
                pull.repository,
                change.commit,
                change.patch,
                pull.branch,
                change.title,
                token,
                onto=head,
                refuses=_is_ci_file,
            )
        record_push(engine, pull, pushed)
    except (RefusedPathError, WorkflowRefusedError):
        stop(engine, pull, "ci_files")
        return {
            "error": "The change holds a CI configuration file, and a follow-up does not change build files. Nothing "
            "was sent, and follow-up is off now. The edits stay in this chat, where the user must do this. Stop here."
        }
    except BaseGoneError as error:
        return {"error": str(error)}
    except (RepoFetchError, RepoPublishError, ChangeRefusedError) as error:
        return {"error": str(error)}
    except DomainError:
        return {"error": "GitHub did not answer. Nothing was sent. Try again."}
    return {"branch": pull.branch, "commit": pushed}


def follow_up_push_tool(engine: Any, pull: FollowedPull) -> dspy.Tool:
    """Build the tool that pushes a follow-up turn's fix.

    Args:
        engine: The SQLAlchemy engine.
        pull: The pull request of the turn. The agent cannot name another one.

    Returns:
        The tool.
    """

    async def push_pull_request_fix(message: str) -> dict[str, Any]:
        """Push the fix.

        Args:
            message: The commit message.

        Returns:
            The branch and the commit, or an ``error``.
        """
        return await asyncio.to_thread(_push_fix, engine, pull, message)

    return dspy.Tool(
        push_pull_request_fix,
        name=FOLLOW_UP_PUSH_TOOL,
        desc=(
            f"Push every change of this chat's copy of {pull.repository} as one commit to the branch of pull request "
            f"#{pull.number}. The user approved this for this one branch. Call it once, after the fix is tested. "
            "A change of a CI configuration file, for example in .github/ or a Jenkinsfile, sends nothing and ends the "
            "follow-up. Returns {branch, commit}, or {error}."
        ),
        arg_desc={"message": "The commit message: one line that says what the fix does."},
    )


__all__ = [
    "FOLLOW_UP_PUSH_TOOL",
    "ChangeRefusedError",
    "PreparedChange",
    "approved_change",
    "follow_up_push_tool",
    "has_unpublished_changes",
    "prepare_change",
    "prepare_for_approval",
    "pull_request_tool",
]
