"""Tests for the computers and paired phones of phone control (SKY-1736).

The routes run with the real token checks over in-memory SQLite. SQLite
ignores ``FOR UPDATE``, so the race tests need PostgreSQL: point
``APP_DESKTOP_LINK_TEST_DB_URL`` at an explicitly disposable database.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi import Depends, FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, func, select, text, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...config import app_env, settings
from ...notifications import dispatch
from ...notifications.catalog import BUDGET_NEAR, CHANNELS, IOS, PHONE_PAIRED
from ...remote_control import pairing, registry
from ...storage.models import (
    ApiTokenModel,
    Base,
    DesktopLinkModel,
    DesktopTokenModel,
    NotificationModel,
    NotificationPreferenceModel,
    RemoteAuditModel,
    RemoteComputerModel,
    RemotePhoneModel,
    UserModel,
)
from ..account_data_service import delete_account, export_account
from ..auth import generate_api_token, hash_api_token, refuse_phone_off_list
from ..desktop_auth import generate_desktop_token
from ..errors import DomainError
from ..phone_auth import PHONE_SCOPES
from ..remote_mcp_routes import session_token
from ..routers import remote_control
from ..routers.desktop_link import create_desktop_link_router
from ..routers.notifications import create_notifications_router
from ..routers.remote_control import create_remote_control_router
from .test_desktop_link import _authorize, _bearer, _code, _domain_error_json, _exchange, _refresh, _Store

ALICE = "alice@example.test"
BOB = "bob@example.test"
MAC_SCOPES = "identity sync remote"
_KEY = "test-backend-auth-secret-0123456789"
_PG_URL = app_env("APP_DESKTOP_LINK_TEST_DB_URL")

_CONTRACT = Path(__file__).parents[4] / "contracts" / "remote-control"

Mailbox = list[tuple[str, str, str, str]]


class Key:
    """A software P-256 key in the forms of the pairing contract."""

    def __init__(self) -> None:
        """Make a fresh key."""
        self.private = ec.generate_private_key(ec.SECP256R1())
        raw = pairing.public_key_bytes(self.private)
        self.public = pairing.to_base64(raw)
        self.id = pairing.computer_id_for(raw)

    def sign(self, message: bytes) -> str:
        """Return the contract signature of ``message``."""
        return pairing.to_base64(pairing.sign(self.private, message))


class Link:
    """A live link of an account, with its access token."""

    def __init__(self, engine: Engine, username: str = ALICE, scopes: str = MAC_SCOPES, kind: str = "desktop") -> None:
        """Store the link and its token pair.

        Args:
            engine: Database of the app.
            username: Owner.
            scopes: Scope string of the link.
            kind: Client kind of the link.
        """
        now = datetime.now(UTC)
        self.id = f"dl_{uuid4()}"
        self.token = generate_desktop_token("access")
        self._engine = engine
        with Session(engine) as session, session.begin():
            session.add(
                DesktopLinkModel(
                    id=self.id,
                    username=username,
                    device_name="Device",
                    scopes=scopes,
                    created_at=now,
                    absolute_expires_at=now + timedelta(days=365),
                    client_kind=kind,
                )
            )
            for token, token_kind in ((self.token, "access"), (generate_desktop_token("refresh"), "refresh")):
                session.add(
                    DesktopTokenModel(
                        token_hash=hash_api_token(token),
                        link_id=self.id,
                        kind=token_kind,
                        created_at=now,
                        expires_at=now + timedelta(hours=1),
                    )
                )

    @property
    def headers(self) -> dict[str, str]:
        """Return the bearer header of the link token."""
        return _bearer(self.token)

    def revoke(self) -> None:
        """End the link."""
        with Session(self._engine) as session, session.begin():
            session.execute(
                update(DesktopLinkModel).where(DesktopLinkModel.id == self.id).values(revoked_at=datetime.now(UTC))
            )


def _phone_link(engine: Engine, username: str = ALICE) -> Link:
    """Sign a phone in."""
    return Link(engine, username, " ".join(PHONE_SCOPES), "phone")


def _add_users(engine: Engine) -> None:
    """Add the accounts of Alice and Bob."""
    with Session(engine) as session, session.begin():
        session.add_all([UserModel(email=email, name="Example", password_hash="x") for email in (ALICE, BOB)])


def _app_client(engine: Engine) -> TestClient:
    """Serve the remote control, link and inbox routers with the real token checks."""
    store = _Store(engine)
    app = FastAPI(dependencies=[Depends(refuse_phone_off_list)])
    app.state.job_store = store
    app.add_exception_handler(DomainError, _domain_error_json)
    for create in (create_remote_control_router, create_desktop_link_router, create_notifications_router):
        app.include_router(create(job_store=store))
    return TestClient(app)


@pytest.fixture(autouse=True)
def _auth(monkeypatch: pytest.MonkeyPatch) -> None:
    """Set the session signing key."""
    monkeypatch.setattr(settings, "backend_auth_secret", SecretStr(_KEY))


@pytest.fixture
def mailbox(monkeypatch: pytest.MonkeyPatch) -> Mailbox:
    """Capture each security email."""
    sent: Mailbox = []
    monkeypatch.setattr(remote_control, "_send_notice", lambda *notice: sent.append(notice))
    return sent


@pytest.fixture
def harness(mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, Engine]:
    """Return a client over in-memory SQLite with the accounts of Alice and Bob."""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    _add_users(engine)
    monkeypatch.setattr("core.notifications.dispatch.notification_engine", lambda: engine)
    return _app_client(engine), engine


def _web(username: str = ALICE) -> dict[str, str]:
    """Return the header of a browser session."""
    return _bearer(session_token(username, _KEY))


def _answer(response: Any) -> tuple[int, str]:
    """Return the status and the semantic code of an error."""
    return response.status_code, _code(response)


def _challenge(client: TestClient, link: Link) -> str:
    """Get a challenge for a link."""
    response = client.post("/remote-control/challenge", headers=link.headers)
    assert response.status_code == 200, response.text
    return response.json()["challenge"]


def _register(client: TestClient, link: Link, key: Key, **extra: Any) -> Any:
    """Prove a key on a link and return the response."""
    challenge = extra.pop("challenge", None) or _challenge(client, link)
    message = registry.registration_message(pairing.read_base64(challenge), key.id, link.id)
    body = {
        "challenge": challenge,
        "public_key": key.public,
        "signature": key.sign(message),
        "name": "Studio Mac",
        "platform": "mac",
    }
    return client.post("/remote-control/computers", headers=link.headers, json=body | extra)


def _computer(client: TestClient, engine: Engine, username: str = ALICE, **extra: Any) -> tuple[Link, Key]:
    """Turn phone control on for a new computer."""
    link, key = Link(engine, username), Key()
    response = _register(client, link, key, **extra)
    assert response.status_code == 200, response.text
    return link, key


def _pair(client: TestClient, link: Link, key: Key, phone: Link, **extra: Any) -> Any:
    """Add a phone from its computer and return the response."""
    body = {
        "phone_link_id": phone.id,
        "name": "Alice's iPhone",
        "device_public_key": Key().public,
        "command_public_key": Key().public,
    }
    return client.post(f"/remote-control/computers/{key.id}/phones", headers=link.headers, json=body | extra)


def _paired(client: TestClient, engine: Engine) -> tuple[Link, Key, Link, str]:
    """Return a computer, its key, a paired phone and the pairing id."""
    link, key = _computer(client, engine)
    phone = _phone_link(engine)
    response = _pair(client, link, key, phone)
    assert response.status_code == 200, response.text
    return link, key, phone, response.json()["id"]


def _devices(client: TestClient, username: str = ALICE) -> list[dict[str, Any]]:
    """Return the web list."""
    response = client.get("/remote-control/devices", headers=_web(username))
    assert response.status_code == 200, response.text
    return response.json()


# --- Who can call ---

COMPUTER_CALLS = [
    ("POST", "/remote-control/challenge"),
    ("POST", "/remote-control/computers"),
    ("POST", "/remote-control/computers/x/off"),
    ("GET", "/remote-control/computers/x/phones"),
    ("POST", "/remote-control/computers/x/phones"),
    ("PUT", "/remote-control/computers/x/phones"),
    ("POST", "/remote-control/computers/x/phones/y/removed"),
    # The relay (SKY-1700). The devices use the same two paths in opposite directions.
    ("GET", "/remote-control/computers/x/commands"),
    ("POST", "/remote-control/computers/x/events"),
    ("POST", "/remote-control/computers/x/offers"),
    ("DELETE", "/remote-control/computers/x/offers/w"),
    ("POST", "/remote-control/computers/x/signals"),
]
RELAY_PHONE_CALLS = [
    ("GET", "/remote-control/pairing"),
    ("GET", "/remote-control/computers/x/events"),
    ("POST", "/remote-control/computers/x/commands"),
]
REMOVALS = [("DELETE", "/remote-control/phones/y"), ("DELETE", "/remote-control/computers/z")]
PHONE_CALLS = [("GET", "/remote-control/computers"), *RELAY_PHONE_CALLS, *REMOVALS]
WEB_CALLS = [("GET", "/remote-control/devices"), *REMOVALS]


def _credentials(engine: Engine) -> dict[str, dict[str, str]]:
    """Return one header for each kind of caller."""
    pat = generate_api_token()
    with Session(engine) as session, session.begin():
        session.add(
            ApiTokenModel(username=ALICE, token_hash=hash_api_token(pat), last4=pat[-4:], created_at=datetime.now(UTC))
        )
    plain_mac, phone = Link(engine, scopes="identity balance:read sync models connectors web"), _phone_link(engine)
    return {
        "none": {},
        "api_token": _bearer(pat),
        "web": _web(),
        "remote_mac": Link(engine).headers,
        "plain_mac": plain_mac.headers,
        "mac_chat": _bearer(session_token(ALICE, _KEY, link_id=plain_mac.id)),
        "phone": phone.headers,
        "phone_chat": _bearer(session_token(ALICE, _KEY, link_id=phone.id)),
    }


def test_each_route_has_a_closed_list_of_callers(harness: Any) -> None:
    """The routes are the ones under test, and each other credential gets its refusal on each of them."""
    client, engine = harness
    served = {
        (method, route.path)
        for route in create_remote_control_router(job_store=_Store(engine)).routes
        if isinstance(route, APIRoute)
        for method in route.methods
    }
    named = {
        (
            method,
            path.replace("/x", "/{computer_id}")
            .replace("/y", "/{pairing_id}")
            .replace("/z", "/{removal_id}")
            .replace("/w", "/{offer_id}"),
        )
        for method, path in COMPUTER_CALLS + PHONE_CALLS + WEB_CALLS
    }
    assert served == named
    headers = _credentials(engine)
    off_list = (403, "auth.phone_route_not_allowed")
    not_for_mac = (401, "auth.desktop_token_not_allowed")
    invalid = (401, "auth.invalid_token")
    session_only = (403, "desktop.session_required")
    refusals = {
        "none": dict.fromkeys(("computer", "phone", "web"), (401, "auth.missing_token")),
        "api_token": {"computer": invalid, "phone": (403, "auth.phone_session_required"), "web": session_only},
        "web": {"computer": invalid, "phone": (403, "auth.phone_session_required")},
        "remote_mac": {"phone": not_for_mac, "web": not_for_mac},
        "plain_mac": {"computer": (403, "desktop.scope_missing"), "phone": not_for_mac, "web": not_for_mac},
        "mac_chat": {"computer": invalid, "phone": (403, "auth.phone_session_required"), "web": session_only},
        "phone": {"computer": off_list, "web": off_list},
        "phone_chat": {"computer": off_list, "web": off_list},
    }
    calls = {"computer": COMPUTER_CALLS, "phone": PHONE_CALLS[:-2], "web": WEB_CALLS[:1]}
    for caller, refused in refusals.items():
        for group, expected in refused.items():
            for method, path in calls[group]:
                response = client.request(
                    method, path, headers=headers[caller], json={} if method in {"POST", "PUT"} else None
                )
                assert _answer(response) == expected, (caller, method, path)
    # The shared removal routes: only the web and a phone pass the credential check.
    for (method, path), missing in zip(REMOVALS, ("remote.phone_not_found", "remote.computer_not_found"), strict=True):
        for caller, expected in {
            "none": (401, "auth.missing_token"),
            "api_token": session_only,
            "mac_chat": session_only,
            "remote_mac": not_for_mac,
            "plain_mac": not_for_mac,
            "web": (404, missing),
            "phone": (404, missing),
            "phone_chat": (404, missing),
        }.items():
            response = client.request(method, path, headers=headers[caller])
            assert _answer(response) == expected, (caller, path)


def test_the_browser_gives_the_scope_and_a_refresh_never_adds_it(harness: Any) -> None:
    """A browser approval can give ``remote``. A refresh keeps the approved scopes, whatever it asks."""
    client, _ = harness
    client.headers.update(_web())
    for scope, opens in (("identity remote", 200), ("identity sync", 403)):
        response, verifier = _authorize(client, scope=scope)
        assert response.status_code == 200, response.text
        pair = _exchange(client, response.json()["code"], verifier).json()
        assert pair["scope"] == scope
        widened = client.post(
            "/desktop/link/token",
            json={
                "grant_type": "refresh_token",
                "refresh_token": pair["refresh_token"],
                "scope": "identity sync remote",
            },
        ).json()
        assert widened["scope"] == scope
        again = _refresh(client, widened["refresh_token"]).json()
        assert again["scope"] == scope
        answer = client.post("/remote-control/challenge", headers=_bearer(again["access_token"]))
        assert answer.status_code == opens


def test_the_session_token_of_a_linked_mac_cannot_approve_the_scope(harness: Any) -> None:
    """Only a person in a browser approves ``remote``; a chat on a linked Mac is refused."""
    client, engine = harness
    client.headers.update(_bearer(session_token(ALICE, _KEY, link_id=Link(engine, scopes="identity sync").id)))
    response, _ = _authorize(client, scope="identity remote")
    assert _answer(response) == (403, "desktop.session_required")


# --- The computer key ---


def test_the_signed_bytes_are_canonical_and_have_their_own_label() -> None:
    """The bytes have the form of the contract, and its table names the label one time."""
    assert registry.registration_message(b"\x01\x02", "c1", "dl_1") == (
        b"skynet-remote/server/register\x00\x00\x00\x02\x01\x02\x00\x00\x00\x02c1\x00\x00\x00\x04dl_1"
    )
    labels = re.findall(r"^\| `([a-z-]+(?:/[a-z-]+)?)` \|", (_CONTRACT / "README.md").read_text(), re.MULTILINE)
    assert labels.count("server/register") == 1
    assert not [one for one in labels for two in labels if one is not two and two.startswith(one)]


def _vectors() -> dict[str, Any]:
    """Return the test vectors of the pairing contract."""
    return json.loads((_CONTRACT / "vectors" / "pairing.json").read_text())


def _vector_key(name: str) -> Key:
    """Return a public test key of the vectors with its private half, which the contract makes from its name."""
    seed = b"\x00" + hashlib.sha256(f"skynet-remote TEST ONLY {name} key".encode()).digest()[:31]
    key = Key()
    key.private = ec.derive_private_key(int.from_bytes(seed, "big"), ec.SECP256R1())
    raw = pairing.public_key_bytes(key.private)
    assert raw.hex() == _vectors()["keys"][name]
    key.public, key.id = pairing.to_base64(raw), pairing.computer_id_for(raw)
    return key


def test_the_registry_stores_the_devices_of_the_contract_vectors(harness: Any) -> None:
    """The ids of the server are the ids that both devices make, with the keys and name of the pairing messages."""
    client, engine = harness
    vectors = _vectors()["pairing"]
    request = json.loads(vectors["request"])
    computer, link, phone = _vector_key("computer"), Link(engine), _phone_link(engine)
    assert json.loads(vectors["offer"])["computer_key"] == computer.public
    assert _register(client, link, computer).json()["id"] == vectors["computer_id"]
    response = _pair(
        client,
        link,
        computer,
        phone,
        name=request["phone_name"],
        device_public_key=request["device_key"],
        command_public_key=request["command_key"],
    )
    assert response.status_code == 200, response.text
    stored = response.json()
    assert (stored["phone_id"], stored["name"]) == (vectors["phone_id"], vectors["phone_name"])
    assert stored["device_public_key"] == _vector_key("device").public
    # The computer key signed a session in the vectors. That signature proves nothing here.
    session_signature = json.loads(_vectors()["session"]["finish"])["signature"]
    assert _answer(_register(client, link, computer, signature=session_signature)) == (400, "remote.invalid_signature")


def test_the_registry_accepts_the_phone_names_of_the_contract(harness: Any) -> None:
    """Each clean name of the vectors pairs, and each other form of it is refused."""
    client, engine = harness
    link, key = _computer(client, engine)
    phone = _phone_link(engine)
    names = _vectors()["phone_names"]
    assert len(names) > 10
    for entry in names:
        if entry["clean"]:
            assert _pair(client, link, key, phone, name=entry["clean"]).status_code == 200, entry
        if entry["typed"] != entry["clean"]:
            assert _pair(client, link, key, phone, name=entry["typed"]).status_code == 422, entry


def test_a_challenge_works_one_time_also_after_a_wrong_signature(harness: Any) -> None:
    """A used challenge is refused, and the first try uses it up."""
    client, engine = harness
    link, key = Link(engine), Key()
    challenge = _challenge(client, link)
    with Session(engine) as session:
        assert challenge not in str(session.get_one(DesktopLinkModel, link.id).remote_challenge_hash)
    assert _register(client, link, key, challenge=challenge).status_code == 200
    assert _answer(_register(client, link, key, challenge=challenge)) == (400, "remote.challenge_invalid")

    challenge = _challenge(client, link)
    wrong = _register(client, link, key, challenge=challenge, signature=Key().sign(b"other"))
    assert _answer(wrong) == (400, "remote.invalid_signature")
    assert _answer(_register(client, link, key, challenge=challenge)) == (400, "remote.challenge_invalid")


def test_a_challenge_ends_and_belongs_to_one_link(harness: Any) -> None:
    """A late challenge, a replaced one and one of another link are refused."""
    client, engine = harness
    link, other, key = Link(engine), Link(engine), Key()
    first = _challenge(client, link)
    second = _challenge(client, link)
    assert _answer(_register(client, link, key, challenge=first)) == (400, "remote.challenge_invalid")
    assert _answer(_register(client, other, key, challenge=second)) == (400, "remote.challenge_invalid")
    with Session(engine) as session, session.begin():
        session.get_one(DesktopLinkModel, link.id).remote_challenge_expires_at = datetime.now(UTC) - timedelta(
            seconds=1
        )
    assert _answer(_register(client, link, key, challenge=second)) == (400, "remote.challenge_invalid")
    assert _devices(client) == []


@pytest.mark.parametrize("case", ["no label", "other link", "other challenge", "other computer", "not base64"])
def test_a_signature_over_other_bytes_is_refused(harness: Any, case: str) -> None:
    """The signature covers the purpose, the challenge, the computer and the link."""
    client, engine = harness
    link, key = Link(engine), Key()
    challenge = _challenge(client, link)
    raw = pairing.read_base64(challenge)
    signature = {
        "no label": lambda: key.sign(raw),
        "other link": lambda: key.sign(registry.registration_message(raw, key.id, "dl_other")),
        "other challenge": lambda: key.sign(registry.registration_message(b"0" * 32, key.id, link.id)),
        "other computer": lambda: key.sign(registry.registration_message(raw, Key().id, link.id)),
        "not base64": lambda: "!!",
    }[case]()
    response = _register(client, link, key, challenge=challenge, signature=signature)
    assert _answer(response) == (400, "remote.invalid_signature")
    assert _devices(client) == []


def test_only_one_form_of_a_p256_key_is_accepted(harness: Any) -> None:
    """A compressed point, a point off the curve, another curve and padded text are refused."""
    client, engine = harness
    link, key = Link(engine), Key()
    numbers = key.private.public_key()
    other_curve = ec.generate_private_key(ec.SECP256K1()).public_key()
    bad = [
        pairing.to_base64(numbers.public_bytes(Encoding.X962, PublicFormat.CompressedPoint)),
        pairing.to_base64(b"\x04" + b"\x01" * 64),
        pairing.to_base64(other_curve.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)),
        f"{key.public}=",
        "",
    ]
    for public_key in bad:
        assert _answer(_register(client, link, key, public_key=public_key)) == (400, "remote.invalid_key"), public_key


def test_a_new_link_of_the_same_computer_keeps_its_phones(harness: Any) -> None:
    """The proof on a new approval moves the computer to the new link, and the old link loses it."""
    client, engine = harness
    old, key, _, pairing_id = _paired(client, engine)
    new = Link(engine)
    path = f"/remote-control/computers/{key.id}/phones"
    # The scope alone gives no access to a computer of the same account.
    assert _answer(client.get(path, headers=new.headers)) == (404, "remote.computer_not_found")
    assert _register(client, new, key, name="Renamed Mac").status_code == 200
    phones = client.get(path, headers=new.headers).json()
    assert [(phone["id"], phone["removed"]) for phone in phones] == [(pairing_id, False)]
    assert _answer(client.get(path, headers=old.headers)) == (404, "remote.computer_not_found")
    assert [(row["id"], row["name"]) for row in _devices(client)] == [(key.id, "Renamed Mac")]


def test_another_key_never_takes_the_place_of_a_computer(harness: Any) -> None:
    """Another key gives another id, also on the same link, and changes nothing of the first computer."""
    client, engine = harness
    link, key, _, pairing_id = _paired(client, engine)
    thief, thief_key = Link(engine), Key()
    response = _register(client, thief, thief_key, name="Studio Mac")
    assert response.json()["id"] == thief_key.id != key.id
    signed_for_victim = thief_key.sign(b"x")
    refused = _register(client, thief, key, signature=signed_for_victim)
    assert _answer(refused) == (400, "remote.invalid_signature")
    calls = (("GET", "/phones"), ("POST", "/off"), ("POST", f"/phones/{pairing_id}/removed"))
    for method, suffix in calls:
        response = client.request(method, f"/remote-control/computers/{key.id}{suffix}", headers=thief.headers)
        assert _answer(response) == (404, "remote.computer_not_found"), suffix
    assert _pair(client, thief, key, _phone_link(engine)).status_code == 404
    assert client.get(f"/remote-control/computers/{key.id}/phones", headers=link.headers).json()[0]["id"] == pairing_id


def test_off_needs_a_new_proof_to_turn_on(harness: Any) -> None:
    """Off closes the pairing and hides the name. Only the key turns phone control on again."""
    client, engine = harness
    link, key, paired_phone, _ = _paired(client, engine)
    stranger = _phone_link(engine)
    assert client.post(f"/remote-control/computers/{key.id}/off", headers=link.headers).status_code == 204
    assert _answer(_pair(client, link, key, stranger)) == (409, "remote.phone_control_off")
    assert client.get("/remote-control/computers", headers=stranger.headers).json() == []
    own = client.get("/remote-control/computers", headers=paired_phone.headers).json()
    assert [(row["id"], row["enabled"]) for row in own] == [(key.id, False)]
    assert _register(client, link, key).json()["enabled"] is True
    assert _pair(client, link, key, stranger).status_code == 200


# --- Phones ---


def test_a_phone_sees_only_the_name_of_a_computer_that_it_is_not_paired_with(harness: Any) -> None:
    """A paired phone gets the row; another phone gets the name and nothing else."""
    client, engine = harness
    _, key, phone, pairing_id = _paired(client, engine)
    row = client.get("/remote-control/computers", headers=phone.headers).json()[0]
    assert row.pop("last_seen_at") is not None
    removal_id = row.pop("removal_id")
    assert row == {
        "name": "Studio Mac",
        "paired": True,
        "id": key.id,
        "pairing_id": pairing_id,
        "platform": "mac",
        "enabled": True,
    }
    stranger = client.get("/remote-control/computers", headers=_phone_link(engine).headers).json()[0]
    assert {name: value for name, value in stranger.items() if value is not None} == {
        "name": "Studio Mac",
        "paired": False,
        # An opaque name for the removal only. It says nothing about the computer.
        "removal_id": removal_id,
    }
    assert key.id not in removal_id
    assert client.get("/remote-control/computers", headers=_phone_link(engine, BOB).headers).json() == []


def test_only_a_live_phone_of_the_same_account_can_be_added(harness: Any) -> None:
    """A phone of another account, a Mac link, a dead link and an unknown link are the same 404."""
    client, engine = harness
    link, key = _computer(client, engine)
    dead = _phone_link(engine)
    dead.revoke()
    for phone in (_phone_link(engine, BOB), Link(engine), dead):
        assert _answer(_pair(client, link, key, phone)) == (404, "remote.phone_not_found")
    assert _answer(_pair(client, link, key, dead, phone_link_id="dl_none")) == (404, "remote.phone_not_found")


def test_a_phone_needs_two_different_valid_keys(harness: Any) -> None:
    """One key for both roles would skip the Face ID question. The key of the computer is no phone key."""
    client, engine = harness
    link, key = _computer(client, engine)
    phone, one = _phone_link(engine), Key().public
    same = _pair(client, link, key, phone, device_public_key=one, command_public_key=one)
    assert _answer(same) == (400, "remote.invalid_key")
    assert _answer(_pair(client, link, key, phone, device_public_key=key.public)) == (400, "remote.invalid_key")
    assert _answer(_pair(client, link, key, phone, command_public_key="AAAA")) == (400, "remote.invalid_key")


@pytest.mark.parametrize("name", ["", "   ", "a\nb", "x\u202egnp", "\u200b", "n" * 129])
def test_a_name_with_hidden_characters_is_refused(harness: Any, name: str) -> None:
    """A name goes into an email, so it cannot add a line or turn the text around."""
    client, engine = harness
    link, key = _computer(client, engine)
    assert _pair(client, link, key, _phone_link(engine), name=name).status_code == 422
    assert _register(client, link, key, name=name).status_code == 422
    assert _pair(client, link, key, _phone_link(engine), name="של אליס 📱").status_code == 200
    assert _register(client, link, key, name="של אליס 👩‍💻").status_code == 200


def test_a_repeated_add_is_one_phone_and_a_removed_phone_never_returns(harness: Any, mailbox: Mailbox) -> None:
    """A repeat gives the same row and no second email. After a removal the same call is refused."""
    client, engine = harness
    link, key = _computer(client, engine)
    phone = _phone_link(engine)
    keys = {"device_public_key": Key().public, "command_public_key": Key().public}
    first = _pair(client, link, key, phone, **keys).json()
    assert _pair(client, link, key, phone, **keys).json()["id"] == first["id"]
    assert len(mailbox) == 1
    swapped = _pair(client, link, key, phone, **keys | {"command_public_key": Key().public})
    assert _answer(swapped) == (409, "remote.phone_key_used")
    assert client.delete(f"/remote-control/phones/{first['id']}", headers=_web()).status_code == 204
    assert _answer(_pair(client, link, key, phone, **keys)) == (409, "remote.phone_key_used")


def test_a_phone_that_pairs_again_replaces_its_old_keys(harness: Any) -> None:
    """The computer must delete the old keys, and the phone has one pairing with it."""
    client, engine = harness
    link, key, phone, old = _paired(client, engine)
    new = _pair(client, link, key, phone).json()["id"]
    rows = client.get(f"/remote-control/computers/{key.id}/phones", headers=link.headers).json()
    assert {row["id"]: row["removed"] for row in rows} == {old: True, new: False}
    seen = client.get("/remote-control/computers", headers=phone.headers).json()
    assert [row["pairing_id"] for row in seen] == [new]


def test_the_person_gets_an_email_and_an_inbox_notice(harness: Any, mailbox: Mailbox) -> None:
    """Both name the phone and the computer and open the settings page. The link itself removes nothing."""
    client, engine = harness
    link, key = _computer(client, engine, name="<b>Mac</b>")
    assert _pair(client, link, key, _phone_link(engine), name="Phone & Co").status_code == 200
    ((to, subject, body, html),) = mailbox
    assert to == ALICE
    assert all(part in body for part in ("Phone & Co", "<b>Mac</b>", "?settings=security"))
    assert all(part in html for part in ("Phone &amp; Co", "?settings=security"))
    assert "<b>Mac</b>" not in html
    assert not any(part in subject for part in ("Phone", "Mac"))
    (item,) = client.get("/notifications", headers=_web()).json()["items"]
    assert (item["event_type"], item["facts"], item["link"], item["focused"]) == (
        PHONE_PAIRED,
        {"phone": "Phone & Co", "computer": "<b>Mac</b>"},
        "/?settings=security",
        True,
    )
    with Session(engine) as session:
        assert session.scalar(select(NotificationModel.username)) == ALICE
    # A GET of any route changes no pairing.
    assert [phone["removed"] for phone in _devices(client)[0]["phones"]] == [False]


def test_the_notice_goes_to_no_channel_that_leaves_the_app(harness: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The names go only into the security email and the inbox, also when a stored row asks for each channel."""
    client, engine = harness
    asked: list[str] = []
    monkeypatch.setattr(dispatch, "get_channel", asked.append)
    everywhere = dict.fromkeys(CHANNELS, True)
    with Session(engine) as session, session.begin():
        session.add(NotificationPreferenceModel(username=ALICE, channel_grid={PHONE_PAIRED: everywhere}))
    monkeypatch.setattr("core.notifications.preferences._engine", engine)
    _paired(client, engine)
    assert asked == []
    with Session(engine) as session:
        notice = session.scalars(select(NotificationModel)).one()
        assert (notice.event_type, notice.in_inbox, notice.deliveries) == (PHONE_PAIRED, True, {})
    # The same probe does see an event that has channels.
    dispatch.notify(ALICE, BUDGET_NEAR)
    assert IOS in asked


# --- Removal ---


def test_a_removal_is_not_confirmed_until_the_computer_confirms_it(harness: Any) -> None:
    """The web removes at once for the server; the row stays until the computer deleted the phone."""
    client, engine = harness
    link, key, phone, pairing_id = _paired(client, engine)
    path = f"/remote-control/phones/{pairing_id}"
    assert client.delete(path, headers=_web()).status_code == 204
    assert client.delete(path, headers=_web()).status_code == 204
    # The phone is out now, with or without the computer.
    assert client.get("/remote-control/computers", headers=phone.headers).json()[0]["paired"] is False
    assert [(row["id"], row["removed"]) for row in _devices(client)[0]["phones"]] == [(pairing_id, True)]
    with Session(engine) as session:
        assert session.get_one(RemotePhoneModel, pairing_id).removal_confirmed_at is None

    confirm = f"/remote-control/computers/{key.id}/phones/{pairing_id}/removed"
    assert client.post(confirm, headers=link.headers).status_code == 204
    assert _devices(client)[0]["phones"] == []
    assert client.get(f"/remote-control/computers/{key.id}/phones", headers=link.headers).json() == []
    with Session(engine) as session:
        confirmed = session.get_one(RemotePhoneModel, pairing_id).removal_confirmed_at
    assert client.post(confirm, headers=link.headers).status_code == 204
    with Session(engine) as session:
        assert session.get_one(RemotePhoneModel, pairing_id).removal_confirmed_at == confirmed


def test_the_computer_removes_a_phone_in_one_call(harness: Any) -> None:
    """A removal at the computer is confirmed from the start."""
    client, engine = harness
    link, key, phone, pairing_id = _paired(client, engine)
    done = client.post(f"/remote-control/computers/{key.id}/phones/{pairing_id}/removed", headers=link.headers)
    assert done.status_code == 204
    assert _devices(client)[0]["phones"] == []
    assert client.get("/remote-control/computers", headers=phone.headers).json()[0]["paired"] is False


def test_a_phone_removes_only_its_own_pairing(harness: Any) -> None:
    """Another phone of the same account gets 404. Both token forms of the phone work."""
    client, engine = harness
    link, key, phone, pairing_id = _paired(client, engine)
    other = _phone_link(engine)
    assert _pair(client, link, key, other).status_code == 200
    path = f"/remote-control/phones/{pairing_id}"
    assert _answer(client.delete(path, headers=other.headers)) == (404, "remote.phone_not_found")
    assert client.delete(path, headers=phone.headers).status_code == 204
    assert sorted(row["removed"] for row in _devices(client)[0]["phones"]) == [False, True]


def test_the_end_of_the_phone_link_ends_its_pairings(harness: Any) -> None:
    """The computer must delete a phone that signed out, but the web does not call it removed by a person."""
    client, engine = harness
    link, key, phone, pairing_id = _paired(client, engine)

    def web() -> tuple[bool, bool]:
        """Return the two states of the one phone in the web list."""
        (row,) = _devices(client)[0]["phones"]
        return row["removed"], row["signed_out"]

    assert web() == (False, False)
    phone.revoke()
    rows = client.get(f"/remote-control/computers/{key.id}/phones", headers=link.headers).json()
    assert [(row["id"], row["removed"]) for row in rows] == [(pairing_id, True)]
    assert web() == (False, True)
    assert client.delete(f"/remote-control/phones/{pairing_id}", headers=_web()).status_code == 204
    assert web() == (True, False)


def _audit(engine: Engine) -> list[tuple[str, str, str]]:
    """Return the actor, computer and type of each audit row, sorted."""
    with Session(engine) as session:
        rows = session.scalars(select(RemoteAuditModel)).all()
        return sorted((row.actor, row.computer_id, row.command_type) for row in rows)


def test_a_new_pairing_audits_the_one_that_it_ends(harness: Any) -> None:
    """The old pairing of the phone gets its own audit row, and a repeat adds none."""
    client, engine = harness
    link, key, phone, _ = _paired(client, engine)
    ended = ("computer", key.id, "remove")
    assert _audit(engine).count(ended) == 0
    keys = {"device_public_key": Key().public, "command_public_key": Key().public}
    for _ in range(2):
        assert _pair(client, link, key, phone, **keys).status_code == 200
    assert _audit(engine).count(ended) == 1


def test_one_link_holds_one_computer(harness: Any) -> None:
    """A new key on the same link ends the old computer row, its pairings and its access."""
    client, engine = harness
    link, old, phone, pairing_id = _paired(client, engine)
    bystander, bystander_key = _computer(client, engine)
    new = Key()
    assert _register(client, link, new).status_code == 200
    for method, suffix in (("GET", "/phones"), ("POST", f"/phones/{pairing_id}/removed")):
        response = client.request(method, f"/remote-control/computers/{old.id}{suffix}", headers=link.headers)
        assert _answer(response) == (404, "remote.computer_not_found")
    seen = client.get("/remote-control/computers", headers=phone.headers).json()
    assert [row["paired"] for row in seen] == [False, False]
    rows = {row["id"]: row for row in _devices(client)}
    # The web still warns about the phone of the detached computer.
    assert {name: (row["removed"], row["enabled"], len(row["phones"])) for name, row in rows.items()} == {
        old.id: (True, False, 1),
        new.id: (False, True, 0),
        bystander_key.id: (False, True, 0),
    }
    with Session(engine) as session:
        detached = session.get_one(RemoteComputerModel, (ALICE, old.id))
        assert (detached.enabled, detached.link_id) == (False, "")
        ended = session.get_one(RemotePhoneModel, pairing_id)
        assert ended.removed_at is not None
        assert ended.removal_confirmed_at is None
    audit = _audit(engine)
    assert audit.count(("computer", old.id, "turn_off")) == audit.count(("computer", old.id, "remove")) == 1
    path = f"/remote-control/computers/{bystander_key.id}/phones"
    assert client.get(path, headers=bystander.headers).status_code == 200
    # The old key can come back; it then learns which phone it must delete.
    assert _register(client, link, old).status_code == 200
    phones = client.get(f"/remote-control/computers/{old.id}/phones", headers=link.headers).json()
    assert [(row["id"], row["removed"]) for row in phones] == [(pairing_id, True)]
    back = {row["id"]: row["phones"] for row in _devices(client)}
    assert [row["removed"] for row in back[old.id]] == [True]
    assert new.id not in back


def _removal_id(client: TestClient, key: Key) -> str:
    """Return the id that removes a computer, from the web list."""
    return next(row["removal_id"] for row in _devices(client) if row["id"] == key.id)


@pytest.mark.parametrize("caller", ["web", "paired phone", "other phone"])
def test_a_person_removes_a_computer(harness: Any, caller: str) -> None:
    """The removal ends its pairings and its access at once, and leaves the sign-in of the computer alone."""
    client, engine = harness
    link, key, phone, pairing_id = _paired(client, engine)
    other = _phone_link(engine)
    bystander, bystander_key = _computer(client, engine)
    removal_id = _removal_id(client, key)
    headers = {"web": _web(), "paired phone": phone.headers, "other phone": other.headers}[caller]
    if caller != "web":
        seen = client.get("/remote-control/computers", headers=headers).json()
        assert removal_id in {row["removal_id"] for row in seen}
    path = f"/remote-control/computers/{removal_id}"
    for _ in range(2):
        assert client.delete(path, headers=headers).status_code == 204
    for who in (phone, other):
        seen = client.get("/remote-control/computers", headers=who.headers).json()
        assert [row["paired"] for row in seen] == [False]
    assert {row["id"]: row["removed"] for row in _devices(client)} == {key.id: True, bystander_key.id: False}
    phones = f"/remote-control/computers/{key.id}/phones"
    assert _answer(client.get(phones, headers=link.headers)) == (403, "desktop.scope_missing")
    assert client.get("/desktop/v1/whoami", headers=link.headers).json()["scopes"] == ["identity", "sync"]
    assert client.get(phones.replace(key.id, bystander_key.id), headers=bystander.headers).status_code == 200
    with Session(engine) as session:
        ended = session.get_one(RemotePhoneModel, pairing_id)
        assert ended.removed_at is not None
        assert ended.removal_confirmed_at is None
    actor = {"web": "web", "paired phone": phone.id, "other phone": other.id}[caller]
    assert _audit(engine).count((actor, key.id, "remove_computer")) == 1
    assert _audit(engine).count((actor, key.id, "remove")) == 1


def test_a_removed_computer_needs_a_new_approval_by_a_person(harness: Any) -> None:
    """Its program cannot prove the key again by itself. A new browser approval can, and an old removal is then void."""
    client, engine = harness
    link, key, _, pairing_id = _paired(client, engine)
    ready = _challenge(client, link)
    old = _removal_id(client, key)
    assert client.delete(f"/remote-control/computers/{old}", headers=_web()).status_code == 204
    assert _answer(_register(client, link, key, challenge=ready)) == (403, "desktop.scope_missing")
    assert _answer(client.post("/remote-control/challenge", headers=link.headers)) == (403, "desktop.scope_missing")

    approved = Link(engine)
    assert _register(client, approved, key).status_code == 200
    rows = client.get(f"/remote-control/computers/{key.id}/phones", headers=approved.headers).json()
    assert [(row["id"], row["removed"]) for row in rows] == [(pairing_id, True)]
    # A late repeat of the first removal does not hit the computer that came back.
    assert _answer(client.delete(f"/remote-control/computers/{old}", headers=_web())) == (
        404,
        "remote.computer_not_found",
    )
    assert [row["enabled"] for row in _devices(client)] == [True]


def test_a_proof_that_waits_for_the_removal_does_not_bring_the_computer_back(harness: Any) -> None:
    """The proof reads the scope again under the account lock, after its first check passed."""
    client, engine = harness
    link, key = _computer(client, engine)
    value = _challenge(client, link)
    message = registry.registration_message(pairing.read_base64(value), key.id, link.id)
    assert client.delete(f"/remote-control/computers/{_removal_id(client, key)}", headers=_web()).status_code == 204
    with Session(engine) as session, pytest.raises(DomainError) as refused:
        registry.register_computer(
            session,
            ALICE,
            link.id,
            challenge=value,
            public_key=key.public,
            signature=key.sign(message),
            name="Mac",
            platform="mac",
            now=datetime.now(UTC),
        )
    assert (refused.value.status_code, refused.value.code) == (403, "desktop.scope_missing")
    assert _devices(client) == []


@pytest.mark.parametrize("exchanged", ["before the removal", "after the removal"])
def test_an_approval_before_the_removal_does_not_bring_the_computer_back(harness: Any, exchanged: str) -> None:
    """A newer link that the person approved first is refused, and only a later approval works."""
    client, engine = harness
    link, key = _computer(client, engine)
    other, other_key = _computer(client, engine)
    removal = f"/remote-control/computers/{_removal_id(client, key)}"

    def remove() -> None:
        """Remove the computer on the web."""
        assert client.delete(removal, headers=_web()).status_code == 204

    def approve(then: Callable[[], None]) -> Link:
        """Approve in the browser, and do something else before or after the code exchange."""
        response, verifier = _authorize(client, scope="identity remote")
        if exchanged == "after the removal":
            then()
        pair = _exchange(client, response.json()["code"], verifier).json()
        if exchanged == "before the removal":
            then()
        # Only the id and the token of the new link matter here.
        approved = object.__new__(Link)
        approved.id, approved.token, approved._engine = pair["link_id"], pair["access_token"], engine
        return approved

    client.headers.update(_web())
    # The approval revokes the old link, and the computer did not prove its key on the new one yet.
    link.revoke()
    early = approve(remove)
    assert _answer(_register(client, early, key)) == (403, "desktop.scope_missing")
    # The proof showed whose link it is, so it cannot try another key either.
    assert _answer(client.post("/remote-control/challenge", headers=early.headers)) == (403, "desktop.scope_missing")
    assert [row["id"] for row in _devices(client)] == [other_key.id]
    assert _register(client, other, other_key).status_code == 200

    late = approve(lambda: None)
    assert _register(client, late, key).status_code == 200
    # The computer on the later link can prove its key again as before.
    assert _register(client, late, key).status_code == 200


def test_the_web_shows_a_signed_out_computer_as_such(harness: Any) -> None:
    """A computer whose link ended is not on, but a person can still remove it."""
    client, engine = harness
    link, key = _computer(client, engine)

    def web() -> tuple[bool, bool]:
        """Return the two states of the one computer in the web list."""
        (row,) = _devices(client)
        return row["enabled"], row["signed_out"]

    assert web() == (True, False)
    link.revoke()
    assert web() == (False, True)
    assert client.delete(f"/remote-control/computers/{_removal_id(client, key)}", headers=_web()).status_code == 204
    assert _devices(client) == []


# One row for each state: what the web, the paired phone and the computer see.
# Web: computer (enabled, signed_out, removed) and its phone (removed, signed_out).
# Phone: (paired, enabled) or None when the computer is not in its list, or a refusal.
# Computer: whether it must delete the phone, or a refusal.
_VIEWS: dict[str, tuple[Any, Any, Any]] = {
    "on": (((True, False, False), (False, False)), (True, True), False),
    "off": (((False, False, False), (False, False)), (True, False), False),
    "computer signed out": (((False, True, False), (False, False)), (True, False), "desktop.link_revoked"),
    "phone removed": (((True, False, False), (True, False)), (False, None), True),
    "off, phone removed": (((False, False, False), (True, False)), None, True),
    "phone signed out": (((True, False, False), (False, True)), "desktop.link_revoked", True),
    "computer signed out, phone removed": (((False, True, False), (True, False)), None, "desktop.link_revoked"),
    "computer removed": (((False, False, True), (True, False)), None, "desktop.scope_missing"),
    "computer has a new key": (((False, False, True), (True, False)), None, "remote.computer_not_found"),
}


@pytest.mark.parametrize("state", _VIEWS)
def test_the_three_views_agree_in_each_state(harness: Any, state: str) -> None:
    """No view says that a computer or a phone works while another view says that it does not."""
    client, engine = harness
    link, key, phone, pairing_id = _paired(client, engine)
    removal_id = _removal_id(client, key)
    if state.startswith("off"):
        client.post(f"/remote-control/computers/{key.id}/off", headers=link.headers)
    if state.startswith("computer signed out"):
        link.revoke()
    if "phone removed" in state:
        client.delete(f"/remote-control/phones/{pairing_id}", headers=_web())
    if state == "phone signed out":
        phone.revoke()
    if state == "computer removed":
        client.delete(f"/remote-control/computers/{removal_id}", headers=_web())
    if state == "computer has a new key":
        assert _register(client, link, Key()).status_code == 200

    (row,) = [one for one in _devices(client) if one["id"] == key.id]
    (paired,) = row["phones"]
    web = (row["enabled"], row["signed_out"], row["removed"]), (paired["removed"], paired["signed_out"])

    seen = client.get("/remote-control/computers", headers=phone.headers)
    if seen.status_code == 200:
        own = [(one["paired"], one["enabled"]) for one in seen.json() if one["removal_id"] == removal_id]
        by_phone = own[0] if own else None
    else:
        by_phone = _code(seen)

    listed = client.get(f"/remote-control/computers/{key.id}/phones", headers=link.headers)
    by_computer = listed.json()[0]["removed"] if listed.status_code == 200 else _code(listed)
    assert (web, by_phone, by_computer) == _VIEWS[state]


def _shift_removals(engine: Engine, age: timedelta) -> None:
    """Move the end of each pairing ``age`` into the past."""
    with Session(engine) as session, session.begin():
        session.execute(
            update(RemotePhoneModel)
            .where(RemotePhoneModel.removed_at.is_not(None))
            .values(removed_at=datetime.now(UTC) - age)
        )


@pytest.mark.parametrize("cause", ["removal", "key change"])
def test_the_web_warns_for_24_hours_about_a_detached_computer(harness: Any, cause: str) -> None:
    """The warning ends when a direct command can no longer work. The row waits longer for its confirmation."""
    client, engine = harness
    link, key, _, pairing_id = _paired(client, engine)
    if cause == "removal":
        removal = f"/remote-control/computers/{_removal_id(client, key)}"
        assert client.delete(removal, headers=_web()).status_code == 204
    else:
        assert _register(client, link, Key()).status_code == 200

    def detached() -> list[tuple[Any, ...]]:
        """Return the states of the detached computer and of its phones in the web list."""
        return [
            (row["removed"], row["enabled"], row["signed_out"], [(one["id"], one["removed"]) for one in row["phones"]])
            for row in _devices(client)
            if row["id"] == key.id
        ]

    warning = [(True, False, False, [(pairing_id, True)])]
    assert detached() == warning
    _shift_removals(engine, timedelta(hours=23, minutes=59))
    assert detached() == warning
    _shift_removals(engine, timedelta(hours=24))
    assert detached() == []
    with Session(engine) as session:
        assert session.get_one(RemotePhoneModel, pairing_id).removal_confirmed_at is None
    assert [row["removed"] for row in _devices(client)] == ([] if cause == "removal" else [False])


def test_a_confirmation_ends_the_warning(harness: Any) -> None:
    """A computer that comes back within the 24 hours confirms its phones, and is no removed computer any more."""
    client, engine = harness
    _, key, _, pairing_id = _paired(client, engine)
    removal = f"/remote-control/computers/{_removal_id(client, key)}"
    assert client.delete(removal, headers=_web()).status_code == 204
    back = Link(engine)
    assert _register(client, back, key).status_code == 200
    assert [(row["removed"], len(row["phones"])) for row in _devices(client)] == [(False, 1)]
    confirm = f"/remote-control/computers/{key.id}/phones/{pairing_id}/removed"
    assert client.post(confirm, headers=back.headers).status_code == 204
    assert [(row["removed"], row["phones"]) for row in _devices(client)] == [(False, [])]


def test_an_attached_computer_keeps_the_warning_until_it_confirms(harness: Any) -> None:
    """The 24 hours are only for a computer that no one can act on any more."""
    client, engine = harness
    _, _, _, pairing_id = _paired(client, engine)
    assert client.delete(f"/remote-control/phones/{pairing_id}", headers=_web()).status_code == 204
    _shift_removals(engine, timedelta(days=3))
    assert [row["removed"] for row in _devices(client)[0]["phones"]] == [True]


def test_a_removed_computer_frees_its_place(harness: Any) -> None:
    """With five computers, a new phone can remove one that it is not paired with, and the sixth then fits."""
    client, engine = harness
    for _ in range(5):
        _computer(client, engine)
    sixth = Link(engine)
    assert _answer(_register(client, sixth, Key())) == (409, "remote.computer_limit")
    phone = _phone_link(engine)
    seen = client.get("/remote-control/computers", headers=phone.headers).json()
    assert client.delete(f"/remote-control/computers/{seen[0]['removal_id']}", headers=phone.headers).status_code == 204
    assert _register(client, sixth, Key()).status_code == 200


def test_the_computer_syncs_its_list_of_phones(harness: Any) -> None:
    """The phones that it does not name are removed and confirmed. A removed phone that it names stays removed."""
    client, engine = harness
    link, key = _computer(client, engine)
    rows = [_pair(client, link, key, _phone_link(engine)).json() for _ in range(3)]
    path = f"/remote-control/computers/{key.id}/phones"
    kept, dropped, removed = rows
    assert client.delete(f"/remote-control/phones/{removed['id']}", headers=_web()).status_code == 204
    named = {"phone_ids": [kept["phone_id"], removed["phone_id"]]}
    for _ in range(2):
        assert client.put(path, headers=link.headers, json=named).status_code == 204
    after = client.get(path, headers=link.headers).json()
    assert [(row["id"], row["removed"]) for row in after] == [(kept["id"], False), (removed["id"], True)]
    assert _audit(engine).count(("computer", key.id, "confirm_removal")) == 1
    with Session(engine) as session:
        assert session.get_one(RemotePhoneModel, dropped["id"]).removal_confirmed_at is not None
    assert client.put(path, headers=link.headers, json={"phone_ids": ["rp_1"]}).status_code == 422
    thief = Link(engine)
    assert _answer(client.put(path, headers=thief.headers, json={"phone_ids": []})) == (
        404,
        "remote.computer_not_found",
    )


def test_key_changes_use_one_place_and_a_refused_key_changes_nothing(harness: Any) -> None:
    """Six keys on one link never reach the limit. A refusal at the limit keeps the present computers."""
    client, engine = harness
    link = Link(engine)
    for _ in range(6):
        assert _register(client, link, Key()).status_code == 200
    for _ in range(4):
        _computer(client, engine)
    assert _answer(_register(client, Link(engine), Key())) == (409, "remote.computer_limit")
    assert sum(row["enabled"] for row in _devices(client)) == 5


# --- Other accounts ---


def test_another_account_sees_and_changes_nothing(harness: Any) -> None:
    """Each id of Alice is a 404 for Bob, from his computer, his phone and his browser."""
    client, engine = harness
    link, key, _, pairing_id = _paired(client, engine)
    bob = Link(engine, BOB)
    base = f"/remote-control/computers/{key.id}"
    for method, path, headers in (
        ("GET", f"{base}/phones", bob.headers),
        ("POST", f"{base}/off", bob.headers),
        ("POST", f"{base}/phones/{pairing_id}/removed", bob.headers),
        ("DELETE", f"/remote-control/phones/{pairing_id}", _web(BOB)),
        ("DELETE", f"/remote-control/computers/{_removal_id(client, key)}", _web(BOB)),
        ("DELETE", f"/remote-control/computers/{_removal_id(client, key)}", _phone_link(engine, BOB).headers),
        ("DELETE", f"/remote-control/phones/{pairing_id}", _phone_link(engine, BOB).headers),
    ):
        assert client.request(method, path, headers=headers).status_code == 404, (method, path)
    assert _pair(client, bob, key, _phone_link(engine, BOB)).status_code == 404
    assert _devices(client, BOB) == []
    # Bob's own computer cannot confirm a removal for a phone of Alice.
    bob_link, bob_key = _computer(client, engine, BOB)
    response = client.post(
        f"/remote-control/computers/{bob_key.id}/phones/{pairing_id}/removed", headers=bob_link.headers
    )
    assert _answer(response) == (404, "remote.phone_not_found")
    rows = client.get(f"{base}/phones", headers=link.headers).json()
    assert [(row["id"], row["removed"]) for row in rows] == [(pairing_id, False)]


def test_one_computer_under_two_accounts_is_two_rows(harness: Any) -> None:
    """The key holder can use another account, and neither account sees or changes the row of the other."""
    client, engine = harness
    link, key, _, pairing_id = _paired(client, engine)
    assert _register(client, Link(engine, BOB), key, name="Bob's name").status_code == 200
    assert _devices(client, BOB)[0]["phones"] == []
    assert [(row["name"], row["phones"][0]["id"]) for row in _devices(client)] == [("Studio Mac", pairing_id)]
    assert client.get(f"/remote-control/computers/{key.id}/phones", headers=link.headers).status_code == 200


# --- Limits ---


def test_a_sixth_computer_is_refused(harness: Any) -> None:
    """The present five can prove their key again, and one that signs out or turns off frees its place."""
    client, engine = harness
    computers = [_computer(client, engine) for _ in range(5)]
    sixth = Link(engine)
    assert _answer(_register(client, sixth, Key())) == (409, "remote.computer_limit")
    assert _register(client, *computers[0]).status_code == 200
    assert _register(client, Link(engine, BOB), Key()).status_code == 200
    computers[1][0].revoke()
    assert _register(client, sixth, Key()).status_code == 200
    # The computer that signed out needs a free place again too.
    assert _answer(_register(client, Link(engine), computers[1][1])) == (409, "remote.computer_limit")
    link, key = computers[2]
    assert client.post(f"/remote-control/computers/{key.id}/off", headers=link.headers).status_code == 204
    assert _register(client, Link(engine), computers[1][1]).status_code == 200
    # To turn phone control on again, a computer needs a free place.
    assert _answer(_register(client, link, key)) == (409, "remote.computer_limit")


def test_a_sixth_phone_is_refused(harness: Any) -> None:
    """One phone with two computers counts one time, and a removed phone frees its place."""
    client, engine = harness
    link, key = _computer(client, engine)
    second, second_key = _computer(client, engine)
    phones = [_phone_link(engine) for _ in range(5)]
    first, *_ = [_pair(client, link, key, phone).json()["id"] for phone in phones]
    sixth = _phone_link(engine)
    for computer in ((link, key), (second, second_key)):
        assert _answer(_pair(client, *computer, sixth)) == (409, "remote.phone_limit")
    assert _pair(client, second, second_key, phones[4]).status_code == 200
    assert client.delete(f"/remote-control/phones/{first}", headers=_web()).status_code == 204
    assert _pair(client, link, key, sixth).status_code == 200


# --- Audit, export and deletion ---


def test_the_audit_holds_no_name_and_ends_after_90_days(harness: Any) -> None:
    """Each change adds one row with ids and types only, and the sweep deletes the old ones."""
    client, engine = harness
    link, key, _, pairing_id = _paired(client, engine)
    client.delete(f"/remote-control/phones/{pairing_id}", headers=_web())
    client.post(f"/remote-control/computers/{key.id}/phones/{pairing_id}/removed", headers=link.headers)
    client.post(f"/remote-control/computers/{key.id}/off", headers=link.headers)
    with Session(engine) as session, session.begin():
        rows = session.scalars(select(RemoteAuditModel).order_by(RemoteAuditModel.created_at)).all()
        assert [(row.actor, row.command_type, row.result) for row in rows] == [
            ("computer", "turn_on", "ok"),
            (pairing_id, "pair", "ok"),
            ("web", "remove", "ok"),
            ("computer", "confirm_removal", "ok"),
            ("computer", "turn_off", "ok"),
        ]
        rows[0].created_at = datetime.now(UTC) - timedelta(days=90, minutes=1)
        rows[1].created_at = datetime.now(UTC) - timedelta(days=89)
    assert registry.purge_old_audit(engine) == 1
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(RemoteAuditModel)) == 4


def test_the_export_has_the_rows_and_the_deletion_removes_them(harness: Any) -> None:
    """All three tables are in the export, and only the rows of the deleted account go."""
    client, engine = harness
    _, key, _, pairing_id = _paired(client, engine)
    _computer(client, engine, BOB)
    with Session(engine) as session:
        bundle = export_account(session, ALICE)["remote_control"]
        assert [row["id"] for row in bundle["computers"]] == [key.id]
        assert [row["id"] for row in bundle["phones"]] == [pairing_id]
        assert [row["command_type"] for row in bundle["audit"]] == ["turn_on", "pair"]
        delete_account(session, ALICE, registry_for=lambda: None)
        session.commit()
        for model in (RemoteComputerModel, RemotePhoneModel, RemoteAuditModel):
            assert set(session.scalars(select(model.username))) <= {BOB}, model
        assert session.scalar(select(func.count()).select_from(RemoteComputerModel)) == 1


# --- Races, on PostgreSQL ---


@pytest.fixture
def database(mailbox: Mailbox) -> Iterator[Engine]:
    """Create every table in a fresh schema and drop it after."""
    if not _PG_URL or not _PG_URL.startswith("postgresql"):
        pytest.skip("Set APP_DESKTOP_LINK_TEST_DB_URL to an explicitly disposable PostgreSQL database.")
    schema = f"remote_control_test_{uuid4().hex}"
    admin = create_engine(_PG_URL)
    with admin.begin() as connection:
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(
        _PG_URL, connect_args={"options": f"-csearch_path={schema},public"}, pool_size=20, max_overflow=20
    )
    try:
        Base.metadata.create_all(engine)
        _add_users(engine)
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _together(calls: list[Callable[[], Any]]) -> list[Any]:
    """Start all calls at one moment and return their results."""
    barrier = threading.Barrier(len(calls))

    def run(call: Callable[[], Any]) -> Any:
        """Wait for the other calls, then make this one."""
        barrier.wait(timeout=30)
        return call()

    with ThreadPoolExecutor(len(calls)) as pool:
        return list(pool.map(run, calls))


def test_five_computers_at_most_when_eight_register_together(database: Engine) -> None:
    """Exactly five of eight concurrent proofs get a place."""
    client = _app_client(database)
    ready = [(link := Link(database), Key(), _challenge(client, link)) for _ in range(8)]
    answers = _together(
        [
            lambda link=link, key=key, value=value: _register(client, link, key, challenge=value)
            for link, key, value in ready
        ]
    )
    assert sorted(answer.status_code for answer in answers) == [200] * 5 + [409] * 3
    assert len(_devices(client)) == 5


def test_five_phones_at_most_when_eight_pair_together(database: Engine) -> None:
    """Exactly five of eight concurrent phones get a place, over two computers."""
    client = _app_client(database)
    computers = [_computer(client, database) for _ in range(2)]
    phones = [_phone_link(database) for _ in range(8)]
    answers = _together(
        [
            lambda index=index, phone=phone: _pair(client, computers[index % 2][0], computers[index % 2][1], phone)
            for index, phone in enumerate(phones)
        ]
    )
    assert sorted(answer.status_code for answer in answers) == [200] * 5 + [409] * 3


def test_one_link_keeps_one_computer_when_two_keys_register_and_a_phone_pairs(database: Engine) -> None:
    """Two proofs on one link and a pairing at one moment leave one live computer on it."""
    client = _app_client(database)
    link, first = _computer(client, database)
    phone, second = _phone_link(database), Key()
    value = _challenge(client, link)
    answers = _together(
        [
            lambda: _register(client, link, second, challenge=value).status_code,
            lambda: _pair(client, link, first, phone).status_code,
            lambda: client.post(f"/remote-control/computers/{first.id}/off", headers=link.headers).status_code,
        ]
    )
    assert answers[0] == 200
    assert max(answers) < 500
    present = [row for row in _devices(client) if not row["removed"]]
    assert [(row["id"], row["enabled"], row["phones"]) for row in present] == [(second.id, True, [])]
    with Session(database) as session:
        assert session.get_one(RemoteComputerModel, (ALICE, first.id)).enabled is False
        assert all(session.scalars(select(RemotePhoneModel.removed_at.is_not(None))))


@pytest.mark.parametrize("attempt", range(4))
def test_a_removal_and_a_proof_at_one_moment_leave_no_way_back(database: Engine, attempt: int) -> None:
    """Whatever comes first, the removed computer is out and its link can prove nothing more."""
    client = _app_client(database)
    link, key, phone, _ = _paired(client, database)
    value = _challenge(client, link)
    path = f"/remote-control/computers/{_removal_id(client, key)}"
    answers = _together(
        [
            lambda: client.delete(path, headers=_web()).status_code,
            lambda: client.delete(path, headers=phone.headers).status_code,
            lambda: _register(client, link, key, challenge=value).status_code,
            lambda: _pair(client, link, key, phone).status_code,
        ]
    )
    assert answers[:2] == [204, 204]
    assert max(answers) < 500
    assert [(row["removed"], row["enabled"]) for row in _devices(client)] == [(True, False)]
    assert _answer(client.post("/remote-control/challenge", headers=link.headers)) == (403, "desktop.scope_missing")


def test_one_challenge_passes_one_time_when_used_together(database: Engine) -> None:
    """Only one of six concurrent uses of a challenge registers."""
    client = _app_client(database)
    link, key = Link(database), Key()
    value = _challenge(client, link)
    answers = _together([lambda: _register(client, link, key, challenge=value)] * 6)
    assert sorted(answer.status_code for answer in answers) == [200] + [400] * 5


def test_a_repeated_add_makes_one_row_when_sent_together(database: Engine, mailbox: Mailbox) -> None:
    """Six concurrent repeats of one call are one phone and one email."""
    client = _app_client(database)
    link, key = _computer(client, database)
    phone = _phone_link(database)
    keys = {"device_public_key": Key().public, "command_public_key": Key().public}
    answers = _together([lambda: _pair(client, link, key, phone, **keys)] * 6)
    assert {answer.status_code for answer in answers} == {200}
    assert len({answer.json()["id"] for answer in answers}) == 1
    assert len(mailbox) == 1


@pytest.mark.parametrize("attempt", range(4))
def test_a_deletion_leaves_no_row_of_a_change_at_the_same_time(database: Engine, attempt: int) -> None:
    """The deletion and each change end without a deadlock, and no row outlives the account."""
    client = _app_client(database)
    link, key, _, pairing_id = _paired(client, database)
    phone, spare = _phone_link(database), Link(database)
    value = _challenge(client, spare)

    def delete() -> int:
        """Delete Alice's account."""
        with Session(database) as session:
            delete_account(session, ALICE, registry_for=lambda: None)
            session.commit()
        return 204

    confirm = f"/remote-control/computers/{key.id}/phones/{pairing_id}/removed"
    answers = _together(
        [
            delete,
            lambda: _pair(client, link, key, phone).status_code,
            lambda: _register(client, spare, Key(), challenge=value).status_code,
            lambda: client.post(confirm, headers=link.headers).status_code,
            lambda: client.delete(f"/remote-control/phones/{pairing_id}", headers=_web()).status_code,
        ]
    )
    assert max(answers) < 500
    with Session(database) as session, session.begin():
        for model in (RemoteComputerModel, RemotePhoneModel, RemoteAuditModel):
            assert session.scalar(select(func.count()).select_from(model)) == 0, model
