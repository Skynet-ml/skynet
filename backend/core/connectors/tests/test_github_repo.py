"""Tests for fetching a repository at one commit and packing its tree."""

from __future__ import annotations

import base64
import subprocess
import tarfile
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr

from ...api.errors import DomainError
from ...config import settings
from .. import github, github_repo, oauth, transport
from ..github_repo import (
    GITHUB_HOST,
    RepoFetchError,
    RepoRateLimitError,
    commit_diff,
    commit_summary,
    fetch_snapshot,
    git_auth_env,
    github_token,
    list_commits,
    patched_repo_zip,
    resolve_commit,
)
from ..vault import ConnectorSecret

_GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]


def _git(cwd: Path, *arguments: str) -> str:
    """Run git in a fixture repository.

    Args:
        cwd: Repository root.
        *arguments: Arguments after ``git``.

    Returns:
        Standard output, stripped.
    """
    return subprocess.run([*_GIT, *arguments], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _repository(root: Path, files: dict[str, str]) -> tuple[Path, str]:
    """Create a committed repository that serves any commit by id.

    Args:
        root: Folder to create.
        files: Relative path to text.

    Returns:
        The repository and its head commit.
    """
    root.mkdir(parents=True)
    _git(root, "init", "--quiet")
    _git(root, "config", "uploadpack.allowAnySHA1InWant", "true")
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    _git(root, "add", "--all")
    _git(root, "commit", "--quiet", "-m", "init")
    return root, _git(root, "rev-parse", "HEAD")


def test_fetch_packs_the_pinned_tree_with_submodules_and_marks_them_read_only(tmp_path: Path) -> None:
    """Fetch the exact commit, include submodule files, strip git metadata, and list the submodule."""
    library, _ = _repository(tmp_path / "library", {"lib.py": "LIB = 1\n"})
    app, first = _repository(tmp_path / "app", {"src/app.py": "x = 1\n"})
    _git(app, "-c", "protocol.file.allow=always", "submodule", "add", "--quiet", f"file://{library}", "vendor/lib")
    _git(app, "commit", "--quiet", "-m", "submodule")
    pinned = _git(app, "rev-parse", "HEAD")
    (app / "src/app.py").write_text("x = 2\n")
    _git(app, "commit", "--quiet", "-am", "later")

    snapshot = fetch_snapshot("acme/app", pinned, None, tmp_path / "work", remote=f"file://{app}")

    assert snapshot.commit == pinned != first
    assert snapshot.readonly_paths == ("vendor/lib",)
    with tarfile.open(snapshot.archive) as packed:
        names = set(packed.getnames())
        assert packed.extractfile("src/app.py").read() == b"x = 1\n"
    assert "vendor/lib/lib.py" in names
    assert not any(".git" in Path(name).parts for name in names)
    assert not (tmp_path / "work" / "checkout").exists()


def test_fetch_failure_explains_without_leaking_the_token(tmp_path: Path) -> None:
    """Report a clone failure in plain words and never echo the credential."""
    with pytest.raises(RepoFetchError) as raised:
        fetch_snapshot("acme/app", "0" * 40, "ghp_supersecret", tmp_path / "work", remote=f"file://{tmp_path}/none")

    assert "ghp_supersecret" not in str(raised.value)


def test_auth_is_a_scoped_header_in_the_environment() -> None:
    """Send the token only to GitHub, through config the process list never shows."""
    environment = git_auth_env("ghp_supersecret")

    assert environment["GIT_CONFIG_KEY_0"] == f"http.{GITHUB_HOST}/.extraheader"
    header = environment["GIT_CONFIG_VALUE_0"].split(" ")[-1]
    assert base64.b64decode(header).decode() == "x-access-token:ghp_supersecret"
    assert environment["GIT_TERMINAL_PROMPT"] == "0"
    assert "GIT_CONFIG_COUNT" not in git_auth_env(None)


def test_patched_zip_holds_the_whole_tree_with_the_patch_applied(tmp_path: Path) -> None:
    """Apply the version's patch to the pinned commit and zip every file under the repository's name."""
    app, pinned = _repository(tmp_path / "app", {"src/app.py": "x = 1\n", "README.md": "hi\n"})
    patch = "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n-x = 1\n+x = 2\n"

    archive = patched_repo_zip("acme/app", pinned, patch, None, tmp_path / "work", remote=f"file://{app}")

    with zipfile.ZipFile(archive) as packed:
        assert sorted(packed.namelist()) == ["app/README.md", "app/src/app.py"]
        assert packed.read("app/src/app.py") == b"x = 2\n"
    assert not (tmp_path / "work" / "checkout").exists()


def test_patched_zip_refuses_a_patch_that_does_not_apply(tmp_path: Path) -> None:
    """Raise rather than zip a tree the version never produced."""
    app, pinned = _repository(tmp_path / "app", {"src/app.py": "x = 1\n"})
    patch = "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n-y = 9\n+x = 2\n"

    with pytest.raises(RepoFetchError):
        patched_repo_zip("acme/app", pinned, patch, None, tmp_path / "work", remote=f"file://{app}")


def test_commit_diff_returns_the_change_from_the_base(tmp_path: Path) -> None:
    """Diff a later commit against the pinned base, so the judge scores the same change as a patch (SKY-696)."""
    app, base = _repository(tmp_path / "app", {"src/app.py": "x = 1\n"})
    (app / "src/app.py").write_text("x = 2\n")
    _git(app, "commit", "--quiet", "-am", "candidate")
    candidate = _git(app, "rev-parse", "HEAD")

    diff = commit_diff("acme/app", base, candidate, None, tmp_path / "work", remote=f"file://{app}")

    assert "-x = 1" in diff
    assert "+x = 2" in diff
    assert diff.startswith("diff --git a/src/app.py b/src/app.py")
    assert not (tmp_path / "work" / "diff").exists()


def _apply_commit_diff(tmp_path: Path, base_bytes: bytes, commit_bytes: bytes) -> tuple[str, bytes]:
    """Diff a commit that changes one file's exact bytes, then apply the diff at the base.

    Args:
        tmp_path: Test folder.
        base_bytes: The file at the base.
        commit_bytes: The file at the candidate commit.

    Returns:
        The diff, and the file's bytes after the diff is applied at the base.
    """
    app, _ = _repository(tmp_path / "app", {"README.md": "hi\n"})
    raw = ["-c", "core.autocrlf=false"]
    (app / "a.txt").write_bytes(base_bytes)
    _git(app, *raw, "add", "a.txt")
    _git(app, *raw, "commit", "--quiet", "-m", "base")
    base = _git(app, "rev-parse", "HEAD")
    (app / "a.txt").write_bytes(commit_bytes)
    _git(app, *raw, "commit", "--quiet", "-am", "candidate")
    candidate = _git(app, "rev-parse", "HEAD")

    diff = commit_diff("acme/app", base, candidate, None, tmp_path / "work", remote=f"file://{app}")

    _git(app, *raw, "checkout", "--quiet", base)
    (tmp_path / "candidate.patch").write_bytes(diff.encode("utf-8"))
    _git(app, *raw, "apply", "--binary", str(tmp_path / "candidate.patch"))
    return diff, (app / "a.txt").read_bytes()


def test_commit_diff_keeps_crlf_so_it_applies_at_the_base(tmp_path: Path) -> None:
    """Keep each CRLF of a changed line, so the diff matches the CRLF file at the base."""
    diff, applied = _apply_commit_diff(tmp_path, b"one\r\ntwo\r\nthree\r\n", b"one\r\nTWO\r\nthree\r\n")

    assert "-two\r\n+TWO\r\n" in diff
    assert applied == b"one\r\nTWO\r\nthree\r\n"


def test_commit_diff_keeps_crlf_of_added_lines(tmp_path: Path) -> None:
    """Give the commit's exact bytes when only added lines carry CR, where a lost CR would still apply."""
    _, applied = _apply_commit_diff(tmp_path, b"one\ntwo\n", b"one\ntwo\r\nadded\r\n")

    assert applied == b"one\ntwo\r\nadded\r\n"


def test_commit_diff_keeps_a_lone_cr_inside_a_line(tmp_path: Path) -> None:
    """Keep a CR inside a line, which text mode would turn into a line break."""
    _, applied = _apply_commit_diff(tmp_path, b"a\rb\n", b"a\rB\n")

    assert applied == b"a\rB\n"


def test_commit_diff_refuses_a_commit_that_does_not_descend_from_the_base(tmp_path: Path) -> None:
    """Refuse a candidate on another line of history, because its diff would undo the base."""
    app, base = _repository(tmp_path / "app", {"src/app.py": "x = 1\n"})
    _git(app, "checkout", "--quiet", "--orphan", "other")
    (app / "src/app.py").write_text("y = 1\n")
    _git(app, "add", "--all")
    _git(app, "commit", "--quiet", "-m", "other")
    stranger = _git(app, "rev-parse", "HEAD")

    with pytest.raises(RepoFetchError, match="does not descend"):
        commit_diff("acme/app", base, stranger, None, tmp_path / "work", remote=f"file://{app}")


def test_list_commits_reads_the_branch_and_trims_titles(monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub commits keep the first message line and the committer date."""
    sha = "d" * 40
    body = [{"sha": sha, "commit": {"message": "Add cases\n\nbody", "committer": {"date": "2026-11-03T09:00:00Z"}}}]
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        """Record the request and return one page of commits."""
        seen.append(request)
        return httpx.Response(200, json=body)

    monkeypatch.setattr(transport, "CLIENT", httpx.Client(transport=httpx.MockTransport(answer)))
    assert list_commits("tok", "acme/app", "dev") == [
        {"sha": sha, "title": "Add cases", "date": "2026-11-03T09:00:00Z"}
    ]
    assert seen[0].url.path == "/repos/acme/app/commits"
    assert seen[0].url.params["sha"] == "dev"


def test_resolve_commit_without_a_token_calls_anonymously(monkeypatch: pytest.MonkeyPatch) -> None:
    """A public repository pins its default branch with no Authorization header (SKY-568)."""
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        """Record the request and answer the repository and commit lookups."""
        seen.append(request)
        if request.url.path == "/repos/acme/app":
            return httpx.Response(200, json={"default_branch": "main"})
        return httpx.Response(200, json={"sha": "e" * 40})

    monkeypatch.setattr(transport, "CLIENT", httpx.Client(transport=httpx.MockTransport(answer)))

    assert resolve_commit(None, "acme/app", None) == "e" * 40
    assert [request.url.path for request in seen] == ["/repos/acme/app", "/repos/acme/app/commits/main"]
    assert all("authorization" not in request.headers for request in seen)


def test_commit_summary_drops_a_commit_without_an_id() -> None:
    """A commit with no id is skipped, and a long title is cut."""
    assert commit_summary(None, "msg", None) is None
    assert len(commit_summary("e" * 40, "x" * 500, None)["title"]) == 120


@pytest.mark.parametrize(
    ("status", "headers", "code"),
    [
        (403, {"X-RateLimit-Remaining": "0"}, "connectors.rate_limited"),
        (429, {}, "connectors.rate_limited"),
        (403, {}, "connectors.rejected"),
        (403, {"X-RateLimit-Remaining": "12"}, "connectors.rejected"),
    ],
)
def test_a_spent_rate_limit_is_not_a_refusal(status: int, headers: dict[str, str], code: str) -> None:
    """A 429, or a 403 with no calls left, reports the rate limit; any other 403 stays a refusal (SKY-568)."""
    with pytest.raises(DomainError) as raised:
        transport.raise_for_status(httpx.Response(status, headers=headers), "github")

    assert raised.value.code == code


def test_resolve_commit_reports_the_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """A spent rate limit says so, not that the repository is missing; only an anonymous read advises to connect."""

    def answer(request: httpx.Request) -> httpx.Response:
        """Answer like GitHub after the anonymous quota is spent."""
        return httpx.Response(403, headers={"X-RateLimit-Remaining": "0"}, json={"message": "API rate limit exceeded"})

    monkeypatch.setattr(transport, "CLIENT", httpx.Client(transport=httpx.MockTransport(answer)))

    with pytest.raises(RepoRateLimitError) as anonymous:
        resolve_commit(None, "acme/app", None)
    with pytest.raises(RepoRateLimitError) as linked:
        resolve_commit("gh-token", "acme/app", None)

    assert str(anonymous.value) == "GitHub's rate limit is reached. Try again later. Connect GitHub to raise the limit."
    assert str(linked.value) == "GitHub's rate limit is reached. Try again later."


@pytest.fixture
def github_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """Configure the Skynet GitHub App next to a classic OAuth app."""
    monkeypatch.setattr(settings, "github_oauth_client_id", "classic-id")
    monkeypatch.setattr(settings, "github_oauth_client_secret", SecretStr("classic-secret"))
    monkeypatch.setattr(settings, "github_app_slug", "skynet-ml")
    monkeypatch.setattr(settings, "github_app_client_id", "app-id")
    monkeypatch.setattr(settings, "github_app_client_secret", SecretStr("app-secret"))


@pytest.fixture
def no_github_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """Leave the Skynet GitHub App unconfigured, with only the classic OAuth app."""
    monkeypatch.setattr(settings, "github_oauth_client_id", "classic-id")
    monkeypatch.setattr(settings, "github_oauth_client_secret", SecretStr("classic-secret"))
    for name in ("github_app_slug", "github_app_client_id", "github_app_client_secret"):
        monkeypatch.setattr(settings, name, None)


class _FakeVault:
    """Hold one GitHub connector in memory, as the connector vault does."""

    def __init__(self, secret: ConnectorSecret) -> None:
        """Store the connector.

        Args:
            secret: The stored connector.
        """
        self.secret = secret
        self.saved: dict[str, Any] = {}
        self.invalid = False

    def resolve(self, _username: str, _provider: str) -> ConnectorSecret:
        """Return the stored connector.

        Returns:
            The connector.
        """
        return self.secret

    def get(self, _username: str, _provider: str) -> None:
        """Return no secret-free view; the refresh then keeps no label or scopes."""

    def save(self, _username: str, _provider: str, **fields: Any) -> None:
        """Record the refreshed tokens.

        Args:
            **fields: The saved fields.
        """
        self.saved = fields

    def mark_invalid(self, _username: str, _provider: str) -> None:
        """Record that the connector needs a reconnect."""
        self.invalid = True


def _expired_app_token() -> ConnectorSecret:
    """Build a stored App user token that expired a minute ago.

    Returns:
        The connector.
    """
    return ConnectorSecret(
        access_token="ghu_old",
        refresh_token="ghr_old",
        expires_at=datetime.now(UTC) - timedelta(minutes=1),
        auth_method="oauth",
    )


@pytest.mark.usefixtures("github_app")
def test_oauth_start_uses_the_github_app_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """With the three App settings set, the GitHub sign-in uses the App client id and sends no scope."""
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode()))

    app = github.oauth_app()
    query = parse_qs(urlsplit(oauth.build_authorize_url(app, "alice", "https://api.test/cb")).query)

    assert (app.client_id, app.client_secret) == ("app-id", "app-secret")
    assert query["client_id"] == ["app-id"]
    assert "scope" not in query


@pytest.mark.usefixtures("no_github_app")
def test_oauth_start_keeps_the_classic_oauth_app_without_the_github_app() -> None:
    """With the App settings unset, the classic OAuth app and its scopes still drive the sign-in."""
    app = github.oauth_app()

    assert (app.client_id, app.client_secret, app.scopes) == ("classic-id", "classic-secret", github.SCOPES)
    assert github.app_install_url() is None


@pytest.mark.usefixtures("github_app")
def test_an_expired_app_token_refreshes_with_its_refresh_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """An expired App user token is refreshed with the App client, and the new pair is stored."""
    vault = _FakeVault(_expired_app_token())
    sent: list[dict[str, str]] = []

    def answer(url: str, *, data: dict[str, str], **_kwargs: Any) -> httpx.Response:
        """Record the grant and answer like GitHub's token endpoint."""
        sent.append(data)
        body = {"access_token": "ghu_new", "refresh_token": "ghr_new", "expires_in": 28800, "scope": ""}
        return httpx.Response(200, json=body)

    monkeypatch.setattr(oauth.httpx, "post", answer)
    monkeypatch.setattr(github_repo, "ConnectorVault", lambda _engine: vault)

    assert github_token(object(), "alice") == "ghu_new"
    assert sent == [
        {
            "grant_type": "refresh_token",
            "refresh_token": "ghr_old",
            "client_id": "app-id",
            "client_secret": "app-secret",
        }
    ]
    assert vault.saved["refresh_token"] == "ghr_new"
    assert vault.saved["expires_at"] > datetime.now(UTC)
    assert not vault.invalid


@pytest.mark.usefixtures("github_app")
def test_a_refused_refresh_token_marks_github_for_reconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub's ``bad_refresh_token`` answer marks the connector invalid and asks the user to connect again."""
    vault = _FakeVault(_expired_app_token())

    def refuse(*_args: Any, **_kwargs: Any) -> httpx.Response:
        """Answer like GitHub for a spent or revoked refresh token."""
        return httpx.Response(200, json={"error": "bad_refresh_token"})

    monkeypatch.setattr(oauth.httpx, "post", refuse)
    monkeypatch.setattr(github_repo, "ConnectorVault", lambda _engine: vault)

    with pytest.raises(RepoFetchError, match="Connect GitHub again"):
        github_token(object(), "alice")
    assert vault.invalid
    assert vault.saved == {}


@pytest.mark.usefixtures("github_app")
def test_a_refresh_race_loser_uses_the_winners_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """When a parallel caller spent the single-use refresh token first, the loser uses its stored pair."""
    vault = _FakeVault(_expired_app_token())
    winner = ConnectorSecret(
        access_token="ghu_winner",
        refresh_token="ghr_winner",
        expires_at=datetime.now(UTC) + timedelta(hours=8),
        auth_method="oauth",
    )

    def refuse_after_the_winner_saved(*_args: Any, **_kwargs: Any) -> httpx.Response:
        """Store the winner's pair, then refuse the spent refresh token like GitHub."""
        vault.secret = winner
        return httpx.Response(200, json={"error": "bad_refresh_token"})

    monkeypatch.setattr(oauth.httpx, "post", refuse_after_the_winner_saved)
    monkeypatch.setattr(github_repo, "ConnectorVault", lambda _engine: vault)

    assert github_token(object(), "alice") == "ghu_winner"
    assert not vault.invalid
    assert vault.saved == {}


def _not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer every GitHub API call with a 404.

    Args:
        monkeypatch: The test's patcher.
    """
    monkeypatch.setattr(
        transport, "CLIENT", httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(404, json={})))
    )


@pytest.mark.usefixtures("github_app")
def test_a_repository_outside_the_installation_links_to_the_app_install(monkeypatch: pytest.MonkeyPatch) -> None:
    """A 404 with an App user token says where to install the App; a PAT or classic token keeps the plain message."""
    _not_found(monkeypatch)

    with pytest.raises(RepoFetchError) as app_token:
        resolve_commit("ghu_token", "acme/app", "main")
    for other in ("gho_token", "github_pat_token", "ghp_token"):
        with pytest.raises(RepoFetchError) as raised:
            resolve_commit(other, "acme/app", "main")
        assert str(raised.value) == "GitHub could not find acme/app at 'main'."

    assert "https://github.com/apps/skynet-ml/installations/new" in str(app_token.value)


@pytest.mark.usefixtures("no_github_app")
def test_a_missing_repository_has_no_install_link_without_the_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without the App, a 404 keeps the plain message."""
    _not_found(monkeypatch)

    with pytest.raises(RepoFetchError) as raised:
        resolve_commit("gho_token", "acme/app", "main")

    assert str(raised.value) == "GitHub could not find acme/app at 'main'."
