"""Tests for the dictation transcription route (OpenRouter-only + guards).

Mounts the router with the auth dependency overridden and the OpenRouter leg
monkeypatched — no network. Covers the unconfigured 503, the size-cap 413,
the happy path, the provider-failure 502, and the Mac app's calls to its linked
hosted account. Free platform dictation and
the caller's own OpenRouter key run against an in-memory SQLite engine. The
OpenRouter request/response contract runs against an ``httpx.MockTransport``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...billing.byok_vault import ProviderKeyVault
from ...config import settings
from ...local import managed_dictation
from ...storage.models import Base, BillingProviderKeyModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import transcription
from ..routers.transcription import create_transcription_router

_USER = AuthenticatedUser(username="alice", role="user", groups=())


def _client(job_store: Any = None) -> TestClient:
    """Mount the transcription router authed as a fixed user.

    Args:
        job_store: Store backing the eligibility check; the default has no
            engine, so there are no billing tables to gate on.

    Returns:
        A test client for the mounted router.
    """
    app = FastAPI()
    app.include_router(create_transcription_router(job_store=job_store or SimpleNamespace()))
    app.dependency_overrides[get_authenticated_user] = lambda: _USER

    @app.exception_handler(DomainError)
    async def _domain_error_handler(_request, exc: DomainError) -> JSONResponse:
        """Mirror the app-level envelope so tests can assert on ``code``."""
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "code": exc.code, "params": exc.params},
        )

    return TestClient(app)


def _post_audio(client: TestClient, payload: bytes = b"RIFFxxxx") -> httpx.Response:
    """POST a small multipart clip to /transcribe."""
    return client.post(
        "/transcribe",
        files={"audio": ("take.webm", payload, "audio/webm")},
        data={"language": "he-IL"},
    )


def test_unconfigured_returns_typed_503(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a transcription key, the route answers an honest 503."""
    monkeypatch.setattr(settings, "transcription_api_key", None)
    resp = _post_audio(_client())
    assert resp.status_code == 503
    assert resp.json()["code"] == "transcription.unconfigured"


def test_oversized_clip_rejected_413(monkeypatch: pytest.MonkeyPatch) -> None:
    """A clip over the cap is rejected before the provider is contacted."""
    monkeypatch.setattr(settings, "transcription_api_key", SecretStr("sk-or-test"))
    monkeypatch.setattr(transcription, "_MAX_AUDIO_BYTES", 4)
    resp = _post_audio(_client(), payload=b"12345")
    assert resp.status_code == 413
    assert resp.json()["code"] == "transcription.too_large"


def test_openrouter_leg_returns_transcript(monkeypatch: pytest.MonkeyPatch) -> None:
    """With a transcription key set, the leg serves the transcript."""
    monkeypatch.setattr(settings, "transcription_api_key", SecretStr("sk-or-test"))

    seen: dict[str, str] = {}

    async def _fake_openrouter(_client, _audio, _filename, key) -> str:
        """Record the key and return a Hebrew transcript."""
        seen["key"] = key
        return "מהיר מאוד"

    monkeypatch.setattr(transcription, "_openrouter_transcribe", _fake_openrouter)
    resp = _post_audio(_client())
    assert resp.status_code == 200
    assert resp.json() == {"text": "מהיר מאוד", "provider": "openrouter"}
    assert seen == {"key": "sk-or-test"}


@pytest.mark.parametrize("leg", ["_openrouter_transcribe", "_hosted_transcribe"])
def test_half_a_character_in_a_paid_transcript_is_replaced(monkeypatch: pytest.MonkeyPatch, leg: str) -> None:
    """A transcript with half a character still reaches the user on both legs."""
    hosted = leg == "_hosted_transcribe"
    monkeypatch.setattr(settings, "transcription_api_key", None if hosted else SecretStr("sk-or-test"))
    monkeypatch.setattr(settings, "local_mode", hosted)

    async def _half(*_args) -> str:
        """Return a transcript that holds half a character."""
        return "מהיר \ud83d"

    monkeypatch.setattr(transcription, leg, _half)
    resp = _post_audio(_client())
    assert resp.status_code == 200
    assert resp.json() == {"text": "מהיר ?", "provider": "openrouter"}


def test_provider_failure_returns_502(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failing OpenRouter call answers a typed 502."""
    monkeypatch.setattr(settings, "transcription_api_key", SecretStr("sk-or-test"))

    async def _boom(_client, _audio, _filename, _key) -> str:
        """Fail like an upstream error."""
        raise RuntimeError("openrouter transcribe: 500")

    monkeypatch.setattr(transcription, "_openrouter_transcribe", _boom)
    resp = _post_audio(_client())
    assert resp.status_code == 502
    assert resp.json()["code"] == "transcription.failed"


def test_router_reuses_one_http_client_across_clips(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each clip goes out on the same client, so the OpenRouter connection stays open."""
    monkeypatch.setattr(settings, "transcription_api_key", SecretStr("sk-or-test"))
    seen: list[httpx.AsyncClient] = []

    async def _fake_openrouter(client, _audio, _filename, _key) -> str:
        """Record the client the route passed in."""
        seen.append(client)
        return "hi"

    monkeypatch.setattr(transcription, "_openrouter_transcribe", _fake_openrouter)
    client = _client()
    assert [_post_audio(client).status_code for _ in range(2)] == [200, 200]
    assert len(seen) == 2
    assert seen[0] is seen[1]


def test_shutdown_closes_the_shared_client_and_the_next_clip_opens_a_new_one() -> None:
    """The lifespan close shuts the client and forgets it, so a restart does not reuse a dead client."""
    first = transcription._http()
    asyncio.run(transcription.close_http_client())
    assert first.is_closed
    assert transcription._http_client is None
    second = transcription._http()
    assert second is not first
    assert not second.is_closed
    asyncio.run(transcription.close_http_client())
    asyncio.run(transcription.close_http_client())


async def _call_openrouter(handler: Any) -> str:
    """Run the OpenRouter leg against a mock transport.

    Args:
        handler: ``httpx.MockTransport`` request handler.

    Returns:
        What :func:`transcription._openrouter_transcribe` returned.
    """
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await transcription._openrouter_transcribe(client, b"OggS-audio", "take.webm", "sk-or-key")


def test_openrouter_request_and_response_contract() -> None:
    """The leg posts multipart audio to OpenRouter and reads ``text``."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        """Record the request and answer with a transcript."""
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["content_type"] = request.headers["content-type"]
        seen["body"] = request.read()
        return httpx.Response(
            200, json={"text": "שלום", "usage": {"seconds": 2.1, "cost": 0.000508, "total_tokens": 10}}
        )

    text = asyncio.run(_call_openrouter(handler))

    assert text == "שלום"
    assert seen["url"] == "https://openrouter.ai/api/v1/audio/transcriptions"
    assert seen["auth"] == "Bearer sk-or-key"
    assert seen["content_type"].startswith("multipart/form-data")
    assert b'name="model"\r\n\r\nopenai/whisper-large-v3-turbo' in seen["body"]
    assert b'name="file"; filename="take.webm"' in seen["body"]
    assert b"OggS-audio" in seen["body"]


def test_openrouter_error_status_raises() -> None:
    """A non-OK OpenRouter answer raises, which the route maps to a typed 502."""

    def handler(_request: httpx.Request) -> httpx.Response:
        """Answer like an out-of-credit upstream."""
        return httpx.Response(402, json={"error": {"code": 402, "message": "Insufficient credits"}})

    with pytest.raises(RuntimeError, match="openrouter transcribe: 402"):
        asyncio.run(_call_openrouter(handler))


class _BillingStore:
    """Job-store stand-in exposing an engine."""

    def __init__(self, engine: Any) -> None:
        """Bind the engine.

        Args:
            engine: SQLAlchemy engine with the BYOK tables.
        """
        self.engine = engine


@pytest.fixture
def billing_engine(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """Yield an in-memory SQLite engine with billing tables and a vault key."""
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode("utf-8")))
    monkeypatch.setattr(settings, "transcription_api_key", SecretStr("sk-or-platform"))
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    yield engine
    Base.metadata.drop_all(engine)


def _save_key(engine: Any, provider: str, secret: str, api_base: str | None = None) -> Any:
    """Store and verify a BYOK key for the test user without a network probe, and return its view."""
    ok = SimpleNamespace(status_code=200, is_success=True)
    with patch("core.billing.byok_vault.httpx.get", return_value=ok):
        return ProviderKeyVault(engine=engine).save_key(_USER.username, provider, secret, api_base=api_base)


def _seen_keys(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Stub the OpenRouter leg and return the list of API keys it was called with."""
    keys: list[str] = []

    async def _fake_openrouter(_client, _audio, _filename, key) -> str:
        """Record the key and return a fixed transcript."""
        keys.append(key)
        return "hi"

    monkeypatch.setattr(transcription, "_openrouter_transcribe", _fake_openrouter)
    return keys


def test_account_without_balance_dictates_on_platform_key(monkeypatch: pytest.MonkeyPatch, billing_engine: Any) -> None:
    """An account with no balance, no Pro and no BYOK key still dictates for free."""
    keys = _seen_keys(monkeypatch)
    assert _post_audio(_client(_BillingStore(billing_engine))).status_code == 200
    assert keys == ["sk-or-platform"]


def test_own_openrouter_key_is_used_without_a_platform_key(
    monkeypatch: pytest.MonkeyPatch, billing_engine: Any
) -> None:
    """A verified OpenRouter BYOK key transcribes on that key."""
    _save_key(billing_engine, "openrouter", "sk-or-own")
    monkeypatch.setattr(settings, "transcription_api_key", None)
    keys = _seen_keys(monkeypatch)
    client = _client(_BillingStore(billing_engine))
    assert [_post_audio(client).status_code for _ in range(2)] == [200, 200]
    assert keys == ["sk-or-own", "sk-or-own"]


def test_openrouter_key_with_custom_base_is_not_sent_to_openrouter(
    monkeypatch: pytest.MonkeyPatch, billing_engine: Any
) -> None:
    """An OpenRouter connection pointed at another host keeps its key off openrouter.ai."""
    monkeypatch.setattr("core.billing.byok_vault._pinned_address", lambda *args, **kwargs: "8.8.8.8")
    monkeypatch.setattr(ProviderKeyVault, "_probe", lambda *args, **kwargs: "verified")
    _save_key(billing_engine, "openrouter", "proxy-secret", api_base="https://proxy.example.com/v1")
    keys = _seen_keys(monkeypatch)
    assert _post_audio(_client(_BillingStore(billing_engine))).status_code == 200
    assert keys == ["sk-or-platform"]


def test_groq_byok_key_no_longer_serves_dictation(monkeypatch: pytest.MonkeyPatch, billing_engine: Any) -> None:
    """A verified Groq BYOK key stays a model key only; dictation uses the platform key."""
    _save_key(billing_engine, "groq", "gsk-own")
    keys = _seen_keys(monkeypatch)
    assert _post_audio(_client(_BillingStore(billing_engine))).status_code == 200
    assert keys == ["sk-or-platform"]


def test_openrouter_key_with_a_stored_allowed_models_list_is_used(
    monkeypatch: pytest.MonkeyPatch, billing_engine: Any
) -> None:
    """An old allowed models list that excludes the dictation model has no effect."""
    view = _save_key(billing_engine, "openrouter", "sk-or-own")
    with Session(billing_engine) as session:
        row = session.get(BillingProviderKeyModel, view.id)
        assert row is not None
        row.allowed_models = ["openrouter/other/x"]
        session.commit()
    keys = _seen_keys(monkeypatch)
    assert _post_audio(_client(_BillingStore(billing_engine))).status_code == 200
    assert keys == ["sk-or-own"]


def _soniox(monkeypatch: pytest.MonkeyPatch, status: int = 201) -> list[httpx.Request]:
    """Answer the shared client's Soniox calls and return the requests it receives."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Record the request and answer like the temporary key endpoint."""
        requests.append(request)
        return httpx.Response(status, json={"api_key": "snx_temp_1", "expires_at": "2026-12-21T00:01:00Z"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(transcription, "_http", lambda: client)
    monkeypatch.setattr(settings, "soniox_api_key", SecretStr("snx-platform"))
    return requests


def test_live_without_a_soniox_key_returns_typed_503(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a Soniox key, the live route answers its own typed 503."""
    monkeypatch.setattr(settings, "soniox_api_key", None)
    resp = _client().post("/transcribe/live")
    assert resp.status_code == 503
    assert resp.json()["code"] == "transcription.live_unconfigured"


def test_live_issues_a_single_use_limited_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """The browser gets a one-stream key with a time limit, never the platform key."""
    requests = _soniox(monkeypatch)
    resp = _client().post("/transcribe/live")
    assert resp.status_code == 200
    assert resp.json() == {
        "url": "wss://stt-rt.soniox.com/transcribe-websocket",
        "model": "stt-rt-v6",
        "api_key": "snx_temp_1",
        "max_seconds": 600,
    }
    assert "snx-platform" not in resp.text
    assert str(requests[0].url) == "https://api.soniox.com/v1/auth/temporary-api-key"
    assert requests[0].headers["authorization"] == "Bearer snx-platform"
    assert json.loads(requests[0].content) == {
        "usage_type": "transcribe_websocket",
        "expires_in_seconds": 60,
        "single_use": True,
        "max_session_duration_seconds": 600,
    }


def test_live_provider_failure_returns_502(monkeypatch: pytest.MonkeyPatch) -> None:
    """A refused key answers a typed 502."""
    _soniox(monkeypatch, status=401)
    resp = _client().post("/transcribe/live")
    assert resp.status_code == 502
    assert resp.json()["code"] == "transcription.failed"


_LIVE_ANSWER = {"url": "wss://stt.example/ws", "model": "stt-rt-v6", "api_key": "snx_temp_2", "max_seconds": 600}


def _mac_app(monkeypatch: pytest.MonkeyPatch, status: int, payload: Any, *, linked: bool = True) -> list[tuple]:
    """Act as a Mac app without provider keys and return the calls that reach hosted.

    Args:
        monkeypatch: Pytest patcher.
        status: The hosted status.
        payload: The hosted JSON body, or an exception that the call raises.
        linked: Whether the Mac is linked to a hosted account.

    Returns:
        A list of ``(method, path, headers, body)``.
    """
    calls: list[tuple] = []
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "soniox_api_key", None)
    monkeypatch.setattr(settings, "transcription_api_key", None)
    monkeypatch.setattr(managed_dictation.hosted_link, "link_status", lambda *_a: object() if linked else None)

    def _forward(_engine, _username, method, path, _query, headers, body) -> Any:
        """Record the call and answer like hosted."""
        calls.append((method, path, headers, body))
        if isinstance(payload, Exception):
            raise payload
        return SimpleNamespace(status=status, chunks=lambda: iter([json.dumps(payload).encode()]), close=lambda: None)

    monkeypatch.setattr(managed_dictation.hosted_proxy, "forward", _forward)
    return calls


def test_mac_app_gets_its_live_key_from_hosted(monkeypatch: pytest.MonkeyPatch, billing_engine: Any) -> None:
    """A linked Mac app without a Soniox key returns the single-use key hosted issued."""
    calls = _mac_app(monkeypatch, 200, _LIVE_ANSWER)
    resp = _client(_BillingStore(billing_engine)).post("/transcribe/live")
    assert (resp.status_code, resp.json()) == (200, _LIVE_ANSWER)
    assert calls == [("POST", "transcribe/live", {}, b"")]


def test_mac_app_sends_its_clip_to_hosted(monkeypatch: pytest.MonkeyPatch, billing_engine: Any) -> None:
    """A linked Mac app without an OpenRouter key posts the clip to hosted as multipart."""
    calls = _mac_app(monkeypatch, 200, {"text": "hello", "provider": "openrouter"})
    resp = _post_audio(_client(_BillingStore(billing_engine)), payload=b"clip-bytes")
    assert (resp.status_code, resp.json()["text"]) == (200, "hello")
    ((method, path, headers, body),) = calls
    assert (method, path) == ("POST", "transcribe")
    assert headers["content-type"].startswith("multipart/form-data; boundary=")
    assert b'name="audio"; filename="take.webm"' in body
    assert b"clip-bytes" in body


@pytest.mark.parametrize(
    ("status", "payload"),
    [
        (404, {"detail": "Not Found"}),
        (503, {"code": "transcription.live_unconfigured"}),
        (200, {"unexpected": True}),
        (0, DomainError("hosted_link.unreachable", status=503)),
    ],
)
def test_mac_app_reports_unconfigured_when_hosted_cannot_help(
    monkeypatch: pytest.MonkeyPatch, billing_engine: Any, status: int, payload: Any
) -> None:
    """An older, unconfigured or unreachable hosted keeps the normal 503, so the composer can fall back."""
    _mac_app(monkeypatch, status, payload)
    client = _client(_BillingStore(billing_engine))
    live, clip = client.post("/transcribe/live"), _post_audio(client)
    assert (live.status_code, live.json()["code"]) == (503, "transcription.live_unconfigured")
    assert (clip.status_code, clip.json()["code"]) == (503, "transcription.unconfigured")


def test_unlinked_mac_app_never_calls_hosted(monkeypatch: pytest.MonkeyPatch, billing_engine: Any) -> None:
    """Without a link, both routes answer 503 and send nothing."""
    calls = _mac_app(monkeypatch, 200, _LIVE_ANSWER, linked=False)
    client = _client(_BillingStore(billing_engine))
    assert [client.post("/transcribe/live").status_code, _post_audio(client).status_code] == [503, 503]
    assert calls == []


def test_hosted_deployment_never_forwards(monkeypatch: pytest.MonkeyPatch, billing_engine: Any) -> None:
    """Outside local mode the routes never use a hosted link."""
    calls = _mac_app(monkeypatch, 200, _LIVE_ANSWER)
    monkeypatch.setattr(settings, "local_mode", False)
    assert _client(_BillingStore(billing_engine)).post("/transcribe/live").status_code == 503
    assert calls == []
