"""Tests for the two-way provider key sync between the Mac app and hosted (SKY-1363).

A fake hosted key store sits behind the fake hosted link server. No test
calls a real provider or a real hosted server.
"""

from __future__ import annotations

import json
import logging
import secrets
import socket
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...api.auth import AuthenticatedUser, get_authenticated_user
from ...api.routers.billing import create_billing_router
from ...billing.byok_upstreams import NO_KEY
from ...billing.byok_vault import ProviderKeyVault
from ...config import settings
from ...storage.models import BillingProviderKeyModel, UserConnectorModel
from .. import byok_sync, hosted_link
from .fake_hosted import FakeHosted
from .test_hosted_link import _USER, _link
from .test_hosted_link import hosted as hosted

_LOCAL_SECRET = "sk-local-test-0001"
_HOSTED_SECRET = "sk-hosted-test-0002"


@dataclass
class FakeKeyStore:
    """The hosted account's provider keys, served on the hosted key routes."""

    keys: dict[str, dict[str, Any]] = field(default_factory=dict)
    calls: list[tuple[str, str]] = field(default_factory=list)
    sent: list[str] = field(default_factory=list)
    refused_secrets: set[str] = field(default_factory=set)
    refused_patches: set[str] = field(default_factory=set)
    failing_patches: set[str] = field(default_factory=set)
    export_body: Any = None
    account: str = "acct-1"
    down: bool = False

    def add(self, secret: str, *, provider: str = "openai", label: str | None = None) -> str:
        """Store a key on hosted, as the web app does.

        Args:
            secret: The key's secret.
            provider: The provider slug.
            label: The key's label.

        Returns:
            The hosted key id.
        """
        key_id = secrets.token_hex(8)
        self.keys[key_id] = {
            "id": key_id,
            "provider": provider,
            "label": label,
            "api_base": None,
            "params": {},
            "secret": secret,
            "status": "verified",
            "disabled": False,
        }
        return key_id

    def handle(self, request: httpx.Request) -> httpx.Response | None:
        """Answer a hosted key route, or return ``None`` for another route.

        Args:
            request: The incoming request.

        Returns:
            The response, or ``None``.
        """
        path = request.url.path
        if path != "/desktop/v1/byok-keys" and not path.startswith("/billing/byok/keys"):
            return None
        self.calls.append((request.method, path))
        self.sent.append(request.content.decode("utf-8"))
        if self.down:
            return httpx.Response(500, json={"code": "internal"})
        if path == "/desktop/v1/byok-keys":
            if self.export_body is not None:
                return httpx.Response(200, json=self.export_body)
            return httpx.Response(200, json={"account": self.account, "keys": list(self.keys.values())})
        body = json.loads(request.content) if request.content else {}
        if request.method == "POST" and path == "/billing/byok/keys":
            if body["secret"] in self.refused_secrets:
                return httpx.Response(400, json={"code": "billing.byok_invalid_key"})
            key_id = self.add(body["secret"], provider=body["provider"], label=body.get("label"))
            self.keys[key_id].update(api_base=body.get("api_base"), disabled=bool(body.get("disabled")))
            return httpx.Response(201, json={"id": key_id})
        key_id = path.rsplit("/", 1)[-1]
        if request.method == "DELETE":
            self.keys.pop(key_id, None)
            return httpx.Response(200, json={"keys": []})
        if request.method == "PATCH":
            key = self.keys.get(key_id)
            if key is None:
                return httpx.Response(404, json={"code": "billing.byok_key_not_found"})
            if key_id in self.refused_patches:
                return httpx.Response(400, json={"code": "billing.byok_invalid_endpoint"})
            if key_id in self.failing_patches:
                return httpx.Response(502, json={"code": "billing.byok_probe_failed"})
            if "label" in body:
                key["label"] = body["label"] or None
            if body.get("disabled") is not None:
                key["disabled"] = body["disabled"]
            if body.get("secret"):
                key["secret"] = body["secret"]
                key["api_base"] = body.get("api_base")
            return httpx.Response(200, json={"id": key_id})
        return httpx.Response(405, json={"code": "method_not_allowed"})


@pytest.fixture
def engine() -> Engine:
    """Return an in-memory database with the link and key tables.

    Returns:
        The engine.
    """
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    UserConnectorModel.metadata.tables[UserConnectorModel.__tablename__].create(eng)
    BillingProviderKeyModel.metadata.tables[BillingProviderKeyModel.__tablename__].create(eng)
    return eng


@pytest.fixture
def store(hosted: FakeHosted, monkeypatch: pytest.MonkeyPatch) -> FakeKeyStore:
    """Serve a fake hosted key store next to the fake link server, with no provider probes.

    Args:
        hosted: The fake hosted link server.
        monkeypatch: Pytest fixture used to swap the transport and the probe.

    Returns:
        The fake key store.
    """
    keys = FakeKeyStore()
    inner = hosted.transport()

    def route(request: httpx.Request) -> httpx.Response:
        """Send key routes to the key store and the rest to the link server."""
        return keys.handle(request) or inner.handle_request(request)

    monkeypatch.setattr(hosted_link, "_TRANSPORT", httpx.MockTransport(route))
    monkeypatch.setattr(ProviderKeyVault, "_probe", lambda self, *args, **kwargs: "verified")
    monkeypatch.setattr(byok_sync, "_last_run", 0.0)
    return keys


def _vault(engine: Engine) -> ProviderKeyVault:
    """Return the local vault.

    Args:
        engine: Local database.

    Returns:
        The vault.
    """
    return ProviderKeyVault(engine=engine)


def _local(engine: Engine) -> list[tuple[str, str | None, bool]]:
    """Return the local active keys as ``(secret, label, disabled)``.

    Args:
        engine: Local database.

    Returns:
        The keys in key order.
    """
    return [(key.secret or "", key.label, key.disabled) for key in _vault(engine).export_keys(_USER)]


def _remote(store: FakeKeyStore) -> list[tuple[str, str | None, bool]]:
    """Return the hosted keys as ``(secret, label, disabled)``.

    Args:
        store: The fake key store.

    Returns:
        The keys, sorted by secret.
    """
    return sorted((key["secret"], key["label"], key["disabled"]) for key in store.keys.values())


def _sync(engine: Engine) -> bool:
    """Run one sync with no throttle.

    Args:
        engine: Local database.

    Returns:
        Whether a local key changed.
    """
    return byok_sync.sync_keys(engine, _USER)


def test_not_linked_is_a_no_op(engine: Engine, store: FakeKeyStore) -> None:
    """Without a link, the sync calls nothing and local keys stay as they are."""
    _vault(engine).add_key(_USER, "openai", _LOCAL_SECRET)

    assert _sync(engine) is False

    assert store.calls == []
    assert _local(engine) == [(_LOCAL_SECRET, None, False)]


def test_hosted_mode_is_a_no_op(
    engine: Engine,
    hosted: FakeHosted,
    store: FakeKeyStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The hosted server never runs the sync, even with link data in its database.

    Args:
        engine: Local database.
        hosted: The fake hosted link server.
        store: The fake key store.
        monkeypatch: Pytest fixture used to leave local mode.
    """
    _link(engine, hosted)
    monkeypatch.setattr(settings, "local_mode", False)

    assert _sync(engine) is False
    assert store.calls == []


def test_local_add_reaches_hosted_and_hosted_add_reaches_the_mac(
    engine: Engine, hosted: FakeHosted, store: FakeKeyStore
) -> None:
    """A new key on either side appears on the other side, keeping hosted's status."""
    _link(engine, hosted)
    _vault(engine).add_key(_USER, "openai", _LOCAL_SECRET, label="Mac")
    store.add(_HOSTED_SECRET, provider="anthropic", label="Web")

    assert _sync(engine) is True

    assert _remote(store) == [(_HOSTED_SECRET, "Web", False), (_LOCAL_SECRET, "Mac", False)]
    assert sorted(_local(engine)) == [(_HOSTED_SECRET, "Web", False), (_LOCAL_SECRET, "Mac", False)]
    pulled = next(key for key in _vault(engine).export_keys(_USER) if key.secret == _HOSTED_SECRET)
    assert (pulled.provider, pulled.status) == ("anthropic", "verified")


def test_sync_is_idempotent(engine: Engine, hosted: FakeHosted, store: FakeKeyStore) -> None:
    """A second sync with no change writes nothing on either side."""
    _link(engine, hosted)
    _vault(engine).add_key(_USER, "openai", _LOCAL_SECRET)
    store.add(_HOSTED_SECRET)
    _sync(engine)
    store.calls.clear()

    assert _sync(engine) is False

    assert store.calls == [("GET", "/desktop/v1/byok-keys")]
    assert len(_local(engine)) == 2
    assert len(store.keys) == 2


def test_first_link_pairs_a_key_that_both_sides_have(engine: Engine, hosted: FakeHosted, store: FakeKeyStore) -> None:
    """The same key on both sides before the link becomes one pair, not two copies."""
    _link(engine, hosted)
    _vault(engine).add_key(_USER, "openai", _LOCAL_SECRET)
    store.add(_LOCAL_SECRET)

    _sync(engine)

    assert len(store.keys) == 1
    assert _local(engine) == [(_LOCAL_SECRET, None, False)]
    assert ("POST", "/billing/byok/keys") not in store.calls


def test_changes_flow_both_ways(engine: Engine, hosted: FakeHosted, store: FakeKeyStore) -> None:
    """A label, state or secret change on one side reaches the other side."""
    _link(engine, hosted)
    view = _vault(engine).add_key(_USER, "openai", _LOCAL_SECRET)
    _sync(engine)
    [hosted_id] = store.keys

    _vault(engine).update_key(_USER, view.id, label="Renamed", disabled=True)
    _sync(engine)
    assert _remote(store) == [(_LOCAL_SECRET, "Renamed", True)]

    store.keys[hosted_id].update(secret=_HOSTED_SECRET, label=None, disabled=False)
    assert _sync(engine) is True
    assert _local(engine) == [(_HOSTED_SECRET, None, False)]


def test_both_sides_changed_keeps_the_mac_version(engine: Engine, hosted: FakeHosted, store: FakeKeyStore) -> None:
    """When both sides changed a key since the last sync, the Mac version wins."""
    _link(engine, hosted)
    view = _vault(engine).add_key(_USER, "openai", _LOCAL_SECRET)
    _sync(engine)
    [hosted_id] = store.keys

    store.keys[hosted_id]["label"] = "Web"
    _vault(engine).update_key(_USER, view.id, label="Mac")
    _sync(engine)

    assert _remote(store) == [(_LOCAL_SECRET, "Mac", False)]
    assert _local(engine) == [(_LOCAL_SECRET, "Mac", False)]


def test_deletes_flow_both_ways_without_coming_back(engine: Engine, hosted: FakeHosted, store: FakeKeyStore) -> None:
    """A delete on either side removes the key on the other side, for good."""
    _link(engine, hosted)
    mac = _vault(engine).add_key(_USER, "openai", _LOCAL_SECRET)
    web_id = store.add(_HOSTED_SECRET)
    _sync(engine)
    assert len(store.keys) == 2

    _vault(engine).remove_key(_USER, mac.id)
    store.keys.pop(web_id)
    _sync(engine)

    assert store.keys == {}
    assert _local(engine) == []
    _sync(engine)
    assert store.keys == {}
    assert _local(engine) == []


def test_hosted_outage_keeps_the_delete_for_the_next_sync(
    engine: Engine, hosted: FakeHosted, store: FakeKeyStore
) -> None:
    """A delete made while hosted is down reaches hosted on a later sync, and the key does not come back."""
    _link(engine, hosted)
    mac = _vault(engine).add_key(_USER, "openai", _LOCAL_SECRET)
    _sync(engine)
    _vault(engine).remove_key(_USER, mac.id)

    store.down = True
    assert _sync(engine) is False
    store.down = False
    _sync(engine)

    assert store.keys == {}
    assert _local(engine) == []


def test_refused_key_is_not_sent_again(engine: Engine, hosted: FakeHosted, store: FakeKeyStore) -> None:
    """A key that hosted refuses stays local and is not sent again until it changes."""
    _link(engine, hosted)
    store.refused_secrets.add(_LOCAL_SECRET)
    _vault(engine).add_key(_USER, "openai", _LOCAL_SECRET)

    _sync(engine)
    store.calls.clear()
    _sync(engine)

    assert ("POST", "/billing/byok/keys") not in store.calls
    assert store.keys == {}
    assert _local(engine) == [(_LOCAL_SECRET, None, False)]


def test_relink_to_the_same_account_keeps_pending_deletes(
    engine: Engine, hosted: FakeHosted, store: FakeKeyStore
) -> None:
    """A delete that waits for hosted, or that hosted made while unlinked, still wins after a relink."""
    _link(engine, hosted)
    mac = _vault(engine).add_key(_USER, "openai", _LOCAL_SECRET)
    web_id = store.add(_HOSTED_SECRET)
    _sync(engine)

    _vault(engine).remove_key(_USER, mac.id)
    store.down = True
    _sync(engine)
    store.down = False
    hosted_link.unlink(engine, _USER)
    store.keys.pop(web_id)
    _link(engine, hosted)
    _sync(engine)

    assert store.keys == {}
    assert _local(engine) == []


def test_link_to_another_account_deletes_nothing(engine: Engine, hosted: FakeHosted, store: FakeKeyStore) -> None:
    """A link to another account keeps the Mac's keys, copies them there, and sends no old delete."""
    _link(engine, hosted)
    _vault(engine).add_key(_USER, "openai", _LOCAL_SECRET)
    gone = _vault(engine).add_key(_USER, "anthropic", _HOSTED_SECRET)
    _sync(engine)
    _vault(engine).remove_key(_USER, gone.id)
    store.down = True
    _sync(engine)
    store.down = False
    hosted_link.unlink(engine, _USER)

    store.keys.clear()
    store.account = "acct-2"
    store.calls.clear()
    _link(engine, hosted)
    _sync(engine)

    assert _local(engine) == [(_LOCAL_SECRET, None, False)]
    assert _remote(store) == [(_LOCAL_SECRET, None, False)]
    assert not [call for call in store.calls if call[0] == "DELETE"]


def test_a_bad_export_deletes_no_local_key(engine: Engine, hosted: FakeHosted, store: FakeKeyStore) -> None:
    """An export with no account or no key list stops the sync instead of reading every key as deleted."""
    _link(engine, hosted)
    _vault(engine).add_key(_USER, "openai", _LOCAL_SECRET)
    _sync(engine)

    for body in ({}, {"account": "acct-1", "keys": None}, {"keys": []}):
        store.export_body = body
        assert _sync(engine) is False
        assert _local(engine) == [(_LOCAL_SECRET, None, False)]


def test_a_pull_keeps_a_local_change_made_during_the_sync(engine: Engine, store: FakeKeyStore) -> None:
    """The vault does not write a hosted version over a key that changed after the sync read it."""
    vault = _vault(engine)
    view = vault.add_key(_USER, "openai", _LOCAL_SECRET)
    [snapshot] = vault.export_keys(_USER)
    vault.update_key(_USER, view.id, label="Mine")
    theirs = replace(snapshot, secret=_HOSTED_SECRET, label="Web")

    stored = vault.store_synced_key(
        _USER, theirs, key_id=view.id, hosted_key_id="h", digest="d", hosted_account="a", expect=snapshot
    )

    assert stored is False
    assert _local(engine) == [(_LOCAL_SECRET, "Mine", False)]


def test_a_hosted_change_after_a_refused_change_reaches_the_mac(
    engine: Engine, hosted: FakeHosted, store: FakeKeyStore
) -> None:
    """A refused local change is not sent again, and a later hosted change still reaches the Mac."""
    _link(engine, hosted)
    view = _vault(engine).add_key(_USER, "openai", _LOCAL_SECRET)
    _sync(engine)
    [hosted_id] = store.keys
    store.refused_patches.add(hosted_id)

    _vault(engine).update_key(_USER, view.id, label="Refused")
    _sync(engine)
    store.calls.clear()
    _sync(engine)
    assert [call for call in store.calls if call[0] == "PATCH"] == []

    store.keys[hosted_id]["label"] = "Web"
    assert _sync(engine) is True
    assert _local(engine) == [(_LOCAL_SECRET, "Web", False)]


def test_one_failing_key_does_not_block_the_others(engine: Engine, hosted: FakeHosted, store: FakeKeyStore) -> None:
    """A hosted 5xx on one key skips that key, and the other keys still sync."""
    _link(engine, hosted)
    first = _vault(engine).add_key(_USER, "openai", _LOCAL_SECRET)
    second = _vault(engine).add_key(_USER, "anthropic", _HOSTED_SECRET)
    _sync(engine)
    first_hosted = next(key_id for key_id, key in store.keys.items() if key["secret"] == _LOCAL_SECRET)
    store.failing_patches.add(first_hosted)

    _vault(engine).update_key(_USER, first.id, label="One")
    _vault(engine).update_key(_USER, second.id, label="Two")
    _sync(engine)

    assert _remote(store) == [(_HOSTED_SECRET, "Two", False), (_LOCAL_SECRET, None, False)]


def test_throttle_skips_a_read_sync(engine: Engine, hosted: FakeHosted, store: FakeKeyStore) -> None:
    """A read trigger inside the interval does not call hosted again."""
    _link(engine, hosted)
    byok_sync.sync_keys(engine, _USER, min_interval=30)
    store.calls.clear()

    byok_sync.sync_keys(engine, _USER, min_interval=30)

    assert store.calls == []


def test_no_secret_in_logs(
    engine: Engine, hosted: FakeHosted, store: FakeKeyStore, caplog: pytest.LogCaptureFixture
) -> None:
    """Sync logs, refusals and outages never carry a secret.

    Args:
        engine: Local database.
        store: The fake key store.
        caplog: Pytest log capture.
    """
    caplog.set_level(logging.DEBUG)
    _link(engine, hosted)
    store.refused_secrets.add(_LOCAL_SECRET)
    _vault(engine).add_key(_USER, "openai", _LOCAL_SECRET)
    store.add(_HOSTED_SECRET)
    _sync(engine)
    store.down = True
    _sync(engine)

    assert caplog.records
    assert _LOCAL_SECRET not in caplog.text
    assert _HOSTED_SECRET not in caplog.text


def test_key_routes_trigger_the_sync(
    engine: Engine, hosted: FakeHosted, store: FakeKeyStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A key write pushes after the answer, and a key read pulls the account's keys.

    Args:
        engine: Local database.
        hosted: The fake hosted link server.
        store: The fake key store.
        monkeypatch: Pytest fixture used to end the read throttle.
    """
    _link(engine, hosted)
    app = FastAPI()
    app.include_router(create_billing_router(job_store=SimpleNamespace(engine=engine)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username=_USER, role="user", groups=())
    client = TestClient(app)

    added = client.post("/billing/byok/keys", json={"provider": "openai", "secret": _LOCAL_SECRET, "label": "Mac"})
    assert added.status_code == 201, added.text
    assert _remote(store) == [(_LOCAL_SECRET, "Mac", False)]

    store.add(_HOSTED_SECRET, provider="anthropic")
    # The push just ran, so a read inside the interval would skip the pull.
    monkeypatch.setattr(byok_sync, "_last_run", 0.0)
    listed = client.get("/billing/byok/keys")
    assert listed.status_code == 200, listed.text
    assert {key["provider"] for key in listed.json()["keys"]} == {"openai", "anthropic"}
    assert _HOSTED_SECRET not in listed.text

    removed = client.delete(f"/billing/byok/keys/{added.json()['id']}")
    assert removed.status_code == 200, removed.text
    assert _remote(store) == [(_HOSTED_SECRET, None, False)]


def test_a_synced_rename_keeps_saved_preflights_fresh(engine: Engine, store: FakeKeyStore) -> None:
    """A pulled label change keeps ``updated_at``; a pulled secret change moves it."""
    vault = _vault(engine)
    view = vault.add_key(_USER, "openai", _LOCAL_SECRET)
    [snapshot] = vault.export_keys(_USER)

    def updated_at() -> object:
        """Return the stored key's ``updated_at``."""
        with Session(engine) as session:
            row = session.get(BillingProviderKeyModel, view.id)
            assert row is not None
            return row.updated_at

    before = updated_at()
    for change, moved in (({"label": "Web"}, False), ({"secret": _HOSTED_SECRET}, True)):
        stored = vault.store_synced_key(
            _USER, replace(snapshot, **change), key_id=view.id, hosted_key_id="h", digest="d", hosted_account="a"
        )
        assert stored is True
        assert (updated_at() != before) is moved


_PUBLIC_BASE = "https://models.example.com/v1"
_LOCAL_ENTRIES = [
    ("http://models.example.com/v1", _LOCAL_SECRET),
    ("https://127.0.0.1:11434/v1", _LOCAL_SECRET),
    ("https://127.1/v1", _LOCAL_SECRET),
    ("https://192.168.1.20/v1", _LOCAL_SECRET),
    ("https://169.254.7.7/v1", _LOCAL_SECRET),
    ("https://[::1]/v1", _LOCAL_SECRET),
    ("https://[fe80::1]/v1", _LOCAL_SECRET),
    ("https://[::ffff:10.0.0.5]/v1", _LOCAL_SECRET),
    ("https://[64:ff9b::a00:5]/v1", _LOCAL_SECRET),
    ("https://[2002:a00:5::1]/v1", _LOCAL_SECRET),
    ("https://100.64.0.1/v1", _LOCAL_SECRET),
    ("https://224.0.0.251/v1", _LOCAL_SECRET),
    ("https://localhost/v1", _LOCAL_SECRET),
    ("https://gpu-box/v1", _LOCAL_SECRET),
    ("https://GPU.local./v1", _LOCAL_SECRET),
    ("https://gpu.home.arpa/v1", _LOCAL_SECRET),
    (_PUBLIC_BASE, NO_KEY),
]


@pytest.fixture
def dns(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Answer name lookups from a table; a name that is not in it does not resolve.

    Args:
        monkeypatch: Pytest fixture used to swap the resolver.

    Returns:
        The table of host name to address.
    """
    table = {"models.example.com": "8.8.8.8"}

    def resolve(host: str, port: Any, *_args: Any, **_kwargs: Any) -> list[Any]:
        """Answer one lookup, or fail as the resolver does."""
        if host not in table:
            raise socket.gaierror("no such name")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (table[host], port or 443))]

    monkeypatch.setattr("core.billing.mcp_broker.socket.getaddrinfo", resolve)
    return table


def _save(engine: Engine, secret: str, api_base: str, *, key_id: str | None = None, label: str = "Box") -> str:
    """Store a custom entry as the settings screen leaves it, with no endpoint check.

    Args:
        engine: Local database.
        secret: The entry's secret.
        api_base: The entry's endpoint.
        key_id: The entry to change, or ``None`` for a new one.
        label: The entry's label.

    Returns:
        The entry's id.
    """
    vault = _vault(engine)
    with Session(engine) as session:
        row = session.get(BillingProviderKeyModel, key_id) if key_id else None
        if row is None:
            row = BillingProviderKeyModel(username=_USER, provider="custom", sort_order=0, status="verified")
            session.add(row)
        row.secret_ciphertext = vault._cipher().encrypt(secret.encode("utf-8"))
        row.last4 = secret[-4:]
        row.api_base = api_base
        row.label = label
        session.commit()
        return row.id


def _entries(engine: Engine) -> list[tuple[str | None, str | None]]:
    """Return the local active keys as ``(endpoint, secret)``.

    Args:
        engine: Local database.

    Returns:
        The keys in key order.
    """
    return [(key.api_base, key.secret) for key in _vault(engine).export_keys(_USER)]


@pytest.mark.parametrize(("api_base", "secret"), _LOCAL_ENTRIES)
def test_a_local_only_entry_never_leaves_the_mac(
    engine: Engine, hosted: FakeHosted, store: FakeKeyStore, dns: dict[str, str], api_base: str, secret: str
) -> None:
    """The sync sends no write for an entry that only the Mac can use, and keeps the entry."""
    _link(engine, hosted)
    _save(engine, secret, api_base)

    _sync(engine)
    _sync(engine)

    assert set(store.calls) == {("GET", "/desktop/v1/byok-keys")}
    assert "".join(store.sent) == ""
    assert _entries(engine) == [(api_base, secret)]


def test_a_public_endpoint_with_a_real_key_still_syncs(
    engine: Engine, hosted: FakeHosted, store: FakeKeyStore, dns: dict[str, str]
) -> None:
    """A public HTTPS entry reaches hosted once, and its later change reaches hosted too."""
    _link(engine, hosted)
    key_id = _save(engine, _LOCAL_SECRET, _PUBLIC_BASE)
    _sync(engine)
    [remote] = store.keys.values()
    assert (remote["api_base"], remote["secret"]) == (_PUBLIC_BASE, _LOCAL_SECRET)

    _save(engine, "sk-local-test-0003", _PUBLIC_BASE, key_id=key_id)
    _sync(engine)
    [remote] = store.keys.values()
    assert (remote["api_base"], remote["secret"]) == (_PUBLIC_BASE, "sk-local-test-0003")


def test_a_public_name_with_a_private_address_stays_on_the_mac(
    engine: Engine, hosted: FakeHosted, store: FakeKeyStore, dns: dict[str, str]
) -> None:
    """A name that resolves to a private address, or not at all, sends nothing until it is public."""
    _link(engine, hosted)
    base = "https://gpu.example.com/v1"
    _save(engine, _LOCAL_SECRET, base)

    _sync(engine)
    dns["gpu.example.com"] = "192.168.1.20"
    _sync(engine)
    assert "".join(store.sent) == ""

    dns["gpu.example.com"] = "8.8.4.4"
    _sync(engine)
    assert [key["api_base"] for key in store.keys.values()] == [base]


@pytest.mark.parametrize(("api_base", "secret"), [*_LOCAL_ENTRIES, ("https://gpu.example.com/v1", _LOCAL_SECRET)])
def test_an_entry_that_becomes_local_deletes_the_old_hosted_copy(
    engine: Engine, hosted: FakeHosted, store: FakeKeyStore, dns: dict[str, str], api_base: str, secret: str
) -> None:
    """Hosted keeps no stale key, gets nothing about the new entry, and the entry stays."""
    dns["gpu.example.com"] = "10.0.0.5"
    _link(engine, hosted)
    key_id = _save(engine, _HOSTED_SECRET, _PUBLIC_BASE)
    _sync(engine)
    [hosted_id] = store.keys
    store.sent.clear()
    store.calls.clear()

    _save(engine, secret, api_base, key_id=key_id)
    _sync(engine)
    _sync(engine)

    assert store.keys == {}
    writes = [call for call in store.calls if call[0] != "GET"]
    assert writes == [("DELETE", f"/billing/byok/keys/{hosted_id}")]
    assert "".join(store.sent) == ""
    assert _entries(engine) == [(api_base, secret)]


def test_an_outage_keeps_the_delete_of_the_old_copy_for_the_next_sync(
    engine: Engine, hosted: FakeHosted, store: FakeKeyStore, dns: dict[str, str]
) -> None:
    """An entry that became local while hosted was down still removes its old copy later."""
    _link(engine, hosted)
    key_id = _save(engine, _LOCAL_SECRET, _PUBLIC_BASE)
    _sync(engine)

    _save(engine, _LOCAL_SECRET, "http://192.168.1.20/v1", key_id=key_id)
    store.down = True
    _sync(engine)
    assert len(store.keys) == 1
    store.down = False
    _sync(engine)

    assert store.keys == {}
    assert _entries(engine) == [("http://192.168.1.20/v1", _LOCAL_SECRET)]


def test_an_entry_that_becomes_public_again_syncs(
    engine: Engine, hosted: FakeHosted, store: FakeKeyStore, dns: dict[str, str]
) -> None:
    """The end of a pair does not block the entry when the user makes it public later."""
    _link(engine, hosted)
    key_id = _save(engine, _LOCAL_SECRET, "http://192.168.1.20/v1")
    _sync(engine)
    _save(engine, _LOCAL_SECRET, _PUBLIC_BASE, key_id=key_id)
    _sync(engine)

    assert [key["api_base"] for key in store.keys.values()] == [_PUBLIC_BASE]
    assert _entries(engine) == [(_PUBLIC_BASE, _LOCAL_SECRET)]


@pytest.mark.parametrize("change", ["delete", "edit"])
def test_hosted_cannot_delete_or_overwrite_a_local_only_entry(
    engine: Engine, hosted: FakeHosted, store: FakeKeyStore, dns: dict[str, str], change: str
) -> None:
    """A paired entry whose name is private now survives a hosted delete or edit.

    The hosted edit is a public key of its own, so it arrives as a second entry.
    """
    base = "https://gpu.example.com/v1"
    dns["gpu.example.com"] = "8.8.4.4"
    _link(engine, hosted)
    _save(engine, _LOCAL_SECRET, base)
    _sync(engine)
    [hosted_id] = store.keys

    dns["gpu.example.com"] = "192.168.1.20"
    if change == "delete":
        store.keys.clear()
        expected = [(base, _LOCAL_SECRET)]
    else:
        store.keys[hosted_id].update(secret=_HOSTED_SECRET, api_base=_PUBLIC_BASE)
        expected = [(base, _LOCAL_SECRET), (_PUBLIC_BASE, _HOSTED_SECRET)]
    _sync(engine)
    _sync(engine)

    assert _entries(engine) == expected
    assert list(store.keys) == ([] if change == "delete" else [hosted_id])


@pytest.mark.parametrize("side", ["local", "hosted"])
def test_a_label_edit_of_a_private_entry_stays_on_its_side(
    engine: Engine, hosted: FakeHosted, store: FakeKeyStore, dns: dict[str, str], side: str
) -> None:
    """The entry and its old hosted copy stay as they are, with no write and no second local copy."""
    base = "https://gpu.example.com/v1"
    dns["gpu.example.com"] = "8.8.4.4"
    _link(engine, hosted)
    key_id = _save(engine, _LOCAL_SECRET, base)
    _sync(engine)

    dns["gpu.example.com"] = "192.168.1.20"
    if side == "local":
        _save(engine, _LOCAL_SECRET, base, key_id=key_id, label="Renamed")
    else:
        [remote] = store.keys.values()
        remote["label"] = "Renamed"
    store.sent.clear()
    store.calls.clear()
    for _ in range(3):
        _sync(engine)

    labels = ("Renamed", "Box") if side == "local" else ("Box", "Renamed")
    assert _local(engine) == [(_LOCAL_SECRET, labels[0], False)]
    assert _remote(store) == [(_LOCAL_SECRET, labels[1], False)]
    assert {call[0] for call in store.calls} == {"GET"}
    assert "".join(store.sent) == ""


def test_a_hosted_copy_of_an_entry_whose_name_does_not_resolve_changes_nothing(
    engine: Engine, hosted: FakeHosted, store: FakeKeyStore, dns: dict[str, str]
) -> None:
    """The sync cannot tell if the entry is local, so it makes no pair and no copy until the name resolves."""
    base = "https://gpu.example.com/v1"
    _link(engine, hosted)
    _save(engine, _LOCAL_SECRET, base)
    key_id = store.add(_LOCAL_SECRET, provider="custom", label="Web")
    store.keys[key_id]["api_base"] = base

    _sync(engine)
    _sync(engine)
    assert _local(engine) == [(_LOCAL_SECRET, "Box", False)]
    assert _remote(store) == [(_LOCAL_SECRET, "Web", False)]

    dns["gpu.example.com"] = "8.8.4.4"
    _sync(engine)
    assert _local(engine) == _remote(store) == [(_LOCAL_SECRET, "Box", False)]


@pytest.mark.parametrize("edit", ["none", "rename", "disable"])
@pytest.mark.parametrize("start", ["paired", "twin", "unresolved twin"])
def test_a_deleted_local_only_entry_never_comes_back(
    engine: Engine, hosted: FakeHosted, store: FakeKeyStore, dns: dict[str, str], start: str, edit: str
) -> None:
    """The delete also removes the hosted copy, whatever the user changed before it."""
    base = "https://gpu.example.com/v1"
    _link(engine, hosted)
    key_id = _save(engine, _LOCAL_SECRET, base)
    if start == "paired":
        dns["gpu.example.com"] = "8.8.4.4"
        _sync(engine)
    else:
        store.keys[store.add(_LOCAL_SECRET, provider="custom", label="Web")]["api_base"] = base
    if start != "unresolved twin":
        dns["gpu.example.com"] = "192.168.1.20"
    before = _remote(store)
    store.sent.clear()
    store.calls.clear()

    if edit == "rename":
        _vault(engine).update_key(_USER, key_id, label="Renamed")
    elif edit == "disable":
        _vault(engine).update_key(_USER, key_id, disabled=True)
    for _ in range(3):
        _sync(engine)
    assert _local(engine) == [(_LOCAL_SECRET, "Renamed" if edit == "rename" else "Box", edit == "disable")]
    assert _remote(store) == before
    assert {call[0] for call in store.calls} == {"GET"}

    _vault(engine).remove_key(_USER, key_id)
    for _ in range(3):
        _sync(engine)
        assert _local(engine) == []
        assert _remote(store) == []
    assert "".join(store.sent) == ""


@pytest.mark.parametrize("edit", ["none", "rename", "disable"])
def test_a_replaced_secret_of_a_local_only_entry_never_comes_back(
    engine: Engine, hosted: FakeHosted, store: FakeKeyStore, dns: dict[str, str], edit: str
) -> None:
    """The old secret leaves hosted, the new one stays on the Mac, and there is no second entry."""
    base = "https://gpu.example.com/v1"
    dns["gpu.example.com"] = "8.8.4.4"
    _link(engine, hosted)
    key_id = _save(engine, _LOCAL_SECRET, base)
    _sync(engine)
    dns["gpu.example.com"] = "192.168.1.20"
    store.sent.clear()
    if edit == "rename":
        _vault(engine).update_key(_USER, key_id, label="Renamed")
    elif edit == "disable":
        _vault(engine).update_key(_USER, key_id, disabled=True)
    for _ in range(3):
        _sync(engine)

    label = "Renamed" if edit == "rename" else "Box"
    _save(engine, _HOSTED_SECRET, base, key_id=key_id, label=label)
    for _ in range(3):
        _sync(engine)
        assert _local(engine) == [(_HOSTED_SECRET, label, edit == "disable")]
        assert _remote(store) == []
    assert "".join(store.sent) == ""

    _vault(engine).remove_key(_USER, key_id)
    for _ in range(3):
        _sync(engine)
        assert _local(engine) == _remote(store) == []


@pytest.mark.parametrize("start", ["paired", "twin"])
def test_a_local_edit_reaches_hosted_when_the_name_is_public_again(
    engine: Engine, hosted: FakeHosted, store: FakeKeyStore, dns: dict[str, str], start: str
) -> None:
    """The Mac version wins after the entry stops being local, so a disabled key stays off."""
    base = "https://gpu.example.com/v1"
    dns["gpu.example.com"] = "8.8.4.4"
    _link(engine, hosted)
    key_id = _save(engine, _LOCAL_SECRET, base)
    if start == "paired":
        _sync(engine)
    else:
        store.keys[store.add(_LOCAL_SECRET, provider="custom", label="Web")]["api_base"] = base
    dns["gpu.example.com"] = "192.168.1.20"
    _vault(engine).update_key(_USER, key_id, disabled=True)
    for _ in range(3):
        _sync(engine)

    dns["gpu.example.com"] = "8.8.4.4"
    for _ in range(3):
        _sync(engine)
        assert _local(engine) == _remote(store) == [(_LOCAL_SECRET, "Box", True)]


def test_a_keyless_hosted_entry_is_not_copied_to_the_mac(
    engine: Engine, hosted: FakeHosted, store: FakeKeyStore, dns: dict[str, str]
) -> None:
    """The stand-in for no key does not sync from hosted, and hosted keeps its entry."""
    _link(engine, hosted)
    key_id = store.add(NO_KEY, provider="custom")
    store.keys[key_id]["api_base"] = _PUBLIC_BASE
    _save(engine, NO_KEY, _PUBLIC_BASE)

    _sync(engine)

    assert _entries(engine) == [(_PUBLIC_BASE, NO_KEY)]
    assert list(store.keys) == [key_id]
    assert all(call[0] == "GET" for call in store.calls)


def test_a_local_only_entry_is_not_named_in_logs(
    engine: Engine, hosted: FakeHosted, store: FakeKeyStore, dns: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    """The skip of an entry logs neither its key nor its address."""
    caplog.set_level(logging.DEBUG)
    _link(engine, hosted)
    _save(engine, _LOCAL_SECRET, "https://gpu.example.com/v1")
    _save(engine, _LOCAL_SECRET, "http://192.168.1.20/v1")

    _sync(engine)

    assert "Skipped a provider key" in caplog.text
    for text in (_LOCAL_SECRET, "gpu.example.com", "192.168.1.20"):
        assert text not in caplog.text
