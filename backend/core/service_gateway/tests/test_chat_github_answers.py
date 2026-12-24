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
from core.api.routers.connectors import create_connectors_router
from core.config import settings
from core.connectors import oauth, transport
from core.connectors.credentials import connector_secret
from core.connectors.github_publish import (
    COMMIT_AUTHOR,
    RepoPublishError,
    find_open_pull_request,
    open_pull_request,
    push_edits,
)
from core.connectors.github_repo import RepoFetchError, RepoRateLimitError, github_token, resolve_commit
from core.connectors.vault import ConnectorVault
from core.service_gateway.agents import chat_repo_publish
from core.service_gateway.agents.chat_repo import _refused
from core.service_gateway.agents.chat_repo_publish import ChangeRefusedError, prepare_change
from core.service_gateway.agents.generalist import _TurnAuthoringFlag
from core.service_gateway.agents.repo_browser import fetch_repo_tarball
from core.service_gateway.agents.workspace_tools import workspace_tools
from core.storage.models import Base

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

        def selected_repo(self) -> SimpleNamespace:
            """Return the selected repository."""
            return SimpleNamespace(repository=REPO, ref="")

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
        again = "Connect GitHub again: the connection is missing or has expired."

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
ONLY_PUBLIC = (
    f"{REFUSED_LIST} Without a GitHub connection, only a public repository can be read."
    " Connect GitHub to optimize a private repository."
)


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


def _linked() -> str:
    """Return the token of a user with a GitHub connection."""
    return "gho_t"


@pytest.mark.parametrize("linked", [True, False], ids=["connected", "not connected"])
@pytest.mark.parametrize("ref", ["main", "c" * 40], ids=["branch", "commit"])
@pytest.mark.parametrize("answer", ANSWERS)
def test_a_failed_list_names_only_a_proven_cause(
    monkeypatch: pytest.MonkeyPatch, answer: str, ref: str, linked: bool
) -> None:
    """The chat's read tools name a refusal only for a refusal, with and without a connection."""
    monkeypatch.setattr(transport, "CLIENT", httpx.Client(transport=httpx.MockTransport(ANSWERS[answer])))
    refused = REFUSED_LIST if linked else ONLY_PUBLIC
    expected = _expected(answer, refused, refused, f"list {REPO}")
    if not linked and answer in QUOTAS:
        expected = f"{QUOTA} Connect GitHub to raise the limit."

    assert _read(_linked if linked else lambda: None, ref) == {"error": expected}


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


@pytest.mark.parametrize("answer", ANSWERS)
def test_a_failed_file_read_names_only_a_proven_cause(monkeypatch: pytest.MonkeyPatch, answer: str) -> None:
    """One file that GitHub does not send follows the same rule."""
    transports = httpx.MockTransport(_github_files(ANSWERS[answer]))
    monkeypatch.setattr(transport, "CLIENT", httpx.Client(transport=transports))
    refused = f"Could not read it: {404 if answer == 'not found' else 409}: {PICKER_TEXTS[answer]}"

    assert _read(_linked, path="app.py") == {"error": _expected(answer, refused, refused, f"read {REPO}")}


@pytest.mark.parametrize("read", ["not found", "no permission", "rate limit", "unavailable", "public"])
@pytest.mark.parametrize("answer", ANSWERS)
def test_a_read_after_a_failed_refresh_names_only_a_proven_cause(
    monkeypatch: pytest.MonkeyPatch, engine: Any, answer: str, read: str
) -> None:
    """The agent asks for a connection only when GitHub refused the refresh; a public repository opens anyway."""

    def token() -> str | None:
        """Load the token as the chat's route does.

        Returns:
            The token, or None for a refused refresh.
        """
        try:
            return connector_secret(ConnectorVault(engine), "alice", "github").access_token
        except DomainError as error:
            if (outage := oauth.refresh_outage(error)) is not None:
                raise outage from error
            return None

    contents = _github_files(_status(404)) if read == "public" else ANSWERS[read]
    monkeypatch.setattr(transport, "CLIENT", httpx.Client(transport=httpx.MockTransport(contents)))
    with httpx.Client(transport=httpx.MockTransport(ANSWERS[answer])) as client:
        monkeypatch.setattr(oauth.httpx, "post", client.post)
        shown = _read(token)

    if read == "public":
        assert "error" not in shown
        return
    anonymous = _expected(read, ONLY_PUBLIC, ONLY_PUBLIC, f"list {REPO}")
    if read == "rate limit":
        anonymous = f"{QUOTA} Connect GitHub to raise the limit."
    assert shown == {"error": _expected(answer, anonymous, anonymous, "renew your GitHub connection")}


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
CONNECT = "GitHub refused to create the repository. Connect GitHub again and retry."


@pytest.mark.parametrize("token", ["gho_t", "ghu_t"])
@pytest.mark.parametrize("answer", ANSWERS)
def test_a_failed_create_names_only_a_proven_cause(
    monkeypatch: pytest.MonkeyPatch, engine: Any, answer: str, token: str
) -> None:
    """The tool that creates a repository follows the same rule, and keeps its status."""
    ConnectorVault(engine).save("alice", "github", access_token=token, auth_method="token", account_label="alice")
    monkeypatch.setattr(transport, "CLIENT", httpx.Client(transport=httpx.MockTransport(ANSWERS[answer])))

    status, shown = _create(engine)

    refused = INSTALL if token == "ghu_t" else CONNECT
    assert (status, shown["detail"]) == (502, _expected(answer, CONNECT, refused, "create the repository"))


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
