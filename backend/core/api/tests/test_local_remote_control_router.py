"""Tests for the local routes of phone control (SKY-1739).

They call the routes as any program on the computer can, and prove that no call without the proof of the
desktop main process turns a limit on.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...config import settings
from ...local.remote import command_log, dialog_proof, policy
from ...remote_control.pairing import PairedPhone, PhoneRequest, RemoteControlError, phone_id_for
from ...remote_control.protocol import Command
from ...storage.models import AgentConversationModel, Base, RemoteControlPhoneModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers.local_remote_control import create_local_remote_control_router

_USER = "local@skynet.local"
_TEST_SECRET = "ab" * 32
_BASE = "/local/remote-control"
_SWITCHES = ("enabled", "full_access", "terminal", "files", "git", "route", "session_approval")
_ROUTES = (
    ("GET", "", None),
    ("PUT", "/switches/enabled", {"on": False}),
    ("PUT", "/max-mode", {"mode": "supervised"}),
    ("PUT", "/chats/c", {"on": False}),
    ("POST", "/folders", {"path": "/x"}),
    ("DELETE", "/folders/f", None),
    ("DELETE", "/phones/p", None),
    ("GET", "/changes/c", None),
    ("POST", "/changes/c/confirm", {"proof": "x"}),
    ("DELETE", "/changes/c", None),
    ("GET", "/log", None),
    ("POST", "/pairing", None),
    ("GET", "/pairing/p", None),
    ("DELETE", "/pairing/p", None),
    ("POST", "/phones/p/disconnect", None),
    ("GET", "/terminals", None),
    ("DELETE", "/terminals/t", None),
)


def _framed(value: bytes) -> bytes:
    """Put the length before a byte string.

    Args:
        value: The bytes.

    Returns:
        Four bytes with the length, then the bytes.
    """
    return len(value).to_bytes(4, "big") + value


def _desktop_proof(change: dict[str, Any]) -> str:
    """Build the proof only from the JSON answer, as the desktop main process must.

    Args:
        change: The change that the dialog shows.

    Returns:
        The proof as hex digits.
    """
    head = (change["id"], base64.b64decode(change["challenge"]), str(change["expires_at"]), change["action"])
    pairs = [text for field in change["fields"] for text in (field["name"], field["value"])]
    message = b"skynet-remote-consent-v1"
    message += b"".join(_framed(part if isinstance(part, bytes) else part.encode()) for part in head)
    message += len(change["fields"]).to_bytes(4, "big") + b"".join(_framed(text.encode()) for text in pairs)
    return hmac.new(bytes.fromhex(_TEST_SECRET), message, hashlib.sha256).hexdigest()


@pytest.fixture
def engine() -> Engine:
    """Return an in-memory database.

    Returns:
        The engine.
    """
    made = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    names = ["agent_conversations", *(f"remote_control_{name}" for name in ("limits", "folders", "chats", "phones"))]
    Base.metadata.create_all(
        made, tables=[Base.metadata.tables[name] for name in (*names, "remote_control_commands", "user_connectors")]
    )
    with Session(made) as session, session.begin():
        session.add(AgentConversationModel(id="chat-1", username=_USER, title="My\u202e chat"))
        session.add(AgentConversationModel(id="chat-2", username="other", title="Hidden"))
    return made


@pytest.fixture
def client(engine: Engine, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """Return a client for an app with only this router, in local mode.

    Args:
        engine: The database.
        tmp_path_factory: Makes the folder of the secrets file.
        monkeypatch: Pytest monkeypatch.

    Returns:
        The client, signed in as the local user.
    """
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode()))
    monkeypatch.setattr(settings, "local_mode", True)
    file = tmp_path_factory.mktemp("secrets") / "stack-secrets.json"
    file.write_text(json.dumps({dialog_proof.SECRET_KEY: _TEST_SECRET}), encoding="utf-8")
    monkeypatch.setenv("APP_SECRETS_FILE", str(file))
    dialog_proof.drop_all(_USER)
    app = FastAPI()

    @app.exception_handler(DomainError)
    async def _domain_error(_request: object, exc: DomainError) -> JSONResponse:
        """Answer with the code, as the real app does.

        Args:
            _request: The request.
            exc: The error.

        Returns:
            The answer.
        """
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code})

    app.include_router(create_local_remote_control_router(job_store=SimpleNamespace(engine=engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(_USER, "user", ())
    return TestClient(app)


def _confirm(client: TestClient, change: dict[str, Any], proof: str) -> Any:
    """Send a proof.

    Args:
        client: The client.
        change: The change.
        proof: The proof.

    Returns:
        The response.
    """
    return client.post(f"{_BASE}/changes/{change['id']}/confirm", json={"proof": proof})


def test_the_routes_are_hidden_outside_local_mode(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Hosted deployments answer 404 on each route, and the schema names none.

    Args:
        client: The client.
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.setattr(settings, "local_mode", False)
    for method, path, body in _ROUTES:
        assert client.request(method, _BASE + path, json=body).status_code == 404, path
    app = cast(FastAPI, client.app)
    assert app.openapi()["paths"] == {}
    known = {(method, getattr(route, "path", "")) for route in app.routes for method in getattr(route, "methods", ())}
    assert len([path for _method, path in known if path.startswith(_BASE)]) == len(_ROUTES)


def test_each_limit_is_off_at_first(client: TestClient) -> None:
    """The answer has each limit at its lowest value.

    Args:
        client: The client.
    """
    state = client.get(_BASE).json()
    assert all(state[name] is False for name in _SWITCHES)
    assert (state["max_mode"], state["folders"], state["phones"], state["chats"]) == ("supervised", [], [], {})


def test_a_call_alone_raises_nothing(client: TestClient, tmp_path: Path) -> None:
    """Each call only makes a change that waits, and a guess of the proof does not store it.

    Args:
        client: The client.
        tmp_path: Pytest's temporary directory.
    """
    client.put(f"{_BASE}/chats/chat-1", json={"on": False})
    client.put(f"{_BASE}/switches/all_chats", json={"on": False})
    before = client.get(_BASE).json()
    answers = [
        *(client.put(f"{_BASE}/switches/{name}", json={"on": True}) for name in (*_SWITCHES, "all_chats")),
        *(client.put(f"{_BASE}/max-mode", json={"mode": mode}) for mode in ("auto_accept_edits", "auto")),
        client.put(f"{_BASE}/chats/chat-1", json={"on": True}),
        client.post(f"{_BASE}/folders", json={"path": str(tmp_path)}),
    ]
    for answer in answers:
        assert answer.status_code == 200
        assert answer.json()["limits"] == before
        change = answer.json()["change"]
        assert client.get(f"{_BASE}/changes/{change['id']}").json() == change
        for proof in ("", "0" * 64, change["challenge"]):
            assert _confirm(client, change, proof).json() == {"code": "local.remote.not_confirmed"}
    assert client.get(_BASE).json() == before


def test_no_route_pairs_a_phone_or_names_full_access_as_a_mode(client: TestClient) -> None:
    """A program cannot even open the dialog for a phone.

    Args:
        client: The client.
    """
    assert client.post(f"{_BASE}/phones", json={"phone_id": "p"}).status_code in {404, 405}
    assert client.put(f"{_BASE}/phones/p", json={"name": "p"}).status_code in {404, 405}
    for mode in ("full_access", "yolo", "unknown"):
        assert client.put(f"{_BASE}/max-mode", json={"mode": mode}).status_code == 422
    assert client.put(f"{_BASE}/switches/phones", json={"on": True}).status_code == 422
    assert client.put(f"{_BASE}/switches/enabled", json={"on": "yes"}).status_code == 422


def test_the_desktop_proof_stores_one_change_one_time(client: TestClient) -> None:
    """A proof for another change and a used proof are refused. Turn off needs no proof.

    Args:
        client: The client.
    """
    on = client.put(f"{_BASE}/switches/enabled", json={"on": True}).json()["change"]
    raised = client.put(f"{_BASE}/max-mode", json={"mode": "auto"}).json()["change"]
    assert on["fields"] == [{"name": "switch", "value": "enabled"}]
    assert (raised["action"], raised["fields"]) == ("raise_mode", [{"name": "mode", "value": "auto"}])
    assert _confirm(client, raised, _desktop_proof(on)).status_code == 403

    stored = _confirm(client, on, _desktop_proof(on))
    assert stored.json()["limits"]["enabled"] is True
    assert _confirm(client, on, _desktop_proof(on)).json() == {"code": "local.remote.change_ended"}
    off = client.put(f"{_BASE}/switches/enabled", json={"on": False}).json()
    assert (off["change"], off["limits"]["enabled"]) == (None, False)
    assert _confirm(client, on, _desktop_proof(on)).status_code == 410
    assert client.get(_BASE).json()["enabled"] is False


def test_a_refused_change_ends(client: TestClient) -> None:
    """After "Cancel" in the dialog, a later proof does nothing.

    Args:
        client: The client.
    """
    change = client.put(f"{_BASE}/switches/git", json={"on": True}).json()["change"]
    assert client.delete(f"{_BASE}/changes/{change['id']}").status_code == 204
    assert _confirm(client, change, _desktop_proof(change)).status_code == 410


def test_folders_and_chats(client: TestClient, tmp_path: Path) -> None:
    """The dialog shows the real folder and the title of the chat. To remove needs no dialog.

    Args:
        client: The client.
        tmp_path: Pytest's temporary directory.
    """
    change = client.post(f"{_BASE}/folders", json={"path": str(tmp_path)}).json()["change"]
    assert change["fields"][1] == {"name": "path", "value": str(tmp_path.resolve())}
    (folder,) = _confirm(client, change, _desktop_proof(change)).json()["limits"]["folders"]
    assert client.delete(f"{_BASE}/folders/{folder['id']}").json()["limits"]["folders"] == []
    refused = client.post(f"{_BASE}/folders", json={"path": str(Path.home())})
    assert (refused.status_code, refused.json()) == (422, {"code": "local.remote.folder_refused"})

    assert client.put(f"{_BASE}/chats/chat-1", json={"on": False}).json()["limits"]["chats"] == {"chat-1": False}
    back = client.put(f"{_BASE}/chats/chat-1", json={"on": True}).json()["change"]
    assert back["fields"] == [{"name": "chat_id", "value": "chat-1"}, {"name": "title", "value": "My chat"}]
    for missing in ("chat-2", "none"):
        assert client.put(f"{_BASE}/chats/{missing}", json={"on": False}).status_code == 404


def test_phones_and_the_log(client: TestClient, engine: Engine) -> None:
    """A phone from the pairing code gets its dialog. The answers show no key.

    Args:
        client: The client.
        engine: The database.
    """
    keys = [
        ec.generate_private_key(ec.SECP256R1())
        .public_key()
        .public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        for _ in range(2)
    ]
    phone_id = phone_id_for(*keys)
    phone = PairedPhone(phone_id, "Phone", "account", keys[0], keys[1])
    request = PhoneRequest(phone_id, "Phone", "012345", "reveal")
    with pytest.raises(policy.LimitError):
        policy.ask_phone(engine, _USER, request, allow=lambda: phone)
    on = client.put(f"{_BASE}/switches/enabled", json={"on": True}).json()["change"]
    _confirm(client, on, _desktop_proof(on))
    waiting = policy.ask_phone(engine, _USER, request, allow=lambda: phone)
    change = client.get(f"{_BASE}/changes/{waiting.id}").json()
    assert (change["action"], change["fields"]) == (
        "allow_phone",
        [
            {"name": "phone_id", "value": phone_id},
            {"name": "name", "value": "Phone"},
            {"name": "digits", "value": "012345"},
        ],
    )
    (shown,) = _confirm(client, change, _desktop_proof(change)).json()["limits"]["phones"]
    assert shown.keys() == {"phone_id", "name", "paired_at"}

    command = Command("chats.list", "command-1", "", "", "", 1_800_000_000_000, {}, "hash")
    assert command_log.StoredCommandLog(engine, _USER).begin(phone_id, command)

    with Session(engine) as session, session.begin():
        session.get_one(RemoteControlPhoneModel, (_USER, phone_id)).command_public_key = keys[0]
    clash = client.get(f"{_BASE}/changes/{policy.ask_phone(engine, _USER, request, allow=lambda: phone).id}").json()
    known = _confirm(client, clash, _desktop_proof(clash))
    assert (known.status_code, known.json()) == (409, {"code": "local.remote.phone_known"})

    assert client.delete(f"{_BASE}/phones/{phone_id}").json()["limits"]["phones"] == []
    (entry,) = client.get(f"{_BASE}/log").json()["commands"]
    assert (entry["phone_name"], entry["command"], entry["state"]) == ("Phone", "chats.list", "running")


def test_a_pairing_that_ended_has_its_own_code(client: TestClient, engine: Engine) -> None:
    """The person must start the pairing again. "Cancel" tells the phone.

    Args:
        client: The client.
        engine: The database.
    """
    on = client.put(f"{_BASE}/switches/enabled", json={"on": True}).json()["change"]
    _confirm(client, on, _desktop_proof(on))
    refused: list[str] = []

    def allow() -> PairedPhone:
        """Act as a pairing whose time is over.

        Raises:
            RemoteControlError: Always.
        """
        raise RemoteControlError("expired")

    changes = [
        policy.ask_phone(
            engine,
            _USER,
            PhoneRequest(name, "Phone", "012345", "reveal"),
            allow=allow,
            refuse=lambda name=name: refused.append(name),
        )
        for name in ("p1", "p2")
    ]
    change = client.get(f"{_BASE}/changes/{changes[0].id}").json()
    ended = _confirm(client, change, _desktop_proof(change))
    assert (ended.status_code, ended.json()) == (409, {"code": "local.remote.pairing_ended"})
    assert _confirm(client, change, _desktop_proof(change)).json() == {"code": "local.remote.change_ended"}
    assert client.delete(f"{_BASE}/changes/{changes[1].id}").status_code == 204
    assert refused == ["p1", "p2"]
    assert client.get(_BASE).json()["phones"] == []


def test_a_lower_mode_needs_no_dialog_while_full_access_is_on(client: TestClient) -> None:
    """The settings page gets the new limits at once.

    Args:
        client: The client.
    """
    change = client.put(f"{_BASE}/switches/full_access", json={"on": True}).json()["change"]
    assert _confirm(client, change, _desktop_proof(change)).json()["limits"]["full_access"] is True
    answer = client.put(f"{_BASE}/max-mode", json={"mode": "auto_accept_edits"}).json()
    assert answer["change"] is None
    assert (answer["limits"]["full_access"], answer["limits"]["max_mode"]) == (False, "auto_accept_edits")


def test_with_no_secret_only_a_lower_limit_works(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """A backend without the desktop app refuses each change that needs a dialog.

    Args:
        client: The client.
        monkeypatch: Pytest monkeypatch.
    """
    monkeypatch.delenv("APP_SECRETS_FILE")
    refused = client.put(f"{_BASE}/switches/enabled", json={"on": True})
    assert (refused.status_code, refused.json()) == (503, {"code": "local.remote.no_dialog"})
    assert client.put(f"{_BASE}/switches/enabled", json={"on": False}).status_code == 200


def test_a_computer_without_phone_control_names_no_chat_settings(client: TestClient) -> None:
    """The window reads the state also while phone control is off, and then keeps its own settings.

    Args:
        client: The client.
    """
    assert client.get(_BASE).json()["chat_settings"] == {}
