"""Send a plain web chat's repository edits to GitHub as a draft pull request (SKY-1403).

The backend reads the edited files out of the chat's sandbox, compares them
with a fresh copy of the same commit, and builds a patch. The user approves
exactly that patch in the chat. Then the backend pushes it to a new branch
and opens the draft pull request. The sandbox never gets the GitHub token.

Everything the sandbox returns is untrusted: the agent's code runs there, so
it can answer any command as it likes. The checks here run on the received
bytes, and the approval card shows the result of git's own comparison.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import io
import logging
import os
import posixpath
import re
import subprocess
import tarfile
import tempfile
import tomllib
import unicodedata
from collections.abc import Callable, Iterable
from contextvars import ContextVar
from dataclasses import dataclass
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Any, cast

import dspy

from ...connectors.github_publish import RepoPublishError, open_pull_request, push_version, target_branch
from ...connectors.github_repo import RepoFetchError, github_token, resolve_commit
from ...models.blackbox import REPO_COMMIT_PATTERN
from ...sandbox import sync_bridge
from ...sandbox.environment import SandboxEnvironment
from ..optimization.blackbox.repo_constraints import CONSTRAINTS_FILE
from ..optimization.blackbox.repo_tree import MAX_PATCH_BYTES, patch_violations
from .attachment_sandbox import REPO_FOLDER, ChatCheckout, NoLiveCheckoutError, SandboxCommandRunner, held_chat_runner
from .chat_repo import PULL_REQUEST_TOOL
from .repo_browser import RepoCheckoutError, checkout_fetcher

logger = logging.getLogger(__name__)

MAX_CHANGED_FILES = 300
MAX_CHANGE_BYTES = 8 * 1024 * 1024
MAX_TITLE_CHARS = 200
MAX_BODY_CHARS = 20_000
# The approval card is one event of the chat stream, so it holds only the first part of a long diff.
MAX_SHOWN_DIFF_BYTES = 60_000

_LIST_BYTES = 32 * 1024 * 1024
# Each file adds a header and padding to its content in the tar archive.
_TAR_BYTES = MAX_CHANGE_BYTES + MAX_CHANGED_FILES * 4096 + 64 * 1024
# The sandbox's file reads are capped at 16 MiB, and base64 adds a third.
_PART_BYTES = 6 * 1024 * 1024
_READ_SECONDS = 180
_TOO_LARGE_EXIT = 73
_OUT = ".skynet-upload/changes"
_NO_GIT = r"\( -iname .git -prune \) -o"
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
# The first line, so a reader who does not scroll sees it.
_CUT_NOTICE = (
    f"DIFF TRUNCATED: only the first {MAX_SHOWN_DIFF_BYTES // 1000} KB of the diff show here. The pull request holds "
    "all of it.\n\n"
)
_TOO_LARGE = f"The changed files hold more than {MAX_CHANGE_BYTES // 1024**2} MB. Remove large files and try again."
_GONE = (
    f"The sandbox has no open copy of the repository and branch that this chat selects now, so there are no edits "
    f"to send. Edits from an earlier sandbox are gone. Tell the user, and make the edits again in {REPO_FOLDER}/."
)
_MOVING = "Skynet could not read the edited files from the sandbox. Stop running commands and try again."


class ChangeRefusedError(RuntimeError):
    """The edits cannot become a pull request; the text says why, for the agent and the user."""


@dataclass(frozen=True)
class PreparedChange:
    """The exact change that the approval card shows and an approval sends."""

    repository: str
    commit: str
    base: str
    branch: str
    patch: str
    title: str
    body: str
    # The card's text: where the change goes, each file with its counts and mode, and the text diff.
    detail: str
    # Whether the diff in ``detail`` stops before its end.
    truncated: bool = False


# The approval gate sets the change it showed, so the tool can send nothing else.
approved_change: ContextVar[PreparedChange | None] = ContextVar("approved_change", default=None)


def _read_out(env: SandboxEnvironment, producer: str, limit: int, too_large: str) -> bytes:
    """Run a command in the sandbox and read its standard output as bytes.

    Args:
        env: The chat's sandbox.
        producer: The shell command that writes the bytes.
        limit: The most bytes to accept.
        too_large: The refusal when there are more.

    Returns:
        The bytes.

    Raises:
        ChangeRefusedError: When the output is too large or the command failed.
    """
    command = (
        f"rm -rf {_OUT} && mkdir -p {_OUT} && ( {producer}\n) > {_OUT}/raw || exit 1;"
        f' [ "$(wc -c < {_OUT}/raw)" -le {limit} ] || {{ rm -rf {_OUT}; exit {_TOO_LARGE_EXIT}; }};'
        f" split -b {_PART_BYTES} -a 4 {_OUT}/raw {_OUT}/part. || exit 1;"
        f' n=0; for p in {_OUT}/part.*; do [ -f "$p" ] || continue;'
        f' base64 < "$p" > {_OUT}/$n.b64 || exit 1; n=$((n+1)); done; echo "$n"'
    )
    result = sync_bridge.run(partial(env.exec, command, timeout_sec=_READ_SECONDS))
    if result.exit_code == _TOO_LARGE_EXIT:
        raise ChangeRefusedError(too_large)
    count = result.stdout.strip()
    if not result.ok or not re.fullmatch(r"[0-9]{1,3}", count) or int(count) > limit // _PART_BYTES + 1:
        raise ChangeRefusedError(_MOVING)
    data = bytearray()
    for index in range(int(count)):
        text = sync_bridge.run(partial(env.download_file, f"{_OUT}/{index}.b64"))
        if text is None:
            raise ChangeRefusedError(_MOVING)
        try:
            data += base64.b64decode(text)
        except (binascii.Error, ValueError) as error:
            raise ChangeRefusedError(_MOVING) from error
        if len(data) > limit:
            raise ChangeRefusedError(too_large)
    return bytes(data)


def _names(data: bytes) -> set[str]:
    """Read the NUL-separated paths that ``find .`` printed.

    Args:
        data: The output.

    Returns:
        The paths, relative to the repository.
    """
    return {name.decode("utf-8", "surrogateescape").removeprefix("./") for name in data.split(b"\0") if name}


def _box_files(env: SandboxEnvironment) -> tuple[dict[str, tuple[str, bool]], set[str]]:
    """List the edited copy's files with their digests, and its links.

    Args:
        env: The chat's sandbox.

    Returns:
        Each file's SHA-256 and whether it is executable, and the paths that are neither file nor folder.
    """
    too_many = "The repository folder holds too many files to compare. Remove generated files and try again."
    # A folder the find cannot read would look like deleted files, so its failure must stop the read.
    enter = f"[ -d {REPO_FOLDER} ] && [ ! -L {REPO_FOLDER} ] && cd {REPO_FOLDER}"
    listed = f'names="$PWD/{_OUT}/names"; {enter} && find . {_NO_GIT} -type f -print0 > "$names"'
    digests = _read_out(env, f'{listed} && xargs -0 -r sha256sum -z < "$names"', _LIST_BYTES, too_many)
    executable = _names(
        _read_out(env, f"{enter} && find . {_NO_GIT} -type f -perm -100 -print0", _LIST_BYTES, too_many)
    )
    links = _names(_read_out(env, f"{enter} && find . {_NO_GIT} ! -type f ! -type d -print0", _LIST_BYTES, too_many))
    files: dict[str, tuple[str, bool]] = {}
    for line in digests.decode("utf-8", "surrogateescape").split("\0"):
        if not line:
            continue
        match = re.fullmatch(r"([0-9a-f]{64}) [ *](.+)", line, re.DOTALL)
        if match is None:
            raise ChangeRefusedError(_MOVING)
        name = match[2].removeprefix("./")
        files[name] = (match[1], name in executable)
    return files, links


def _base_files(archive: bytes) -> dict[str, tuple[str, bool]]:
    """List the files of the commit's checkout archive with their digests.

    Args:
        archive: The gzip tar archive that the sandbox also got.

    Returns:
        Each file's SHA-256 and whether it is executable.
    """
    files: dict[str, tuple[str, bool]] = {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        for member in tar:
            if (source := tar.extractfile(member) if member.isfile() else None) is not None:
                digest = hashlib.file_digest(cast(Any, source), "sha256").hexdigest()
                files[member.name] = (digest, bool(member.mode & 0o100))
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
            if member.name not in paths or (source := tar.extractfile(member)) is None:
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
        raise ChangeRefusedError(
            f"'{path}' is part of a GitHub Actions workflow. This chat cannot change workflow or action files, "
            "because GitHub runs them with the repository's own secrets. Undo that change and try again."
        )


def _box_contents(env: SandboxEnvironment, paths: set[str]) -> dict[str, bytes]:
    """Read some files out of the edited copy.

    Args:
        env: The chat's sandbox.
        paths: The files, which :func:`_check_path` accepted.

    Returns:
        Each file's bytes.

    Raises:
        ChangeRefusedError: When the content is too large, or the sandbox sent anything but these regular files.
    """
    if not paths:
        return {}
    listing = ".skynet-upload/changes.list"
    sync_bridge.run(partial(env.upload_files, {listing: "".join(f"./{path}\n" for path in sorted(paths))}))
    data = _read_out(env, f"tar -C {REPO_FOLDER} --no-recursion -cf - -T {listing}", _TAR_BYTES, _TOO_LARGE)
    contents: dict[str, bytes] = {}
    total = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
            for member in tar:
                name = member.name.removeprefix("./")
                # A sparse file states any size it likes, so the size counts before the read.
                total += member.size
                if name not in paths or name in contents or not member.isreg():
                    raise ChangeRefusedError(_MOVING)
                if total > MAX_CHANGE_BYTES:
                    raise ChangeRefusedError(_TOO_LARGE)
                source = tar.extractfile(member)
                contents[name] = source.read() if source is not None else b""
    except (tarfile.TarError, OSError, ValueError, EOFError) as error:
        raise ChangeRefusedError(_MOVING) from error
    if set(contents) != paths:
        raise ChangeRefusedError(_MOVING)
    return contents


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
    configured = ("core.autocrlf=false", "core.safecrlf=false", "core.fileMode=true")
    with tempfile.TemporaryFile() as output:
        result = subprocess.run(
            ["git", *(part for setting in configured for part in ("-c", setting)), *arguments],
            cwd=root,
            env={
                "PATH": os.environ.get("PATH", os.defpath),
                "HOME": str(root),
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CEILING_DIRECTORIES": str(root.parent),
            },
            input=stdin,
            stdout=output,
            stderr=subprocess.DEVNULL,
            timeout=_READ_SECONDS,
            check=False,
        )
        output.seek(0)
        text = output.read(limit + 1)
    if result.returncode not in accept:
        logger.warning("git %s failed for a chat's change with exit code %s", arguments[0], result.returncode)
        raise ChangeRefusedError("Skynet could not compare the edited files with the repository.")
    if len(text) > limit and not cut:
        raise ChangeRefusedError("The change is too large to compare. Remove large files and try again.")
    return text


def _write(root: Path, files: dict[str, bytes], executable: set[str]) -> None:
    """Write checked paths into a temporary folder.

    Args:
        root: The folder.
        files: Each path's bytes.
        executable: The paths that get the executable bit.
    """
    for path, data in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(0o755 if path in executable else 0o644)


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
    with tempfile.TemporaryDirectory(prefix="skynet-chat-ignore-") as folder:
        root = Path(folder)
        _git(root, "init", "--quiet")
        _write(root, rules, set())
        # Without the "./", git reads a name that starts with a colon as a pattern.
        names = _nul(f"./{path}" for path in paths)
        # Git exits with 1 when it ignores none of them.
        return _names(_git(root, "check-ignore", "-z", "--stdin", "--no-index", stdin=names, accept=(0, 1)))


def _build_patch(
    base: dict[str, bytes], edited: dict[str, bytes], changed: set[str], executable: tuple[set[str], set[str]]
) -> tuple[str, str, bool]:
    """Build the change's patch, and the text that shows it, with git.

    Args:
        base: The commit's version of the changed files and of every ``.gitattributes`` file.
        edited: The sandbox's version of the files that still exist.
        changed: The changed paths, deleted ones included.
        executable: The executable paths of the commit, and of the edited copy.

    Returns:
        The patch, the card's text, and whether that text stops before the end of the diff.

    Raises:
        ChangeRefusedError: When git sees no change, or a changed file is in Git LFS.
    """
    with tempfile.TemporaryDirectory(prefix="skynet-chat-change-") as folder:
        root = Path(folder)
        _git(root, "init", "--quiet")
        _write(root, base, executable[0])
        _git(root, "add", "--force", "--all")
        old = _git(root, "write-tree").decode().strip()
        for path in changed & set(base):
            (root / path).unlink()
            for parent in PurePosixPath(path).parents:
                # A file can take the place of its old folder.
                if parent.name and not any((root / parent).iterdir()):
                    (root / parent).rmdir()
        _write(root, edited, executable[1])
        _git(root, "add", "--force", "--all")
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
    shown = []
    for row, path in zip(status[::2], status[1::2], strict=False):
        before, after, _, _, kind = row.removeprefix(":").split(" ")
        added, removed = lines.get(path, ("0", "0"))
        counts = "(binary)" if added == "-" else f"+{added} -{removed}"
        mode = ""
        if kind[:1] == "M" and before != after:
            mode = f"  mode {before} \u2192 {after}"
        elif kind[:1] == "A" and after == "100755":
            mode = f"  mode {after}"
        if mode and after == "100755":
            mode += " (executable)"
        # The marks keep a path with right-to-left letters in one readable piece.
        shown.append(f"{kind[:1]}  \u2066{path}\u2069  {counts}{mode}")
    truncated = len(text) > MAX_SHOWN_DIFF_BYTES
    body = _visible(text[:MAX_SHOWN_DIFF_BYTES].decode("utf-8", "replace")).rstrip("\n")
    return patch, "\n".join(shown) + f"\n\n{body}", truncated


def _compare(env: SandboxEnvironment, checkout: ChatCheckout, *, archive: bytes) -> tuple[str, str, bool]:
    """Compare the edited copy with its commit.

    Args:
        env: The chat's sandbox.
        checkout: The copy's repository, branch and commit.
        archive: The commit's checkout archive, downloaded again by the backend.

    Returns:
        The patch, the card's text, and whether that text stops before the end of the diff.

    Raises:
        ChangeRefusedError: When the edits cannot be sent.
    """
    base = _base_files(archive)
    files, links = _box_files(env)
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

    changed_rules = attribute_files(edited | new)
    for path in changed_rules:
        _check_path(path)
    if len(changed_rules) > MAX_CHANGED_FILES:
        raise ChangeRefusedError(f"The change has more than {MAX_CHANGED_FILES} files.")
    base_rules = _base_contents(archive, attribute_files(base))
    kept_rules = {path: data for path, data in base_rules.items() if path in files} | _box_contents(env, changed_rules)
    ignores = {path: data for path, data in kept_rules.items() if path.endswith(".gitignore")}
    unseen = new | (links - set(base))
    ignored = _ignored(ignores, {path for path in unseen if "\0" not in path})
    new -= ignored
    if kept_links := sorted(links - ignored):
        raise ChangeRefusedError(
            f"'{kept_links[0]}' is a link or a special file. This chat can send only regular files. Remove it."
        )
    changed = edited | new | (set(base) - set(files))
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
    patch, shown, truncated = _build_patch(
        attributes | _base_contents(archive, changed),
        _box_contents(env, changed & set(files)),
        changed,
        ({path for path, (_, runs) in base.items() if runs}, {path for path, (_, runs) in files.items() if runs}),
    )
    if problems := patch_violations(patch, ["."], protected_paths=protected):
        raise ChangeRefusedError(problems[0])
    return patch, shown, truncated


def prepare_change(engine: Any, username: str, conversation_id: str, arguments: dict[str, Any]) -> PreparedChange:
    """Build the change that the approval card shows, from the chat's open sandbox.

    Args:
        engine: The SQLAlchemy engine of the connector vault.
        username: The chat's owner; only this user's own GitHub connection is used.
        conversation_id: The stored chat.
        arguments: The tool call's title and body.

    Returns:
        The change to approve.

    Raises:
        ChangeRefusedError: When there is nothing to send, or it cannot be sent.
    """
    title = " ".join(str(arguments.get("title") or "").split())
    body = str(arguments.get("body") or "").strip()
    if not title or len(title) > MAX_TITLE_CHARS or len(body) > MAX_BODY_CHARS:
        raise ChangeRefusedError(
            f"Give a title of at most {MAX_TITLE_CHARS} characters and a body of at most {MAX_BODY_CHARS}."
        )
    runner = held_chat_runner(conversation_id)
    if not isinstance(runner, SandboxCommandRunner):
        raise ChangeRefusedError(_GONE)
    try:
        checkout = runner.read_checkout(lambda _env, held: held)
        token = github_token(engine, username)
        branch = None if re.fullmatch(REPO_COMMIT_PATTERN, checkout.ref) else checkout.ref or None
        base = target_branch(token, checkout.repository, branch)
        # The branch can be gone since the copy, and GitHub refuses a pull request into it only after the push.
        resolve_commit(token, checkout.repository, base)
        archive = checkout_fetcher(lambda: token, checkout.repository, checkout.commit)()
        patch, shown, truncated = runner.read_checkout(partial(_compare, archive=archive))
    except NoLiveCheckoutError as error:
        raise ChangeRefusedError(_GONE) from error
    except (RepoFetchError, RepoCheckoutError) as error:
        raise ChangeRefusedError(str(error)) from error
    digest = hashlib.sha256(f"{checkout.commit}\n{patch}".encode()).hexdigest()[:12]
    head = f"skynet/chat-{digest}"
    return PreparedChange(
        repository=checkout.repository,
        commit=checkout.commit,
        base=base,
        branch=head,
        patch=patch,
        title=title,
        body=body,
        detail=f"{_CUT_NOTICE if truncated else ''}{checkout.repository}\n{head} \u2192 {_visible(base)}\n\n{shown}",
        truncated=truncated,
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
        return _MOVING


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
        push_version(change.repository, change.commit, change.patch, change.branch, change.title, token)
        pushed = True
        pull = open_pull_request(
            token,
            change.repository,
            head=change.branch,
            base_branch=change.base,
            title=change.title,
            body=change.body,
        )
    except (RepoFetchError, RepoPublishError) as error:
        where = f" The edits are on the branch {change.branch}." if pushed else ""
        return {"error": f"{error}{where}"}
    return {"url": pull.url, "number": pull.number, "branch": pull.branch, "base": change.base, "draft": pull.draft}


def pull_request_tool(engine: Any, username: str) -> dspy.Tool:
    """Build the tool that sends the chat's edits to GitHub.

    Args:
        engine: The SQLAlchemy engine of the connector vault.
        username: The chat's owner.

    Returns:
        The tool; the approval gate prepares its change and asks in every mode.
    """

    async def open_draft_pull_request(title: str, body: str = "") -> dict[str, Any]:
        """Send the approved change.

        Args:
            title: Not used here: the approved change holds it.
            body: Not used here: the approved change holds it.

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
            f"Send every change in {REPO_FOLDER}/ to GitHub as a new branch and a draft pull request into the "
            "selected branch. The user sees the changed files and must approve first. Files that .gitignore names "
            "stay out. A later call sends all edits again, as a new pull request. Returns {url, number, branch, "
            "base, draft}, or {error}."
        ),
        arg_desc={
            "title": "The pull request's title, which is also the commit message.",
            "body": "The pull request's description in Markdown: what changed and why, and how it was tested.",
        },
    )


__all__ = [
    "ChangeRefusedError",
    "PreparedChange",
    "approved_change",
    "prepare_change",
    "prepare_for_approval",
    "pull_request_tool",
]
