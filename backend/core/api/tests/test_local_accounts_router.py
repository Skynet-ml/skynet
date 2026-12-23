"""Tests for the routes of the CLI accounts, with a fake CLI in place of the vendors' ones."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...config import settings
from ...local import cli_accounts
from ...service_gateway.agents.attachment_sandbox import local_workspace
from ...storage.models import AgentConversationModel, Base
from ..auth import AuthenticatedUser, get_authenticated_user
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
    trash = tmp_path / "fake-trash"
    trash.write_text(f'#!/bin/sh\nmv "$1" "{tmp_path}/trashed"\n')
    trash.chmod(0o755)
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path / "state"))
    monkeypatch.setattr(cli_accounts, "find_cli", lambda _name: str(fake))
    monkeypatch.setattr(cli_accounts, "_TRASH_BINARY", str(trash))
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


def _add(client: TestClient, name: str = "Work") -> str:
    """Add a Codex account.

    Args:
        client: The client.
        name: Its name.

    Returns:
        Its id.
    """
    response = client.post(_URL, json={"provider": "codex-cli", "name": name})
    assert response.status_code == 200, response.text
    return response.json()["account"]["id"]


def test_the_routes_are_404_outside_the_mac_app(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """A hosted deployment has no accounts."""
    monkeypatch.setattr(settings, "local_mode", False)
    assert client.get(_URL).status_code == 404
    assert client.post(_URL, json={"provider": "codex-cli", "name": "Work"}).status_code == 404
    assert client.delete(f"{_URL}/codex-cli/first").status_code == 404


def test_the_list_shows_names_and_states_but_no_path(client: TestClient, tmp_path: Path) -> None:
    """The answer has the accounts of both CLIs and the ones that the chat uses."""
    work = _add(client)
    cli_accounts.remember("codex-cli", work, local_workspace("mine"))
    response = client.get(_URL, params={"chat": "mine"})
    assert response.json() == {
        "accounts": {
            "claude-code": [{"id": "first", "name": "", "default": True, "paused": False}],
            "codex-cli": [
                {"id": "first", "name": "", "default": True, "paused": False},
                {"id": work, "name": "Work", "default": False, "paused": False},
            ],
        },
        "chat": {"codex-cli": work},
        "chat_unreadable": [],
    }
    assert str(tmp_path) not in response.text


@pytest.mark.parametrize("chat", ["theirs", "missing"])
def test_the_list_refuses_a_chat_of_another_user(client: TestClient, chat: str) -> None:
    """The chat's account is only for the chat's owner."""
    assert client.get(_URL, params={"chat": chat}).status_code == 404


def test_change_status_sign_out_and_remove(client: TestClient, tmp_path: Path) -> None:
    """One account goes through every route."""
    work = _add(client)
    url = f"{_URL}/codex-cli/{work}"
    rows = client.patch(url, json={"name": "Team", "paused": True}).json()["accounts"]
    assert rows[1] == {"id": work, "name": "Team", "default": False, "paused": True}
    (cli_accounts.folder("codex-cli", work) / "in").touch()
    assert client.get(f"{url}/status").json() == {"signed_in": True}
    assert client.post(f"{url}/logout").json() == {"signed_in": False}
    assert client.get(f"{url}/status").json() == {"signed_in": False}
    assert [row["id"] for row in client.delete(url).json()["accounts"]] == ["first"]
    assert (tmp_path / "trashed").is_dir()


@pytest.mark.parametrize(
    ("method", "path", "body", "status", "reason"),
    [
        ("POST", "", {"provider": "antigravity", "name": "x"}, 404, "unknown_provider"),
        ("POST", "", {"provider": "codex-cli", "name": " "}, 409, "bad_name"),
        ("PATCH", "/codex-cli/nope", {"name": "x"}, 404, "removed"),
        ("PATCH", "/codex-cli/first", {"paused": True}, 409, "is_default"),
        ("PATCH", "/muse/first", {"name": "x"}, 404, "unknown_provider"),
        ("GET", "/muse/first/status", None, 404, "unknown_provider"),
        ("GET", "/codex-cli/nope/status", None, 404, "removed"),
        ("POST", "/codex-cli/first/logout", None, 409, "first_account"),
        ("POST", "/muse/first/logout", None, 404, "unknown_provider"),
        ("DELETE", "/codex-cli/first", None, 409, "first_account"),
        ("DELETE", "/muse/first", None, 404, "unknown_provider"),
    ],
)
def test_a_refused_change_gives_its_reason(
    client: TestClient, method: str, path: str, body: dict | None, status: int, reason: str
) -> None:
    """The app words each reason code itself."""
    response = client.request(method, _URL + path, json=body)
    assert (response.status_code, response.json()) == (status, {"detail": reason})


def test_a_damaged_list_is_an_error_and_stays(client: TestClient, tmp_path: Path) -> None:
    """A list that cannot be read is never shown as one account, and a new account does not overwrite it."""
    _add(client)
    listed = tmp_path / "state/cli-accounts/accounts.json"
    listed.write_text("{")
    assert (client.get(_URL).status_code, client.get(_URL).json()) == (409, {"detail": "unreadable"})
    response = client.post(_URL, json={"provider": "codex-cli", "name": "Team"})
    assert (response.status_code, response.json()) == (409, {"detail": "unreadable"})
    assert listed.read_text() == "{"


def test_the_list_names_the_clis_whose_choice_is_unreadable(client: TestClient) -> None:
    """The menu can then ask the user to pick, with the accounts still shown."""
    work = _add(client)
    chat = local_workspace("mine")
    chat.mkdir(parents=True)
    (chat / cli_accounts.CHOICE_FILE).write_text("[]")
    body = client.get(_URL, params={"chat": "mine"}).json()
    assert (body["chat"], sorted(body["chat_unreadable"])) == ({}, ["claude-code", "codex-cli"])
    assert [row["id"] for row in body["accounts"]["codex-cli"]] == ["first", work]
