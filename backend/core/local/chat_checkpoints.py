"""File checkpoints of a local chat's folder, kept as hidden Git refs, to undo what an agent did to the files.

Ported from T3 Code (``CheckpointStore.ts``, ``GitVcsDriver.ts``), MIT License, Copyright (c) 2026 T3 Tools Inc.

A checkpoint is a commit of the working tree that no branch knows: tracked files and
untracked files that Git does not ignore. A folder below the repository root covers only itself.
Each populated submodule keeps its own checkpoint under the same ref name.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import os
import shutil
import subprocess
import tempfile
import uuid
from collections.abc import Generator, Iterable
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

from ..connectors.github_repo import RepoFetchError, git_command, git_environment, remove_tree, run_program

logger = logging.getLogger(__name__)

MAX_NEW_BYTES = 256 * 1024 * 1024
_TIMEOUT_SECONDS = 600
_REFS = "refs/skynet/checkpoints"
_GITLINK = "160000"
# Between a chat id and the name of the snapshot that a restore takes first.
_UNDO = "\nundo-"

# A server that a Git hook started inherits these, and they point git at another repository.
REPOSITORY_VARIABLES = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_COMMON_DIR",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_QUARANTINE_PATH",
    "GIT_NAMESPACE",
    "GIT_PREFIX",
    "GIT_LITERAL_PATHSPECS",
    "GIT_GLOB_PATHSPECS",
    "GIT_NOGLOB_PATHSPECS",
    "GIT_ICASE_PATHSPECS",
)
_IDENTITY = {
    "GIT_AUTHOR_NAME": "Skynet",
    "GIT_AUTHOR_EMAIL": "skynet@localhost",
    "GIT_COMMITTER_NAME": "Skynet",
    "GIT_COMMITTER_EMAIL": "skynet@localhost",
}
_SETTINGS = {
    "core.hooksPath": os.devnull,
    "core.fsmonitor": "false",
    "core.untrackedCache": "false",
    "core.longpaths": "true",
    "core.safecrlf": "false",
    # A folder in a project can pose as a bare repository whose settings run programs.
    "safe.bareRepository": "explicit",
    # Writes of the scratch index must not expire the shared index that the user's split index needs.
    "core.splitIndex": "false",
    "splitIndex.sharedIndexExpire": "never",
    # Otherwise git flags the entries it writes as unchanged, and hides later edits of them.
    "core.ignorestat": "false",
    # Git then drops the skip flag of each file that is on the disk, so its edits count.
    "sparse.expectFilesOutsideOfPatterns": "false",
    # Submodules restore from their own checkpoints; git would move their HEAD instead.
    "submodule.recurse": "false",
    "maintenance.auto": "false",
    "gc.auto": "0",
    "core.fsync": "objects,reference",
    "core.fsyncMethod": "batch",
}


class CheckpointError(Exception):
    """A checkpoint that git could not save, read or restore."""


@dataclass(frozen=True)
class _Repo:
    """A folder in a Git working tree, with the environment that keeps git from running the user's programs."""

    cwd: Path
    prefix: str
    env: dict[str, str]


def _run(
    cwd: Path, env: dict[str, str], arguments: Iterable[str], data: bytes | None = None
) -> subprocess.CompletedProcess[bytes]:
    """Run git in a folder.

    Args:
        cwd: The folder.
        env: The whole environment.
        arguments: The git arguments.
        data: The standard input.

    Returns:
        The ended command.

    Raises:
        CheckpointError: When git is missing or takes too long.
    """
    try:
        # Only the program: the Windows settings of ``git_command`` replace the user's own line endings and links.
        argv = [git_command()[0], "-C", str(cwd), *arguments]
        return run_program(argv, timeout=_TIMEOUT_SECONDS, env=env, input=data or b"")
    except (OSError, RepoFetchError, subprocess.TimeoutExpired) as error:
        raise CheckpointError(f"Git did not run: {error}") from error


def _git(repo: _Repo, *arguments: str, data: bytes | None = None, ok: tuple[int, ...] = (0,)) -> bytes:
    """Run a git command that must work.

    Args:
        repo: The folder.
        *arguments: The git arguments.
        data: The standard input.
        ok: The exit codes that are no failure.

    Returns:
        The standard output.

    Raises:
        CheckpointError: When the command fails.
    """
    result = _run(repo.cwd, repo.env, arguments, data)
    if result.returncode not in ok:
        detail = result.stderr.decode(errors="replace").strip()[-2000:]
        raise CheckpointError(f"git {arguments[0]} failed: {detail or f'exit code {result.returncode}'}")
    return result.stdout


def _names(output: bytes) -> list[str]:
    """Split the output of a ``-z`` command.

    Args:
        output: The output.

    Returns:
        The names.
    """
    return [os.fsdecode(name) for name in output.split(b"\0") if name]


def _stdin(names: Iterable[str]) -> bytes:
    """Write names for a command that reads them with ``-z``.

    Args:
        names: The names.

    Returns:
        The standard input.
    """
    return b"".join(os.fsencode(name) + b"\0" for name in names)


def _with_settings(env: dict[str, str], settings: dict[str, str]) -> dict[str, str]:
    """Add git settings to an environment, after the ones that it already has.

    Args:
        env: The environment.
        settings: Setting name to value.

    Returns:
        The new environment.
    """
    try:
        count = int(env.get("GIT_CONFIG_COUNT") or 0)
    except ValueError:
        count = 0
    added = {}
    for index, (name, value) in enumerate(settings.items(), count):
        added |= {f"GIT_CONFIG_KEY_{index}": name, f"GIT_CONFIG_VALUE_{index}": value}
    return {**env, **added, "GIT_CONFIG_COUNT": str(count + len(settings))}


def _open(cwd: Path) -> _Repo | None:
    """Find the repository of a folder.

    Args:
        cwd: The folder.

    Returns:
        The folder in its repository, or ``None`` when it is in no working tree.

    Raises:
        CheckpointError: When git does not run.
    """
    if not cwd.is_dir():
        return None
    cwd = cwd.resolve()
    inherited = {name: value for name, value in os.environ.items() if name not in REPOSITORY_VARIABLES}
    prompts = {"GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "", "SSH_ASKPASS": ""}
    env = _with_settings(git_environment({**inherited, **prompts, **_IDENTITY}), _SETTINGS)
    inside = _run(cwd, env, ["rev-parse", "--is-inside-work-tree"])
    if inside.returncode != 0 or inside.stdout.strip() != b"true":
        return None
    repo = _Repo(cwd, "", env)
    # Git 2.54 also runs hooks that the settings name, and ``core.hooksPath`` does not stop those.
    hooks = _names(_git(repo, "config", "-z", "--name-only", "--get-regexp", r"^hook\.", ok=(0, 1)))
    off = {f"{name.rpartition('.')[0]}.enabled": "false" for name in hooks if name.count(".") > 1}
    prefix = os.fsdecode(_git(repo, "rev-parse", "--show-prefix").removesuffix(b"\n"))
    return _Repo(cwd, prefix, _with_settings(env, off))


def _required(cwd: Path) -> _Repo:
    """Find the repository of a folder that must have one.

    Args:
        cwd: The folder.

    Returns:
        The folder in its repository.

    Raises:
        CheckpointError: When the folder is in no working tree.
    """
    repo = _open(cwd)
    if repo is None:
        raise CheckpointError("The folder is not in a Git repository.")
    return repo


def _git_path(repo: _Repo, name: str) -> Path:
    """Find a file of the repository's own data.

    Args:
        repo: The folder.
        name: The file's name for git, for example ``index``.

    Returns:
        The path; it can be missing.
    """
    return repo.cwd / os.fsdecode(_git(repo, "rev-parse", "--git-path", name).removesuffix(b"\n"))


def _submodules(repo: _Repo) -> dict[str, _Repo]:
    """List the submodules below the folder that have their own files on the disk.

    Args:
        repo: The folder.

    Returns:
        Path below the folder to the submodule.
    """
    found = {}
    for entry in _names(_git(repo, "ls-files", "--stage", "-z", "--", ".")):
        mode, _, path = entry.partition("\t")
        folder = repo.cwd / path
        # Behind a link, or without its own ``.git``, git works on some other repository.
        if mode.startswith(_GITLINK) and (folder / ".git").exists() and folder.resolve() == folder:
            submodule = _open(folder)
            if submodule is not None and submodule.prefix == "":
                found[path] = submodule
    return found


def _chat_refs(chat_id: str) -> str:
    """Give the start of a chat's ref names.

    Args:
        chat_id: The chat.

    Returns:
        The ref folder, with a slash at the end.
    """
    encoded = base64.urlsafe_b64encode(chat_id.encode()).decode().rstrip("=")
    return f"{_REFS}/{encoded}/turn/"


def _saved(repo: _Repo, chat_id: str) -> dict[int, str]:
    """List a chat's checkpoints.

    Args:
        repo: The folder.
        chat_id: The chat.

    Returns:
        Turn to commit.
    """
    lines = _git(repo, "for-each-ref", "--format=%(objectname) %(refname)", _chat_refs(chat_id)).decode().splitlines()
    return {int(ref.rpartition("/")[2]): commit for commit, ref in (line.split(" ") for line in lines)}


def _commit(repo: _Repo, chat_id: str, turn: int) -> str:
    """Find the commit of a checkpoint.

    Args:
        repo: The folder.
        chat_id: The chat.
        turn: The turn.

    Returns:
        The commit.

    Raises:
        CheckpointError: When the checkpoint is missing.
    """
    commit = _saved(repo, chat_id).get(turn)
    if commit is None:
        raise CheckpointError(f"There is no checkpoint for turn {turn}.")
    return commit


@contextlib.contextmanager
def _scratch(repo: _Repo) -> Generator[tuple[Path, _Repo]]:
    """Make a temporary index and object store, so a command cannot touch the user's own.

    Args:
        repo: The folder.

    Yields:
        The temporary folder and the repository that uses it.
    """
    # ``git gc`` deletes old folders with this start, so a crash leaves nothing forever.
    folder = Path(tempfile.mkdtemp(prefix="tmp_objdir-skynet-", dir=_git_path(repo, "objects")))
    try:
        objects = folder / "objects"
        (objects / "info").mkdir(parents=True)
        # Relative, because this file cannot name each folder that a disk can hold.
        (objects / "info" / "alternates").write_bytes(b"../..\n")
        paths = {"GIT_INDEX_FILE": str(folder / "index"), "GIT_OBJECT_DIRECTORY": str(objects)}
        yield folder, replace(repo, env={**repo.env, **paths})
    finally:
        remove_tree(folder)


def _publish(folder: Path) -> None:
    """Move the new objects of a temporary store into the repository.

    Args:
        folder: The folder of ``_scratch``.
    """
    objects = folder / "objects"
    files = [path for path in objects.glob("*/*") if path.parent.name != "info"]
    # Git finds a pack by its ``.idx``, so that file comes last.
    for path in sorted(files, key=lambda path: path.suffix == ".idx"):
        target = folder.parent / path.relative_to(objects)
        if not target.exists():
            target.parent.mkdir(exist_ok=True)
            path.replace(target)


def _seed_index(repo: _Repo, scratch: _Repo, sparse: bool) -> None:
    """Start the temporary index from the user's index, so git reads only the files that changed.

    The user's index also names files that Git ignores but the user added by force.

    Args:
        repo: The folder.
        scratch: The same folder with the temporary index.
        sparse: Whether this is a sparse checkout.
    """
    index = _git_path(repo, "index")
    if index.exists():
        copy = Path(scratch.env["GIT_INDEX_FILE"])
        shutil.copyfile(index, copy)
        # Git checks a file again when it is as new as the index, so the copy must not look newer.
        modified = int(index.stat().st_mtime)
        os.utime(copy, (modified, modified))
    elif _run(repo.cwd, repo.env, ["rev-parse", "--verify", "--quiet", "HEAD^{commit}"]).returncode == 0:
        _git(scratch, "read-tree", "HEAD")
    entries = [(entry[0], entry[2:]) for entry in _names(_git(scratch, "ls-files", "-v", "-z", "--", "."))]
    # These flags hide edits. In a sparse checkout, a file with the skip flag is absent on purpose.
    unchanged = [path for tag, path in entries if tag.islower()]
    _git(scratch, "update-index", "--no-assume-unchanged", "-z", "--stdin", data=_stdin(unchanged))
    skipped = [] if sparse else [path for tag, path in entries if tag in "Ss"]
    _git(scratch, "update-index", "--no-skip-worktree", "-z", "--stdin", data=_stdin(skipped))
    if repo.prefix:
        # A conflict elsewhere in the repository would stop the snapshot of this folder.
        lines = _names(_git(scratch, "ls-files", "--unmerged", "-z", "--", ":/"))
        conflicts = {path for path in (line.partition("\t")[2] for line in lines) if path.startswith("../")}
        _git(scratch, "update-index", "--force-remove", "-z", "--stdin", data=_stdin(conflicts))


def _stage_files(repo: _Repo, scratch: _Repo) -> None:
    """Put the files on the disk into the temporary index.

    Args:
        repo: The folder.
        scratch: The same folder with the temporary index.

    Raises:
        CheckpointError: When git cannot read the files, or ignores the whole folder.
    """
    sparse = _git(repo, "config", "--type=bool", "core.sparseCheckout", ok=(0, 1)).strip() == b"true"
    _seed_index(repo, scratch, sparse)
    outside = ["--sparse"] if sparse else []
    if repo.prefix:
        # A restore needs the ignore rules above the folder, to keep what they hid at this time.
        levels = range(1, repo.prefix.count("/") + 1)
        rules = ["../" * level + ".gitignore" for level in levels]
        if rules := [path for path in rules if (repo.cwd / path).is_file()]:
            _git(scratch, "add", "-f", *outside, "--", *rules)
        if _run(repo.cwd, repo.env, ["check-ignore", "--no-index", "-q", f"../{repo.cwd.name}"]).returncode == 0:
            if not _git(scratch, "ls-files", "-z", "--", "."):
                raise CheckpointError("Git ignores this folder, so it cannot have checkpoints.")
            _git(scratch, "add", "-u", *outside, "--", ".")
            return
    add = ["add", "-A", *outside]
    if _run(scratch.cwd, scratch.env, [*add, "--", "."]).returncode == 0:
        return
    # Git cannot record a new repository without a commit, or a file that it may not read.
    untracked = _names(_git(scratch, "ls-files", "--others", "--exclude-standard", "-z", "--", "."))
    empty = [
        path
        for path in untracked
        if path.endswith("/")
        and _run(repo.cwd / path, repo.env, ["rev-parse", "--verify", "--quiet", "HEAD^{commit}"]).returncode != 0
    ]
    _git(scratch, *add, "--ignore-errors", "--", ".", *(f":(exclude,literal){path}" for path in empty), ok=(0, 1))


def _capture_repo(repo: _Repo, chat_id: str, turn: int) -> None:
    """Save the files of one repository, and then those of its submodules.

    Args:
        repo: The folder.
        chat_id: The chat.
        turn: The turn.

    Raises:
        CheckpointError: When git cannot save the files, or they are too large.
    """
    with _scratch(repo) as (folder, scratch):
        _stage_files(repo, scratch)
        tree = _git(scratch, "write-tree").decode().strip()
        head = _git(repo, "rev-parse", "--verify", "--quiet", "HEAD^{commit}", ok=(0, 1)).decode().strip()
        parent = ["-p", head] if head else []
        commit = _git(scratch, "commit-tree", tree, *parent, "-m", "skynet checkpoint").decode().strip()
        size = sum(path.stat().st_size for path in folder.glob("objects/*/*"))
        # The first checkpoint has any size, else a folder with large new files never gets one.
        if size > MAX_NEW_BYTES and _saved(repo, chat_id):
            raise CheckpointError(f"This checkpoint needs more than {MAX_NEW_BYTES // 1024**2} MB of new data.")
        _publish(folder)
        _git(repo, "update-ref", f"{_chat_refs(chat_id)}{turn}", commit)
    for path, submodule in _submodules(repo).items():
        try:
            _capture_repo(submodule, chat_id, turn)
        except CheckpointError as error:
            # Without a checkpoint, a restore leaves the submodule as it is.
            logger.warning("No checkpoint of submodule %s: %s", path, error)
            _delete_refs(submodule, chat_id, [turn])


def _delete_refs(repo: _Repo, chat_id: str, turns: Iterable[int]) -> None:
    """Delete checkpoints of one repository.

    Args:
        repo: The folder.
        chat_id: The chat.
        turns: The turns; a missing one is no error.
    """
    commands = (part for turn in turns for part in (f"delete {_chat_refs(chat_id)}{turn}", ""))
    _git(repo, "update-ref", "--stdin", "-z", data=_stdin(commands))


def _ignored_then(repo: _Repo, commit: str, paths: list[str]) -> set[str]:
    """Find the files that Git ignored when the checkpoint was made.

    Such a file is not in the checkpoint, and may be older than it. Only the rules tell.

    Args:
        repo: The folder.
        commit: The checkpoint.
        paths: Files below the folder.

    Returns:
        The ignored ones.
    """
    with _scratch(repo) as (folder, scratch):
        _git(scratch, "read-tree", commit)
        rules = _git(scratch, "ls-files", "-z", "--", ":(top,glob,icase)**/.gitignore")
        if not rules:
            return set()
        tree = folder / "rules"
        tree.mkdir()
        _git(scratch, "checkout-index", "-z", "--stdin", f"--prefix={tree}/", data=rules)
        git_dir = os.fsdecode(_git(repo, "rev-parse", "--absolute-git-dir").removesuffix(b"\n"))
        # The ``./`` keeps a name that starts with a colon from being a pattern.
        start = f"./{repo.prefix}"
        ignored = _git(
            replace(scratch, cwd=tree),
            f"--git-dir={git_dir}",
            f"--work-tree={tree}",
            "check-ignore",
            "--no-index",
            "-z",
            "--stdin",
            data=_stdin(start + path for path in paths),
            ok=(0, 1),
        )
        return {name.removeprefix(start) for name in _names(ignored)}


def _deleted_then(repo: _Repo, commit: str) -> set[str]:
    """Find the files that HEAD had when the checkpoint was made, but the disk did not.

    Args:
        repo: The folder.
        commit: The checkpoint.

    Returns:
        Paths below the folder.
    """
    if _run(repo.cwd, repo.env, ["rev-parse", "--verify", "--quiet", f"{commit}^"]).returncode != 0:
        return set()
    diff = ("diff-tree", "-r", "--name-only", "--no-renames", "--no-ext-diff", "--diff-filter=D", "--relative", "-z")
    return set(_names(_git(repo, *diff, f"{commit}^", commit, "--", ".")))


def _made_since(path: Path, saved_at: int) -> bool:
    """Tell whether a file is surely newer than a checkpoint.

    Args:
        path: The file.
        saved_at: The second when the checkpoint was made.

    Returns:
        False also when the system does not know when the file was made.
    """
    try:
        return getattr(path.lstat(), "st_birthtime", 0) >= saved_at + 1
    except OSError:
        return False


def _delete_files(repo: _Repo, commit: str, paths: list[str]) -> tuple[list[str], list[str]]:
    """Delete files that the checkpoint lacks, and the folders that this empties.

    Args:
        repo: The folder.
        commit: The checkpoint.
        paths: Files below the folder.

    Returns:
        The files that stay because the checkpoint could not hold them, and the files that did not go.
    """
    ignored = _ignored_then(repo, commit, paths) if paths else set()
    if ignored:
        # What was already deleted then, the turn wrote again.
        ignored -= _deleted_then(repo, commit)
        # A rule file of the turn would go on hiding the turn's other files.
        saved_at = int(_git(repo, "show", "-s", "--format=%ct", commit))
        rules = {name for name in ignored if PurePosixPath(name).name.lower() == ".gitignore"}
        ignored -= {name for name in rules if _made_since(repo.cwd / name, saved_at)}
    kept, failed = [], []
    for name in paths:
        path = repo.cwd / name
        # The checkpoint also leaves out a file that nobody may read.
        if name in ignored or not (path.is_symlink() or os.access(path, os.R_OK)):
            kept.append(name)
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError:
            failed.append(name)
            continue
        with contextlib.suppress(OSError):
            for parent in path.relative_to(repo.cwd).parents[:-1]:
                (repo.cwd / parent).rmdir()
    return kept, failed


def _write_files(repo: _Repo, commit: str, *pathspec: str, data: bytes | None = None) -> None:
    """Write files of a checkpoint to the disk and to the index.

    Args:
        repo: The folder.
        commit: The checkpoint.
        *pathspec: The arguments that name the files.
        data: The standard input.
    """
    sparse = _git(repo, "config", "--type=bool", "core.sparseCheckout", ok=(0, 1)).strip() == b"true"
    flags = [] if sparse else ["--ignore-skip-worktree-bits"]
    _git(repo, "restore", "--source", commit, "--worktree", "--staged", *flags, *pathspec, data=data)


@contextlib.contextmanager
def _then_unstage(repo: _Repo, *pathspec: str, data: bytes | None = None) -> Generator[None]:
    """Make index entries as in HEAD after a restore, so it leaves nothing staged, also when it fails.

    Args:
        repo: The folder.
        *pathspec: The arguments that name the files.
        data: The standard input.

    Yields:
        Nothing.
    """
    try:
        yield
    except BaseException:
        # The first failure is the one to tell.
        with contextlib.suppress(CheckpointError):
            _git(repo, "reset", "--quiet", *pathspec, data=data)
        raise
    _git(repo, "reset", "--quiet", *pathspec, data=data)


def _restore_folder(repo: _Repo, commit: str) -> None:
    """Make the whole folder as it was at the checkpoint.

    Args:
        repo: The folder.
        commit: The checkpoint.

    Raises:
        CheckpointError: When a file cannot be written or deleted.
    """
    staged = _names(
        _git(
            repo,
            *("diff-index", "--cached", "--relative", "--no-renames", "--name-only", "--diff-filter=A", "-z"),
            *(commit, "--", "."),
        )
    )
    # Git deletes a staged file that the checkpoint lacks, also one that was only ignored then. Not
    # staged, it goes through the checks below. New ignore rules must go first, or they hide new files.
    staged = [path for path in staged if PurePosixPath(path).name.lower() != ".gitignore"]
    if staged:
        # The turn wrote these again, so Git may delete them.
        gone = _deleted_then(repo, commit)
        staged = [path for path in staged if path not in gone]
    with _then_unstage(repo, "--", "."):
        _git(repo, "update-index", "--force-remove", "-z", "--stdin", data=_stdin(staged))
        if _git(repo, "ls-files", "--cached", f"--with-tree={commit}", "-z", "--", "."):
            _write_files(repo, commit, "--", ".")
            # Git also deletes the folder itself with its last tracked file.
            repo.cwd.mkdir(parents=True, exist_ok=True)
        done: set[str] = set()
        failed: list[str] = []
        while True:
            untracked = _names(_git(repo, "ls-files", "--others", "--exclude-standard", "-z", "--", "."))
            # A name with a slash at the end is another repository, which no checkpoint holds.
            new = [path for path in untracked if path not in done and not path.endswith("/")]
            if not new:
                break
            # A deleted ``.gitignore`` can show more files, so look again.
            done.update(new)
            failed += _delete_files(repo, commit, new)[1]
        if failed:
            raise CheckpointError(f"Could not delete {len(failed)} files, the first is {failed[0]!r}.")


def _restore_paths(repo: _Repo, commit: str, paths: list[str]) -> None:
    """Make some files as they were at the checkpoint.

    Args:
        repo: The folder.
        commit: The checkpoint.
        paths: The files, below the folder.

    Raises:
        CheckpointError: When a file cannot be written or deleted.
    """
    for name in paths:
        path = repo.cwd / name
        parents = [repo.cwd / parent for parent in PurePosixPath(name).parents[:-1]]
        if any(parent.is_symlink() or (parent.exists() and not parent.is_dir()) for parent in parents):
            raise CheckpointError(f"A folder of {name!r} is now a file or a link. Restore all files instead.")
        if path.is_dir() and not path.is_symlink():
            raise CheckpointError(f"{name!r} is a folder. Restore all files instead.")
    saved = set(_names(_git(repo, "ls-tree", "-r", "-z", "--name-only", commit)))
    pathspecs = _stdin(f":(literal){name}" for name in paths)
    from_stdin = ("--pathspec-from-file=-", "--pathspec-file-nul")
    with _then_unstage(repo, *from_stdin, data=pathspecs):
        # First, because on a disk that ignores case a new name can be the same file as a saved one.
        absent = [name for name in paths if name not in saved and os.path.lexists(repo.cwd / name)]
        failed = _delete_files(repo, commit, absent)[1]
        if writes := [name for name in paths if name in saved]:
            _write_files(repo, commit, *from_stdin, data=_stdin(f":(literal){name}" for name in writes))
        if failed:
            raise CheckpointError(f"Could not delete {len(failed)} files, the first is {failed[0]!r}.")


def _check_path(name: str) -> None:
    """Refuse a path that is not a plain file name below the folder.

    Args:
        name: The path.

    Raises:
        CheckpointError: When the path leaves the folder or is Git's own data.
    """
    parts = [*name.split("/"), *Path(name).parts]
    # On Windows ``C:name`` is not absolute, but it is on another disk.
    if "\0" in name or Path(name).anchor or any(part.lower() in ("", ".", "..", ".git") for part in parts):
        raise CheckpointError(f"{name!r} is not a file of this folder.")


def _check_index(repo: _Repo) -> None:
    """Refuse a restore while another Git command writes the index.

    Args:
        repo: The folder.

    Raises:
        CheckpointError: When the index is locked.
    """
    index = _git_path(repo, "index")
    if index.with_name(index.name + ".lock").exists():
        raise CheckpointError("Git's index is locked. Wait for other Git operations to finish, then try again.")


def _undo_ids(repo: _Repo, chat_id: str) -> list[str]:
    """List the snapshots that failed restores of a chat left.

    Args:
        repo: The folder.
        chat_id: The chat.

    Returns:
        The ids under which they are saved.
    """
    names = _git(repo, "for-each-ref", "--format=%(refname)", _REFS).decode().splitlines()
    keys = {name.removeprefix(f"{_REFS}/").partition("/")[0] for name in names}
    ids = (base64.urlsafe_b64decode(key + "=" * (-len(key) % 4)).decode(errors="replace") for key in keys)
    return [found for found in ids if found.startswith(chat_id + _UNDO)]


def _indexes(repo: _Repo) -> dict[Path, bytes]:
    """Read the index of a repository and of its submodules.

    Args:
        repo: The folder.

    Returns:
        Path to content.
    """
    index = _git_path(repo, "index")
    found = {index: index.read_bytes()} if index.exists() else {}
    for submodule in _submodules(repo).values():
        found |= _indexes(submodule)
    return found


def _put_back(repo: _Repo, undo: str, indexes: dict[Path, bytes]) -> None:
    """Make the folder as it was before a restore that failed.

    Args:
        repo: The folder.
        undo: The id of the snapshot.
        indexes: What :func:`_indexes` gave before the restore.

    Raises:
        CheckpointError: When a file cannot be written or deleted.
    """
    # Git then sees which files are still right, and leaves them.
    _git(repo, "read-tree", _commit(repo, undo, 0))
    _git(repo, "update-index", "-q", "--refresh", ok=(0, 1))
    _restore_repo(repo, undo, 0, None)
    for index, content in indexes.items():
        index.write_bytes(content)


def _restore_all(repo: _Repo, chat_id: str, turn: int) -> None:
    """Restore the whole folder, or leave it as it is now when that fails.

    Each restore takes its own snapshot: one that an earlier failure left is older than the user's later edits.

    Args:
        repo: The folder.
        chat_id: The chat.
        turn: The turn.

    Raises:
        CheckpointError: When the restore fails.
    """
    # Before the snapshot, so a restore that cannot start costs nothing.
    _commit(repo, chat_id, turn)
    _check_index(repo)
    undo = f"{chat_id}{_UNDO}{uuid.uuid4().hex}"
    indexes = _indexes(repo)
    _capture_repo(repo, undo, 0)
    try:
        _restore_repo(repo, chat_id, turn, None)
    except (CheckpointError, OSError):
        try:
            _put_back(repo, undo, indexes)
        except (CheckpointError, OSError) as error:
            # The snapshot is now the only copy of the user's files, so it stays until a restore works.
            logger.warning(
                "A failed restore left %s partly restored; its files are in %s0: %s", repo.cwd, _chat_refs(undo), error
            )
        else:
            _delete(repo, undo, None)
        raise
    for old in _undo_ids(repo, chat_id):
        _delete(repo, old, None)


def _restore_repo(repo: _Repo, chat_id: str, turn: int, paths: list[str] | None) -> None:
    """Restore one repository, and then its submodules.

    Args:
        repo: The folder.
        chat_id: The chat.
        turn: The turn.
        paths: The files, or ``None`` for all.

    Raises:
        CheckpointError: When the restore fails.
    """
    commit = _commit(repo, chat_id, turn)
    _check_index(repo)
    # Before the restore, which can take a submodule out of the index.
    submodules = _submodules(repo)
    if paths is None:
        _restore_folder(repo, commit)
        parts = {name: None for name, submodule in submodules.items() if turn in _saved(submodule, chat_id)}
    else:
        parts = {name: [path for path in paths if path.startswith(f"{name}/")] for name in submodules}
        for name, files in parts.items():
            if files:
                _commit(submodules[name], chat_id, turn)
        inside = {path for files in parts.values() for path in files}
        if own := [path for path in paths if path not in inside]:
            _restore_paths(repo, commit, own)
    errors = []
    for name, files in parts.items():
        if files == []:
            continue
        try:
            below = None if files is None else [path.removeprefix(f"{name}/") for path in files]
            _restore_repo(submodules[name], chat_id, turn, below)
        except CheckpointError as error:
            errors.append(f"Submodule {name}: {error}")
    if errors:
        raise CheckpointError(" ".join(errors))


def _changed(repo: _Repo, chat_id: str, from_turn: int, to_turn: int) -> list[str]:
    """List the files that differ between two checkpoints of a repository and its submodules.

    Args:
        repo: The folder.
        chat_id: The chat.
        from_turn: The first checkpoint.
        to_turn: The second checkpoint.

    Returns:
        Paths below the folder.
    """
    commits = [_commit(repo, chat_id, turn) for turn in (from_turn, to_turn)]
    diff = ("diff-tree", "-r", "--name-only", "--no-renames", "--no-ext-diff", "--relative", "-z")
    paths = _names(_git(repo, *diff, *commits, "--", "."))
    for name, submodule in _submodules(repo).items():
        if {from_turn, to_turn} <= _saved(submodule, chat_id).keys():
            paths += [f"{name}/{path}" for path in _changed(submodule, chat_id, from_turn, to_turn)]
    return paths


def _copy(repo: _Repo, from_chat: str, to_chat: str, up_to_turn: int) -> None:
    """Copy checkpoints to another chat, in a repository and its submodules.

    Args:
        repo: The folder.
        from_chat: The chat to copy from.
        to_chat: The chat to copy to.
        up_to_turn: The last turn to copy.
    """
    present = _saved(repo, to_chat)
    turns = {turn: commit for turn, commit in _saved(repo, from_chat).items() if turn <= up_to_turn}
    new = {turn: commit for turn, commit in turns.items() if turn not in present}
    commands = (part for turn, commit in new.items() for part in (f"create {_chat_refs(to_chat)}{turn}", commit))
    _git(repo, "update-ref", "--stdin", "-z", data=_stdin(commands))
    for submodule in _submodules(repo).values():
        _copy(submodule, from_chat, to_chat, up_to_turn)


def _delete(repo: _Repo, chat_id: str, after_turn: int | None) -> None:
    """Delete checkpoints in a repository and its submodules.

    Args:
        repo: The folder.
        chat_id: The chat.
        after_turn: Keep this turn and the earlier ones; ``None`` keeps nothing.
    """
    _delete_refs(repo, chat_id, [turn for turn in _saved(repo, chat_id) if after_turn is None or turn > after_turn])
    for submodule in _submodules(repo).values():
        _delete(submodule, chat_id, after_turn)


async def capture(cwd: Path, chat_id: str, turn: int) -> bool:
    """Save the folder's files as a checkpoint, without a change to HEAD, a branch, the index or a file.

    The checkpoint leaves out ignored files, files that nobody may read, new repositories without a
    commit, and the content of other untracked repositories. The user's clean filters (Git LFS) run.

    Args:
        cwd: The chat's folder.
        chat_id: The chat.
        turn: 0 before the first message, then the user turn that ended.

    Returns:
        False when the folder is in no Git repository.

    Raises:
        CheckpointError: When git cannot save the files; an earlier checkpoint of this turn then stays.
    """

    def work() -> bool:
        """Save the files.

        Returns:
            Whether there is a repository.

        Raises:
            CheckpointError: When the disk refuses a write.
        """
        repo = _open(cwd)
        if repo is None:
            return False
        try:
            _capture_repo(repo, chat_id, turn)
        except OSError as error:
            raise CheckpointError(f"Could not save the checkpoint: {error}") from error
        return True

    return await asyncio.to_thread(work)


async def has(cwd: Path, chat_id: str, turn: int) -> bool:
    """Check whether a checkpoint exists.

    Args:
        cwd: The chat's folder.
        chat_id: The chat.
        turn: The turn.

    Returns:
        Whether it exists.
    """

    def work() -> bool:
        """Look for the ref.

        Returns:
            Whether it exists.
        """
        repo = _open(cwd)
        return repo is not None and turn in _saved(repo, chat_id)

    return await asyncio.to_thread(work)


async def changed_paths(cwd: Path, chat_id: str, from_turn: int, to_turn: int) -> list[str]:
    """List the files that differ between two checkpoints.

    Args:
        cwd: The chat's folder.
        chat_id: The chat.
        from_turn: The first checkpoint.
        to_turn: The second checkpoint.

    Returns:
        Paths relative to ``cwd``, with ``/``, as ``restore`` takes them. A renamed file gives both names.

    Raises:
        CheckpointError: When a checkpoint is missing.
    """
    return await asyncio.to_thread(lambda: _changed(_required(cwd), chat_id, from_turn, to_turn))


async def restore(cwd: Path, chat_id: str, turn: int, paths: list[str] | None = None) -> None:
    """Make the files as they were at a checkpoint. HEAD and the branches stay.

    This overwrites later edits and deletes files that the checkpoint lacks, so capture first to keep
    an undo. Files that Git ignores, or ignored at the checkpoint, stay. Staged changes to the
    restored files become unstaged.

    Args:
        cwd: The chat's folder.
        chat_id: The chat.
        turn: The turn.
        paths: Only these files, relative to ``cwd``; ``None`` for the whole folder.

    Raises:
        CheckpointError: When the restore fails. A missing checkpoint, a bad path or a locked index
            changes no file. After a later failure of a whole restore, the files and the staged changes
            are put back as they were before it; if that fails too, a hidden ref keeps them. With
            ``paths``, some files can be restored and the others not.
    """

    def work() -> None:
        """Restore the files.

        Raises:
            CheckpointError: When the disk refuses a change.
        """
        for name in paths or []:
            _check_path(name)
        try:
            if paths is None:
                _restore_all(_required(cwd), chat_id, turn)
            else:
                _restore_repo(_required(cwd), chat_id, turn, paths)
        except OSError as error:
            raise CheckpointError(f"Could not restore the files: {error}") from error

    await asyncio.to_thread(work)


async def copy(cwd: Path, from_chat: str, to_chat: str, up_to_turn: int) -> None:
    """Give a forked chat the checkpoints of its source. One that the new chat already has stays.

    Args:
        cwd: The chat's folder.
        from_chat: The chat to copy from.
        to_chat: The chat to copy to.
        up_to_turn: The last turn to copy.

    Raises:
        CheckpointError: When the folder is in no repository or git fails.
    """
    await asyncio.to_thread(lambda: _copy(_required(cwd), from_chat, to_chat, up_to_turn))


async def delete(cwd: Path, chat_id: str, after_turn: int | None = None) -> None:
    """Delete a chat's checkpoints. A folder in no repository has none, so that is no error.

    Args:
        cwd: The chat's folder.
        chat_id: The chat.
        after_turn: Keep this turn and the earlier ones; ``None`` keeps nothing.

    Raises:
        CheckpointError: When git fails.
    """

    def work() -> None:
        """Delete the refs."""
        repo = _open(cwd)
        if repo is not None:
            _delete(repo, chat_id, after_turn)
            for undo in _undo_ids(repo, chat_id) if after_turn is None else ():
                _delete(repo, undo, None)

    await asyncio.to_thread(work)
