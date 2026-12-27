"""Speech-to-text for composer dictation. [INTERNAL]

``POST /transcribe`` — accept one recorded clip (multipart ``audio`` plus an
optional ``language`` hint from the UI locale) and return its transcript.

Dictation has two providers. Whisper large-v3-turbo through OpenRouter
transcribes recorded clips here and is the fallback: a clip returns in about
a second. With no key it answers a typed 503 whose message the composer shows
as the reason; a provider error answers 502.

``POST /transcribe/live`` — issue a single-use Soniox key, so the browser streams
its microphone straight to Soniox and gets text while the user talks. The audio
does not pass through this server, which keeps the extra hop out of the delay.

The ``language`` field is accepted for wire compatibility but never
forwarded: Whisper treats the param as a directive, and the UI locale isn't
necessarily the spoken language.

Dictation is free for every signed-in account and paid from the platform's
keys (OpenRouter for clips, Soniox for live text), not from user balances.
A caller with a verified OpenRouter BYOK key is transcribed on that key instead. Dictation has no quota and no spend limit.

The Mac app ships no provider key. Its local backend sends both calls to the
linked hosted account when it has no key of its own.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ValidationError

from ...config import settings
from ...local import managed_dictation
from ...storage.artifacts import make_storable
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..openrouter_byok import own_openrouter_key

logger = logging.getLogger("app.api.transcription")

_OPENROUTER_BASE = "https://openrouter.ai/api/v1"
_MODEL = "openai/whisper-large-v3-turbo"
# OpenRouter's multipart upload cap; dictation takes are far below it.
_MAX_AUDIO_MB = 25
_MAX_AUDIO_BYTES = _MAX_AUDIO_MB * 1024 * 1024
_HTTP_TIMEOUT_S = 120.0

_SONIOX_KEY_URL = "https://api.soniox.com/v1/auth/temporary-api-key"
_SONIOX_STREAM_URL = "wss://stt-rt.soniox.com/transcribe-websocket"
_SONIOX_MODEL = "stt-rt-v6"
# The key must open its stream within this time; an open stream outlives it.
_LIVE_KEY_TTL_S = 60
_LIVE_MAX_SESSION_S = 600


class TranscriptionResponse(BaseModel):
    """Response body for ``POST /transcribe``: transcript plus provider used."""

    text: str
    provider: str


class LiveTranscriptionResponse(BaseModel):
    """Response body for ``POST /transcribe/live``: how the browser opens one live stream."""

    url: str
    model: str
    api_key: str
    max_seconds: int


async def _soniox_browser_key(client: httpx.AsyncClient, api_key: str) -> str:
    """Issue a Soniox key that opens one time-limited transcription stream.

    Args:
        client: Shared HTTP client.
        api_key: The platform's Soniox key.

    Returns:
        The temporary key.

    Raises:
        RuntimeError: On a non-OK provider response.
    """
    res = await client.post(
        _SONIOX_KEY_URL,
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "usage_type": "transcribe_websocket",
            "expires_in_seconds": _LIVE_KEY_TTL_S,
            "single_use": True,
            "max_session_duration_seconds": _LIVE_MAX_SESSION_S,
        },
    )
    if res.status_code >= 400:
        raise RuntimeError(f"soniox temporary key: {res.status_code}")
    return str(res.json()["api_key"])


async def _openrouter_transcribe(client: httpx.AsyncClient, audio: bytes, filename: str, api_key: str) -> str:
    """Transcribe one clip via Whisper large-v3-turbo on OpenRouter.

    Args:
        client: Shared HTTP client.
        audio: Raw audio bytes.
        filename: Client filename; OpenRouter derives the audio format from
            its extension (``take.webm`` or ``take.m4a``).
        api_key: OpenRouter bearer token.

    Returns:
        The transcript text.

    Raises:
        RuntimeError: On a non-OK provider response.
    """
    res = await client.post(
        f"{_OPENROUTER_BASE}/audio/transcriptions",
        headers={"Authorization": f"Bearer {api_key}"},
        files={"file": (filename, audio)},
        data={"model": _MODEL},
    )
    if res.status_code >= 400:
        raise RuntimeError(f"openrouter transcribe: {res.status_code}")
    return str(res.json().get("text") or "")


async def _hosted_transcribe(engine: Any, username: str, audio: bytes, filename: str) -> str | None:
    """Transcribe one clip on the Mac app's linked hosted account.

    Args:
        engine: Local database.
        username: The local user.
        audio: Raw audio bytes.
        filename: Client filename; hosted derives the audio format from it.

    Returns:
        The transcript, or ``None`` when hosted gave none.
    """
    form = httpx.Request("POST", "http://hosted/transcribe", files={"audio": (filename, audio)})
    answer = await run_in_threadpool(
        managed_dictation.ask_hosted,
        engine,
        username,
        "transcribe",
        body=form.read(),
        content_type=form.headers["content-type"],
    )
    text = (answer or {}).get("text")
    return text if isinstance(text, str) else None


# One client for the process keeps the TCP and TLS connection to each provider
# open between clips. A new client per clip paid a new SSL context and a new
# handshake on every take. The app lifespan closes it at shutdown.
_http_client: httpx.AsyncClient | None = None


def _http() -> httpx.AsyncClient:
    """Return the shared provider client, created on first use."""
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(timeout=httpx.Timeout(_HTTP_TIMEOUT_S))
    return _http_client


async def close_http_client() -> None:
    """Close the shared provider client and forget it, so the next clip opens a new one."""
    global _http_client
    client, _http_client = _http_client, None
    if client is not None:
        await client.aclose()


def create_transcription_router(job_store: Any) -> APIRouter:
    """Build the dictation transcription router.

    Args:
        job_store: Store whose engine backs the BYOK table used to find the
            caller's own OpenRouter key.

    Returns:
        A configured :class:`APIRouter` exposing ``POST /transcribe`` and
        ``POST /transcribe/live``.
    """
    router = APIRouter()

    @router.post(
        "/transcribe",
        response_model=TranscriptionResponse,
        summary="Transcribe one recorded audio clip to text",
    )
    async def transcribe(
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
        audio: Annotated[UploadFile, File()],
        language: Annotated[str | None, Form()] = None,
    ) -> TranscriptionResponse:
        """Run the clip through Whisper on OpenRouter and return the transcript.

        Args:
            user: Authenticated caller (dictation is login-gated like the
                composers that host it); keys the lookup of the caller's own OpenRouter key.
            audio: The recorded clip (webm/opus everywhere, AAC-in-MP4 on
                Safari).
            language: Optional BCP-47 tag from the UI locale; accepted but
                unused — Whisper auto-detects the spoken language.

        Returns:
            The transcript and which provider produced it.

        Raises:
            DomainError: 413 when the clip exceeds the size cap, 503 when no OpenRouter key is
                configured, 502 when the provider call failed.
        """
        del language
        data = await audio.read()
        if len(data) > _MAX_AUDIO_BYTES:
            raise DomainError("transcription.too_large", status=413, max_mb=_MAX_AUDIO_MB)
        filename = audio.filename or "take.webm"
        engine = getattr(job_store, "engine", None)
        own_key = own_openrouter_key(engine, user.username, f"openrouter/{_MODEL}")
        if own_key is None and not settings.transcription_api_key:
            if settings.local_mode:
                text = await _hosted_transcribe(engine, user.username, data, filename)
                if text is not None:
                    return TranscriptionResponse(text=make_storable(text), provider="openrouter")
            raise DomainError("transcription.unconfigured", status=503)
        api_key = own_key or settings.transcription_api_key.get_secret_value()

        try:
            text = await _openrouter_transcribe(_http(), data, filename, api_key)
        except (RuntimeError, httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError) as err:
            logger.warning("transcription failed (openrouter): %s", err)
            raise DomainError("transcription.failed", status=502) from err
        return TranscriptionResponse(text=make_storable(text), provider="openrouter")

    @router.post(
        "/transcribe/live",
        response_model=LiveTranscriptionResponse,
        summary="Issue a single-use key for one live transcription stream",
    )
    async def transcribe_live(
        user: Annotated[AuthenticatedUser, Depends(get_authenticated_user)],
    ) -> LiveTranscriptionResponse:
        """Issue the key and address for one live dictation stream.

        Args:
            user: Authenticated caller (dictation is login-gated).

        Returns:
            The stream address, model, single-use key and session limit.

        Raises:
            DomainError: 503 when no Soniox key is configured, 502 when Soniox issued no key.
        """
        if not settings.soniox_api_key:
            if settings.local_mode:
                engine = getattr(job_store, "engine", None)
                answer = await run_in_threadpool(managed_dictation.ask_hosted, engine, user.username, "transcribe/live")
                try:
                    return LiveTranscriptionResponse.model_validate(answer)
                except ValidationError:
                    logger.info("hosted issued no live transcription key")
            raise DomainError("transcription.live_unconfigured", status=503)
        try:
            key = await _soniox_browser_key(_http(), settings.soniox_api_key.get_secret_value())
        except (RuntimeError, httpx.HTTPError, KeyError, ValueError, TypeError) as err:
            logger.warning("live transcription key failed (soniox): %s", err)
            raise DomainError("transcription.failed", status=502) from err
        return LiveTranscriptionResponse(
            url=_SONIOX_STREAM_URL, model=_SONIOX_MODEL, api_key=key, max_seconds=_LIVE_MAX_SESSION_S
        )

    return router
