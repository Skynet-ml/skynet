"""The text that the web chat shows for each GitHub call and each kind of failed answer (SKY-1403)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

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
from core.connectors import github, oauth, transport
from core.connectors.github_publish import find_open_pull_request, open_pull_request
from core.connectors.github_repo import RepoFetchError, RepoRateLimitError, github_token, resolve_commit
from core.connectors.vault import ConnectorVault
from core.service_gateway.agents import chat_repo_publish
from core.service_gateway.agents.chat_repo_publish import prepare_change
from core.service_gateway.agents.repo_browser import fetch_repo_tarball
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


def _status(status: int, headers: dict[str, str] | None = None) -> Callable[[httpx.Request], httpx.Response]:
    """Make an answer with an error status.

    Args:
        status: The HTTP status.
        headers: The response's headers.

    Returns:
        The handler.
    """
    return lambda _request: httpx.Response(status, headers=headers, json={"message": "no"})


ANSWERS = {
    "not found": _status(404),
    "no permission": _status(403, {"x-ratelimit-remaining": "12"}),
    "spent quota": _status(403, {"x-ratelimit-remaining": "0"}),
    "rate limit": _status(429),
    "server error": _status(500),
    "unavailable": _status(503),
    "timeout": _fail(httpx.ReadTimeout),
    "no network": _fail(httpx.ConnectError),
}
QUOTAS = {"spent quota", "rate limit"}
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
        assert isinstance(shown.value, RepoRateLimitError) is (answer in QUOTAS)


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
        app = FastAPI()
        app.add_exception_handler(DomainError, lambda _request, error: JSONResponse({"code": error.code}))
        app.include_router(create_connectors_router(job_store=SimpleNamespace(engine=engine)))
        app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
            username="alice", role="user", groups=()
        )
        code = TestClient(app).get("/connectors/github/branches", params={"repo": REPO}).json()["code"]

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
    "spent quota": QUOTA,
    "rate limit": QUOTA,
    "server error": "GitHub returned an unexpected error (HTTP 500). Try again in a moment.",
    "unavailable": "GitHub returned an unexpected error (HTTP 503). Try again in a moment.",
    "timeout": "GitHub could not be reached. Try again in a moment.",
    "no network": "GitHub could not be reached. Try again in a moment.",
}


@pytest.mark.parametrize("answer", ANSWERS)
def test_the_picker_names_only_a_proven_cause(monkeypatch: pytest.MonkeyPatch, answer: str) -> None:
    """The branch list of the picker already has one text for each kind of answer."""
    monkeypatch.setattr(transport, "CLIENT", httpx.Client(transport=httpx.MockTransport(ANSWERS[answer])))

    with pytest.raises(DomainError) as shown:
        github.list_branches("gho_t", REPO)

    assert shown.value.detail == PICKER_TEXTS[answer]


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
