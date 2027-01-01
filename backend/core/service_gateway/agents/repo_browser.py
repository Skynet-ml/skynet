"""Read-only view of a repository or a local folder for the setup agent's Metric screen.

The agent sees a repository job's structure as a compact,
hierarchical tree (folders collapse to file counts past a depth or line
budget) and opens what it needs through two ReAct tools: one expands a
folder, the other reads a file. Every call goes to GitHub with the caller's
own token, or with no token for a public repository when the caller has no
link, so the agent can only see what the caller can.

In desktop local mode the source can be a local folder (SKY-995).
:class:`LocalFolderBrowser` reads it from disk with the same tree and file
output, and never writes to it. It lists and hashes the folder with
:mod:`core.local.folder_tree`, as the run does, so a draft's base is the
run's commit. :func:`read_folder_text` and :func:`read_folder_bytes` read one file of it.

A setup chat also gets a full copy of the chosen ref in its command
workspace (SKY-945). :func:`fetch_repo_tarball` downloads it with the
caller's token, in the backend, and :func:`checkout_tarball` turns it into a
clean archive that the workspace unpacks at ``repo/``.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import tarfile
import threading
import zlib
from collections.abc import Callable, Collection
from contextvars import ContextVar
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any
from urllib.parse import quote

from ...api.errors import DomainError
from ...config import settings
from ...connectors import github, repo_hosts, transport
from ...connectors.github_repo import (
    LoadedToken,
    NoToken,
    RepoFetchError,
    commit_files,
    failure_text,
    git_turn,
    load_token,
)
from ...connectors.repo_drafts import MAX_ARCHIVE_BYTES
from ...local import git_access
from ...local.folder_tree import (
    FOLDER_ENTRIES_MAX,
    FolderTreeError,
    folder_entries,
    folder_source_id,
    is_env_name,
    is_listed_file,
    open_no_follow,
)
from ...models.blackbox import LOCAL_REPO_PROVIDER, REPO_COMMIT_PATTERN
from .speculative_calls import check_on_use, guessing

logger = logging.getLogger(__name__)

TREE_LINE_BUDGET = 160
TREE_DEPTH = 3
FILES_PER_FOLDER = 12
FOLDER_DEPTH = 2
FILE_BYTES = 40_000
FILE_LINES = 400
# A part holds FILE_LINES lines and FILE_BYTES bytes; the parts reach this many bytes of one file.
FILE_SCAN_BYTES = 400_000
READS_PER_TURN = 10
# Set while a code-mode script runs the read. Its text goes to the script and not to the model, so it does not use up
# the reads above, and "already read" would be false for the model. A script has its own limit of calls.
script_reads: ContextVar[bool] = ContextVar("repo_script_reads", default=False)
KEY_FILE_BYTES = 6_000
# The run's 200 MB cap is on the gzip pack, so the raw files the agent hashes may sum far above it.
LOCAL_FOLDER_READ_BYTES = 1024 * 1024 * 1024
# A chat's checkout uses the same raw cap as a chat's folder copy, and the run's cap on the download.
REPO_CHECKOUT_BYTES = LOCAL_FOLDER_READ_BYTES
REPO_TARBALL_BYTES = MAX_ARCHIVE_BYTES
# Linux makes no link with a longer target.
_LINK_TARGET_BYTES = 4095

# A read's result: the text, ``{"error": ...}`` when the read failed, or
# ``{"note": ...}`` for an empty folder or a file this turn already read. The chat card reads the key, never the wording.
RepoRead = str | dict[str, str]

# What an opening look at a repository reads: what the project says it is,
# and what it is built with. Root level only; the first match of each wins.
README_NAMES = ("readme.md", "readme.rst", "readme.txt", "readme")
MANIFEST_NAMES = (
    "package.json",
    "pyproject.toml",
    "setup.py",
    "requirements.txt",
    "cargo.toml",
    "go.mod",
    "pom.xml",
    "build.gradle",
    "build.gradle.kts",
    "gemfile",
    "composer.json",
    "mix.exs",
)

# Generated or vendored folders say nothing about the project and would eat
# the tree's line budget; they stay as one collapsed line.
NOISE_DIRS = frozenset(
    {
        ".git",
        "node_modules",
        "__pycache__",
        ".next",
        "dist",
        "build",
        "out",
        ".venv",
        "venv",
        "vendor",
        ".turbo",
        ".cache",
        "coverage",
        "target",
    }
)


def _build_nodes(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Nest flat tree entries into ``{name: subtree}`` dicts; files map to ``None``.

    Args:
        entries: ``[{"path", "type": "file" | "dir"}]`` from GitHub.

    Returns:
        The root folder as a nested dict.
    """
    root: dict[str, Any] = {}
    for entry in entries:
        parts = [p for p in str(entry.get("path", "")).split("/") if p]
        if not parts:
            continue
        node = root
        for part in parts[:-1]:
            child = node.get(part)
            if not isinstance(child, dict):
                child = {}
                node[part] = child
            node = child
        leaf = parts[-1]
        if entry.get("type") == "dir":
            if not isinstance(node.get(leaf), dict):
                node[leaf] = {}
        else:
            node.setdefault(leaf, None)
    return root


def _file_count(node: dict[str, Any]) -> int:
    """Count the files under a folder, recursively.

    Args:
        node: A nested folder dict.

    Returns:
        The number of files.
    """
    return sum(1 if child is None else _file_count(child) for child in node.values())


def _render(node: dict[str, Any], *, max_depth: int, line_budget: int, marks: set[str], base: str = "") -> list[str]:
    """Render a folder as an indented tree, collapsing what does not fit.

    Args:
        node: The folder to render.
        max_depth: Folders deeper than this collapse to ``name/ (N files)``.
        line_budget: Stop adding lines past this many.
        marks: Paths to flag as editable by the optimizer.
        base: The folder's own path, for marking.

    Returns:
        The tree lines.
    """
    lines: list[str] = []

    def walk(folder: dict[str, Any], prefix: str, depth: int, path: str) -> None:
        """Append one folder's children to ``lines``."""
        folders = sorted(k for k, v in folder.items() if isinstance(v, dict))
        files = sorted(k for k, v in folder.items() if v is None)
        for name in folders:
            if len(lines) >= line_budget:
                return
            child_path = f"{path}/{name}" if path else name
            child = folder[name]
            mark = "  [editable]" if child_path in marks else ""
            if name in NOISE_DIRS or depth >= max_depth:
                lines.append(f"{prefix}{name}/ ({_file_count(child)} files){mark}")
            else:
                lines.append(f"{prefix}{name}/{mark}")
                walk(child, prefix + "  ", depth + 1, child_path)
        for index, name in enumerate(files):
            if len(lines) >= line_budget:
                return
            if index >= FILES_PER_FOLDER:
                lines.append(f"{prefix}... +{len(files) - index} more files")
                return
            child_path = f"{path}/{name}" if path else name
            mark = "  [editable]" if child_path in marks else ""
            lines.append(f"{prefix}{name}{mark}")

    walk(node, "", 0, base)
    if len(lines) >= line_budget:
        lines.append("... (tree cut here; call list_repo_folder to see more)")
    return lines


def compact_tree(entries: list[dict[str, Any]], editable_paths: list[str]) -> str:
    """Render a repository's tree for the agent's prompt.

    Args:
        entries: ``[{"path", "type"}]`` from GitHub.
        editable_paths: Paths the optimizer may change, flagged in the tree.

    Returns:
        The indented tree, one entry per line.
    """
    marks = {p.strip("/") for p in editable_paths if p.strip("/")}
    return "\n".join(_render(_build_nodes(entries), max_depth=TREE_DEPTH, line_budget=TREE_LINE_BUDGET, marks=marks))


def source_noun(provider: str | None) -> str:
    """Name the kind of source the agent reads, for its tool texts.

    Args:
        provider: The run's ``repo_provider``.

    Returns:
        ``"folder"`` for a local folder, else ``"repository"``.
    """
    return "folder" if provider == LOCAL_REPO_PROVIDER else "repository"


class RepoBrowser:
    """The repository a black-box job optimizes, browsable by the agent's tools.

    Built once per request from the caller's token and the host's tree. The
    caller's tool wrapper emits the chat events for each read.
    """

    def __init__(
        self,
        *,
        token: str | None,
        repository: str,
        branch: str,
        editable_paths: list[str],
        entries: list[dict[str, Any]],
        truncated: bool,
        provider: str = github.PROVIDER,
        no_token: NoToken | None = None,
    ) -> None:
        """Hold the repository, its tree and the caller's token.

        Args:
            token: The caller's token for the repository host; ``None`` reads a
                public GitHub repository anonymously.
            repository: The repository path, ``owner/name`` or a GitLab group path.
            branch: Branch name; empty for the default branch.
            editable_paths: Paths the optimizer may change.
            entries: The tree from the host.
            truncated: Whether the host cut the tree short.
            provider: The repository host.
            no_token: Why ``token`` is ``None``.
        """
        self.repository = repository
        self.provider = provider
        self.branch = branch
        self.editable_paths = editable_paths
        self._token = token
        self._no_token = no_token
        self._entries = entries
        self._truncated = truncated
        self._nodes = _build_nodes(entries)
        self._files = {str(e.get("path")) for e in entries if e.get("type") == "file"}
        self._reads = 0
        # One reply can read several files at the same time, each in its own thread.
        self._reads_lock = threading.Lock()
        self._key_files: list[tuple[str, str]] = []
        self._hidden: set[str] = set()
        # The tree before the first hide, so a path the draft stops deleting comes back.
        self._unhidden: tuple[set[str], list[dict[str, Any]], list[tuple[str, str]]] | None = None
        # What the agent opened, in order, so its result can name the files.
        self.files_read: list[str] = []
        # Parts read_repo_file returned this turn, as (path, first line, line limit): a repeat would put the same text in
        # every later call again (SKY-796).
        self._shown: set[tuple[str, int, int]] = set()

    def _read_text(self, path: str, limit: int) -> tuple[str, bool]:
        """Read one text file from the repository host.

        Args:
            path: File path inside the repository.
            limit: Most bytes to return.

        Returns:
            The text and whether it was cut at ``limit``.
        """
        if self.provider == github.PROVIDER:
            return github.read_text_file(self._token, self.repository, self.branch, path, limit)
        return repo_hosts.host(self.provider).read_text_file(self._token, self.repository, self.branch, path, limit)

    def _header(self) -> str:
        """Name the source on the summary's first line.

        Returns:
            The repository and the branch it is read at.
        """
        return f"Repository {self.repository} on branch {self.branch or 'the default branch'}."

    def _cut_note(self) -> str:
        """Say that the tree is incomplete.

        Returns:
            The note for a tree the host cut short.
        """
        return "GitHub cut the tree short, so some files are missing above."

    def summary(self) -> str:
        """Describe the repository and its compact tree for the prompt.

        Returns:
            A header line, the editable paths and the tree.
        """
        # The setup agent opens the repository with no editable paths: the Repository screen sets them.
        editable = (
            f"The optimizer may change: {', '.join(self.editable_paths)}."
            if self.editable_paths
            else "The Repository screen sets the paths the optimizer may change."
        )
        lines = [
            self._header(),
            editable,
            "Tree ([editable] marks what the optimizer may change):",
            compact_tree(self._entries, self.editable_paths),
        ]
        if self._truncated:
            lines.append(self._cut_note())
        for path, text in self._key_files:
            lines += ["", f"--- {path} (already read for you) ---", text]
        return "\n".join(lines)

    def _key_file_paths(self) -> list[str]:
        """Pick the root README and build manifest an opening look reads.

        Returns:
            Up to two root paths, README first; the first name match of each wins.
        """
        roots = {path.lower(): path for path in self._files if "/" not in path}
        picks = (
            next((roots[name] for name in names if name in roots), None) for names in (README_NAMES, MANIFEST_NAMES)
        )
        return [path for path in picks if path is not None]

    def preload_key_files(self) -> None:
        """Read the root README and build manifest into the summary, for an opening look.

        A light read by design: two root files at most, each capped at
        ``KEY_FILE_BYTES``, never the rest of the repository. A file that
        cannot be read is skipped.
        """
        for path in self._key_file_paths():
            try:
                text, truncated = self._read_text(path, KEY_FILE_BYTES)
            except Exception as exc:  # an unreadable file leaves the opening look without it
                logger.info("Key file %s unreadable in %s: %s", path, self.repository, exc)
                continue
            self._key_files.append((path, text + ("\n... (file cut here)" if truncated else "")))

    def _tool(self, run: Callable[[], RepoRead]) -> RepoRead:
        """Run one read under the per-turn read limit.

        Args:
            run: Produces the observation.

        Returns:
            The observation, or ``{"error": ...}`` for the read limit or a failed read.
        """
        try:
            with self._reads_lock:
                if self._reads >= READS_PER_TURN and not script_reads.get():
                    return {"error": "Read limit for this turn reached. Work with what you have read, or ask the user."}
                self._reads += not script_reads.get()
            return run()
        except Exception as exc:  # a failed read is an observation, not a failed turn
            logger.info("Repository read failed for %s: %s", self.repository, exc)
            text = f"Could not read it: {exc}"
            if self.provider == github.PROVIDER and isinstance(exc, DomainError):
                text = failure_text(exc, text, f"read {self.repository}", no_token=self._no_token)
            return {"error": text}

    def file_text(self, path: str, limit: int) -> RepoRead:
        """Read one repository file whole, as the base text of an edit.

        The read counts toward the per-turn read limit, like
        :meth:`read_repo_file`.

        Args:
            path: File path inside the repository, exactly as the tree shows it.
            limit: Most bytes the file may have.

        Returns:
            The raw text, or ``{"error": ...}`` when the file does not exist, is
            larger than ``limit``, the read fails, or the read limit is reached.
        """

        def run() -> RepoRead:
            """Fetch the whole file."""
            if path not in self._files:
                return {
                    "error": f"No file named {path!r} in the {source_noun(self.provider)}. "
                    "Check the tree for the exact path."
                }
            text, truncated = self._read_text(path, limit)
            if truncated:
                return {"error": f"{path} is larger than {limit} bytes, so it cannot be edited here."}
            if path not in self.files_read:
                self.files_read.append(path)
            return text

        return self._tool(run)

    def read_unmetered(self, path: str, limit: int) -> tuple[str, bool] | None:
        """Read one repository file for Skynet's own checks, outside the agent's read limit.

        The read does not count toward the per-turn read limit and is not
        added to ``files_read``: it is not the agent's read.

        Args:
            path: File path inside the repository, exactly as the tree shows it.
            limit: Most bytes to return.

        Returns:
            The text and whether it was cut at ``limit``, or ``None`` when the
            repository has no such file. A failed host read raises.
        """
        if path not in self._files:
            if not self._truncated:
                return None
            # A cut tree may not list the file, so only the host's 404 proves it is missing.
            try:
                return self._read_text(path, limit)
            except DomainError as error:
                if error.code == "connectors.not_found":
                    return None
                raise
        return self._read_text(path, limit)

    def hide(self, paths: Collection[str]) -> None:
        """Leave exactly these files out of every later tree, listing and read, as the setup draft deletes them.

        A folder that only held such files goes too. A file that an earlier
        call hid and ``paths`` no longer holds comes back, as the draft wrote
        it again (SKY-997).

        Args:
            paths: File paths inside the repository.
        """
        if self._unhidden is None:
            self._unhidden = (self._files, self._entries, self._key_files)
        files, entries, key_files = self._unhidden
        gone = {path for path in paths if path in files}
        if gone == self._hidden:
            return
        self._hidden = gone
        kept = [entry for entry in entries if str(entry.get("path")) not in gone]
        for path in gone:
            parent = path.rpartition("/")[0]
            while parent and not any(str(entry.get("path")).startswith(f"{parent}/") for entry in kept):
                kept = [entry for entry in kept if str(entry.get("path")) != parent]
                parent = parent.rpartition("/")[0]
        self._files = files - gone
        self._entries = kept
        self._nodes = _build_nodes(kept)
        self._key_files = [(path, text) for path, text in key_files if path not in gone]

    def overview(self) -> RepoRead:
        """Show the repository's tree with its README and manifest, as one read.

        Returns:
            :meth:`summary`, or ``{"error": ...}`` for the read limit.
        """
        return self._tool(self.summary)

    def list_repo_folder(self, path: str) -> RepoRead:
        """Show one folder of the repository two levels deep.

        Call it when the tree in ``repo`` collapsed a folder you need to see
        into a file count. Use ``""`` for the repository root.

        Args:
            path: Folder path inside the repository.

        Returns:
            The folder's tree, ``{"note": ...}`` when it is empty, or
            ``{"error": ...}`` when it does not exist.
        """
        clean = path.strip().strip("/")

        def run() -> RepoRead:
            """Render the folder."""
            node: Any = self._nodes
            for part in [p for p in clean.split("/") if p]:
                node = node.get(part) if isinstance(node, dict) else None
            if not isinstance(node, dict):
                return {"error": f"No folder named {clean!r} in the {source_noun(self.provider)}."}
            marks = {p.strip("/") for p in self.editable_paths}
            lines = _render(node, max_depth=FOLDER_DEPTH, line_budget=TREE_LINE_BUDGET, marks=marks, base=clean)
            return "\n".join(lines) if lines else {"note": "The folder is empty."}

        return self._tool(run)

    def read_repo_file(self, path: str, start_line: int = 1, limit: int | None = None) -> RepoRead:
        """Read one part of one file of the repository.

        Open the files that tell you what the project does and how it is
        judged: the README, the package or build manifest, the entry point,
        existing tests, and the files the optimizer may change. A long file
        comes back one part at a time, and the cut note names the lines that
        came back and the line the next part starts at.

        Args:
            path: File path inside the repository, exactly as the tree shows it.
            start_line: The first line of the part, counted from 1.
            limit: The most lines of the part; ``None`` or more than
                ``FILE_LINES`` gives ``FILE_LINES``.

        Returns:
            The part's text with line numbers, ``{"note": ...}`` when this
            turn already read the part, or ``{"error": ...}`` when the file
            or the line does not exist.
        """
        clean = path.strip().strip("/")
        first = max(start_line, 1)
        count = FILE_LINES if limit is None else min(max(limit, 1), FILE_LINES)
        if not script_reads.get() and (clean, first, count) in self._shown and clean in self._files:
            part = clean if first == 1 else f"{clean} from line {first}"
            return {"note": f"{part} was already read in this turn. Use the text from that read."}

        def run() -> RepoRead:
            """Fetch the file and cut one part from it."""
            if clean not in self._files:
                return {
                    "error": f"No file named {clean!r} in the {source_noun(self.provider)}. "
                    "Check the tree for the exact path."
                }
            text, truncated = self._read_text(clean, FILE_SCAN_BYTES)
            # Only a line feed ends a line, as in an editor: splitlines also breaks at form feeds and U+2028.
            lines = text.split("\n")
            if not lines[-1]:
                lines.pop()
            elif (
                truncated and len(lines) > 1 and not lines[-1].endswith("\r") and len(lines[-1].encode()) <= FILE_BYTES
            ):
                # The byte cap can end in the middle of a line, and a half line must not pass as a whole one.
                # A carriage return at the cut is the end of a whole CRLF line; a bare one inside a line is too
                # rare to tell apart. A half line longer than a part stays, because it comes back marked as cut.
                lines.pop()
            lines = [line.removesuffix("\r") for line in lines]
            if first > max(len(lines), 1):
                if truncated:
                    return {"error": f"Line {first} of {clean} is past the read size limit of {FILE_SCAN_BYTES} bytes."}
                return {"error": f"{clean} has only {len(lines)} line{'' if len(lines) == 1 else 's'}."}
            page: list[str] = []
            size = 0
            for line in lines[first - 1 : first - 1 + count]:
                raw = line.encode()
                size += len(raw) + 1
                if page and size > FILE_BYTES:
                    break
                if len(raw) > FILE_BYTES:
                    line = (
                        raw[:FILE_BYTES].decode(errors="ignore")
                        + " ... (line cut here; the rest of this line cannot be read)"
                    )
                page.append(line)
            last = first + len(page) - 1
            body = "\n".join(f"{first + i:>4} {line}" for i, line in enumerate(page))
            shown = f"lines {first}-{last} came back"
            if last < len(lines):
                body += (
                    f"\n... (file cut here; {shown}; call read_repo_file with start_line={last + 1} for the next part)"
                )
            elif truncated:
                body += f"\n... (file cut here; {shown}; the rest is past the read size limit)"
            if clean not in self.files_read:
                self.files_read.append(clean)
            if not script_reads.get():
                self._shown.add((clean, first, count))
            return body

        return self._tool(run)


# The provider name in a missing-file error, as the hosts' ``connectors.not_found`` carries one.
_FOLDER_LABEL = "Local folder"
_BAD_PATH = "The folder path is not a valid path on this computer."


class MacGitBrowser(RepoBrowser):
    """A GitHub repository the Mac app reads with the Mac's own git access, never a Skynet token (SKY-1249)."""

    def __init__(
        self, *, method: git_access.GitMethod, repository: str, commit: str, entries: list[dict[str, Any]]
    ) -> None:
        """Hold the repository, its tree and the picked git access method.

        Args:
            method: The git access method the user picked in the Mac app.
            repository: ``owner/name`` on github.com.
            commit: The commit the tree was listed at.
            entries: The tree from :func:`~core.local.git_access.tree_entries`.
        """
        super().__init__(
            token=None, repository=repository, branch=commit, editable_paths=[], entries=entries, truncated=False
        )
        self._method = method

    def _read_text(self, path: str, limit: int) -> tuple[str, bool]:
        """Read one text file with the Mac's git.

        Args:
            path: File path inside the repository.
            limit: Most bytes to return.

        Returns:
            The text and whether it was cut at ``limit``.
        """
        return git_access.read_text_file(self._method, self.repository, self.branch, path, limit)


class FolderReadRefusedError(FolderTreeError):
    """A local folder read that is refused: not in local mode, or a path outside the folder."""


def folder_root(root: str | Path) -> Path:
    """Check the chosen folder and resolve it.

    Args:
        root: The folder's absolute path.

    Returns:
        The resolved folder.

    Raises:
        FolderReadRefusedError: Outside desktop local mode, for a path the disk cannot take, a relative path, a linked
            folder, or when no folder is there.
    """
    if not settings.local_mode:
        raise FolderReadRefusedError("A local folder can be read only in the desktop app.")
    # A NUL or a lone surrogate makes the path calls raise a bare ValueError, which the agent's caller does not expect.
    try:
        encoded = os.fsencode(root)
    except ValueError:
        raise FolderReadRefusedError(_BAD_PATH) from None
    if b"\x00" in encoded:
        raise FolderReadRefusedError("The folder path must not hold a NUL character.")
    path = Path(root)
    if not path.is_absolute():
        raise FolderReadRefusedError("The folder path must be absolute.")
    # The run refuses a linked root, so the agent must not read one either; a link above it is fine.
    if path.is_symlink():
        raise FolderReadRefusedError("The folder is a link, which is never followed.")
    try:
        resolved = path.resolve()
    except ValueError:
        raise FolderReadRefusedError(_BAD_PATH) from None
    if not resolved.is_dir():
        raise FolderReadRefusedError(f"No folder at {root}.")
    return resolved


def _folder_file(base: Path, path: str) -> str:
    """Find one file under the folder, and refuse any path that leaves it, has a link or names a ``.env*`` file.

    Args:
        base: The resolved folder from :func:`folder_root`.
        path: The file path from the folder root.

    Returns:
        The file's ``/``-joined path below ``base``, with no link in it.

    Raises:
        FolderReadRefusedError: For an absolute path, a ``..`` part, a ``.env*`` part, or a link.
        DomainError: ``connectors.not_found`` when no file is there.
    """
    clean = path.replace("\\", "/")
    if not clean or clean.startswith("/") or PureWindowsPath(clean).drive:
        raise FolderReadRefusedError(f"{path!r} is not a path inside the folder.")
    parts = PurePosixPath(clean).parts
    if ".." in parts:
        raise FolderReadRefusedError(f"{path!r} leaves the folder.")
    if any(is_env_name(part) for part in parts):
        raise FolderReadRefusedError(f"{path!r} is a .env file, which can hold secrets, so it is never read.")
    full = base
    for part in parts:
        full = full / part
        # The listing leaves every link out, so a read never goes through one either.
        if full.is_symlink():
            raise FolderReadRefusedError(f"{path!r} goes through a link, which is never followed.")
    if not full.is_file():
        raise DomainError("connectors.not_found", status=404, provider=_FOLDER_LABEL)
    return "/".join(parts)


def read_folder_bytes(
    root: str | Path, path: str, limit: int, files: Collection[str] | None = None
) -> tuple[bytes, bool]:
    """Read the raw bytes of one file of a local folder, with the checks of :func:`read_folder_text`.

    Args:
        root: The folder's absolute path.
        path: The file path from the folder root.
        limit: Most bytes to return.
        files: The folder's full listing of files, or ``None`` to check only
            this path with :func:`is_listed_file`, without a walk of the folder.

    Returns:
        The bytes and whether they were cut at ``limit``.

    Raises:
        FolderReadRefusedError: See :func:`folder_root` and :func:`_folder_file`.
        DomainError: ``connectors.not_found`` when no file is there, or the listing leaves it out.
        OSError: When the file cannot be read, or became a link or a non-regular file since the check.
    """
    base = folder_root(root)
    rel = _folder_file(base, path)
    # Only what the run would copy is readable, so a gitignored or skipped file stays out (SKY-990's filter).
    listed = is_listed_file(base, rel) if files is None else rel in files
    if not listed:
        raise DomainError("connectors.not_found", status=404, provider=_FOLDER_LABEL)
    # The checks above can race a swap on disk; open_no_follow walks each part again without following links.
    with open_no_follow(base, rel) as handle:
        content = handle.read(limit + 1)
    return content[:limit], len(content) > limit


def read_folder_text(root: str | Path, path: str, limit: int, files: Collection[str]) -> tuple[str, bool]:
    """Read one text file of a local folder, like a host's ``read_text_file``.

    Args:
        root: The folder's absolute path.
        path: The file path from the folder root.
        limit: Most bytes to return.
        files: The folder's full listing of files.

    Returns:
        The text (bad UTF-8 replaced) and whether it was cut at ``limit``.

    Raises:
        FolderReadRefusedError: See :func:`folder_root` and :func:`_folder_file`.
        DomainError: ``connectors.not_found`` when no file is there, or the listing leaves it out.
        OSError: When the file cannot be read, or became a link or a non-regular file since the check.
    """
    content, cut = read_folder_bytes(root, path, limit, files)
    return content.decode("utf-8", errors="replace"), cut


class LocalFolderBrowser(RepoBrowser):
    """A local folder, browsable by the agent's tools like a repository; it is never written.

    Only in desktop local mode, and only under the chosen folder. ``branch``
    holds the folder's ``folder_source_id``, the id the run pins as its
    commit, so draft files record it as their base.
    """

    def __init__(self, root: str | Path, name: str | None = None) -> None:
        """List the folder and hash its files.

        Args:
            root: The folder's absolute path.
            name: The path that the agent sees, when ``root`` is a copy of the user's folder.

        Raises:
            FolderReadRefusedError: See :func:`folder_root`, and when the files sum past ``LOCAL_FOLDER_READ_BYTES``.
            FolderTreeError: When the folder cannot be listed.
        """
        base = folder_root(root)
        # The cut walk is a prefix of the full one, so one full walk gives the tree, the id and the reads.
        full, _ = folder_entries(base, None)
        # Hashing reads every byte, so a folder too large to read is refused before the first read.
        if sum(int(e.get("size", 0)) for e in full) > LOCAL_FOLDER_READ_BYTES:
            raise FolderReadRefusedError(
                f"The folder holds more than {LOCAL_FOLDER_READ_BYTES / 1024**3:g} GB of files, "
                "which is more than the setup agent can read. Ask the user to pick a smaller folder."
            )
        entries, truncated = full[:FOLDER_ENTRIES_MAX], len(full) > FOLDER_ENTRIES_MAX
        super().__init__(
            token=None,
            repository=name or str(base),
            branch=folder_source_id(base, full),
            editable_paths=[],
            entries=entries,
            truncated=truncated,
            provider=LOCAL_REPO_PROVIDER,
        )
        self.root = base
        # Reads check the full list; only the tree the agent sees is cut.
        self._files = {str(e["path"]) for e in full if e.get("type") == "file"}

    def _read_text(self, path: str, limit: int) -> tuple[str, bool]:
        """Read one file of the folder from disk.

        Args:
            path: File path from the folder root.
            limit: Most bytes to return.

        Returns:
            The text and whether it was cut at ``limit``.
        """
        return read_folder_text(self.root, path, limit, self._files)

    def _file_state(self, path: str) -> tuple[int, ...] | None:
        """Take what changes on disk when a file changes.

        Args:
            path: File path from the folder root.

        Returns:
            The state, or ``None`` when the read itself could not open the file.
        """
        try:
            # Opened as the read opens it: a parent folder that became a link must not give the old file's state.
            with open_no_follow(self.root, path) as handle:
                stat = os.fstat(handle.fileno())
        except (OSError, ValueError):
            return None
        # A tool can put the size and the modified time back, but not the inode's change time.
        return (stat.st_dev, stat.st_ino, stat.st_mode, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)

    def read_repo_file(self, path: str, start_line: int = 1, limit: int | None = None) -> RepoRead:
        """Read one part of one file; an early read counts only while the file on disk stays the same.

        Args:
            path: File path from the folder root, exactly as the tree shows it.
            start_line: The first line of the part, counted from 1.
            limit: The most lines of the part.

        Returns:
            See :meth:`RepoBrowser.read_repo_file`.
        """
        if guessing():
            clean = path.strip().strip("/")
            before = self._file_state(clean)
            # The user, another chat or a command that still runs can change the file with no sign in this turn.
            check_on_use(lambda: before is not None and self._file_state(clean) == before)
        return super().read_repo_file(path, start_line, limit)

    def _header(self) -> str:
        """Name the folder on the summary's first line.

        Returns:
            The folder, and that it has no branch, pull request or host link.
        """
        return f"Local folder {self.repository}. It has no branch, no pull request and no host link."

    def _cut_note(self) -> str:
        """Say that the tree is incomplete.

        Returns:
            The note for a folder past :data:`FOLDER_ENTRIES_MAX` entries.
        """
        return f"The folder has more than {FOLDER_ENTRIES_MAX} entries, so some files are missing above."


class RepoCheckoutError(RuntimeError):
    """A repository checkout that cannot go into a chat's workspace; the message is safe to show."""

    def __init__(self, message: str, *, permanent: bool = False) -> None:
        """Keep the message, and whether a new download of the same ref fails the same way.

        Args:
            message: The reason, safe to show.
            permanent: True for a ref that is above a size or entry limit.
        """
        super().__init__(message)
        self.permanent = permanent


def fetch_repo_tarball(token: str | None, repository: str, ref: str | None, no_token: NoToken | None = None) -> bytes:
    """Download one ref of a GitHub repository as a gzip tar archive.

    The download runs in the backend. GitHub redirects it to a signed
    ``codeload`` link, and the HTTP client drops the token on that redirect.

    Args:
        token: The caller's GitHub token; None reads a public repository.
        repository: The repository as ``owner/name``.
        ref: The branch or commit; empty for the default branch.
        no_token: Why ``token`` is None.

    Returns:
        The archive's bytes.

    Raises:
        RepoCheckoutError: The download failed, or the archive is above :data:`REPO_TARBALL_BYTES`.
    """
    ref = (ref or "").strip()
    try:
        owner, name = github._split_repo(repository)
        # A branch name may hold slashes; encoded, it stays one path segment.
        url = f"{github._repo_url(owner, name)}/tarball" + (f"/{quote(ref, safe='')}" if ref else "")
        data, truncated = transport.download(
            url, provider=github.PROVIDER, headers=github._headers(token), max_bytes=REPO_TARBALL_BYTES
        )
    except DomainError as exc:
        # A 404 is not permanent: the ref can be pushed, or access granted, later in the chat.
        wanted = f"{repository} at {ref or 'its default branch'}"
        raise RepoCheckoutError(
            failure_text(exc, f"GitHub did not send {wanted}.", f"download {wanted}", no_token=no_token)
        ) from exc
    if truncated:
        raise RepoCheckoutError(
            f"{repository} is larger than {REPO_TARBALL_BYTES // 1024**2} MB compressed, "
            "so it is too large for the chat workspace.",
            permanent=True,
        )
    return data


def checkout_tarball(data: bytes, *, links: bool = False) -> bytes:
    """Make a clean archive of a GitHub tarball's files for the chat workspace.

    The archive's top folder (``<owner>-<repo>-<sha>/``) goes, so the files
    unpack straight into ``repo/``. Only folders and regular files stay: a
    link, a device or a path that leaves the folder is dropped, so the
    unpacked checkout can never point outside the workspace.

    Args:
        data: The gzip tar archive from GitHub.
        links: Whether symbolic links stay too, as they are. Only for an archive that
            nothing outside a cloud sandbox unpacks, because a link can point anywhere.

    Returns:
        A gzip tar archive of the kept folders and files.

    Raises:
        RepoCheckoutError: The archive is not readable, holds more than
            :data:`FOLDER_ENTRIES_MAX` entries, or its unpacked stream passes
            :data:`REPO_CHECKOUT_BYTES`.
    """
    out = io.BytesIO()
    entries = 0
    try:
        with (
            tarfile.open(fileobj=io.BytesIO(data), mode="r|gz") as source,
            tarfile.open(fileobj=out, mode="w:gz", compresslevel=1) as target,
        ):
            while (member := source.next()) is not None:
                # A stream read keeps every member it read; a hostile archive of empty entries would fill memory.
                source.members.clear()
                entries += 1
                if entries > FOLDER_ENTRIES_MAX:
                    raise RepoCheckoutError(
                        f"The repository has more than {FOLDER_ENTRIES_MAX} entries, "
                        "so it is too large for the chat workspace.",
                        permanent=True,
                    )
                # The offset counts headers, folders and dropped members too, not only the kept files.
                if source.offset > REPO_CHECKOUT_BYTES:
                    raise RepoCheckoutError(
                        f"The repository holds more than {REPO_CHECKOUT_BYTES / 1024**3:g} GB of files, "
                        "so it is too large for the chat workspace.",
                        permanent=True,
                    )
                parts = PurePosixPath(member.name).parts
                if len(parts) < 2 or member.name.startswith("/") or ".." in parts:
                    continue
                if not (member.isdir() or member.isfile() or (links and member.issym())):
                    continue
                info = tarfile.TarInfo("/".join(parts[1:]))
                info.mtime = member.mtime
                if member.issym():
                    if len(member.linkname.encode("utf-8", "surrogateescape")) > _LINK_TARGET_BYTES:
                        continue
                    info.type, info.mode, info.linkname = tarfile.SYMTYPE, 0o777, member.linkname
                    target.addfile(info)
                    continue
                if member.isdir():
                    info.type, info.mode = tarfile.DIRTYPE, 0o755
                    target.addfile(info)
                    continue
                info.size, info.mode = member.size, 0o755 if member.mode & 0o111 else 0o644
                target.addfile(info, source.extractfile(member))
    except (tarfile.TarError, OSError, EOFError, zlib.error) as exc:
        raise RepoCheckoutError("The repository archive from GitHub is not readable.") from exc
    # With no buffer view open, CPython hands over the buffer itself here, not a copy.
    return out.getvalue()


def checkout_gaps(archive: bytes, token: str | None, repository: str, commit: str, username: str) -> list[str]:
    """List the paths where a checkout archive does not hold what its commit holds.

    GitHub's archive has no submodules and no ``export-ignore`` files, and it
    writes other bytes for ``export-subst`` and some line-ending rules. A
    change on such a path does not apply to the commit.

    Args:
        archive: The archive from :func:`checkout_tarball` with its links.
        token: The caller's GitHub token; None reads a public repository.
        repository: The repository as ``owner/name``.
        commit: The commit of the archive.
        username: The chat's owner, who waits while another of their chats runs git.

    Returns:
        The paths that are missing or different, sorted.

    Raises:
        RepoFetchError: The commit cannot be read.
    """
    with git_turn(username):
        tree = commit_files(repository, commit, token)
    same: set[str] = set()
    extra: set[str] = set()
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        for member in tar:
            if member.isdir():
                continue
            target = member.linkname.encode("utf-8", "surrogateescape") if member.issym() else None
            # Git names a blob by this SHA-1; it protects nothing here.
            digest = hashlib.sha1(
                b"blob %d\0" % (member.size if target is None else len(target)), usedforsecurity=False
            )
            if target is not None:
                digest.update(target)
            elif (source := tar.extractfile(member)) is not None:
                while chunk := source.read(1024**2):
                    digest.update(chunk)
            kind = "120000" if target is not None else "100755" if member.mode & 0o100 else "100644"
            mode, object_id = tree.get(member.name, ("", ""))
            # Very old commits have the mode 100664, which git reads as 100644.
            if (mode.replace("100664", "100644"), object_id) == (kind, digest.hexdigest()):
                same.add(member.name)
            else:
                extra.add(member.name)
    return sorted((set(tree) | extra) - same)


def checkout_fetcher(
    github_token: Callable[[], str | None] | None, repository: str, ref: str, *, links: bool = False
) -> Callable[[], bytes]:
    """Build the function that makes a chat's checkout archive of one GitHub ref.

    The token is read only when the function runs, in the backend, and goes
    only into the download's headers.

    Args:
        github_token: Returns the caller's GitHub token, or None; None when the caller cannot supply one.
        repository: The repository as ``owner/name``.
        ref: The branch or commit; empty for the default branch.
        links: Whether the archive keeps symbolic links, see :func:`checkout_tarball`.

    Returns:
        A function that returns the archive from :func:`checkout_tarball`.
    """

    def fetch() -> bytes:
        """Download the ref and keep only its folders, regular files and wanted links.

        Returns:
            The archive for the chat workspace.

        Raises:
            RepoCheckoutError: The download failed, or the archive is too large.
        """
        mac_git = git_access.method_for(github.PROVIDER)
        if mac_git is None:
            loaded = _checkout_token(github_token)
            return checkout_tarball(fetch_repo_tarball(loaded.token, repository, ref, loaded.no_token), links=links)
        # The Mac app fetches with the Mac's own git access, never a Skynet token (SKY-1249).
        try:
            commit = git_access.pin(mac_git, repository, ref)
            data = git_access.checkout_archive(mac_git, repository, commit, REPO_TARBALL_BYTES)
        except git_access.RepoTooLargeError as exc:
            raise RepoCheckoutError(str(exc), permanent=True) from exc
        except RepoFetchError as exc:
            raise RepoCheckoutError(str(exc)) from exc
        return checkout_tarball(data, links=links)

    return fetch


def _checkout_token(github_token: Callable[[], str | None] | None) -> LoadedToken:
    """Read the caller's GitHub token for a checkout, or why there is none.

    Args:
        github_token: Returns the caller's GitHub token, or None; None when the caller cannot supply one.

    Returns:
        The token, or the reason. GitHub serves a public repository without a token (SKY-568).
    """
    loaded = load_token(github_token)
    if loaded.failure is not None:
        logger.info("Chat checkout cannot load the GitHub token: %s", type(loaded.failure).__name__)
    return loaded


def checkout_commit(github_token: Callable[[], str | None] | None, repository: str, ref: str) -> str:
    """Pin a checkout's ref to the commit it is at now, as the read tools do each turn.

    Args:
        github_token: Returns the caller's GitHub token, or None; None when the caller cannot supply one.
        repository: The repository as ``owner/name``.
        ref: The branch or commit; empty for the default branch.

    Returns:
        The commit, or ``ref`` itself when it is a commit or GitHub does not answer.
    """
    if re.fullmatch(REPO_COMMIT_PATTERN, ref):
        return ref
    try:
        if (mac_git := git_access.method_for(github.PROVIDER)) is not None:
            return git_access.pin(mac_git, repository, ref)
        return repo_hosts.resolve_commit(github.PROVIDER, _checkout_token(github_token).token, repository, ref or None)
    except Exception as exc:  # the download then reports the failure in the command's note
        logger.info("Chat checkout cannot pin %s: %s", repository, type(exc).__name__)
        return ref
