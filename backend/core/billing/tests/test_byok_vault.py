"""Tests for ``ProviderKeyVault``: encrypt-at-rest, the verify probe, and routes.

Covers that secrets are stored only as ciphertext (never plaintext), that the
verify probe classifies a provider response into verified / invalid /
unverified, that decryption round-trips for the run path, and that the
mutations refuse to run without a configured vault key. Each test stands up an
in-memory SQLite engine with the billing tables and patches ``httpx.get`` so no
network call is made.
"""

from __future__ import annotations

import importlib.util
import socket
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session

from core.api.errors import DomainError
from core.billing import byok_vault
from core.billing.byok_bridge import resolve_byok_model_config
from core.billing.byok_upstreams import UPSTREAMS, resolve_upstream
from core.billing.byok_vault import (
    _PROVIDER_PROBES,
    STATUS_INVALID,
    STATUS_UNVERIFIED,
    STATUS_VERIFIED,
    ProviderKeyVault,
)
from core.billing.mcp_broker import _pinned_address
from core.config import app_env, settings
from core.models.common import ModelConfig
from core.storage.models import Base, BillingProviderKeyModel, ModelPrivacyPreferenceModel


@pytest.fixture
def engine() -> Iterator[object]:
    """Yield an in-memory SQLite engine with the billing tables created."""
    eng = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(eng)
    yield eng
    Base.metadata.drop_all(eng)


@pytest.fixture
def vault_key(monkeypatch: pytest.MonkeyPatch) -> str:
    """Set a real Fernet vault key so encryption/decryption works, and return it."""
    key = Fernet.generate_key().decode("utf-8")
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(key))
    monkeypatch.setattr("core.billing.byok_vault._pinned_address", lambda *args, **kwargs: "8.8.8.8")
    monkeypatch.setattr(httpx.Client, "get", lambda self, *args, **kwargs: _probe_response(200))
    return key


def _probe_response(status_code: int) -> object:
    """Build a stand-in httpx response with the given status code.

    Args:
        status_code: The HTTP status the fake probe response reports.

    Returns:
        An object exposing the ``status_code`` / ``is_success`` httpx reads.
    """
    return SimpleNamespace(status_code=status_code, is_success=200 <= status_code < 300)


def _set_legacy_status(engine: object, username: str, status: str, key_id: str | None = None) -> None:
    """Give stored keys a status the save path no longer writes.

    Rows saved before the verified-only rule can still be unverified or invalid.

    Args:
        engine: Vault database.
        username: Account whose keys change.
        status: The stored status to set.
        key_id: The one key to change; every key of the account when ``None``.
    """
    with Session(engine) as session:
        rows = session.query(BillingProviderKeyModel).filter_by(username=username)
        for row in rows:
            if key_id is None or row.id == key_id:
                row.status = status
        session.commit()


def _key_count(engine: object) -> int:
    """Return how many key rows the vault stores.

    Args:
        engine: Vault database.

    Returns:
        The number of stored key rows.
    """
    with Session(engine) as session:
        return session.query(BillingProviderKeyModel).count()


def test_save_key_stores_ciphertext_not_plaintext(engine: object, vault_key: str) -> None:
    """The stored row holds Fernet ciphertext — the plaintext never appears in the DB."""
    vault = ProviderKeyVault(engine=engine)
    secret = "sk-supersecret-abcd"
    with patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(200)):
        view = vault.save_key("u@x.com", "openrouter", secret)
    assert view.last4 == "abcd"
    assert view.status == STATUS_VERIFIED
    with Session(engine) as session:
        row = session.query(BillingProviderKeyModel).filter_by(username="u@x.com", provider="openrouter").one()
        assert row is not None
        assert secret.encode("utf-8") not in row.secret_ciphertext
        # The ciphertext round-trips back to the original secret under the key.
        assert Fernet(vault_key.encode("utf-8")).decrypt(row.secret_ciphertext).decode() == secret


def test_save_key_verified_on_2xx(engine: object, vault_key: str) -> None:
    """A 2xx probe response marks the key verified on entry."""
    vault = ProviderKeyVault(engine=engine)
    with patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(200)):
        view = vault.save_key("u@x.com", "openrouter", "sk-ant-1234")
    assert view.status == STATUS_VERIFIED


def test_save_anthropic_canonical_base_uses_native_auth(engine: object, vault_key: str) -> None:
    """Use Anthropic authentication for its canonical saved base."""
    with patch("core.billing.byok_vault.httpx.Client.get", return_value=_probe_response(200)) as get:
        view = ProviderKeyVault(engine=engine).save_key(
            "u@x.com", "anthropic", "anthropic-secret", api_base="https://api.anthropic.com/v1/"
        )
    assert view.status == STATUS_VERIFIED
    assert get.call_args.kwargs["headers"] == {"x-api-key": "anthropic-secret", "anthropic-version": "2023-06-01"}


@pytest.mark.parametrize(
    "api_base", [None, "https://openrouter.ai", "https://openrouter.ai/api/v1", "https://OPENROUTER.AI:443/api/v1/"]
)
def test_save_openrouter_key_uses_credential_specific_probe(
    engine: object, vault_key: str, api_base: str | None
) -> None:
    """Verify an OpenRouter secret through its authenticated key endpoint.

    Args:
        engine: Local vault database.
        vault_key: Configured encryption key fixture.
        api_base: Default or canonical saved provider endpoint.
    """
    vault = ProviderKeyVault(engine=engine)
    with patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(200)) as get:
        view = vault.save_key("u@x.com", "openrouter", "sk-or-1234", api_base=api_base)
    assert view.status == STATUS_VERIFIED
    assert [call.args[0] for call in get.call_args_list] == ["https://openrouter.ai/api/v1/key"]


def test_save_key_rejected_on_auth_rejection(engine: object, vault_key: str) -> None:
    """A 401 probe response refuses the key with a 400 and stores nothing."""
    vault = ProviderKeyVault(engine=engine)
    with (
        patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(401)),
        pytest.raises(DomainError) as exc,
    ):
        vault.save_key("u@x.com", "openrouter", "sk-bad-9999")
    assert exc.value.code == "billing.byok_key_rejected"
    assert exc.value.status_code == 400
    assert _key_count(engine) == 0


def test_save_key_unverifiable_on_network_error(engine: object, vault_key: str) -> None:
    """A network error gives no verdict, so the key is refused with a 502 and nothing is stored."""
    vault = ProviderKeyVault(engine=engine)
    with (
        patch("core.billing.byok_vault.httpx.get", side_effect=httpx.ConnectError("down")),
        pytest.raises(DomainError) as exc,
    ):
        vault.save_key("u@x.com", "openrouter", "sk-maybe-0000")
    assert exc.value.code == "billing.byok_key_unverifiable"
    assert exc.value.status_code == 502
    assert _key_count(engine) == 0


def test_save_key_unverifiable_on_unexpected_status(engine: object, vault_key: str) -> None:
    """A 500 from the provider is inconclusive, so the key is refused and nothing is stored."""
    vault = ProviderKeyVault(engine=engine)
    with (
        patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(500)),
        pytest.raises(DomainError) as exc,
    ):
        vault.save_key("u@x.com", "openrouter", "sk-shrug-1111")
    assert exc.value.code == "billing.byok_key_unverifiable"
    assert _key_count(engine) == 0


@pytest.mark.parametrize(
    ("code", "error"), [(401, "billing.byok_key_rejected"), (500, "billing.byok_key_unverifiable")]
)
def test_add_key_stores_nothing_without_a_verified_probe(engine: object, vault_key: str, code: int, error: str) -> None:
    """A second key that the probe does not verify is refused and leaves the first key alone.

    Args:
        engine: Vault database.
        vault_key: Configured encryption key fixture.
        code: The HTTP status the probe returns.
        error: The expected error code.
    """
    vault = ProviderKeyVault(engine=engine)
    with patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(200)):
        vault.add_key("u@x.com", "openrouter", "sk-first-1111")
    with (
        patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(code)),
        pytest.raises(DomainError) as exc,
    ):
        vault.add_key("u@x.com", "openrouter", "sk-second-2222")
    assert exc.value.code == error
    assert [view.last4 for view in vault.list_keys("u@x.com").keys] == ["1111"]


def test_save_key_rotates_in_place(engine: object, vault_key: str) -> None:
    """Saving a second key for the same provider replaces the first (rotation)."""
    vault = ProviderKeyVault(engine=engine)
    with patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(200)):
        vault.save_key("u@x.com", "openrouter", "sk-first-1111")
        vault.save_key("u@x.com", "openrouter", "sk-second-2222")
    snapshot = vault.list_keys("u@x.com")
    assert len(snapshot.keys) == 1
    assert snapshot.keys[0].last4 == "2222"


def test_save_key_requires_vault_key(engine: object, monkeypatch: pytest.MonkeyPatch) -> None:
    """Saving a key without a configured vault key raises 503, never a 500."""
    monkeypatch.setattr(settings, "byok_vault_key", None)
    vault = ProviderKeyVault(engine=engine)
    with pytest.raises(DomainError) as exc:
        vault.save_key("u@x.com", "openrouter", "sk-1234")
    assert exc.value.status_code == 503


def test_save_key_rejects_unknown_provider(engine: object, vault_key: str) -> None:
    """An unknown provider slug is rejected with a 400."""
    vault = ProviderKeyVault(engine=engine)
    with pytest.raises(DomainError) as exc:
        vault.save_key("u@x.com", "nope", "sk-1234")
    assert exc.value.status_code == 400


def test_save_key_rejects_empty_secret(engine: object, vault_key: str) -> None:
    """A blank secret is rejected with a 400 before any probe runs."""
    vault = ProviderKeyVault(engine=engine)
    with pytest.raises(DomainError) as exc:
        vault.save_key("u@x.com", "openrouter", "   ")
    assert exc.value.status_code == 400


def test_list_keys_is_secret_free_and_works_without_vault_key(
    engine: object, vault_key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Listing keys returns masked views and serves even when the vault key is gone."""
    vault = ProviderKeyVault(engine=engine)
    with patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(200)):
        vault.save_key("u@x.com", "openrouter", "sk-keep-7777")
    monkeypatch.setattr(settings, "byok_vault_key", None)
    snapshot = vault.list_keys("u@x.com")
    assert len(snapshot.keys) == 1
    view = snapshot.keys[0]
    assert view.provider == "openrouter"
    assert view.last4 == "7777"
    assert not hasattr(view, "secret")


def test_verify_key_reprobe_updates_status(engine: object, vault_key: str) -> None:
    """Re-verifying a legacy key saved while the provider was down flips it to verified."""
    vault = ProviderKeyVault(engine=engine)
    with patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(200)):
        vault.save_key("u@x.com", "openrouter", "sk-later-8888")
    _set_legacy_status(engine, "u@x.com", STATUS_UNVERIFIED)
    with patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(200)):
        reverified = vault.verify_key("u@x.com", "openrouter")
    assert reverified.status == STATUS_VERIFIED


def test_verify_key_keeps_verified_on_inconclusive_reprobe(engine: object, vault_key: str) -> None:
    """A re-test that can't reach the provider leaves a verified key verified."""
    vault = ProviderKeyVault(engine=engine)
    with patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(200)):
        view = vault.save_key("u@x.com", "openrouter", "sk-live-9999")
    assert view.status == STATUS_VERIFIED
    with patch("core.billing.byok_vault.httpx.get", side_effect=httpx.ConnectError("down")):
        rechecked = vault.verify_key("u@x.com", "openrouter")
    assert rechecked.status == STATUS_VERIFIED


def test_verify_key_demotes_verified_on_rejection(engine: object, vault_key: str) -> None:
    """A definitive rejection still unseats a previously verified key."""
    vault = ProviderKeyVault(engine=engine)
    with patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(200)):
        vault.save_key("u@x.com", "openrouter", "sk-live-1111")
    with patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(401)):
        rechecked = vault.verify_key("u@x.com", "openrouter")
    assert rechecked.status == STATUS_INVALID


def test_verify_key_missing_raises_404(engine: object, vault_key: str) -> None:
    """Verifying a provider with no stored key raises 404."""
    vault = ProviderKeyVault(engine=engine)
    with pytest.raises(DomainError) as exc:
        vault.verify_key("u@x.com", "openrouter")
    assert exc.value.status_code == 404


def test_remove_key_is_idempotent(engine: object, vault_key: str) -> None:
    """Removing a key forgets it; removing again is a harmless no-op."""
    vault = ProviderKeyVault(engine=engine)
    with patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(200)):
        vault.save_key("u@x.com", "openrouter", "sk-gone-3333")
    vault.remove_key("u@x.com", "openrouter")
    vault.remove_key("u@x.com", "openrouter")
    assert vault.list_keys("u@x.com").keys == []


def test_save_key_custom_api_base_probes_that_endpoint(engine: object, vault_key: str) -> None:
    """A connection with a custom api_base verifies against that endpoint, not a default."""
    vault = ProviderKeyVault(engine=engine)
    captured: dict[str, str] = {}

    def fake_get(url: str, headers: dict[str, str]) -> object:
        """Record the probe URL + auth header, then report a 2xx.

        Args:
            url: The endpoint the probe hit.
            headers: The request headers (carrying the auth shape).

        Returns:
            A stand-in 200 response.
        """
        captured["url"] = url
        captured["auth"] = headers.get("Authorization", "")
        return _probe_response(200)

    with patch("core.billing.byok_vault.httpx.Client.get", side_effect=fake_get):
        view = vault.save_key("u@x.com", "custom", "sk-custom-1234", api_base="https://host.example/v1")
    assert view.status == STATUS_VERIFIED
    assert view.api_base == "https://host.example/v1"
    assert captured["url"] == "https://host.example/v1/models"
    assert captured["auth"] == "Bearer sk-custom-1234"


def test_save_key_custom_root_falls_back_across_models_paths(
    engine: object,
    vault_key: str,
) -> None:
    """A root custom URL falls back from ``/v1/models`` to ``/models``."""
    vault = ProviderKeyVault(engine=engine)

    with patch(
        "core.billing.byok_vault.httpx.Client.get",
        side_effect=[_probe_response(404), _probe_response(200)],
    ) as get:
        view = vault.save_key(
            "u@x.com",
            "custom",
            "sk-custom-1234",
            api_base="https://host.example",
        )

    assert view.status == STATUS_VERIFIED
    assert [call.args[0] for call in get.call_args_list] == [
        "https://host.example/v1/models",
        "https://host.example/models",
    ]


def test_save_key_unknown_provider_without_api_base_rejected(engine: object, vault_key: str) -> None:
    """An unknown provider with no custom api_base is rejected with a 400."""
    vault = ProviderKeyVault(engine=engine)
    with pytest.raises(DomainError) as exc:
        vault.save_key("u@x.com", "custom", "sk-1234")
    assert exc.value.status_code == 400


def test_vault_probe_rejects_private_base(engine: object, monkeypatch: pytest.MonkeyPatch) -> None:
    """Refuse a private custom probe without sending a key."""
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [(0, 0, 0, "", ("10.1.2.3", 443))])
    assert ProviderKeyVault(engine=engine)._probe("custom", "private", "https://private.example/v1") == STATUS_INVALID


@pytest.mark.parametrize("base", ["http://public.example/v1", "https://public.example/v1?x=1"])
def test_vault_probe_rejects_unsafe_shape(engine: object, base: str) -> None:
    """Classify legacy unsafe endpoint shapes as invalid."""
    assert ProviderKeyVault(engine=engine)._probe("custom", "secret", base) == STATUS_INVALID


@pytest.mark.parametrize("failure", ["shape", "private", "dns"])
def test_verify_key_classifies_legacy_endpoint_failures(
    engine: object, vault_key: str, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """Return a verification status for unsafe legacy URLs and DNS outages."""
    vault = ProviderKeyVault(engine=engine)
    vault.save_key("u@x.com", "custom", "secret", api_base="https://public.example/v1")
    _set_legacy_status(engine, "u@x.com", STATUS_UNVERIFIED)
    with Session(engine) as session:
        row = session.query(BillingProviderKeyModel).filter_by(username="u@x.com", provider="custom").one()
        if failure == "shape":
            row.api_base = "http://public.example/v1"
        session.commit()

    def resolve(*args: object, **kwargs: object) -> object:
        """Simulate DNS failure or a rebind to a private address."""
        if failure == "dns":
            raise socket.gaierror("dns unavailable")
        return [(0, 0, 0, "", ("10.0.0.1", 443))]

    monkeypatch.setattr("core.billing.byok_vault._pinned_address", _pinned_address)
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    result = vault.verify_key("u@x.com", "custom")
    assert result.status == (STATUS_UNVERIFIED if failure == "dns" else STATUS_INVALID)


def test_vault_probe_unverified_on_dns_failure(engine: object, monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not treat DNS outages as invalid keys."""

    def fail(*args: object, **kwargs: object) -> object:
        """Simulate a DNS outage."""
        raise socket.gaierror("dns unavailable")

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    assert ProviderKeyVault(engine=engine)._probe("custom", "secret", "https://public.example/v1") == STATUS_UNVERIFIED


def test_vault_save_unverifiable_on_dns_failure(
    engine: object, vault_key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refuse a safe endpoint with a 502 and store nothing while DNS is unavailable."""

    def fail(*args: object, **kwargs: object) -> object:
        """Simulate a DNS outage."""
        raise socket.gaierror("dns unavailable")

    monkeypatch.setattr("core.billing.byok_vault._pinned_address", _pinned_address)
    monkeypatch.setattr(socket, "getaddrinfo", fail)
    with pytest.raises(DomainError) as exc:
        ProviderKeyVault(engine=engine).save_key("u@x.com", "custom", "secret", api_base="https://public.example/v1")
    assert exc.value.code == "billing.byok_key_unverifiable"
    assert exc.value.status_code == 502
    assert _key_count(engine) == 0


def test_vault_save_rejects_unsafe_shape(engine: object, vault_key: str) -> None:
    """Return an i18n domain error for an unsafe endpoint."""
    with pytest.raises(DomainError) as error:
        ProviderKeyVault(engine=engine).save_key("u@x.com", "custom", "secret", api_base="http://public.example/v1")
    assert error.value.code == "billing.byok_invalid_endpoint"
    assert error.value.status_code == 400


def test_vault_save_rejects_private_base(engine: object, vault_key: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject a private custom base before storing or probing its key."""
    monkeypatch.setattr("core.billing.byok_vault._pinned_address", _pinned_address)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [(0, 0, 0, "", ("127.0.0.1", 443))])
    with pytest.raises(DomainError) as error:
        ProviderKeyVault(engine=engine).save_key("u@x.com", "custom", "private", api_base="https://private.example/v1")
    assert error.value.status_code == 400
    assert error.value.code == "billing.byok_invalid_endpoint"
    with Session(engine) as session:
        assert session.query(BillingProviderKeyModel).count() == 0


@pytest.mark.parametrize("slug", ["together"])
def test_probe_and_runtime_use_same_base(slug: str) -> None:
    """Keep verification and inference on the same provider endpoint."""
    assert _PROVIDER_PROBES[slug]["url"] == f"{UPSTREAMS[slug].base_url}/models"


def test_deepseek_probe_uses_root_endpoint() -> None:
    """Use DeepSeek's root key probe while chat uses v1."""
    assert _PROVIDER_PROBES["deepseek"]["url"] == "https://api.deepseek.com/models"
    assert UPSTREAMS["deepseek"].base_url == "https://api.deepseek.com/v1"


@pytest.mark.parametrize(
    ("base", "probe", "dispatch"),
    [
        (None, "https://api.deepseek.com/models", "https://api.deepseek.com/v1"),
        ("https://api.deepseek.com", "https://api.deepseek.com/v1/models", "https://api.deepseek.com/v1"),
        ("https://api.deepseek.com/v1", "https://api.deepseek.com/v1/models", "https://api.deepseek.com/v1"),
        ("https://api.deepseek.com/beta", "https://api.deepseek.com/beta/models", "https://api.deepseek.com/beta"),
    ],
)
def test_deepseek_probe_matches_dispatch(
    engine: object, vault_key: str, base: str | None, probe: str, dispatch: str
) -> None:
    """Keep the saved DeepSeek endpoint and its model probe aligned."""
    with (
        patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(200)) as direct,
        patch("core.billing.byok_vault.httpx.Client.get", return_value=_probe_response(200)) as pinned,
    ):
        view = ProviderKeyVault(engine=engine).save_key("u@x.com", "deepseek", "secret", api_base=base)
    assert view.status == STATUS_VERIFIED
    assert (pinned if base else direct).call_args.args[0] == probe
    assert resolve_upstream({"name": "deepseek/model", "base_url": base}).base_url == dispatch


@pytest.mark.parametrize("base", ["https://API.ANTHROPIC.COM/v1", "https://api.anthropic.com:443/v1"])
def test_canonical_anthropic_probe_normalizes_endpoint(engine: object, vault_key: str, base: str) -> None:
    """Preserve native probe authentication for equivalent endpoint spellings."""
    with patch("core.billing.byok_vault.httpx.Client.get", return_value=_probe_response(200)) as get:
        view = ProviderKeyVault(engine=engine).save_key("u@x.com", "anthropic", "secret", api_base=base)
    assert view.status == STATUS_VERIFIED
    assert get.call_args.kwargs["headers"] == {"x-api-key": "secret", "anthropic-version": "2023-06-01"}


@pytest.mark.parametrize("status", [200, 302])
def test_custom_probe_pins_host_and_tls(engine: object, monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    """Pin probe DNS and refuse redirects with the credential attached."""
    monkeypatch.setattr(socket, "getaddrinfo", lambda *args, **kwargs: [(0, 0, 0, "", ("8.8.8.8", 443))])
    requests: list[httpx.Request] = []

    def send(_transport: httpx.HTTPTransport, request: httpx.Request) -> httpx.Response:
        """Capture the pinned probe at the socket transport boundary."""
        requests.append(request)
        return httpx.Response(status, headers={"Location": "https://elsewhere.example/models"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    result = ProviderKeyVault(engine=engine)._probe("custom", "private", "https://public.example/v1")
    assert result == (STATUS_VERIFIED if status == 200 else STATUS_UNVERIFIED)
    assert len(requests) == 1
    assert str(requests[0].url) == "https://8.8.8.8/v1/models"
    assert requests[0].headers["host"] == "public.example"
    assert requests[0].extensions["sni_hostname"] == "public.example"
    assert requests[0].headers["authorization"] == "Bearer private"


def test_resolve_connection_round_trips_api_base_and_params(engine: object, vault_key: str) -> None:
    """The run path resolves the secret along with the custom endpoint and params."""
    vault = ProviderKeyVault(engine=engine)
    with patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(200)):
        vault.save_key(
            "u@x.com",
            "custom",
            "sk-resolve-9999",
            api_base="https://host.example/v1",
            params={
                "organization": "org-1",
                "timeout": 30,
                "max_tokens": 512,
                "metadata": {"tenant": "tenant-1", "model": "routing-label"},
                "extra_headers": {"X-Request-Id": "trace-1"},
            },
        )
    resolved = vault.resolve_connection("u@x.com", "custom")
    assert resolved is not None
    assert resolved.secret == "sk-resolve-9999"
    assert resolved.api_base == "https://host.example/v1"
    assert resolved.params == {
        "organization": "org-1",
        "timeout": 30,
        "max_tokens": 512,
        "metadata": {"tenant": "tenant-1", "model": "routing-label"},
        "extra_headers": {"X-Request-Id": "trace-1"},
    }


def test_save_key_drops_connection_overrides_from_plaintext_params(
    engine: object,
    vault_key: str,
) -> None:
    """Reserved params cannot persist a second key, endpoint, or model in plaintext."""
    vault = ProviderKeyVault(engine=engine)
    with patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(200)):
        vault.save_key(
            "u@x.com",
            "custom",
            "sk-resolve-9999",
            api_base="https://host.example/v1",
            params={
                "api_key": "plaintext-secret",
                "base_url": "https://untrusted.example/v1",
                "api_base": "https://also-untrusted.example/v1",
                "model": "openai/different-model",
                "organization": "org-1",
            },
        )

    resolved = vault.resolve_connection("u@x.com", "custom")
    assert resolved is not None
    assert resolved.params == {"organization": "org-1"}


def test_save_key_recursively_drops_case_varied_plaintext_credentials(
    engine: Engine,
    vault_key: str,
) -> None:
    """Credential-shaped params never persist, regardless of nesting or casing."""
    vault = ProviderKeyVault(engine=engine)
    with patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(200)):
        vault.save_key(
            "u@x.com",
            "custom",
            "sk-resolve-9999",
            api_base="https://host.example/v1",
            params={
                "ClIeNt-SeCrEt": "top-client-secret",
                "AUTHORIZATION": "Bearer top-authorization",
                "accessToken": "top-access-token",
                "token": "top-generic-token",
                "API_KEY": "top-api-key",
                "MODEL": "openai/different-model",
                "BaseURL": "https://untrusted.example/v1",
                "API-Base": "https://also-untrusted.example/v1",
                "organization": "org-1",
                "max_tokens": 256,
                "extra_headers": {
                    "X-API-Key": "nested-api-key",
                    "Authorization": "Bearer nested-authorization",
                    "Authorization-Header": "Bearer alternate-authorization",
                    "X-Request-Id": "trace-1",
                },
                "transport": {
                    "options": [
                        {
                            "refresh_token": "nested-refresh-token",
                            "PrivateKey": "nested-private-key",
                            "region": "us-east-1",
                        }
                    ]
                },
            },
        )

    expected = {
        "organization": "org-1",
        "max_tokens": 256,
        "extra_headers": {"X-Request-Id": "trace-1"},
        "transport": {"options": [{"region": "us-east-1"}]},
    }
    with Session(engine) as session:
        row = session.query(BillingProviderKeyModel).filter_by(username="u@x.com", provider="custom").one()
        assert row.params == expected
    resolved = vault.resolve_connection("u@x.com", "custom")
    assert resolved is not None
    assert resolved.params == expected


def test_resolve_connection_redacts_credentials_from_legacy_params(
    engine: Engine,
    vault_key: str,
) -> None:
    """Resolution strips unsafe fields from rows saved before recursive filtering."""
    vault = ProviderKeyVault(engine=engine)
    with patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(200)):
        vault.save_key(
            "u@x.com",
            "custom",
            "sk-resolve-9999",
            api_base="https://host.example/v1",
            params={"organization": "org-1"},
        )
    with Session(engine) as session:
        row = session.query(BillingProviderKeyModel).filter_by(username="u@x.com", provider="custom").one()
        row.params = {
            "organization": "org-1",
            "Default-Headers": {
                "aUtHoRiZaTiOn": "Bearer legacy-secret",
                "X-Trace-Id": "trace-legacy",
            },
            "nested": [{"CLIENT_SECRET": "legacy-client-secret", "timeout": 10}],
        }
        session.commit()

    resolved = vault.resolve_connection("u@x.com", "custom")
    assert resolved is not None
    assert resolved.params == {
        "organization": "org-1",
        "Default-Headers": {"X-Trace-Id": "trace-legacy"},
        "nested": [{"timeout": 10}],
    }


def test_resolve_connection_missing_returns_none(engine: object, vault_key: str) -> None:
    """Resolving a provider with no stored connection returns None."""
    vault = ProviderKeyVault(engine=engine)
    assert vault.resolve_connection("u@x.com", "openrouter") is None


def _add_keys(vault: ProviderKeyVault, *secrets: str, provider: str = "openai") -> list[str]:
    """Add one key for each secret and return their ids, in order.

    Args:
        vault: The vault under test.
        *secrets: Fake plaintext keys to add.
        provider: Provider slug for every key.

    Returns:
        The new key ids.
    """
    with patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(200)):
        return [vault.add_key("u@x.com", provider, secret).id for secret in secrets]


def test_add_key_keeps_many_keys_for_one_provider(engine: object, vault_key: str) -> None:
    """Two keys for one provider are both saved and listed in the order they were added."""
    vault = ProviderKeyVault(engine=engine)
    first, second = _add_keys(vault, "sk-test-aaaa1111", "sk-test-bbbb2222")
    keys = vault.list_keys("u@x.com").keys
    assert [key.id for key in keys] == [first, second]
    assert [key.sort_order for key in keys] == [0, 1]
    assert [key.last4 for key in keys] == ["1111", "2222"]


def test_resolve_connection_uses_first_enabled_key(engine: object, vault_key: str) -> None:
    """The run path uses the first key by sort_order, and follows a reorder."""
    vault = ProviderKeyVault(engine=engine)
    first, second = _add_keys(vault, "sk-test-aaaa1111", "sk-test-bbbb2222")
    assert vault.resolve_connection("u@x.com", "openai").secret == "sk-test-aaaa1111"
    vault.reorder_keys("u@x.com", [second, first])
    assert vault.resolve_connection("u@x.com", "openai").secret == "sk-test-bbbb2222"
    assert [key.id for key in vault.list_keys("u@x.com").keys] == [second, first]


def test_disabled_key_is_never_used(engine: object, vault_key: str) -> None:
    """A disabled key stays listed, but the run path and the gate skip it."""
    vault = ProviderKeyVault(engine=engine)
    first, second = _add_keys(vault, "sk-test-aaaa1111", "sk-test-bbbb2222")
    vault.update_key("u@x.com", first, disabled=True)
    assert vault.resolve_connection("u@x.com", "openai", verified_only=True).secret == "sk-test-bbbb2222"
    assert [key.id for key in vault.run_keys("u@x.com")] == [second]
    vault.update_key("u@x.com", second, disabled=True)
    assert vault.resolve_connection("u@x.com", "openai") is None
    assert vault.has_verified_connection("u@x.com", "openai") is False
    assert vault.run_keys("u@x.com") == []
    assert [key.disabled for key in vault.list_keys("u@x.com").keys] == [True, True]


def test_deleted_key_is_never_listed_or_used(engine: object, vault_key: str) -> None:
    """Deleting a key by id hides it, wipes its secret, and leaves the other key."""
    vault = ProviderKeyVault(engine=engine)
    first, second = _add_keys(vault, "sk-test-aaaa1111", "sk-test-bbbb2222")
    vault.remove_key("u@x.com", first)
    assert [key.id for key in vault.list_keys("u@x.com").keys] == [second]
    assert vault.resolve_connection("u@x.com", "openai").secret == "sk-test-bbbb2222"
    with Session(engine) as session:
        row = session.get(BillingProviderKeyModel, first)
        assert row.deleted_at is not None
        assert row.secret_ciphertext == b""
    with pytest.raises(DomainError) as exc:
        vault.update_key("u@x.com", first, label="back")
    assert exc.value.status_code == 404
    with pytest.raises(DomainError) as exc:
        vault.reorder_keys("u@x.com", [first])
    assert exc.value.status_code == 404


def test_run_key_follows_key_order_even_when_unverified(engine: object, vault_key: str) -> None:
    """Runs use the first enabled key; a legacy unverified first key is not skipped for a verified one."""
    vault = ProviderKeyVault(engine=engine)
    first, _second = _add_keys(vault, "sk-test-aaaa1111", "sk-test-bbbb2222")
    _set_legacy_status(engine, "u@x.com", STATUS_UNVERIFIED, first)
    assert vault.resolve_connection("u@x.com", "openai").secret == "sk-test-aaaa1111"
    assert vault.resolve_connection("u@x.com", "openai", verified_only=True) is None
    assert vault.has_verified_connection("u@x.com", "openai") is False
    assert [key.last4 for key in vault.run_keys("u@x.com")] == ["1111"]
    assert vault.run_keys("u@x.com", verified_only=True) == []


def test_save_key_turns_the_rotated_key_back_on(engine: object, vault_key: str) -> None:
    """An old-client save on a provider whose keys are all off rotates the first key and turns it on."""
    vault = ProviderKeyVault(engine=engine)
    (only,) = _add_keys(vault, "sk-test-aaaa1111")
    vault.update_key("u@x.com", only, disabled=True)
    with patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(200)):
        saved = vault.save_key("u@x.com", "openai", "sk-test-bbbb2222")
    assert (saved.id, saved.disabled) == (only, False)
    assert vault.resolve_connection("u@x.com", "openai").secret == "sk-test-bbbb2222"


def test_update_key_does_not_write_back_a_key_deleted_during_the_probe(engine: object, vault_key: str) -> None:
    """A key removed while its new secret is probed stays deleted, with no secret."""
    vault = ProviderKeyVault(engine=engine)
    (key_id,) = _add_keys(vault, "sk-test-aaaa1111")

    def probe_then_delete(*_args: object, **_kwargs: object) -> str:
        """Remove the key mid-probe, as a concurrent delete request would.

        Returns:
            A verified probe verdict.
        """
        vault.remove_key("u@x.com", key_id)
        return "verified"

    with patch.object(vault, "_probe", side_effect=probe_then_delete), pytest.raises(DomainError) as excinfo:
        vault.update_key("u@x.com", key_id, secret="sk-test-bbbb2222")
    assert excinfo.value.code == "billing.byok_key_not_found"
    with Session(engine) as session:
        row = session.get(BillingProviderKeyModel, key_id)
        assert row.deleted_at is not None
        assert row.secret_ciphertext == b""


def test_rename_keeps_updated_at_but_turning_off_bumps_it(engine: object, vault_key: str) -> None:
    """A label alone keeps saved preflights fresh; turning the key off makes them stale."""
    vault = ProviderKeyVault(engine=engine)
    (key_id,) = _add_keys(vault, "sk-test-aaaa1111")

    def updated_at() -> datetime:
        """Return the key's stored ``updated_at``.

        Returns:
            The stored timestamp.
        """
        with Session(engine) as session:
            return session.get(BillingProviderKeyModel, key_id).updated_at

    before = updated_at()
    vault.update_key("u@x.com", key_id, label="work")
    assert updated_at() == before
    vault.update_key("u@x.com", key_id, disabled=True)
    assert updated_at() > before


def test_provider_addressed_calls_act_on_first_active_key(engine: object, vault_key: str) -> None:
    """The old provider-addressed save, verify and delete act on the first active key only."""
    vault = ProviderKeyVault(engine=engine)
    first, second = _add_keys(vault, "sk-test-aaaa1111", "sk-test-bbbb2222")
    vault.update_key("u@x.com", first, disabled=True)
    with patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(200)):
        rotated = vault.save_key("u@x.com", "openai", "sk-test-cccc3333")
        verified = vault.verify_key("u@x.com", "openai")
    assert rotated.id == second
    assert verified.id == second
    vault.remove_key("u@x.com", "openai")
    assert [key.id for key in vault.list_keys("u@x.com").keys] == [first]


def test_save_key_creates_a_new_key_after_the_others(engine: object, vault_key: str) -> None:
    """A provider-addressed save for a new provider puts its key last."""
    vault = ProviderKeyVault(engine=engine)
    _add_keys(vault, "sk-test-aaaa1111", "sk-test-bbbb2222")
    with patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(200)):
        view = vault.save_key("u@x.com", "openrouter", "sk-test-cccc3333")
    assert view.sort_order == 2


def test_update_key_changes_label_and_secret(engine: object, vault_key: str) -> None:
    """A patch renames a key, clears the name, and rotates its secret only when the new one verifies."""
    vault = ProviderKeyVault(engine=engine)
    (key_id,) = _add_keys(vault, "sk-test-aaaa1111")
    assert vault.update_key("u@x.com", key_id, label="work").label == "work"
    assert vault.update_key("u@x.com", key_id, clear_label=True).label is None
    with (
        patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(401)),
        pytest.raises(DomainError) as rejected,
    ):
        vault.update_key("u@x.com", key_id, secret="sk-test-dddd4444")
    assert rejected.value.code == "billing.byok_key_rejected"
    unchanged = vault.list_keys("u@x.com").keys[0]
    assert (unchanged.last4, unchanged.status) == ("1111", STATUS_VERIFIED)
    with patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(200)):
        view = vault.update_key("u@x.com", key_id, secret="sk-test-dddd4444")
    assert (view.last4, view.status) == ("4444", STATUS_VERIFIED)
    with pytest.raises(DomainError) as exc:
        vault.update_key("u@x.com", key_id, api_base="https://llm.example.com/v1")
    assert exc.value.status_code == 400


def test_update_key_rejects_another_accounts_key(engine: object, vault_key: str) -> None:
    """An id that belongs to another account is not found."""
    vault = ProviderKeyVault(engine=engine)
    (key_id,) = _add_keys(vault, "sk-test-aaaa1111")
    with pytest.raises(DomainError) as exc:
        vault.update_key("other@x.com", key_id, disabled=True)
    assert exc.value.status_code == 404
    vault.remove_key("other@x.com", key_id)
    assert len(vault.list_keys("u@x.com").keys) == 1


def test_reorder_keeps_unlisted_keys_after_listed_ones(engine: object, vault_key: str) -> None:
    """Unlisted keys follow the listed ones in their old order, and a repeated id counts once."""
    vault = ProviderKeyVault(engine=engine)
    first, second, third = _add_keys(vault, "sk-test-aaaa1111", "sk-test-bbbb2222", "sk-test-cccc3333")
    snapshot = vault.reorder_keys("u@x.com", [third, third])
    assert [key.id for key in snapshot.keys] == [third, first, second]
    assert [key.sort_order for key in snapshot.keys] == [0, 1, 2]


def test_reorder_changes_updated_at_only_for_moved_keys(engine: object, vault_key: str) -> None:
    """A new order changes updated_at of moved keys, so a saved preflight goes stale."""
    vault = ProviderKeyVault(engine=engine)
    first, second, third = _add_keys(vault, "sk-test-aaaa1111", "sk-test-bbbb2222", "sk-test-cccc3333")
    with Session(engine) as session:
        before = {row.id: row.updated_at for row in session.query(BillingProviderKeyModel)}
    vault.reorder_keys("u@x.com", [first, third, second])
    with Session(engine) as session:
        after = {row.id: row.updated_at for row in session.query(BillingProviderKeyModel)}
    assert after[first] == before[first]
    assert after[second] != before[second]
    assert after[third] != before[third]


def test_reorder_locks_the_account_rows(engine: object, vault_key: str) -> None:
    """A reorder reads the rows with a lock, so two reorders at once cannot mix their orders."""
    vault = ProviderKeyVault(engine=engine)
    first, second = _add_keys(vault, "sk-test-aaaa1111", "sk-test-bbbb2222")
    with patch("core.billing.byok_vault._active_rows", wraps=byok_vault._active_rows) as spy:
        vault.reorder_keys("u@x.com", [second, first])
    assert spy.call_args.kwargs.get("lock") is True


def test_locked_read_takes_account_lock_on_postgres() -> None:
    """On Postgres a locked read first takes a per-account lock, so two adds at once see each other."""
    session = SimpleNamespace(
        bind=SimpleNamespace(dialect=SimpleNamespace(name="postgresql")),
        execute=lambda *args, **kwargs: calls.append(args),
        query=lambda *args: SimpleNamespace(
            filter=lambda *a: SimpleNamespace(
                with_for_update=lambda: SimpleNamespace(order_by=lambda *o: SimpleNamespace(all=list))
            )
        ),
    )
    calls: list[tuple] = []
    assert byok_vault._active_rows(session, "u@x.com", lock=True) == []
    assert len(calls) == 1
    assert "pg_advisory_xact_lock" in str(calls[0][0])
    assert calls[0][1] == {"key": "byok_keys:u@x.com"}


def test_update_locks_the_key_row_before_it_writes(engine: object, vault_key: str) -> None:
    """The write reads the key with a lock, so a delete at the same time cannot get its secret back."""
    vault = ProviderKeyVault(engine=engine)
    (key_id,) = _add_keys(vault, "sk-test-aaaa1111")
    with patch.object(ProviderKeyVault, "_owned_row", wraps=ProviderKeyVault._owned_row) as spy:
        vault.update_key("u@x.com", key_id, disabled=True)
    assert spy.call_args_list[-1].kwargs.get("lock") is True


def test_old_save_locks_the_provider_rows(engine: object, vault_key: str) -> None:
    """The old save reads with a lock, so a delete or a second save at the same time is seen first."""
    vault = ProviderKeyVault(engine=engine)
    _add_keys(vault, "sk-test-aaaa1111")
    with (
        patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(200)),
        patch("core.billing.byok_vault._active_rows", wraps=byok_vault._active_rows) as spy,
    ):
        vault.save_key("u@x.com", "openai", "sk-test-bbbb2222")
    assert spy.call_args_list[0].kwargs.get("lock") is True


def test_verify_does_not_stamp_its_verdict_on_a_secret_replaced_during_the_probe(
    engine: object, vault_key: str
) -> None:
    """A secret replaced while a re-verify probes keeps its own verdict, not the old secret's."""
    vault = ProviderKeyVault(engine=engine)
    (key_id,) = _add_keys(vault, "sk-test-aaaa1111")
    calls: list[int] = []

    def probe(*args: object, **kwargs: object) -> object:
        """Replace the secret with a verified one while the re-verify rejects the old one."""
        calls.append(1)
        if len(calls) == 1:
            vault.update_key("u@x.com", key_id, secret="sk-test-new02222")
            return _probe_response(401)
        return _probe_response(200)

    with patch("core.billing.byok_vault.httpx.get", side_effect=probe):
        view = vault.verify_key("u@x.com", key_id)
    assert (view.last4, view.status) == ("2222", STATUS_VERIFIED)
    assert vault.list_keys("u@x.com").keys[0].status == STATUS_VERIFIED


def test_deleted_key_is_marked_invalid_for_older_code(engine: object, vault_key: str) -> None:
    """A deleted row loses its verified mark, so code from before the change never picks it."""
    vault = ProviderKeyVault(engine=engine)
    (key_id,) = _add_keys(vault, "sk-test-aaaa1111")
    vault.remove_key("u@x.com", key_id)
    with Session(engine) as session:
        row = session.get(BillingProviderKeyModel, key_id)
        assert (row.status, row.secret_ciphertext) == (STATUS_INVALID, b"")
        assert row.deleted_at is not None


_MIGRATION_TEST_DB_URL = app_env("APP_BUDGET_TEST_DB_URL")
_MIGRATION = Path(__file__).resolve().parents[3] / "alembic" / "versions" / "a9e5c3d1b7f2_byok_multi_key.py"


@pytest.mark.skipif(
    not _MIGRATION_TEST_DB_URL or not _MIGRATION_TEST_DB_URL.startswith("postgresql"),
    reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
)
def test_migration_backfill_keeps_the_key_that_runs_today_first() -> None:
    """The backfill puts each provider's old run-path key first, and the downgrade drops hidden rows.

    The old run path picked a verified key first, then the most recently
    updated one. Runs in a fresh schema of a disposable Postgres database.
    """
    spec = importlib.util.spec_from_file_location("sky958_byok_multi_key", _MIGRATION)
    assert spec
    assert spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    schema = f"sky958_test_{uuid4().hex}"
    admin = create_engine(_MIGRATION_TEST_DB_URL)
    with admin.begin() as setup:
        setup.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(_MIGRATION_TEST_DB_URL, connect_args={"options": f"-csearch_path={schema},public"})
    try:
        BillingProviderKeyModel.__table__.create(engine)
        with engine.begin() as connection:
            for column in ("disabled", "sort_order", "deleted_at"):
                connection.execute(text(f"ALTER TABLE billing_provider_keys DROP COLUMN {column}"))
            connection.execute(
                text(
                    """
                    INSERT INTO billing_provider_keys
                        (id, username, provider, secret_ciphertext, last4, status, created_at, updated_at, params)
                    VALUES
                        ('old-verified', 'u', 'openai', 'x', '0001', 'verified', '2026-01-01', '2026-01-01', '{}'),
                        ('new-unverified', 'u', 'openai', 'x', '0002', 'unverified', '2026-02-01', '2026-03-01', '{}'),
                        ('new-verified', 'u', 'openai', 'x', '0003', 'verified', '2026-01-10', '2026-04-01', '{}'),
                        ('only', 'u', 'anthropic', 'x', '0004', 'verified', '2026-01-05', '2026-01-05', '{}'),
                        ('other', 'v', 'openai', 'x', '0005', 'unverified', '2026-01-01', '2026-01-01', '{}')
                    """
                )
            )
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
            rows = connection.execute(
                text("SELECT username, id, sort_order FROM billing_provider_keys ORDER BY username, sort_order")
            ).all()
            assert [tuple(row) for row in rows] == [
                ("u", "only", 0),
                ("u", "new-verified", 1),
                ("u", "old-verified", 2),
                ("u", "new-unverified", 3),
                ("v", "other", 0),
            ]
            connection.execute(text("UPDATE billing_provider_keys SET disabled = true WHERE id = 'old-verified'"))
            connection.execute(text("UPDATE billing_provider_keys SET deleted_at = now() WHERE id = 'only'"))
            with Operations.context(MigrationContext.configure(connection)):
                migration.downgrade()
            ids = connection.execute(text("SELECT id FROM billing_provider_keys ORDER BY id")).scalars().all()
            assert ids == ["new-unverified", "new-verified", "other"]
    finally:
        engine.dispose()
        with admin.begin() as teardown:
            teardown.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


@pytest.fixture
def verified_probe(vault_key: str) -> Iterator[None]:
    """Make every key probe succeed, so new keys are verified."""
    with patch("core.billing.byok_vault.httpx.get", return_value=_probe_response(200)):
        yield


def _store_old_settings(engine: object, key_id: str, *, fallback: bool, models: list[str] | None) -> None:
    """Write a fallback flag and an allowed models list that Settings can no longer set.

    Args:
        engine: SQLAlchemy engine of the billing tables.
        key_id: Id of the key to change.
        fallback: The stored fallback flag.
        models: The stored allowed models list.
    """
    with Session(engine) as session:
        row = session.get(BillingProviderKeyModel, key_id)
        assert row is not None
        row.is_fallback = fallback
        row.allowed_models = models
        session.commit()


def test_a_stored_allowed_models_list_has_no_effect(engine: object, verified_probe: None) -> None:
    """A key with an old allowed models list serves every model, like a plain key."""
    vault = ProviderKeyVault(engine=engine)
    limited = vault.add_key("u", "openai", "sk-test-aaaa1111")
    vault.add_key("u", "openai", "sk-test-bbbb2222")
    _store_old_settings(engine, limited.id, fallback=False, models=["openai/gpt-4o"])
    for model in ("openai/gpt-4o", "openai/o3"):
        resolved = vault.resolve_connection("u", "openai", model=model)
        assert resolved is not None
        assert resolved.plan is not None
        assert resolved.secret == "sk-test-aaaa1111"
        assert [key.secret for key in resolved.plan.keys] == ["sk-test-aaaa1111", "sk-test-bbbb2222"]
        assert vault.has_verified_connection("u", "openai", model=model) is True
        assert [view.last4 for view in vault.run_keys("u", model=model, verified_only=True)] == ["1111"]
    config = resolve_byok_model_config(ModelConfig(name="openai/o3", token_source="byok"), username="u", vault=vault)
    assert config.extra["api_key"] == "sk-test-aaaa1111"
    assert "_skynet_byok_allowed_models" not in config.extra


def test_a_stored_fallback_flag_has_no_effect(engine: object, verified_probe: None) -> None:
    """A key with an old fallback flag keeps its place in the key order and is no fallback."""
    vault = ProviderKeyVault(engine=engine)
    first = vault.add_key("u", "openai", "sk-test-ffff0000")
    vault.add_key("u", "openai", "sk-test-aaaa1111")
    _store_old_settings(engine, first.id, fallback=True, models=None)
    resolved = vault.resolve_connection("u", "openai")
    assert resolved is not None
    assert resolved.plan is not None
    assert resolved.secret == "sk-test-ffff0000"
    assert [key.secret for key in resolved.plan.keys] == ["sk-test-ffff0000", "sk-test-aaaa1111"]
    assert resolved.plan.fallbacks == ()
    assert resolved.plan.managed is True
    assert [view.last4 for view in vault.run_keys("u")] == ["0000"]


def test_a_mode_change_clears_a_stored_fallback_flag(engine: Engine, verified_probe: None) -> None:
    """The table refuses a fallback flag next to exclusive, so setting a mode clears the old flag."""
    vault = ProviderKeyVault(engine=engine)
    view = vault.add_key("u", "openai", "sk-test-aaaa1111")
    _store_old_settings(engine, view.id, fallback=True, models=None)
    changed = vault.update_key("u", view.id, is_exclusive=True)
    assert changed.is_exclusive is True
    with Session(engine) as session:
        row = session.get(BillingProviderKeyModel, view.id)
        assert row is not None
        assert row.is_fallback is False


def test_a_required_key_turns_off_the_managed_route(engine: object, verified_probe: None) -> None:
    """Every key serves every model, so a required key turns off the managed route for each model."""
    vault = ProviderKeyVault(engine=engine)
    vault.add_key("u", "openai", "sk-test-aaaa1111")
    strict = vault.add_key("u", "openai", "sk-test-bbbb2222", is_required=True)
    _store_old_settings(engine, strict.id, fallback=False, models=["openai/gpt-4o"])
    for model in ("openai/o3", "openai/gpt-4o"):
        resolved = vault.resolve_connection("u", "openai", model=model)
        assert resolved is not None
        assert resolved.plan is not None
        assert resolved.plan.managed is False


def test_a_stored_account_byok_only_flag_has_no_effect(engine: object, verified_probe: None) -> None:
    """The retired account BYOK only flag stays in the table, but the plan ignores it."""
    vault = ProviderKeyVault(engine=engine)
    vault.add_key("u", "openai", "sk-test-ffff0000")
    with Session(vault._engine) as session:
        session.add(ModelPrivacyPreferenceModel(username="u", byok_only=True))
        session.commit()
    resolved = vault.resolve_connection("u", "openai")
    assert resolved is not None
    assert resolved.plan is not None
    assert resolved.plan.managed is True
