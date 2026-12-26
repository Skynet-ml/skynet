"""Push a run's best repository version to a new branch and open a draft pull request.

Runs only in the trusted parent, after the run ends. The version is applied to
a fresh clone of the pinned commit, so the branch holds exactly one commit on
top of the code the run started from.

Each call is safe to repeat (SKY-712). A branch that already holds the same
content is not pushed again, and an open pull request for the same head is
returned, not opened again. With ``effects``, each call goes through the
effect log keyed by the step id and the target branch or head, so a replayed
step returns the stored result and does not call GitHub.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..api.errors import DomainError
from ..brand import APP_NAME
from ..storage.effect_store import StepEffects
from .github import API_URL, PROVIDER, _headers
from .github_repo import (
    GITHUB_HOST,
    RepoFetchError,
    RepoGitError,
    RepoShallowPushError,
    _git,
    failure_text,
    fetch_trees,
    git_auth_env,
    git_command,
    git_environment,
    git_host,
    limited_git,
    linked_paths,
    rate_limit_message,
    remove_tree,
    run_program,
)
from .repo_drafts import DraftFileError, write_to_checkout
from .transport import get_json, request

COMMIT_AUTHOR = ["-c", f"user.name={APP_NAME}", "-c", "user.email=noreply@skynetml.com", "-c", "commit.gpgsign=false"]
# The branch holds a reviewed diff, never LFS objects, so LFS filters stay off.
_NO_LFS = ["-c", "filter.lfs.process=", "-c", "filter.lfs.clean=cat", "-c", "filter.lfs.smudge=cat"]
CANDIDATE_PREFIX = "skynet/candidate-"
BEST_BRANCH = "skynet/best"
# Stricter than git's ref rules, so an id never needs escaping in a refspec.
_REF_SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}")
# Git names the HTTP status of a failed request; a failed connection has these words and no status.
_GIT_HTTP_STATUS = re.compile(r"^(?:fatal|error): .*The requested URL returned error: (\d{3})", re.MULTILINE)
_GIT_NO_ANSWER = re.compile(r"^(?:fatal: unable to access |error: RPC failed; curl )", re.MULTILINE)
# Git goes on after a failed negotiation, so the words before this line never name the push's own failure.
_GIT_PUSH_GOES_ON = re.compile(r"^warning: push negotiation failed; proceeding anyway with push$", re.MULTILINE)


class RepoPublishError(RuntimeError):
    """Explain, in words a run's owner can act on, why the pull request was not opened."""


class BranchConflictError(RepoPublishError):
    """The branch already holds other content, so a push would replace it."""


class RefusedPathError(RepoPublishError):
    """The push would change a file of the branch that the caller does not allow."""


class BaseGoneError(RepoPublishError):
    """No branch or other ref of the repository holds the commit that the patch was made against."""


@dataclass(frozen=True)
class PublishedChange:
    """The branch and pull request holding a run's best version."""

    branch: str
    url: str
    number: int
    draft: bool


@dataclass(frozen=True)
class HardeningSummary:
    """What a finished metric-hardening job did to the run's metric."""

    attacks: int
    exploits_fixed: int

    def __post_init__(self) -> None:
        """Refuse counts that are not whole numbers of zero or more, or more fixes than attacks.

        Raises:
            ValueError: A count is a bool, not an int, or negative, or
                ``exploits_fixed`` is larger than ``attacks``.
        """
        for count in (self.attacks, self.exploits_fixed):
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise ValueError(f"Hardening counts must be whole numbers of zero or more, not {count!r}.")
        if self.exploits_fixed > self.attacks:
            raise ValueError("A hardening job cannot fix more exploits than it ran attacks.")


def hardening_line(summary: HardeningSummary) -> str:
    """Write the pull request body line that reports a finished hardening job.

    Args:
        summary: The finished job's attack and fix counts.

    Returns:
        For example ``Metric survived 12 attacks, 3 exploits fixed``.
    """
    attacks = "attack" if summary.attacks == 1 else "attacks"
    exploits = "exploit" if summary.exploits_fixed == 1 else "exploits"
    return f"Metric survived {summary.attacks} {attacks}, {summary.exploits_fixed} {exploits} fixed"


def target_branch(token: str, repository: str, branch: str | None) -> str:
    """Return the branch the pull request targets.

    Args:
        token: GitHub token.
        repository: ``owner/name``.
        branch: Branch the run started from, if it named one.

    Returns:
        That branch, or the repository's default branch.
    """
    if branch:
        return branch
    repo = get_json(f"{API_URL}/repos/{repository}", provider=PROVIDER, headers=_headers(token))
    return str(repo["default_branch"])


def history_holds(token: str, repository: str, tip: str, commit: str) -> bool | None:
    """Ask GitHub whether ``commit`` is ``tip`` or one of the commits before it.

    Args:
        token: GitHub token.
        repository: ``owner/name``.
        tip: The newest commit of a branch.
        commit: The commit to look for.

    Returns:
        The answer, or None for a 404: GitHub gives it for two commits with no
        common history, and also for a commit that it cannot find.

    Raises:
        RepoPublishError: When GitHub gives no answer.
    """
    # In this order the usual answer is short: a commit that the tip holds adds no commits and no files.
    url = f"{API_URL}/repos/{repository}/compare/{tip}...{commit}"
    try:
        answer = get_json(url, provider=PROVIDER, headers=_headers(token))
    except DomainError as error:
        if error.code == "connectors.not_found":
            return None
        raise RepoPublishError("GitHub did not compare the commits.") from error
    status = answer.get("status") if isinstance(answer, dict) else None
    if status not in ("identical", "behind", "ahead", "diverged"):
        raise RepoPublishError("GitHub did not compare the commits.")
    return status in ("identical", "behind")


def merge_base(token: str, repository: str, branch: str, commit: str) -> str:
    """Ask GitHub for the newest commit that a branch and a commit share.

    Args:
        token: GitHub token.
        repository: ``owner/name``.
        branch: The branch.
        commit: The commit.

    Returns:
        The shared commit.

    Raises:
        RepoPublishError: When there is none, or GitHub gives no answer.
    """
    pair = f"{quote(branch, safe='')}...{commit}"
    try:
        answer = get_json(f"{API_URL}/repos/{repository}/compare/{pair}", provider=PROVIDER, headers=_headers(token))
    except DomainError as error:
        refusal = f"GitHub could not compare {repository} with the branch '{branch}'."
        raise RepoPublishError(failure_text(error, refusal, f"compare {repository}")) from error
    shared = answer.get("merge_base_commit") if isinstance(answer, dict) else None
    sha = shared.get("sha") if isinstance(shared, dict) else None
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise RepoPublishError("GitHub did not compare the commits.")
    return sha


def push_version(
    repository: str,
    commit: str,
    patch: str,
    branch: str,
    message: str,
    token: str | None,
    *,
    remote: str | None = None,
    provider: str = "github",
    drafts: Mapping[str, str] | None = None,
    readonly_paths: Iterable[str] = (),
    git_env: Mapping[str, str] | None = None,
    effects: StepEffects | None = None,
) -> str:
    """Commit ``patch`` on top of ``commit`` and push it as a new branch.

    The run's draft files go into the same commit, under the patch, because
    the version was made against the tree with them. When the branch already
    holds the same tree, nothing is pushed.

    Args:
        repository: ``owner/name``.
        commit: The pinned commit the version was made against.
        patch: ``git diff --binary`` output of the version.
        branch: New branch name.
        message: Commit message.
        token: Host token; ``None`` for a local remote.
        remote: Push URL override, used by tests with a local repository.
        provider: Repository host, see :data:`~.github_repo.GIT_HOSTS`.
        drafts: The run's ``draft_files``; ``None`` for none.
        readonly_paths: The run's submodule and Git LFS paths, which a draft cannot change.
        git_env: The git environment of the Mac's own git access, used instead
            of ``token`` (SKY-1259); ``None`` uses ``token``.
        effects: The effect log of the step that publishes; ``None`` pushes with no log.

    Returns:
        The commit id on the branch.

    Raises:
        BranchConflictError: When the branch already holds other content.
        RepoPublishError: When the clone, a draft file, the patch or the push fails.
    """
    if effects is not None:
        return effects.once(
            _effect_name("push_version", branch),
            lambda: {
                "commit": push_version(
                    repository,
                    commit,
                    patch,
                    branch,
                    message,
                    token,
                    remote=remote,
                    provider=provider,
                    drafts=drafts,
                    readonly_paths=readonly_paths,
                    git_env=git_env,
                )
            },
        )["commit"]
    workdir = Path(tempfile.mkdtemp(prefix="app-publish-"))
    try:
        origin, user = git_host(provider)
        environment = dict(git_env) if git_env is not None else git_auth_env(token, origin, user)
        _git(["init", "--quiet"], workdir, environment)
        _git(["remote", "add", "origin", remote or f"{origin}/{repository}.git"], workdir, environment)
        _git(["fetch", "--quiet", "--depth", "1", "origin", commit], workdir, environment)
        _git([*_NO_LFS, "-c", "advice.detachedHead=false", "checkout", "--quiet", "FETCH_HEAD"], workdir, environment)
        _stage_drafts(workdir, drafts, readonly_paths, environment)
        if not _applies(workdir, patch):
            raise RepoPublishError("The best version no longer applies to the commit the run started from.")
        _git([*COMMIT_AUTHOR, *_NO_LFS, "commit", "--quiet", "--no-verify", "-m", message], workdir, environment)
        head = _git(["rev-parse", "HEAD"], workdir, environment).strip()
        ref = f"refs/heads/{branch}"
        remote_head = _remote_heads(workdir, ref, environment).get(ref)
        existing = _existing_branch(workdir, branch, head, remote_head, environment)
        if existing is not None:
            return existing
        _git(["push", "--quiet", "origin", f"HEAD:refs/heads/{branch}"], workdir, environment)
        return head
    except RepoFetchError as error:
        raise RepoPublishError(f"Could not push the branch: {error}") from error
    finally:
        remove_tree(workdir)


def _push_failure(error: RepoFetchError) -> str:
    """Explain a failed push of a chat's edits, and name a refusal only when GitHub's answer is one.

    Args:
        error: The failure of a git command.

    Returns:
        The message for the user; git's own words when they name neither a rate limit nor an outage.
    """
    detail = error.detail if isinstance(error, RepoGitError) else ""
    detail = _GIT_PUSH_GOES_ON.split(detail)[-1]
    status = int((_GIT_HTTP_STATUS.findall(detail) or ["0"])[-1])
    # Without the status, these words can come from a path or a rule of the repository.
    if status == 429 or (status == 403 and "secondary rate limit" in detail.lower()):
        return rate_limit_message("GitHub")
    if status >= 500 or (not status and _GIT_NO_ANSWER.search(detail)):
        return "GitHub did not answer, so Skynet could not push the branch. Try again later."
    return f"Could not push the branch: {error}"


def push_edits(
    repository: str,
    commit: str,
    patch: str,
    branch: str,
    message: str,
    token: str | None,
    *,
    onto: str | None = None,
    refuses: Callable[[str], bool] | None = None,
    remote: str | None = None,
) -> str:
    """Commit a chat's patch on top of ``commit`` and push it to GitHub as a new branch, within fixed limits.

    Unlike :func:`push_version`, this writes no file of the repository to the disk:
    a small repository can hold any number of large files. Git reads only the folders
    and the files that the patch changes, and sends only the new contents, also when
    the base branch moved on. When the branch already holds the same content, nothing
    is pushed.

    Args:
        repository: ``owner/name``.
        commit: The commit that the patch was made against.
        patch: ``git diff --binary`` output.
        branch: The new branch's name.
        message: The commit message.
        token: GitHub token; ``None`` for a local remote.
        onto: The commit that ``branch`` holds now. The branch then gets one more commit on top of it, with
            ``commit`` plus ``patch`` as its content. ``None`` makes a new branch.
        refuses: Tells whether a push onto ``onto`` may not add, change or delete the file at a path.
        remote: Push URL override, used by tests with a local repository.

    Returns:
        The commit id on the branch.

    Raises:
        BranchConflictError: When the branch already holds other content, or no longer points to ``onto``.
        RefusedPathError: When ``refuses`` names a file that differs between the branch and the new content.
        BaseGoneError: When no ref of the repository holds ``commit`` now.
        RepoPublishError: When the fetch, the patch or the push fails.
    """
    environment = {**os.environ, **git_auth_env(token)}
    ref = f"refs/heads/{branch}"
    with tempfile.TemporaryDirectory(prefix="app-edits-") as folder:
        root = Path(folder)

        def git(*arguments: str, stdin: bytes = b"", accept: tuple[int, ...] = (0,)) -> str:
            """Run git in the temporary repository.

            Args:
                *arguments: Arguments after ``git``.
                stdin: Standard input.
                accept: The exit codes that are not failures.

            Returns:
                Its output.
            """
            return limited_git(list(arguments), root, environment, stdin=stdin, accept=accept).decode().strip()

        try:
            fetch_trees(root, remote or f"{GITHUB_HOST}/{repository}.git", commit, environment)
            base = git("rev-parse", "FETCH_HEAD^{commit}")
            git("read-tree", base)
            # Without this, git makes one request for each changed file while it applies the patch.
            if old := set(re.findall(r"^index ([0-9a-f]{40,64})\.\.", patch, re.MULTILINE)) - {"0" * len(base)}:
                fetch = ("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--filter=blob:none")
                git(*fetch, "--stdin", "origin", stdin="\n".join(sorted(old)).encode())
            # Git exits with 1 when the patch does not apply, and then it changes nothing.
            git("apply", "--cached", "--binary", "--whitespace=nowarn", "-", stdin=patch.encode(), accept=(0, 1))
            # The contents of the other files are not here.
            tree = git("write-tree", "--missing-ok")
            if tree == git("rev-parse", f"{base}^{{tree}}"):
                raise RepoPublishError("The change does not apply to the commit it started from.")
            existing = dict(line.split("\t")[::-1] for line in git("ls-remote", "origin", ref).splitlines()).get(ref)
            if onto is not None and existing != onto:
                raise BranchConflictError(f"The branch '{branch}' changed on GitHub or is gone.")
            if existing is not None:
                git("fetch", "--quiet", "--depth", "1", "--filter=blob:none", "origin", ref)
                if git("rev-parse", "FETCH_HEAD^{tree}") == tree:
                    return existing
                if onto is None:
                    raise BranchConflictError(f"The branch '{branch}' already holds other content.")
                if refuses is not None:
                    # A rename shows as both of its paths.
                    names = ("diff-tree", "-r", "-z", "--no-renames", "--name-only", "FETCH_HEAD^{tree}", tree)
                    if refused := [path for path in git(*names).split("\0") if path and refuses(path)]:
                        raise RefusedPathError(f"The push would change '{refused[0]}'.")
            head = git(*COMMIT_AUTHOR, "commit-tree", tree, "-p", onto or base, "-m", message)
            # A push knows only the branch tips of GitHub. When the base moved on, it would download each file of
            # the repository and send it again, so git first asks whether GitHub has the base commit.
            # The lease makes git refuse the push when someone else pushed to the branch since the check above.
            lease = [f"--force-with-lease={ref}:{onto}"] if onto else []
            git("-c", "push.negotiate=true", "push", "--quiet", *lease, "origin", f"{head}:{ref}")
            return head
        except RepoShallowPushError as error:
            raise BaseGoneError("No branch on GitHub holds the commit that the edits started from.") from error
        except RepoFetchError as error:
            raise RepoPublishError(_push_failure(error)) from error


def _effect_name(function: str, *arguments: str) -> str:
    """Return the effect name of one publish call: the function and a digest of the arguments that name its target.

    Two calls of one step for two branches or heads are then two effects. A
    digest keeps the key inside the 255 characters of ``effect_key``.

    Args:
        function: The publish function's name.
        *arguments: The branch, head or other arguments that name the target.

    Returns:
        ``<function>:<16 hex digits>``.
    """
    digest = hashlib.sha256(json.dumps(arguments).encode()).hexdigest()[:16]
    return f"{function}:{digest}"


def _remote_heads(workdir: Path, pattern: str, environment: dict[str, str]) -> dict[str, str]:
    """List the remote refs that match ``pattern`` in one ``ls-remote`` call.

    Args:
        workdir: The local repository with ``origin``.
        pattern: An ``ls-remote`` pattern, for example ``refs/heads/skynet/candidate-*``.
        environment: The git environment.

    Returns:
        Each listed ref mapped to its commit id.
    """
    # ls-remote matches a pattern by its tail, so ``refs/heads/x`` also lists ``refs/heads/a/refs/heads/x``.
    # Callers look a ref up by its full name, so such a ref is never taken for the branch.
    lines = _git(["ls-remote", "origin", pattern], workdir, environment).splitlines()
    return {ref: sha for sha, ref in (line.split() for line in lines)}


def _existing_branch(
    workdir: Path, branch: str, commit: str, remote_head: str | None, environment: dict[str, str]
) -> str | None:
    """Return the remote branch's commit when it holds the same tree as ``commit``.

    Args:
        workdir: The local repository with ``origin`` and ``commit``.
        branch: The branch name.
        commit: The local commit to compare with.
        remote_head: The branch's commit on the remote, from :func:`_remote_heads`; ``None`` when it does not exist.
        environment: The git environment.

    Returns:
        The remote commit id, or ``None`` when the branch does not exist.

    Raises:
        BranchConflictError: When the branch holds another tree.
    """
    if remote_head is None:
        return None
    if remote_head != commit:
        _git(["fetch", "--quiet", "--depth", "1", "origin", f"refs/heads/{branch}"], workdir, environment)
        remote_tree = _git(["rev-parse", "FETCH_HEAD^{tree}"], workdir, environment).strip()
        if remote_tree != _git(["rev-parse", f"{commit}^{{tree}}"], workdir, environment).strip():
            raise BranchConflictError(f"The branch '{branch}' already holds other content.")
    return remote_head


def candidate_branch(version_id: str) -> str:
    """Return the branch that holds one candidate version.

    Args:
        version_id: The version's id.

    Returns:
        ``skynet/candidate-<id>``.

    Raises:
        RepoPublishError: When the id cannot be part of a branch name.
    """
    if not _REF_SAFE.fullmatch(version_id):
        raise RepoPublishError(f"'{version_id}' cannot be used in a branch name.")
    return f"{CANDIDATE_PREFIX}{version_id}"


def push_candidates(
    repository: str,
    commit: str,
    versions: Sequence[tuple[str, str]],
    best_id: str,
    token: str | None,
    *,
    remote: str | None = None,
    provider: str = "github",
    drafts: Mapping[str, str] | None = None,
    readonly_paths: Iterable[str] = (),
    git_env: Mapping[str, str] | None = None,
    effects: StepEffects | None = None,
) -> dict[str, str]:
    """Push each version to its own branch and move the best branch to one of them.

    Every candidate commit takes its dates from ``commit``, so the same
    version always makes the same commit id. A retry then pushes nothing new,
    and only ``skynet/best`` is ever rewritten. A candidate branch that holds
    the same tree under another commit keeps that commit.

    Args:
        repository: ``owner/name``.
        commit: The pinned commit every version was made against.
        versions: ``(version id, git diff --binary against commit)`` pairs.
            An empty patch puts the branch on ``commit`` itself.
        best_id: Id of the version ``skynet/best`` points at.
        token: Host token; ``None`` for a local remote.
        remote: Push URL override, used by tests with a local repository.
        provider: Repository host, see :data:`~.github_repo.GIT_HOSTS`.
        drafts: The run's ``draft_files``, committed with every version; ``None`` for none.
        readonly_paths: The run's submodule and Git LFS paths, which a draft cannot change.
        git_env: The git environment of the Mac's own git access, used instead
            of ``token`` (SKY-1259); ``None`` uses ``token``.
        effects: The effect log of the step that publishes; ``None`` pushes with no log.

    Returns:
        Each pushed branch, ``skynet/best`` included, mapped to its commit id.

    Raises:
        BranchConflictError: When a candidate branch already holds other content.
        RepoPublishError: When an id is invalid or repeated, ``best_id`` is
            not a version, a draft file or a patch does not apply, or the push fails.
    """
    if effects is not None:
        return effects.once(
            _effect_name("push_candidates", best_id, *(version_id for version_id, _ in versions)),
            lambda: push_candidates(
                repository,
                commit,
                versions,
                best_id,
                token,
                remote=remote,
                provider=provider,
                drafts=drafts,
                readonly_paths=readonly_paths,
                git_env=git_env,
            ),
        )
    branches = [candidate_branch(version_id) for version_id, _ in versions]
    if len(set(branches)) != len(branches):
        raise RepoPublishError("Two candidate versions have the same id.")
    if best_id not in {version_id for version_id, _ in versions}:
        raise RepoPublishError(f"The best version '{best_id}' is not one of the candidates.")
    workdir = Path(tempfile.mkdtemp(prefix="app-candidates-"))
    try:
        origin, user = git_host(provider)
        environment = dict(git_env) if git_env is not None else git_auth_env(token, origin, user)
        _git(["init", "--quiet"], workdir, environment)
        _git(["remote", "add", "origin", remote or f"{origin}/{repository}.git"], workdir, environment)
        _git(["fetch", "--quiet", "--depth", "1", "origin", commit], workdir, environment)
        date = _git(["log", "-1", "--format=%cI", "FETCH_HEAD"], workdir, environment).strip()
        dated = {**environment, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
        remote_heads = _remote_heads(workdir, f"refs/heads/{CANDIDATE_PREFIX}*", dated)
        pushed: dict[str, str] = {}
        for (version_id, patch), branch in zip(versions, branches, strict=True):
            _git(
                [*_NO_LFS, "-c", "advice.detachedHead=false", "checkout", "--quiet", "--force", commit], workdir, dated
            )
            staged = _stage_drafts(workdir, drafts, readonly_paths, dated)
            if patch.strip():
                _apply(workdir, patch, version_id)
            if patch.strip() or staged:
                message = f"{APP_NAME} candidate {version_id}"
                _git([*COMMIT_AUTHOR, *_NO_LFS, "commit", "--quiet", "--no-verify", "-m", message], workdir, dated)
            head = _git(["rev-parse", "HEAD"], workdir, dated).strip()
            remote_head = remote_heads.get(f"refs/heads/{branch}")
            pushed[branch] = _existing_branch(workdir, branch, head, remote_head, dated) or head
        pushed[BEST_BRANCH] = pushed[candidate_branch(best_id)]
        refspecs = [f"{sha}:refs/heads/{branch}" for branch, sha in pushed.items() if branch != BEST_BRANCH]
        _git(["push", "--quiet", "--atomic", "origin", *refspecs], workdir, dated)
        # The best branch moves in its own push: a remote can refuse only that branch, as the Mac app's
        # local clone does while the user has it checked out (SKY-875), and the candidates must still land.
        try:
            _git(["push", "--quiet", "origin", f"+{pushed[BEST_BRANCH]}:refs/heads/{BEST_BRANCH}"], workdir, dated)
        except RepoFetchError as error:
            # Not a sign-in problem: the candidates just went through with the same sign-in.
            raise RepoPublishError(
                f"The candidate branches are pushed, but {BEST_BRANCH} could not move: {error}"
            ) from None
        return pushed
    except RepoFetchError as error:
        raise RepoPublishError(f"Could not push the candidate branches: {error}") from error
    finally:
        remove_tree(workdir)


def _stage_drafts(
    workdir: Path, drafts: Mapping[str, str] | None, readonly_paths: Iterable[str], environment: dict[str, str]
) -> bool:
    """Write the run's draft files into the checkout and add them to the index.

    Args:
        workdir: Checkout of the pinned commit.
        drafts: The run's ``draft_files``; ``None`` for none.
        readonly_paths: The run's submodule and Git LFS paths, which a draft cannot change.
        environment: The git environment.

    Returns:
        Whether the drafts changed the index.

    Raises:
        RepoPublishError: When a draft file cannot be written.
    """
    try:
        paths = write_to_checkout(workdir, drafts, (*readonly_paths, *linked_paths(workdir, environment)))
    except DraftFileError as error:
        raise RepoPublishError(f"A draft file of the run cannot be written: {error}") from None
    if not paths:
        return False
    # A draft path is a file name, never a pattern: "a*.py" must not also add "ab.py".
    # --force: the user chose each draft, so a path the repo's .gitignore ignores is still published.
    _git([*_NO_LFS, "--literal-pathspecs", "add", "--force", "--", *paths], workdir, environment)
    changed = run_program([*git_command(), "diff", "--cached", "--quiet"], cwd=workdir, env=git_environment(os.environ))
    return changed.returncode != 0


def _applies(workdir: Path, patch: str) -> bool:
    """Apply a patch to the index and working tree.

    Args:
        workdir: Checkout of the pinned commit.
        patch: ``git diff --binary`` output.

    Returns:
        Whether it applied.
    """
    applied = run_program(
        [*git_command(), "apply", "--index", "--binary", "--whitespace=nowarn", "-"],
        cwd=workdir,
        env=git_environment(os.environ),
        # Bytes, because text mode would write CRLF line ends on Windows.
        input=patch.encode("utf-8"),
    )
    return applied.returncode == 0


def _apply(workdir: Path, patch: str, version_id: str) -> None:
    """Apply one version's patch to the index and working tree.

    Args:
        workdir: Checkout of the pinned commit.
        patch: ``git diff --binary`` output.
        version_id: Version id, for the error message.

    Raises:
        RepoPublishError: When the patch does not apply.
    """
    if not _applies(workdir, patch if patch.endswith("\n") else patch + "\n"):
        raise RepoPublishError(f"Version {version_id} does not apply to the commit the run started from.")


def find_open_pull_request(
    token: str, repository: str, *, head: str, base_branch: str | None
) -> PublishedChange | None:
    """Look up the open pull request of a branch.

    Args:
        token: GitHub token with ``repo`` scope.
        repository: ``owner/name``.
        head: The pushed branch.
        base_branch: Branch it merges into; ``None`` accepts every one.

    Returns:
        The pull request, or ``None`` when no open one exists.

    Raises:
        RepoPublishError: When GitHub refuses or does not answer the request.
    """
    params = {"head": f"{repository.split('/', 1)[0]}:{head}", "state": "open"}
    if base_branch:
        params["base"] = base_branch
    url = f"{API_URL}/repos/{repository}/pulls"
    try:
        open_ones = get_json(url, provider=PROVIDER, headers=_headers(token), params=params)
    except DomainError as error:
        action = "list the open pull requests"
        raise RepoPublishError(failure_text(error, f"GitHub refused to {action}.", action)) from error
    return _published(head, open_ones[0]) if open_ones else None


def open_pull_request(
    token: str,
    repository: str,
    *,
    head: str,
    base_branch: str | None,
    title: str,
    body: str,
    hardening: HardeningSummary | None = None,
    effects: StepEffects | None = None,
) -> PublishedChange:
    """Open a draft pull request, or a regular one where the plan has no drafts.

    When an open pull request for ``head`` exists, into ``base_branch`` when
    it is set, return it and open none.

    Args:
        token: GitHub token with ``repo`` scope.
        repository: ``owner/name``.
        head: The pushed branch.
        base_branch: Branch to merge into; ``None`` picks the default branch.
        title: Pull request title.
        body: Pull request description.
        hardening: The run's finished hardening job; ``None`` keeps the body as given.
        effects: The effect log of the step that publishes; ``None`` opens with no log.

    Returns:
        The opened or found pull request.

    Raises:
        RepoPublishError: When GitHub refuses or does not answer the request.
    """
    if effects is not None:
        found = effects.once(
            _effect_name("open_pull_request", head, base_branch or ""),
            lambda: asdict(
                open_pull_request(
                    token,
                    repository,
                    head=head,
                    base_branch=base_branch,
                    title=title,
                    body=body,
                    hardening=hardening,
                )
            ),
        )
        return PublishedChange(**found)
    if (found := find_open_pull_request(token, repository, head=head, base_branch=base_branch)) is not None:
        return found
    if hardening is not None:
        body = f"{body}\n\n{hardening_line(hardening)}" if body else hardening_line(hardening)
    action = "open the pull request"
    refusal = f"GitHub refused to {action}."
    try:
        url = f"{API_URL}/repos/{repository}/pulls"
        fields = {"title": title, "head": head, "base": target_branch(token, repository, base_branch), "body": body}
        response = request("POST", url, provider=PROVIDER, headers=_headers(token), json={**fields, "draft": True})
    except DomainError as error:
        # Private repositories on free plans refuse drafts with a 422.
        if error.params.get("status_code") != 422:
            raise RepoPublishError(failure_text(error, refusal, action)) from error
        try:
            response = request("POST", url, provider=PROVIDER, headers=_headers(token), json=fields)
        except DomainError as retry_error:
            raise RepoPublishError(failure_text(retry_error, refusal, action)) from retry_error
    return _published(head, response.json())


def _published(head: str, pull: dict[str, Any]) -> PublishedChange:
    """Return the change for one GitHub pull request object.

    Args:
        head: The pushed branch.
        pull: The pull request as GitHub returns it.

    Returns:
        The change.
    """
    return PublishedChange(
        branch=head, url=str(pull["html_url"]), number=int(pull["number"]), draft=bool(pull.get("draft"))
    )
