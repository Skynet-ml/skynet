"""What a browser with a pairing link may reach: the gateway's secret, the routes and T3's scopes."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from ...api.auth import get_authenticated_user
from ...api.routers import local_engine
from ...config import settings
from .. import paired_access
from ..paired_access import PAIRED_HEADER, READ, REFUSED, SCOPES_HEADER, PairedAccessMiddleware, gate, may_call

_ALL = " ".join(sorted({scope for needed in paired_access._SCOPES.values() for scope in needed}))


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Serve one app that answers every path with the person it sees.

    Args:
        monkeypatch: Pytest's patcher.

    Yields:
        A client of the app.
    """
    monkeypatch.setattr(settings, "local_user_email", "Me@Example.test")
    app = FastAPI()
    app.add_middleware(PairedAccessMiddleware)

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def who(path: str, request: Request) -> dict[str, object]:
        """Name the person of the request.

        Args:
            path: The path.
            request: The request.

        Returns:
            The path and the person, or no person when the request came without the gateway's header.
        """
        if getattr(request.state, "paired_scopes", None) is None:
            return {"path": path, "user": None}
        user = get_authenticated_user(request, None)
        return {"path": path, "user": user.username, "role": user.role}

    yield TestClient(app)
    gate.close()


def _paired(secret: str, scopes: str = _ALL) -> dict[str, str]:
    """Build the headers of the gateway.

    Args:
        secret: The secret.
        scopes: The scopes of the session.

    Returns:
        The headers.
    """
    return {PAIRED_HEADER: secret, SCOPES_HEADER: scopes}


def test_every_method_of_the_engine_has_a_scope_or_a_refusal() -> None:
    """A new method must get a scope, or go on the list of the work that only the desktop app does."""
    methods = {(group, method) for group, names in local_engine._CALLS.items() for method in names}
    methods |= set(local_engine._STREAMS)
    scoped = set(paired_access._SCOPES)
    assert not scoped & REFUSED
    assert methods - scoped - REFUSED == set()
    assert (scoped | REFUSED) - methods == set()


def test_no_method_is_listed_twice() -> None:
    """A second scope for one method would silently replace the first."""
    listed = [
        (group, method)
        for group, by_scope in paired_access._METHODS.items()
        for names in by_scope.values()
        for method in names.split()
    ]
    assert len(listed) == len(set(listed))


def test_a_request_without_the_header_passes_unchanged(client: TestClient) -> None:
    """The desktop window signs in as before."""
    assert client.get("/settings/anything").json() == {"path": "settings/anything", "user": None}


def test_the_gateway_acts_as_the_person_of_the_app_without_admin_rights(client: TestClient) -> None:
    """The browser sees the local chats, as the one local account."""
    answer = client.get("/agent/conversations", headers=_paired(gate.open()))
    assert answer.json() == {"path": "agent/conversations", "user": "me@example.test", "role": "user"}


def test_a_wrong_secret_or_an_old_gateway_is_refused(client: TestClient) -> None:
    """Only the gateway that runs now gets in, and the answer is not a 401, which would sign the page out."""
    old = gate.open()
    new = gate.open()
    for secret in ("", "made-up", old):
        answer = client.get("/agent/conversations", headers=_paired(secret))
        assert answer.status_code == 403
        assert answer.json()["code"] == "local.not_available"
    assert client.get("/agent/conversations", headers=_paired(new)).status_code == 200
    gate.close()
    for secret in ("", new):
        assert client.get("/agent/conversations", headers=_paired(secret)).status_code == 403


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/auth/local/session"),
        ("GET", "/local/hosted/account"),
        ("GET", "/local/chat-secrets"),
        ("GET", "/local/pasted-secrets"),
        ("GET", "/local/host-cli/accounts"),
        ("POST", "/local/host-cli/accounts/engine"),
        ("GET", "/settings/api-tokens"),
        ("GET", "/billing/wallet"),
        ("GET", "/models/byok"),
        ("GET", "/connectors"),
        ("POST", "/optimizations/generalist-agent"),
        ("GET", "/openapi.json"),
        ("GET", "/agent/conversations/x/../../../settings"),
        ("GET", "/local/engine/v1/threads/list"),
        ("POST", "/local/engine/v1/threads/unknown"),
        ("POST", "/local/engine/v1/phoneAccess/setNetworkAccess"),
        ("POST", "/local/engine/v1/connect/signIn"),
        ("POST", "/local/engine/v1/sshComputers/add"),
        ("POST", "/local/engine/v1/threads/list/more"),
    ],
)
def test_what_t3_keeps_from_a_client_stays_closed_with_every_scope(client: TestClient, method: str, path: str) -> None:
    """The cloud account, saved secrets and the desktop's own work have no door here."""
    assert client.request(method, path, headers=_paired(gate.open())).status_code == 403


def test_each_action_needs_the_scope_of_t3(client: TestClient) -> None:
    """A session that may only read cannot send, stop or open a terminal."""
    read = _paired(gate.open(), READ)
    assert client.get("/agent/conversations", headers=read).status_code == 200
    assert client.post("/local/engine/v1/threads/list", headers=read).status_code == 200
    for method, path in (
        ("POST", "/local/engine/turns"),
        ("POST", "/local/engine/v1/turns/stop"),
        ("POST", "/local/engine/v1/approvals/answerApproval"),
        ("POST", "/local/engine/v1/terminal/open"),
        ("DELETE", "/agent/conversations/c1"),
        ("POST", "/local/terminal/c1/input"),
    ):
        assert client.request(method, path, headers=read).status_code == 403, path
    no_scope = _paired(read[PAIRED_HEADER], "")
    assert client.get("/agent/conversations", headers=no_scope).status_code == 403
    assert client.get("/models/logos/a.svg", headers=no_scope).status_code == 200


def test_joined_scopes_are_all_necessary() -> None:
    """One of two scopes is not enough."""
    assert not may_call({"orchestration:read"}, "media", "readFile")
    assert may_call({"orchestration:read", "filesystem:read"}, "media", "readFile")
