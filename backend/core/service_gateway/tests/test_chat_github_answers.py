"""The text that the web chat shows for each GitHub call and each kind of failed answer (SKY-1403)."""

from __future__ import annotations

import asyncio
import gzip
import os
import shlex
import shutil
import subprocess
import threading
from collections.abc import Callable, Generator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from core.api.auth import AuthenticatedUser, get_authenticated_user
from core.api.errors import DomainError
from core.api.remote_mcp_repo import repository_issues
from core.api.routers.connectors import create_connectors_router
from core.config import settings
from core.connectors import oauth, repo_hosts, transport
from core.connectors.credentials import connector_secret
from core.connectors.github_publish import (
    COMMIT_AUTHOR,
    RepoPublishError,
    find_open_pull_request,
    merge_base,
    open_pull_request,
    push_edits,
)
from core.connectors.github_repo import RepoFetchError, RepoRateLimitError, github_token, resolve_commit
from core.connectors.vault import ConnectorVault
from core.service_gateway.agents import chat_repo_publish
from core.service_gateway.agents.chat_repo import _choice, _refused
from core.service_gateway.agents.chat_repo_publish import ChangeRefusedError, prepare_change
from core.service_gateway.agents.generalist import _TurnAuthoringFlag
from core.service_gateway.agents.repo_browser import RepoCheckoutError, checkout_fetcher, fetch_repo_tarball
from core.service_gateway.agents.workspace_tools import open_repo, workspace_tools
from core.storage.models import Base
from core.worker import repo_staging

REPO = "acme/shop"
QUOTA = "GitHub's rate limit is reached. Try again later."


def _fail(error: type[httpx.RequestError]) -> Callable[[httpx.Request], httpx.Response]:
    """Make an answer for a request that never gets one.

    Args:
        error: The transport failure.

    Returns:
        The handler.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        """Fail in place of an answer.

        Raises:
            httpx.RequestError: Always.
        """
        raise error("down", request=request)

    return handler


def _status(
    status: int, headers: dict[str, str] | None = None, message: str = "no"
) -> Callable[[httpx.Request], httpx.Response]:
    """Make an answer with an error status.

    Args:
        status: The HTTP status.
        headers: The response's headers.
        message: The message in the response's body.

    Returns:
        The handler.
    """
    return lambda _request: httpx.Response(status, headers=headers, json={"message": message})


ANSWERS = {
    "not found": _status(404),
    "no permission": _status(403, {"x-ratelimit-remaining": "12"}),
    "expired token": _status(401, {"x-ratelimit-remaining": "12"}),
    "spent quota": _status(403, {"x-ratelimit-remaining": "0"}),
    "rate limit": _status(429),
    # GitHub's secondary limit leaves calls in the quota, and its retry-after header is optional.
    "secondary limit, header": _status(403, {"x-ratelimit-remaining": "12", "retry-after": "60"}),
    "secondary limit, message": _status(
        403, {"x-ratelimit-remaining": "12"}, "You have exceeded a secondary rate limit. Please wait a few minutes."
    ),
    "server error": _status(500),
    "unavailable": _status(503),
    "timeout": _fail(httpx.ReadTimeout),
    "no network": _fail(httpx.ConnectError),
}
SECONDARY = {"secondary limit, header", "secondary limit, message"}
QUOTAS = {"spent quota", "rate limit"} | SECONDARY
OUTAGES = {"server error", "unavailable", "timeout", "no network"}


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Give a database with Alice's GitHub link, whose access token is stale.

    Args:
        monkeypatch: Sets the vault key and the GitHub App.

    Returns:
        The engine.
    """
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode()))
    monkeypatch.setattr(settings, "github_app_slug", "skynet-ml")
    monkeypatch.setattr(settings, "github_app_client_id", "app-id")
    monkeypatch.setattr(settings, "github_app_client_secret", SecretStr("app-secret"))
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    ConnectorVault(engine).save(
        "alice",
        "github",
        access_token="ghu_old",
        auth_method="oauth",
        account_label="alice",
        refresh_token="ghr_old",
        expires_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    return engine


def _prepare(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prepare a pull request from a commit, which first asks GitHub for the default branch.

    Args:
        monkeypatch: Gives the chat a saved copy and a token.
    """

    class Runner:
        """The chat's runner with a selected repository and nothing left to save."""

        def repo_folders(self) -> dict[str, SimpleNamespace]:
            """Return the selected repository."""
            return {"repo": SimpleNamespace(repository=REPO, ref="")}

        def save_workspace(self) -> list[str]:
            """Return the paths that were not saved."""
            return []

    saved = SimpleNamespace(repository=REPO, ref="", commit="c" * 40)
    monkeypatch.setattr(chat_repo_publish, "SandboxCommandRunner", Runner)
    monkeypatch.setattr(chat_repo_publish, "held_chat_runner", lambda _cid: Runner())
    monkeypatch.setattr(chat_repo_publish, "workspace_store", lambda *_: SimpleNamespace(load=lambda *_: saved))
    monkeypatch.setattr(chat_repo_publish, "github_token", lambda *_: "gho_t")
    prepare_change(None, "alice", "chat-1", {"title": "Fix", "body": ""})


CANNOT_READ = f"Your GitHub connection cannot read {REPO}."
# Each call, its text for "not found" and for "no permission", and what Skynet could not do in an outage.
CALLS: dict[str, tuple[Callable[[pytest.MonkeyPatch], Any], str, str, str]] = {
    "find the branch": (
        lambda _: resolve_commit("gho_t", REPO, "heads/dev"),
        f"GitHub could not find {REPO} at 'heads/dev'.",
        f"GitHub refused to show {REPO} at 'heads/dev'.",
        f"read {REPO}",
    ),
    "find the default branch": (_prepare, CANNOT_READ, CANNOT_READ, f"read {REPO}"),
    "download the files": (
        lambda _: fetch_repo_tarball("gho_t", REPO, "dev"),
        f"GitHub did not send {REPO} at dev.",
        f"GitHub did not send {REPO} at dev.",
        f"download {REPO} at dev",
    ),
    "compare with a branch": (
        lambda _: merge_base("gho_t", REPO, "dev", "c" * 40),
        f"GitHub could not compare {REPO} with the branch 'dev'.",
        f"GitHub could not compare {REPO} with the branch 'dev'.",
        f"compare {REPO}",
    ),
    "list the pull requests": (
        lambda _: find_open_pull_request("gho_t", REPO, head="skynet/x", base_branch="dev"),
        "GitHub refused to list the open pull requests.",
        "GitHub refused to list the open pull requests.",
        "list the open pull requests",
    ),
}


@pytest.mark.parametrize("answer", ANSWERS)
@pytest.mark.parametrize("call", CALLS)
def test_a_failed_call_names_only_a_proven_cause(monkeypatch: pytest.MonkeyPatch, call: str, answer: str) -> None:
    """A refusal is named only for a refusal; a spent limit and an outage say to try again later."""
    run, missing, refused, action = CALLS[call]
    monkeypatch.setattr(transport, "CLIENT", httpx.Client(transport=httpx.MockTransport(ANSWERS[answer])))

    with pytest.raises(RuntimeError) as shown:
        run(monkeypatch)

    assert str(shown.value) == _expected(answer, missing, refused, action)
    if call == "find the branch":
        # A run gives no advice to connect GitHub after this type.
        assert isinstance(shown.value, RepoRateLimitError) is (answer in QUOTAS - SECONDARY)
        assert _refused(shown.value) is (answer in {"not found", "no permission", "expired token"})


@pytest.mark.parametrize("draft", [True, False], ids=["draft", "second try without draft"])
@pytest.mark.parametrize("answer", ANSWERS)
def test_a_failed_pull_request_names_only_a_proven_cause(
    monkeypatch: pytest.MonkeyPatch, answer: str, draft: bool
) -> None:
    """The request that opens the pull request follows the same rule, also after GitHub refused a draft."""

    def handler(request: httpx.Request) -> httpx.Response:
        """List no pull request, refuse a draft when the test says so, and give the answer to the rest.

        Args:
            request: The request.

        Returns:
            GitHub's response.
        """
        if request.method == "GET":
            return httpx.Response(200, json=[])
        if not draft and b'"draft"' in request.content:
            return httpx.Response(422, json={})
        return ANSWERS[answer](request)

    monkeypatch.setattr(transport, "CLIENT", httpx.Client(transport=httpx.MockTransport(handler)))
    refused = "GitHub refused to open the pull request."

    with pytest.raises(RuntimeError) as shown:
        open_pull_request("gho_t", REPO, head="skynet/x", base_branch="dev", title="t", body="b")

    assert str(shown.value) == _expected(answer, refused, refused, "open the pull request")


@pytest.mark.parametrize("answer", ANSWERS)
def test_a_failed_token_refresh_names_only_a_proven_cause(
    monkeypatch: pytest.MonkeyPatch, engine: Any, answer: str
) -> None:
    """The user connects GitHub again only when GitHub refused the refresh, in the chat and in the picker."""
    # A refresh is a POST through the module's own function, not the shared client.
    with httpx.Client(transport=httpx.MockTransport(ANSWERS[answer])) as client:
        monkeypatch.setattr(oauth.httpx, "post", client.post)
        again = "Reconnect GitHub: your GitHub connection no longer works."

        with pytest.raises(RepoFetchError) as shown:
            github_token(engine, "alice")
        code = _picker(engine, "branches")["code"]

    assert str(shown.value) == _expected(answer, again, again, "renew your GitHub connection")
    if answer in QUOTAS:
        assert code == "connectors.rate_limited"
    elif answer in OUTAGES:
        assert code in {"connectors.unreachable", "connectors.provider_error"}
    else:
        assert code == "connectors.expired"


PICKER_TEXTS = {
    "not found": "That item wasn't found on GitHub, or your account can't access it.",
    "no permission": "GitHub refused the request. Your credentials may not have access to this item.",
    "expired token": "GitHub refused the request. Your credentials may not have access to this item.",
    **dict.fromkeys(QUOTAS, QUOTA),
    "server error": "GitHub returned an unexpected error (HTTP 500). Try again in a moment.",
    "unavailable": "GitHub returned an unexpected error (HTTP 503). Try again in a moment.",
    "timeout": "GitHub could not be reached. Try again in a moment.",
    "no network": "GitHub could not be reached. Try again in a moment.",
}


@pytest.mark.parametrize("path", ["repos", "branches"])
@pytest.mark.parametrize("answer", ANSWERS)
def test_the_picker_names_only_a_proven_cause(
    monkeypatch: pytest.MonkeyPatch, engine: Any, answer: str, path: str
) -> None:
    """Both lists of the picker have one text for each kind of answer."""
    ConnectorVault(engine).save("alice", "github", access_token="gho_t", auth_method="token", account_label="alice")
    monkeypatch.setattr(transport, "CLIENT", httpx.Client(transport=httpx.MockTransport(ANSWERS[answer])))

    shown = _picker(engine, path)

    assert shown["detail"] == PICKER_TEXTS[answer]
    assert (shown["code"] == "connectors.rate_limited") is (answer in QUOTAS)
    assert (shown["status"] == 429) is (answer in QUOTAS)


@pytest.mark.parametrize("answer", ANSWERS)
def test_a_failed_comparison_names_only_a_proven_cause(monkeypatch: pytest.MonkeyPatch, answer: str) -> None:
    """A comparison that GitHub does not make says nothing about a rewrite of the branch."""

    def handler(request: httpx.Request) -> httpx.Response:
        """Give the answer to the comparison, and find each commit.

        Args:
            request: The request.

        Returns:
            GitHub's response.
        """
        if "/compare/" in request.url.path:
            return ANSWERS[answer](request)
        return httpx.Response(200, json={"sha": "c" * 40})

    monkeypatch.setattr(transport, "CLIENT", httpx.Client(transport=httpx.MockTransport(handler)))

    with pytest.raises(ChangeRefusedError) as shown:
        chat_repo_publish._check_base("gho_t", REPO, "dev", "d" * 40, "c" * 40)

    if answer in QUOTAS:
        expected = QUOTA
    elif answer in OUTAGES:
        expected = "GitHub did not say whether the branch 'dev' holds the commit of these edits. Try again later."
    elif answer in {"no permission", "expired token"}:
        expected = "GitHub refused to compare the branch 'dev' with the commit of these edits."
    else:
        # GitHub finds the commit, so its 404 means that the branch was rewritten.
        expected = chat_repo_publish._NOT_HELD.format("dev")
    assert str(shown.value) == expected


URL = f"https://github.com/{REPO}.git/"
HTTP = f"fatal: unable to access '{URL}': The requested URL returned error: "
NO_PUSH = "GitHub did not answer, so Skynet could not push the branch. Try again later."
# What git writes for each answer of GitHub, and the text for the user.
GIT_ANSWERS = {
    "not found": (
        f"remote: Repository not found.\nfatal: repository '{URL}' not found",
        f"Could not push the branch: git {{}} failed: fatal: repository '{URL}' not found",
    ),
    "no permission": (
        f"remote: Permission to {REPO}.git denied to alice.\n{HTTP}403",
        f"Could not push the branch: git {{}} failed: {HTTP}403",
    ),
    "expired token": (
        f"remote: Invalid username or token.\nfatal: Authentication failed for '{URL}'",
        f"Could not push the branch: git {{}} failed: fatal: Authentication failed for '{URL}'",
    ),
    "rate limit": (f"{HTTP}429", QUOTA),
    "secondary limit": (f"remote: You have exceeded a secondary rate limit.\n{HTTP}403", QUOTA),
    "server error": (f"remote: Internal Server Error\n{HTTP}500", NO_PUSH),
    "unavailable": (
        "error: RPC failed; HTTP 503 curl 22 The requested URL returned error: 503\n"
        "send-pack: unexpected disconnect while reading sideband packet\nfatal: the remote end hung up unexpectedly",
        NO_PUSH,
    ),
    "timeout": (f"fatal: unable to access '{URL}': Operation timed out after 300000 milliseconds", NO_PUSH),
    "lost connection": ("error: RPC failed; curl 56 Recv failure: Connection reset by peer\nfatal: early EOF", NO_PUSH),
    "no network": (f"fatal: unable to access '{URL}': Could not resolve host: github.com", NO_PUSH),
    "rule of the repository": (
        "remote: error: GH013: Repository rule violations found.\nremote: - path: docs/secondary rate limit.md\n"
        "error: failed to push some refs",
        "Could not push the branch: git {} failed: error: failed to push some refs",
    ),
}


@pytest.mark.parametrize("command", ["fetch", "push"])
@pytest.mark.parametrize("answer", GIT_ANSWERS)
def test_a_failed_push_names_only_a_proven_cause(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, answer: str, command: str
) -> None:
    """The fetch before the push and the push itself follow the same rule; a fake git gives GitHub's answer."""
    stderr, expected = GIT_ANSWERS[answer]
    real = shutil.which("git")
    source = tmp_path / "source"
    for arguments in (
        ["init", "--quiet", "--initial-branch=dev", str(source)],
        ["-C", str(source), "config", "uploadpack.allowFilter", "true"],
        ["-C", str(source), "config", "uploadpack.allowAnySHA1InWant", "true"],
        ["-C", str(source), *COMMIT_AUTHOR, "commit", "--quiet", "--allow-empty", "-m", "one"],
    ):
        subprocess.run([str(real), *arguments], check=True)
    commit = subprocess.check_output([str(real), "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    (tmp_path / "answer").write_text(f"{stderr}\n")
    folder = tmp_path / "bin"
    folder.mkdir()
    fake = folder / "git"
    fake.write_text(
        f'#!/bin/sh\nfor word in "$@"; do\n  if [ "$word" = {command} ]; then\n'
        f"    cat {shlex.quote(str(tmp_path / 'answer'))} >&2\n    exit 128\n  fi\ndone\n"
        f'exec {shlex.quote(str(real))} "$@"\n'
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    patch = "diff --git a/n b/n\nnew file mode 100644\n--- /dev/null\n+++ b/n\n@@ -0,0 +1 @@\n+x\n"

    with pytest.raises(RepoPublishError) as shown:
        push_edits(REPO, commit, patch, "skynet/x", "Fix", None, remote=source.as_uri())

    assert str(shown.value) == expected.format(command)


class _GitServer(ThreadingHTTPServer):
    """A Git host on this computer that answers one kind of request with an error status."""

    def __init__(self, root: Path) -> None:
        """Serve the repositories of a folder.

        Args:
            root: The folder.
        """
        super().__init__(("127.0.0.1", 0), _GitHandler)
        self.root = root
        self.url = f"http://127.0.0.1:{self.server_port}/r.git"
        self.negotiation: int | None = None
        self.push: int | None = None
        self.negotiations = 0


class _GitHandler(BaseHTTPRequestHandler):
    """Give each request to git's own server program, unless the test wants an error."""

    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        """Write nothing.

        Args:
            format: The message.
            *args: Its values.
        """

    def _body(self) -> bytes:
        """Read the request's body, which git sends whole or in chunks.

        Returns:
            The body, unpacked.
        """
        body = b""
        if self.headers.get("Transfer-Encoding"):
            while size := int(self.rfile.readline(), 16):
                body += self.rfile.read(size)
                self.rfile.readline()
            self.rfile.readline()
        else:
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        return gzip.decompress(body) if self.headers.get("Content-Encoding") == "gzip" else body

    def _reply(self, status: int, headers: list[tuple[str, str]], body: bytes) -> None:
        """Send one response.

        Args:
            status: The HTTP status.
            headers: The headers, without the length.
            body: The body.
        """
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        """Answer one request."""
        server = cast(_GitServer, self.server)
        body = self._body()
        path, _, query = self.path.partition("?")
        # Only the negotiation before a push asks the server to wait for the word "done".
        if b"wait-for-done" in body:
            server.negotiations += 1
            if server.negotiation:
                self._reply(server.negotiation, [], b"")
                return
        if server.push and "git-receive-pack" in self.path:
            self._reply(server.push, [], b"")
            return
        environment = {
            **os.environ,
            "GIT_PROJECT_ROOT": str(server.root),
            "GIT_HTTP_EXPORT_ALL": "1",
            "PATH_INFO": path,
            "QUERY_STRING": query,
            "REQUEST_METHOD": self.command,
            "CONTENT_TYPE": self.headers.get("Content-Type", ""),
            "GIT_PROTOCOL": self.headers.get("Git-Protocol", ""),
            "REMOTE_USER": "alice",
        }
        output = subprocess.run(
            ["git", "http-backend"], check=False, input=body, env=environment, capture_output=True
        ).stdout
        head, _, content = output.partition(b"\r\n\r\n")
        fields = dict(line.split(": ", 1) for line in head.decode().split("\r\n"))
        self._reply(int(fields.pop("Status", "200")[:3]), list(fields.items()), content)

    do_POST = do_GET  # noqa: N815


@pytest.fixture
def git_server(tmp_path: Path) -> Generator[_GitServer]:
    """Run a local Git host with one repository, whose branch ``dev`` has one commit.

    Args:
        tmp_path: Holds the repository.

    Yields:
        The server.
    """
    bare = tmp_path / "r.git"
    work = tmp_path / "work"
    for arguments in (
        ["init", "--quiet", "--bare", "--initial-branch=dev", str(bare)],
        ["-C", str(bare), "config", "http.receivepack", "true"],
        ["-C", str(bare), "config", "uploadpack.allowFilter", "true"],
        ["-C", str(bare), "config", "uploadpack.allowAnySHA1InWant", "true"],
        ["init", "--quiet", "--initial-branch=dev", str(work)],
        ["-C", str(work), *COMMIT_AUTHOR, "commit", "--quiet", "--allow-empty", "-m", "one"],
        ["-C", str(work), "push", "--quiet", str(bare), "dev"],
    ):
        subprocess.run(["git", *arguments], check=True)
    server = _GitServer(tmp_path)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    yield server
    server.shutdown()
    thread.join()
    server.server_close()


PATCH = "diff --git a/n b/n\nnew file mode 100644\n--- /dev/null\n+++ b/n\n@@ -0,0 +1 @@\n+x\n"
RULE = """#!/bin/sh
echo 'error: GH013: Repository rule violations found.' >&2
echo 'error: The requested URL returned error: 503' >&2
exit 1
"""
# How the push itself ends, and the text for the user; None for a push that works.
PUSH_ENDS = {
    "accepted": None,
    "rule of the repository": "Could not push the branch: git push failed: error: failed to push some refs to '{url}'",
    "no permission": (
        "Could not push the branch: git push failed: "
        "fatal: unable to access '{url}/': The requested URL returned error: 403"
    ),
    "stale branch": "No branch on GitHub holds the commit that the edits started from.",
    "rate limit": QUOTA,
    "unavailable": NO_PUSH,
}


@pytest.mark.parametrize("end", PUSH_ENDS)
@pytest.mark.parametrize("negotiation", [None, 403, 429, 503])
def test_the_push_text_comes_from_the_answer_that_ended_the_push(
    git_server: _GitServer, negotiation: int | None, end: str
) -> None:
    """Git goes on after a failed negotiation, so that failure never names the reason of a failed push."""
    bare = git_server.root / "r.git"
    commit = subprocess.check_output(["git", "-C", str(bare), "rev-parse", "dev"], text=True).strip()
    git_server.negotiation = negotiation
    git_server.push = {"no permission": 403, "rate limit": 429, "unavailable": 503}.get(end)
    if end == "rule of the repository":
        hook = bare / "hooks" / "pre-receive"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(RULE)
        hook.chmod(0o755)
    if end == "stale branch":
        subprocess.run(["git", "-C", str(bare), "update-ref", "-d", "refs/heads/dev"], check=True)
    expected = PUSH_ENDS[end]

    if expected is None:
        head = push_edits(REPO, commit, PATCH, "skynet/x", "Fix", None, remote=git_server.url)
        pushed = subprocess.check_output(["git", "-C", str(bare), "rev-parse", "skynet/x"], text=True).strip()
        assert pushed == head
    else:
        with pytest.raises(RepoPublishError) as shown:
            push_edits(REPO, commit, PATCH, "skynet/x", "Fix", None, remote=git_server.url)
        assert str(shown.value) == expected.format(url=git_server.url)
    # A server that refuses the push can answer before git negotiates.
    assert git_server.negotiations or git_server.push


REFUSED_LIST = f"GitHub refused to list {REPO}."


def _read(token: Callable[[], str | None], ref: str = "main", path: str = "") -> Any:
    """Call a read tool of a plain web chat with a repository.

    Args:
        token: Returns the user's token.
        ref: The selected branch or commit.
        path: The file to read; empty lists the root folder.

    Returns:
        What the tool gives the agent.
    """
    state: Any = {"repository": REPO, "repo_provider": "github", "repo_branch": ref}
    tools = {tool.name: tool for tool in workspace_tools(state, _TurnAuthoringFlag(), github_token=token)}
    return asyncio.run(tools["read_repo_file" if path else "list_repo_folder"].acall(path=path))


# Why a read has a token or none, and what GitHub answers to the refresh of the stale link.
TOKENS: dict[str, Callable[[httpx.Request], httpx.Response] | None] = {
    "connected": None,
    "never connected": None,
    "expired": _status(400),
    "no answer to the refresh": _status(503),
    "limit at the refresh": _status(429),
}
UNAVAILABLE = {
    "no answer to the refresh": "GitHub did not answer, so Skynet could not renew your GitHub connection."
    " Try again later.",
    "limit at the refresh": QUOTA,
}
LIMIT_ADVICE = {
    "never connected": f"{QUOTA} Connect GitHub to raise the limit.",
    "expired": f"{QUOTA} Your GitHub connection no longer works. Reconnect GitHub to raise the limit.",
}
PUBLIC_ONLY = {
    "never connected": " Without a GitHub connection, only a public repository can be read."
    " Connect GitHub to optimize a private repository.",
    "expired": " Your GitHub connection no longer works, so only a public repository can be read."
    " Reconnect GitHub to optimize a private repository.",
    **dict.fromkeys(
        UNAVAILABLE,
        " Skynet could not load your GitHub connection now, so only a public repository can be read. Try again later.",
    ),
}


@pytest.fixture
def token_state(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, engine: Any) -> Generator[str]:
    """Put Alice's connection in one state of :data:`TOKENS`.

    Args:
        request: Holds the state.
        monkeypatch: Gives GitHub's answer to the refresh.
        engine: The database, with the stale link.

    Yields:
        The state.
    """
    state = request.param
    vault = ConnectorVault(engine)
    if state == "connected":
        vault.save("alice", "github", access_token="gho_t", auth_method="token", account_label="alice")
    if state == "never connected":
        vault.remove("alice", "github")
    with httpx.Client(transport=httpx.MockTransport(TOKENS[state] or _status(500))) as client:
        monkeypatch.setattr(oauth.httpx, "post", client.post)
        yield state


every_token_state = pytest.mark.parametrize("token_state", TOKENS, indirect=True)


def _loader(engine: Any, provider: str = "github") -> Callable[[], str | None]:
    """Make the function that loads the token as the chat's route does.

    Args:
        engine: The database.
        provider: The repository host.

    Returns:
        The function.
    """

    def token() -> str | None:
        """Return the token, or raise why there is none."""
        try:
            return connector_secret(ConnectorVault(engine), "alice", provider).access_token
        except DomainError as error:
            if (outage := oauth.refresh_outage(error)) is not None:
                raise outage from error
            raise

    return token


def _answer_with(monkeypatch: pytest.MonkeyPatch, handler: Callable[[httpx.Request], httpx.Response]) -> None:
    """Give one answer to each request of the shared client.

    Args:
        monkeypatch: Replaces the client.
        handler: The answer.
    """
    monkeypatch.setattr(transport, "CLIENT", httpx.Client(transport=httpx.MockTransport(handler)))


@every_token_state
@pytest.mark.parametrize("ref", ["main", "c" * 40], ids=["branch", "commit"])
@pytest.mark.parametrize("answer", ANSWERS)
def test_a_failed_list_names_only_a_proven_cause(
    monkeypatch: pytest.MonkeyPatch, engine: Any, answer: str, ref: str, token_state: str
) -> None:
    """The chat's read tools say to connect only without a connection, and to reconnect only a dead one."""
    _answer_with(monkeypatch, ANSWERS[answer])
    refused = REFUSED_LIST + PUBLIC_ONLY.get(token_state, "")
    expected = _expected(answer, refused, refused, f"list {REPO}")
    if answer in QUOTAS:
        expected = LIMIT_ADVICE.get(token_state, QUOTA)

    assert _read(_loader(engine), ref) == {"error": UNAVAILABLE.get(token_state, expected)}


def _github_files(contents: Callable[[httpx.Request], httpx.Response]) -> Callable[[httpx.Request], httpx.Response]:
    """Make a GitHub that lists one file and answers its download as the test says.

    Args:
        contents: The answer to the download.

    Returns:
        The handler.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        """Answer one request."""
        if "/contents/" in request.url.path:
            return contents(request)
        if "/git/trees/" in request.url.path:
            return httpx.Response(200, json={"tree": [{"path": "app.py", "type": "blob", "size": 2}]})
        return httpx.Response(200, json={"sha": "c" * 40})

    return handler


@every_token_state
@pytest.mark.parametrize("answer", ANSWERS)
def test_a_failed_file_read_names_only_a_proven_cause(
    monkeypatch: pytest.MonkeyPatch, engine: Any, answer: str, token_state: str
) -> None:
    """One file that GitHub does not send follows the same rule."""
    _answer_with(monkeypatch, _github_files(ANSWERS[answer]))
    refused = f"Could not read it: {404 if answer == 'not found' else 409}: {PICKER_TEXTS[answer]}"
    expected = _expected(answer, refused, refused, f"read {REPO}")
    if answer in QUOTAS:
        expected = LIMIT_ADVICE.get(token_state, QUOTA)

    assert _read(_loader(engine), path="app.py") == {"error": expected}


@every_token_state
@pytest.mark.parametrize("answer", ANSWERS)
def test_a_failed_download_names_only_a_proven_cause(
    monkeypatch: pytest.MonkeyPatch, engine: Any, answer: str, token_state: str
) -> None:
    """The checkout of the selected repository follows the same rule."""
    _answer_with(monkeypatch, ANSWERS[answer])
    refused = f"GitHub did not send {REPO} at dev."
    expected = _expected(answer, refused, refused, f"download {REPO} at dev")
    if answer in QUOTAS:
        expected = LIMIT_ADVICE.get(token_state, QUOTA)

    with pytest.raises(RepoCheckoutError) as shown:
        checkout_fetcher(_loader(engine), REPO, "dev")()

    assert str(shown.value) == expected


@every_token_state
@pytest.mark.parametrize("answer", ANSWERS)
def test_a_failed_download_after_the_choice_names_only_a_proven_cause(
    monkeypatch: pytest.MonkeyPatch, engine: Any, answer: str, token_state: str
) -> None:
    """The choice finds the commit, and its download still knows why there is no token."""
    _answer_with(
        monkeypatch,
        lambda request: (
            ANSWERS[answer](request) if "/tarball" in request.url.path else httpx.Response(200, json={"sha": "c" * 40})
        ),
    )

    choice = _choice(_loader(engine), "alice", REPO, "dev")

    if token_state in UNAVAILABLE:
        assert (choice.state, choice.fetch) == ("outage", None)
        return
    assert choice.fetch is not None
    with pytest.raises(RepoCheckoutError) as shown:
        choice.fetch("c" * 40)
    assert ("Connect GitHub" in str(shown.value)) is (answer in QUOTAS and token_state == "never connected")
    assert ("Reconnect GitHub" in str(shown.value)) is (answer in QUOTAS and token_state == "expired")


@every_token_state
@pytest.mark.parametrize("answer", ANSWERS)
def test_a_failed_choice_names_only_a_proven_cause(
    monkeypatch: pytest.MonkeyPatch, engine: Any, answer: str, token_state: str
) -> None:
    """The chat's selected repository says to connect or to reconnect only when that is what helps."""
    _answer_with(monkeypatch, ANSWERS[answer])

    choice = _choice(_loader(engine), "alice", REPO, "dev")

    if token_state in UNAVAILABLE or answer in QUOTAS | OUTAGES:
        state, problem = "outage", f"Skynet could not read {REPO} on GitHub now. Send another message to try again."
    elif token_state == "never connected":
        state = "refused"
        problem = (
            f"Skynet cannot read {REPO} now: this account has no GitHub connection."
            " Connect GitHub or select another repository."
        )
    elif token_state == "expired" or answer == "expired token":
        state = "refused"
        problem = (
            f"Skynet cannot read {REPO} now: your GitHub connection no longer works."
            " Reconnect GitHub or select another repository."
        )
    else:
        state = "refused"
        problem = f"Your GitHub connection cannot read {REPO} now. Check its access or select another repository."
    assert (choice.state, choice.problem) == (state, problem)


@every_token_state
@pytest.mark.parametrize("step", ["find the branch", "clone"])
@pytest.mark.parametrize("answer", ANSWERS)
def test_a_failed_run_start_names_only_a_proven_cause(
    monkeypatch: pytest.MonkeyPatch, engine: Any, answer: str, step: str, token_state: str
) -> None:
    """A run and a judge call read the repository with the same rule, and keep their error types."""
    _answer_with(monkeypatch, ANSWERS[answer])
    monkeypatch.setattr(repo_staging, "resolve_repo_secrets", lambda payload, **_: {})

    def clone(*_args: Any, **_options: Any) -> None:
        """Fail as git does.

        Raises:
            RepoFetchError: Always.
        """
        raise RepoFetchError("git fetch failed.")

    monkeypatch.setattr(repo_staging, "fetch_snapshot", clone)
    repo = {"repository": REPO, "branch": "dev", "commit": "c" * 40 if step == "clone" else None}

    with pytest.raises(RepoFetchError) as shown:
        repo_staging.stage_repository(
            {"target": {"kind": "repo", "repo": {**repo, "editable_paths": ["src"], "secrets": []}}},
            username="alice",
            binding_id="b",
            engine=engine,
        )

    advice = PUBLIC_ONLY.get(token_state, "")
    if step == "clone":
        assert str(shown.value) == f"git fetch failed.{advice}"
        return
    limited = answer in QUOTAS - SECONDARY
    assert isinstance(shown.value, RepoRateLimitError) is limited
    if limited:
        assert str(shown.value) == LIMIT_ADVICE.get(token_state, QUOTA)
        return
    missing, refused = (f"GitHub {verb} {REPO} at 'dev'." for verb in ("could not find", "refused to show"))
    assert str(shown.value) == _expected(answer, missing, refused, f"read {REPO}") + advice


@every_token_state
@pytest.mark.parametrize("answer", ANSWERS)
def test_a_failed_draft_check_names_only_a_proven_cause(
    monkeypatch: pytest.MonkeyPatch, engine: Any, answer: str, token_state: str
) -> None:
    """The check of a draft from another agent says why the account has no token."""
    _answer_with(monkeypatch, ANSWERS[answer])
    repo = {"repository": REPO, "branch": "dev", "editable_paths": ["src"]}

    issues, notes, _, _ = repository_issues(SimpleNamespace(engine=engine), "alice", repo)

    expected_notes = {
        "connected": [],
        "never connected": ["GitHub is not connected to this account, so only a public repository can be read."],
    }.get(token_state, [PUBLIC_ONLY.get(token_state, "").strip()])
    advice = {
        "connected": "",
        "never connected": " For a private repository, connect GitHub in Skynet first.",
        "expired": " For a private repository, reconnect GitHub in Skynet first.",
    }.get(token_state, " For a private repository, try again later.")
    assert notes == expected_notes
    [issue] = issues
    assert issue.startswith(f"Cannot read {REPO} at 'dev' on GitHub (connectors.")
    assert issue.endswith(f").{advice}")


@every_token_state
@pytest.mark.parametrize("path", ["repos", "branches", "commits", "tree", "file", "raw"])
@pytest.mark.parametrize("answer", ["spent quota", "rate limit", "not found", "no permission", "unavailable"])
def test_each_picker_route_names_only_a_proven_cause(
    monkeypatch: pytest.MonkeyPatch, engine: Any, answer: str, path: str, token_state: str
) -> None:
    """Each route reports the state of the connection first, and reads anonymously only without a connection."""
    _answer_with(monkeypatch, ANSWERS[answer])

    response = _client(engine).get(f"/connectors/github/{path}", params={"repo": REPO, "path": "app.py"})
    shown = response.json()

    if token_state == "expired":
        assert shown["code"] == "connectors.expired"
    elif token_state in UNAVAILABLE:
        limited = token_state == "limit at the refresh"
        assert shown["detail"] == PICKER_TEXTS["rate limit" if limited else "unavailable"]
    elif token_state == "never connected" and path == "repos":
        assert shown["code"] == "connectors.not_connected"
    elif path == "file" and answer == "not found":
        assert shown["missing"] is True
    else:
        assert shown["detail"] == PICKER_TEXTS[answer]


@pytest.mark.parametrize("provider", ["github", "gitlab"])
@pytest.mark.parametrize(
    "failure", ["never connected", "no refresh token", "refused", "outage", "limit", "no vault", "new vault key"]
)
def test_a_missing_token_says_why(monkeypatch: pytest.MonkeyPatch, engine: Any, failure: str, provider: str) -> None:
    """Each caller of the token gets the same reason, for both hosts."""
    monkeypatch.setattr(settings, "gitlab_oauth_client_id", "app-id")
    monkeypatch.setattr(settings, "gitlab_oauth_client_secret", SecretStr("app-secret"))
    name = {"github": "GitHub", "gitlab": "GitLab"}[provider]
    vault = ConnectorVault(engine)
    if failure == "never connected":
        vault.remove("alice", provider)
    else:
        vault.save(
            "alice",
            provider,
            access_token="old",
            auth_method="oauth",
            account_label="alice",
            refresh_token=None if failure == "no refresh token" else "refresh",
            expires_at=datetime.now(UTC) - timedelta(minutes=1),
        )
    if failure == "no vault":
        monkeypatch.setattr(settings, "byok_vault_key", None)
    if failure == "new vault key":
        monkeypatch.setattr(settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode()))
    renew = {"outage": _status(503), "limit": _status(429)}.get(failure, _status(400))
    expected = {
        "never connected": f"Connect {name}: this account has no {name} connection.",
        "outage": f"{name} did not answer, so Skynet could not renew your {name} connection. Try again later.",
        "limit": f"{name}'s rate limit is reached. Try again later.",
        "no vault": f"Skynet could not load your {name} connection. Try again later.",
    }.get(failure, f"Reconnect {name}: your {name} connection no longer works.")

    with httpx.Client(transport=httpx.MockTransport(renew)) as client:
        monkeypatch.setattr(oauth.httpx, "post", client.post)
        with pytest.raises(RepoFetchError) as shown:
            repo_hosts.host_token(engine, "alice", provider)
        assert str(shown.value) == expected
        if provider == "github":
            with pytest.raises(RepoFetchError) as shown:
                github_token(engine, "alice")
            assert str(shown.value) == expected
        else:
            state = {"repository": REPO, "repo_provider": provider, "repo_branch": "main"}
            _, reason = open_repo(state, _loader(engine, provider))
            if failure == "never connected":
                assert reason == "GitLab is not linked, so the repository cannot be read."
            else:
                assert reason == f"{expected} Skynet cannot read the repository without it."


def test_a_read_after_a_vault_failure_gives_no_advice_to_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    """A connection that Skynet cannot load is not a missing connection."""

    def token() -> str:
        """Fail as a database does.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("database down")

    monkeypatch.setattr(transport, "CLIENT", httpx.Client(transport=httpx.MockTransport(ANSWERS["not found"])))

    assert _read(token) == {"error": "Skynet could not load your GitHub connection. Try again later."}


INSTALL = (
    "GitHub refused to create the repository. Install the Skynet GitHub App on all your repositories and accept its"
    " updated permissions, then retry: https://github.com/apps/skynet-ml/installations/new"
)
RECONNECT = "GitHub refused to create the repository. Reconnect GitHub and retry."
NO_ACCESS = "GitHub refused to create the repository. Your GitHub connection may not have permission to create one."


@pytest.mark.parametrize("token", ["gho_t", "ghu_t"])
@pytest.mark.parametrize("answer", ANSWERS)
def test_a_failed_create_names_only_a_proven_cause(
    monkeypatch: pytest.MonkeyPatch, engine: Any, answer: str, token: str
) -> None:
    """The tool that creates a repository follows the same rule, and keeps its status."""
    ConnectorVault(engine).save("alice", "github", access_token=token, auth_method="token", account_label="alice")
    monkeypatch.setattr(transport, "CLIENT", httpx.Client(transport=httpx.MockTransport(ANSWERS[answer])))

    status, shown = _create(engine)

    refused = INSTALL if token == "ghu_t" else NO_ACCESS
    if answer == "expired token":
        refused = RECONNECT
    assert (status, shown["detail"]) == (502, _expected(answer, NO_ACCESS, refused, "create the repository"))


@pytest.mark.parametrize("step", ["account", "repository"])
@pytest.mark.parametrize("answer", ANSWERS)
def test_a_failed_name_check_blames_nobody(
    monkeypatch: pytest.MonkeyPatch, engine: Any, answer: str, step: str
) -> None:
    """GitHub refuses the name, and then does not say whether the user already has such a repository."""
    ConnectorVault(engine).save("alice", "github", access_token="gho_t", auth_method="token", account_label="alice")

    def handler(request: httpx.Request) -> httpx.Response:
        """Refuse the name, and give the answer at the step of the test."""
        if request.method == "POST":
            return httpx.Response(422, json={})
        if step == "repository" and request.url.path == "/user":
            return httpx.Response(200, json={"login": "alice"})
        return ANSWERS[answer](request)

    monkeypatch.setattr(transport, "CLIENT", httpx.Client(transport=httpx.MockTransport(handler)))

    status, shown = _create(engine)

    if step == "repository" and answer == "not found":
        assert (status, shown["detail"]) == (422, "GitHub does not accept 'app' as a repository name.")
    else:
        unknown = "Could not check GitHub for a repository named 'app'. Retry later."
        assert (status, shown.get("detail")) == (502, unknown)


@pytest.mark.parametrize("answer", ANSWERS)
def test_a_create_after_a_failed_refresh_names_only_a_proven_cause(
    monkeypatch: pytest.MonkeyPatch, engine: Any, answer: str
) -> None:
    """The user connects GitHub again only when GitHub refused the refresh."""
    with httpx.Client(transport=httpx.MockTransport(ANSWERS[answer])) as client:
        monkeypatch.setattr(oauth.httpx, "post", client.post)
        _, shown = _create(engine)

    expired = "Your GitHub session expired. Connect again from Settings."
    assert shown["detail"] == (PICKER_TEXTS[answer] if answer in QUOTAS | OUTAGES else expired)


def _client(engine: Any) -> TestClient:
    """Open the connector routes as Alice.

    Args:
        engine: The database.

    Returns:
        The client, whose errors hold their status, code and text.
    """
    app = FastAPI()
    app.add_exception_handler(
        DomainError,
        lambda _request, error: JSONResponse({"status": error.status_code, "code": error.code, "detail": error.detail}),
    )
    app.include_router(create_connectors_router(job_store=SimpleNamespace(engine=engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username="alice", role="user", groups=()
    )
    return TestClient(app)


def _picker(engine: Any, path: str) -> dict[str, Any]:
    """Ask the picker's route for a list that GitHub does not give.

    Args:
        engine: The database.
        path: The list, ``repos`` or ``branches``.

    Returns:
        The error's status, code and text.
    """
    return _client(engine).get(f"/connectors/github/{path}", params={"repo": REPO}).json()


def _create(engine: Any) -> tuple[int, dict[str, Any]]:
    """Ask for a new repository that GitHub does not create.

    Args:
        engine: The database.

    Returns:
        The HTTP status and the error.
    """
    response = _client(engine).post("/connectors/github/repos", json={"name": "app", "objective": "Sort."})
    return response.status_code, response.json()


def _expected(answer: str, missing: str, refused: str, action: str) -> str:
    """Give the right text of one table cell.

    Args:
        answer: The kind of answer.
        missing: The call's text for "not found".
        refused: The call's text for "no permission".
        action: What Skynet could not do.

    Returns:
        The text.
    """
    if answer in QUOTAS:
        return QUOTA
    if answer in OUTAGES:
        return f"GitHub did not answer, so Skynet could not {action}. Try again later."
    return missing if answer == "not found" else refused


def test_the_mac_reads_a_public_repository_without_a_connection(monkeypatch: pytest.MonkeyPatch, engine: Any) -> None:
    """The Mac holds no GitHub token, which is no outage of the connection."""
    monkeypatch.setattr(settings, "local_mode", True)
    _answer_with(monkeypatch, lambda _: httpx.Response(200, json={"sha": "c" * 40}))

    assert _choice(_loader(engine), "alice", REPO, "dev").state == "ok"
