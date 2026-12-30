"""Read what happened on a pull request since Skynet pushed to it: failed checks and review comments (SKY-1409).

Every text that this returns is written by other people or by their programs.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from urllib.parse import quote

from ..api.errors import DomainError
from ..storage.artifacts import storable_text
from .github import API_URL, PROVIDER, _headers
from .transport import download, get_json, no_answer

_PAGE = 100
MAX_PAGES = 10
_FAILED = frozenset({"failure", "timed_out"})
_ACTIONS_APP = "github-actions"
# A log is read from its start, and the failure is at its end.
_MAX_LOG_BYTES = 5 * 1024 * 1024
MAX_EVENT_CHARS = 8000
# A service can report that it began and never come back, and the failed checks must not wait for it for ever.
_MAX_RUNNING = timedelta(hours=1)


@dataclass(frozen=True)
class GitHubReader:
    """A way to read GitHub: with a token here, or with the Mac's own ``gh`` login (``core/local/github_reader``)."""

    # Takes an address and its query, and returns the JSON document.
    json: Callable[[str, dict[str, Any] | None], Any]
    # Takes an address, and returns the file and whether its end is missing.
    file: Callable[[str], tuple[bytes, bool]]


GitHubAccess = str | GitHubReader


@dataclass(frozen=True)
class PullEvent:
    """One thing that happened on a pull request."""

    # Names the check run, status or comment, so the same one never counts twice.
    key: str
    # Skynet itself writes the text of a conflict and of a state; other people write the rest.
    kind: Literal["check", "comment", "conflict", "state"]
    # The check's name, or the login of the comment's author.
    source: str
    text: str
    # The commented file and line, or empty.
    place: str = ""
    # A GitHub Actions job whose log says more than ``text``.
    job: int | None = None
    # How the check ended, in GitHub's own word; empty for a comment.
    conclusion: str = ""


@dataclass(frozen=True)
class PullState:
    """The pull request as GitHub has it now."""

    is_open: bool
    # Whether its branch is still the one that Skynet pushed to, at the same commit.
    is_same: bool
    events: tuple[PullEvent, ...] = ()
    # Failed checks count only when all checks of the commit ended, so one turn gets all of them.
    checks_running: bool = False


@dataclass(frozen=True)
class WatchedPull:
    """A pull request as a local chat watches it: at any commit, because the user's own ``git`` pushes to it."""

    repository: str
    number: int
    url: str
    branch: str
    base: str
    head_sha: str
    outcome: Literal["open", "closed", "merged"]
    # None while GitHub still works it out.
    conflict: bool | None = None
    events: tuple[PullEvent, ...] = ()
    checks_running: bool = False


def conflict_key(sha: str) -> str:
    """Name the merge conflict of one commit.

    Args:
        sha: The pull request's newest commit.

    Returns:
        The event's key.
    """
    return f"conflict:{sha}"


def _reader(access: GitHubAccess) -> GitHubReader:
    """Make a reader of a token; a reader stays as it is.

    Args:
        access: The chat owner's GitHub token, or a reader.

    Returns:
        The reader.
    """
    if isinstance(access, GitHubReader):
        return access
    headers = _headers(access)
    return GitHubReader(
        json=lambda url, params: get_json(url, provider=PROVIDER, headers=headers, params=params),
        file=lambda url: download(url, provider=PROVIDER, headers=headers, max_bytes=_MAX_LOG_BYTES),
    )


def _pages(url: str, github: GitHubReader, key: str | None = None) -> list[dict[str, Any]]:
    """Read a list of GitHub, up to a fixed number of pages.

    Args:
        url: The list's address.
        github: How to read GitHub.
        key: The field that holds the list, for an answer that is an object.

    Returns:
        The entries.
    """
    found: list[dict[str, Any]] = []
    for page in range(1, MAX_PAGES + 1):
        body = github.json(url, {"per_page": _PAGE, "page": page})
        entries = body[key] if key else body
        found += entries
        if len(entries) < _PAGE:
            break
    return found


def _login(entry: dict[str, Any]) -> str:
    """Return a comment's author; a deleted account has none.

    Args:
        entry: The comment.

    Returns:
        The login, or an empty text.
    """
    return str((entry.get("user") or {}).get("login") or "")


def _comments(root: str, number: int, github: GitHubReader) -> list[PullEvent]:
    """Read the comments on the pull request, on its lines, and the texts of its reviews.

    Args:
        root: The repository's API address.
        number: The pull request.
        github: How to read GitHub.

    Returns:
        The comments that have a text.
    """
    events = []
    for entry in _pages(f"{root}/pulls/{number}/comments", github):
        line = entry.get("line") or entry.get("original_line")
        place = f"{entry.get('path')}{f':{line}' if line else ''}"
        events.append(PullEvent(f"line:{entry['id']}", "comment", _login(entry), entry.get("body") or "", place))
    talk = [("comment", entry) for entry in _pages(f"{root}/issues/{number}/comments", github)]
    reviews = _pages(f"{root}/pulls/{number}/reviews", github)
    # The user of the token also gets their own review that they did not send yet.
    talk += [("review", entry) for entry in reviews if entry.get("state") != "PENDING"]
    events += [
        PullEvent(f"{name}:{entry['id']}", "comment", _login(entry), entry.get("body") or "") for name, entry in talk
    ]
    return [event for event in events if event.text.strip()]


def _still_runs(since: Any) -> bool:
    """Tell whether a check with no result can still get one.

    Args:
        since: When GitHub says it began.

    Returns:
        False when that is too long ago; True for a missing or odd time.
    """
    try:
        return datetime.now(UTC) - datetime.fromisoformat(str(since)) < _MAX_RUNNING
    except (TypeError, ValueError):
        return True


def _checks(root: str, sha: str, github: GitHubReader) -> tuple[list[PullEvent], bool]:
    """Read the failed checks and statuses of a commit.

    Args:
        root: The repository's API address.
        sha: The commit.
        github: How to read GitHub.

    Returns:
        The failures, and whether a check still runs.
    """
    events = []
    running = False
    for run in _pages(f"{root}/commits/{sha}/check-runs", github, "check_runs"):
        running = running or (run.get("status") != "completed" and _still_runs(run.get("started_at")))
        if run.get("conclusion") in _FAILED:
            output = run.get("output") or {}
            text = "\n\n".join(str(output[part]) for part in ("title", "summary", "text") if output.get(part))
            job = run["id"] if (run.get("app") or {}).get("slug") == _ACTIONS_APP else None
            name = str(run.get("name") or "")
            events.append(PullEvent(f"check:{run['id']}", "check", name, text, job=job, conclusion=run["conclusion"]))
    for status in _pages(f"{root}/commits/{sha}/status", github, "statuses"):
        running = running or (status.get("state") == "pending" and _still_runs(status.get("updated_at")))
        if status.get("state") in ("failure", "error"):
            text = str(status.get("description") or "")
            name = str(status.get("context") or "")
            events.append(PullEvent(f"status:{status['id']}", "check", name, text, conclusion=status["state"]))
    return events, running


def _read_head(github: GitHubReader, repository: str, number: int, branch: str, sha: str) -> PullState:
    """Read whether the pull request is open and its branch is still as Skynet pushed it.

    Args:
        github: How to read GitHub.
        repository: ``owner/name``.
        number: The pull request.
        branch: The branch that Skynet pushed.
        sha: The commit that Skynet pushed last.

    Returns:
        The state, with no events.

    Raises:
        DomainError: When GitHub refuses or does not answer.
    """
    pull = github.json(f"{API_URL}/repos/{repository}/pulls/{number}", None)
    head = pull["head"]
    home = str((head.get("repo") or {}).get("full_name") or "")
    default = str((pull["base"].get("repo") or {}).get("default_branch") or "")
    # A branch can become the default one later, and the agent never pushes there.
    same = (home.lower(), head["ref"], head["sha"]) == (repository.lower(), branch, sha) and branch != default
    return PullState(is_open=pull.get("state") == "open", is_same=same)


def is_current(token: str, repository: str, number: int, branch: str, sha: str) -> bool:
    """Tell whether a follow-up push may still go to the pull request's branch.

    Args:
        token: The chat owner's GitHub token.
        repository: ``owner/name``.
        number: The pull request.
        branch: The branch that Skynet pushed.
        sha: The commit that Skynet pushed last.

    Returns:
        True for an open pull request whose branch is as Skynet left it.

    Raises:
        DomainError: When GitHub refuses or does not answer.
    """
    state = _read_head(_reader(token), repository, number, branch, sha)
    return state.is_open and state.is_same


def read_pull(token: str, repository: str, number: int, branch: str, sha: str) -> PullState:
    """Read the pull request with its failed checks and comments.

    Args:
        token: The chat owner's GitHub token.
        repository: ``owner/name``.
        number: The pull request.
        branch: The branch that Skynet pushed.
        sha: The commit that Skynet pushed last.

    Returns:
        The state. The events are empty for a closed pull request and for a branch that somebody changed.

    Raises:
        DomainError: When GitHub refuses or does not answer.
    """
    github = _reader(token)
    state = _read_head(github, repository, number, branch, sha)
    if not state.is_open or not state.is_same:
        return state
    root = f"{API_URL}/repos/{repository}"
    failures, running = _checks(root, sha, github)
    return PullState(True, True, (*failures, *_comments(root, number, github)), running)


def read_watched(github: GitHubReader, repository: str, number: int) -> WatchedPull:
    """Read a pull request that a local chat watches, with everything that can wake its agent.

    Args:
        github: How to read GitHub.
        repository: ``owner/name``.
        number: The pull request.

    Returns:
        The pull request. A merged or closed one has that end as its only event.

    Raises:
        DomainError: When GitHub refuses or does not answer.
    """
    pull = github.json(f"{API_URL}/repos/{repository}/pulls/{number}", None)
    sha = pull["head"]["sha"]
    outcome: Literal["open", "closed", "merged"] = (
        "merged" if pull.get("merged") else "open" if pull.get("state") == "open" else "closed"
    )
    found = WatchedPull(
        # GitHub's own spelling, so two spellings are one row.
        repository=pull["base"]["repo"]["full_name"],
        number=number,
        url=pull["html_url"],
        branch=pull["head"]["ref"],
        base=pull["base"]["ref"],
        head_sha=sha,
        outcome=outcome,
    )
    if outcome != "open":
        text = f"The pull request was {'merged' if outcome == 'merged' else 'closed without a merge'}."
        return replace(found, events=(PullEvent(f"state:{outcome}", "state", "", text),))
    root = f"{API_URL}/repos/{repository}"
    failures, running = _checks(root, sha, github)
    conflict = pull.get("mergeable")
    conflict = None if conflict is None else not conflict
    conflicts = (
        [PullEvent(conflict_key(sha), "conflict", "", "The pull request has merge conflicts with its base branch.")]
        if conflict
        else []
    )
    return replace(
        found,
        conflict=conflict,
        events=(*conflicts, *failures, *_comments(root, number, github)),
        checks_running=running,
    )


def viewer(github: GitHubReader) -> str:
    """Return the login that a reader reads GitHub with.

    Args:
        github: How to read GitHub.

    Returns:
        The login.

    Raises:
        DomainError: When GitHub refuses or does not answer.
    """
    return str(github.json(f"{API_URL}/user", None)["login"])


def can_write(token: GitHubAccess, repository: str, login: str) -> bool:
    """Tell whether a person has write access to the repository.

    Args:
        token: The chat owner's GitHub token, or another way to read GitHub.
        repository: ``owner/name``.
        login: The person's GitHub login.

    Returns:
        False also when GitHub does not know the person or does not tell this user.

    Raises:
        DomainError: When GitHub does not answer now.
    """
    if not login:
        return False
    url = f"{API_URL}/repos/{repository}/collaborators/{quote(login, safe='')}/permission"
    try:
        # GitHub reports the role "maintain" as "write" here, and "triage" as "read".
        return _reader(token).json(url, None).get("permission") in ("admin", "write")
    except DomainError as error:
        if no_answer(error):
            raise
        return False


def event_text(token: GitHubAccess, repository: str, event: PullEvent) -> str:
    """Return the text of an event for the agent: the comment, or the end of the check's log.

    Args:
        token: The chat owner's GitHub token, or another way to read GitHub.
        repository: ``owner/name``.
        event: The event.

    Returns:
        The text, cut with a notice, and without what the chat's database cannot hold.
    """
    text = storable_text(event.text)
    if event.job is not None:
        url = f"{API_URL}/repos/{repository}/actions/jobs/{event.job}/logs"
        try:
            data, cut = _reader(token).file(url)
        except DomainError:
            text = f"{text}\n\n(Skynet could not read the log of this check.)".strip()
        else:
            log = storable_text(data.decode("utf-8", "replace"))
            notice = "(The log is too long. This is not its end.)\n" if cut else ""
            if len(log) > MAX_EVENT_CHARS:
                notice += "(Only the last part of what Skynet read is here.)\n"
            return f"{notice}{log[-MAX_EVENT_CHARS:]}"
    if len(text) > MAX_EVENT_CHARS:
        return f"{text[:MAX_EVENT_CHARS]}\n(Skynet cut the rest.)"
    return text or "(GitHub has no text for this.)"
