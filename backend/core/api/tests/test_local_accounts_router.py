"""Tests for the routes of the CLI accounts, with a fake CLI in place of the vendors' ones."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...config import settings
from ...local import cli_accounts, cli_sign_out, run_clis
from ...local.t3.accounts import EngineAccount
from ...local.t3.client import T3EngineError
from ...service_gateway.agents.attachment_sandbox import local_workspace
from ...storage.models import AgentConversationModel, Base
from ..auth import AuthenticatedUser, get_authenticated_user
from ..routers import local_accounts
from ..routers.local_accounts import create_local_accounts_router

_URL = "/local/host-cli/accounts"


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """Mount the router for the user ``alice``, who owns the chat ``mine``.

    Args:
        tmp_path: A temp folder.
        monkeypatch: The patcher.

    Returns:
        The client.
    """
    fake = tmp_path / "fake-cli"
    fake.write_text(
        '#!/bin/sh\ncase "$*" in *status) [ -f "$CODEX_HOME/in" ] ;; *logout) rm -f "$CODEX_HOME/in" ;; esac\n'
    )
    fake.chmod(0o755)
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(cli_accounts, "find_cli", lambda _name: str(fake))
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all(
            [AgentConversationModel(id="mine", username="alice"), AgentConversationModel(id="theirs", username="bob")]
        )
        session.commit()
    app = FastAPI()
    app.include_router(create_local_accounts_router(job_store=SimpleNamespace(engine=engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username="alice", role="user", groups=()
    )
    return TestClient(app)


def _add(client: TestClient) -> str:
    """Add a Codex account.

    Args:
        client: The client.

    Returns:
        Its id.
    """
    response = client.post(_URL, json={"provider": "codex-cli"})
    assert response.status_code == 200, response.text
    return response.json()["account"]["id"]


def test_the_routes_are_404_outside_the_mac_app(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """A hosted deployment has no accounts."""
    monkeypatch.setattr(settings, "local_mode", False)
    assert client.get(_URL).status_code == 404
    assert client.post(_URL, json={"provider": "codex-cli"}).status_code == 404
    assert client.post(f"{_URL}/codex-cli/first/logout").status_code == 404


def test_the_list_shows_names_and_states_but_no_path(client: TestClient, tmp_path: Path) -> None:
    """The answer has the accounts of every CLI and the ones that the chat uses."""
    work = _add(client)
    cli_accounts.keep_email("codex-cli", work, "work@example.com")
    cli_accounts.remember("codex-cli", work, local_workspace("mine"))
    response = client.get(_URL, params={"chat": "mine"})
    first = {"id": "first", "name": "", "default": True, "paused": False, "limited": False}
    assert response.json() == {
        "accounts": {
            "claude-code": [first],
            "codex-cli": [
                first,
                {"id": work, "name": "work@example.com", "default": False, "paused": False, "limited": False},
            ],
            "antigravity": [first],
            "pi": [first],
            "opencode": [first],
            "fx": [first],
            "acp:factory-droid": [first],
        },
        "chat": {"codex-cli": work},
        "chat_unreadable": [],
    }
    assert str(tmp_path) not in response.text


@pytest.mark.parametrize("chat", ["theirs", "missing"])
def test_the_list_refuses_a_chat_of_another_user(client: TestClient, chat: str) -> None:
    """The chat's account is only for the chat's owner."""
    assert client.get(_URL, params={"chat": chat}).status_code == 404


def test_status_and_sign_out(client: TestClient) -> None:
    """The status follows the sign-out, and the account stays on the list."""
    work = _add(client)
    url = f"{_URL}/codex-cli/{work}"
    (cli_accounts.folder("codex-cli", work) / "in").touch()
    assert client.get(f"{url}/status").json() == {"signed_in": True, "name": ""}
    assert client.post(f"{url}/logout").json() == {"signed_in": False}
    assert client.get(f"{url}/status").json() == {"signed_in": False, "name": ""}
    assert [row["id"] for row in client.get(_URL).json()["accounts"]["codex-cli"]] == ["first", work]


@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
def test_an_account_cannot_be_paused_or_removed(client: TestClient, method: str) -> None:
    """The owner decided that the app has the order and the sign-out only."""
    work = _add(client)
    assert client.request(method, f"{_URL}/codex-cli/{work}", json={"paused": True}).status_code == 404
    assert [row["id"] for row in client.get(_URL).json()["accounts"]["codex-cli"]] == ["first", work]


@pytest.mark.parametrize(
    ("method", "path", "body", "status", "reason"),
    [
        ("POST", "", {"provider": "copilot"}, 404, "unknown_provider"),
        ("PUT", "/codex-cli/order", {"accounts": ["nope"]}, 404, "removed"),
        ("PUT", "/muse/order", {"accounts": ["first"]}, 404, "unknown_provider"),
        ("GET", "/muse/first/status", None, 404, "unknown_provider"),
        ("GET", "/codex-cli/nope/status", None, 404, "removed"),
        ("POST", "/codex-cli/first/logout", None, 409, "first_account"),
        ("POST", "/muse/first/logout", None, 404, "unknown_provider"),
    ],
)
def test_a_refused_change_gives_its_reason(
    client: TestClient, method: str, path: str, body: dict | None, status: int, reason: str
) -> None:
    """The app words each reason code itself."""
    response = client.request(method, _URL + path, json=body)
    assert (response.status_code, response.json()) == (status, {"detail": reason})


def test_the_order_route_saves_the_order_and_the_list_shows_the_limit(client: TestClient) -> None:
    """The next read has the new order, with the account that new chats use."""
    work = _add(client)
    cli_accounts.mark_limited("codex-cli", "first", None)
    answer = client.put(f"{_URL}/codex-cli/order", json={"accounts": [work, "first"]}).json()["accounts"]
    assert [(row["id"], row["default"], row["limited"]) for row in answer] == [
        (work, True, False),
        ("first", False, True),
    ]
    assert client.get(_URL).json()["accounts"]["codex-cli"] == answer


def test_a_damaged_list_is_an_error_and_stays(client: TestClient, tmp_path: Path) -> None:
    """A list that cannot be read is never shown as one account, and a new account does not overwrite it."""
    _add(client)
    listed = tmp_path / "state/cli-accounts/accounts.json"
    listed.write_text("{")
    assert (client.get(_URL).status_code, client.get(_URL).json()) == (409, {"detail": "unreadable"})
    response = client.post(_URL, json={"provider": "codex-cli"})
    assert (response.status_code, response.json()) == (409, {"detail": "unreadable"})
    assert listed.read_text() == "{"


def test_the_list_names_the_clis_whose_choice_is_unreadable(client: TestClient) -> None:
    """The menu can then ask the user to pick, with the accounts still shown."""
    work = _add(client)
    chat = local_workspace("mine")
    chat.mkdir(parents=True)
    (chat / cli_accounts.CHOICE_FILE).write_text("[]")
    body = client.get(_URL, params={"chat": "mine"}).json()
    assert (body["chat"], sorted(body["chat_unreadable"])) == ({}, sorted(cli_accounts.VENDORS))
    assert [row["id"] for row in body["accounts"]["codex-cli"]] == ["first", work]


def test_a_provider_sign_out_answers_404_409_or_signed_out(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """An unknown provider is 404, one with no way is 409, and a sign-out answers ``signed_in: false``."""
    url = "/local/host-cli/providers/{}/logout"
    assert client.post(url.format("nothing")).status_code == 404
    refused = client.post(url.format("claude-code"))
    assert refused.status_code == 409
    assert "cannot sign this CLI out" in refused.json()["detail"]

    async def done(_provider_id: str) -> None:
        """Sign nothing out."""

    monkeypatch.setattr(cli_sign_out, "sign_out", done)
    monkeypatch.setattr(run_clis, "forget_sign_in", lambda _provider_id: None)
    assert client.post(url.format("muse")).json() == {"signed_in": False}
    monkeypatch.setattr(settings, "local_mode", False)
    assert client.post(url.format("muse")).status_code == 404


def test_the_engine_route_gives_the_accounts_to_the_engine(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """It answers with each account's id in the engine, and says when the engine or the list cannot be used."""
    engine_client = object()
    answers: list[Exception | list[EngineAccount]] = [
        [EngineAccount("codex-cli", "first", "codex")],
        T3EngineError("disconnected", "no"),
        cli_accounts.AccountError("unreadable"),
    ]

    async def sync(given: object) -> list[EngineAccount]:
        """Answer in place of the engine.

        Args:
            given: The client of the engine.

        Returns:
            The next answer.
        """
        assert given is engine_client
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(local_accounts, "get_engine", lambda: SimpleNamespace(client=lambda: engine_client))
    monkeypatch.setattr(local_accounts.engine_accounts, "sync", sync)
    response = client.post(f"{_URL}/engine")
    assert response.json() == {"accounts": [{"provider": "codex-cli", "account": "first", "engine": "codex"}]}
    response = client.post(f"{_URL}/engine")
    assert (response.status_code, response.json()["detail"]) == (503, "engine_unavailable")
    assert client.post(f"{_URL}/engine").status_code == 409
    monkeypatch.setattr(settings, "local_mode", False)
    assert client.post(f"{_URL}/engine").status_code == 404


def test_the_sign_out_holds_the_account_off_in_the_engine(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine's CLI of this account ends before its login goes."""
    work = _add(client)
    order: list[object] = []

    @contextlib.asynccontextmanager
    async def held_off(*account: str) -> AsyncGenerator[None]:
        """Record the start and the end.

        Args:
            *account: The provider and the account.

        Yields:
            Nothing.
        """
        order.append(account)
        yield
        order.append("on")

    async def sign_out(*_account: str) -> None:
        """Record the sign-out.

        Args:
            *_account: The provider and the account.
        """
        order.append("sign out")

    monkeypatch.setattr(local_accounts.engine_accounts, "held_off", held_off)
    monkeypatch.setattr(cli_accounts, "sign_out", sign_out)
    assert client.post(f"{_URL}/codex-cli/{work}/logout").is_success
    assert order == [("codex-cli", work), "sign out", "on"]


@pytest.mark.parametrize("works", [True, False])
def test_an_engine_in_wsl_gives_the_status_and_signs_out(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, works: bool
) -> None:
    """The sign-in is in the Linux system, so no CLI of Windows runs, and only the engine's answer counts."""
    work = _add(client)
    url = f"{_URL}/codex-cli/{work}"
    state = {"signIn": "signed_in", "email": "work@example.com"}
    calls: list[str] = []

    async def call(group: str, method: str, *args: str) -> list[dict[str, str]] | None:
        """Answer as the engine.

        Args:
            group: The group.
            method: The method.
            *args: Its arguments.

        Returns:
            The accounts for ``list``, else nothing.
        """
        assert group == "providers"
        calls.append(method)
        if method == "signOut":
            assert args[0].endswith(work)
            if works:
                state.update(signIn="signed_out", email="")
        return [{"account": local_accounts.engine_accounts.engine_account("codex-cli", work), **state}]

    async def sync(_client: object) -> list[EngineAccount]:
        """Save nothing.

        Args:
            _client: The client of the engine.

        Returns:
            No accounts.
        """
        return []

    def no_cli(*_args: object, **_kwargs: object) -> None:
        """Refuse a CLI of Windows.

        Args:
            *_args: The call.
            **_kwargs: The call.
        """
        raise AssertionError("a CLI of Windows ran")

    monkeypatch.setattr(settings, "engine_wsl_distro", "Ubuntu")
    monkeypatch.setattr(
        local_accounts, "get_engine", lambda: SimpleNamespace(client=lambda: SimpleNamespace(call=call))
    )
    monkeypatch.setattr(local_accounts.engine_accounts, "sync", sync)
    monkeypatch.setattr(cli_accounts, "signed_in", no_cli)
    monkeypatch.setattr(cli_accounts, "sign_out", no_cli)
    assert client.get(f"{url}/status").json() == {"signed_in": True, "name": "work@example.com"}
    answer = client.post(f"{url}/logout")
    assert "signOut" in calls
    if works:
        assert answer.json() == {"signed_in": False}
        assert client.get(f"{url}/status").json() == {"signed_in": False, "name": ""}
    else:
        assert (answer.status_code, answer.json()["detail"]) == (409, "logout_failed")
    assert client.post(f"{_URL}/codex-cli/first/logout").json()["detail"] == "first_account"
    assert client.get(f"{_URL}/codex-cli/{'0' * 32}/status").status_code == 404
