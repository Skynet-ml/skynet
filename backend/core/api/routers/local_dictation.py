"""Local-only routes for dictation that runs on this computer.

``GET /local/dictation`` tells whether a language can be dictated now.
``POST /local/dictation/model`` downloads the language's model.
``POST /local/dictation/model/cancel`` stops that download, and ``DELETE /local/dictation/model`` deletes the model.
``POST /local/dictation/start`` hands out a single-use key for one take.
``WS /local/dictation/stream`` takes the microphone and returns text. It speaks the same messages as the
hosted live stream, so the dictation screen is the same. No audio and no text leave the computer.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect

from ...config import settings
from ...local import dictation_engine, dictation_models
from ..auth import get_authenticated_user
from .local_runtime import require_local_mode

STREAM_PROTOCOL = "local-dictation"
_POLICY_VIOLATION = 1008
_CONFIG_TIMEOUT_S = 10


class _ScreenLeftError(Exception):
    """The screen closed the stream before the end of the take."""


def _require_language(language: str) -> str:
    """Check that dictation works here and knows the language.

    Args:
        language: The language code.

    Returns:
        The same code.

    Raises:
        HTTPException: 404 without the speech library, 422 for a language that has no model.
    """
    if dictation_engine.library() is None:
        raise HTTPException(status_code=404, detail="Dictation is not available on this computer.")
    if language not in dictation_models.MODELS:
        raise HTTPException(status_code=422, detail="No offline dictation model has this language.")
    return language


async def _audio(socket: WebSocket) -> AsyncIterator[bytes]:
    """Read a take's audio from the stream.

    Args:
        socket: The open stream.

    Yields:
        16-bit PCM pieces, until the empty text frame that ends the take.

    Raises:
        _ScreenLeftError: The screen closed the stream first.
    """
    while True:
        message = await socket.receive()
        if message["type"] == "websocket.disconnect":
            raise _ScreenLeftError
        if message.get("bytes"):
            yield message["bytes"]
        elif message.get("text") == "":
            return


def _offered_key(socket: WebSocket) -> str:
    """Read the key from the stream's subprotocols, the only header that a browser lets a page set.

    Args:
        socket: The new stream.

    Returns:
        The key, or an empty string.
    """
    offered = socket.scope.get("subprotocols") or []
    return offered[1] if len(offered) == 2 and offered[0] == STREAM_PROTOCOL else ""


def create_local_dictation_router() -> APIRouter:
    """Build the router.

    Returns:
        The router with the ``/local/dictation`` routes.
    """
    router = APIRouter(prefix="/local/dictation", include_in_schema=False)
    signed_in = [Depends(require_local_mode), Depends(get_authenticated_user)]

    @router.get("", dependencies=signed_in)
    async def read_status(language: str = "") -> dict[str, Any]:
        """Tell what dictation can do now.

        Args:
            language: The language to check.

        Returns:
            Whether this computer can dictate, the languages, and the state of the language's model.
        """
        known = language in dictation_models.MODELS
        state = await asyncio.to_thread(dictation_models.status, language) if known else {"model": "unsupported"}
        return {
            "available": dictation_engine.library() is not None,
            "languages": sorted(dictation_models.MODELS),
            **state,
        }

    @router.post("/model", dependencies=signed_in)
    async def download_model(language: Annotated[str, Body(embed=True)]) -> dict[str, Any]:
        """Start the download of a language's model.

        Args:
            language: The language.

        Returns:
            The state of the model.

        Raises:
            HTTPException: 409 while another language downloads.
        """
        _require_language(language)
        try:
            await asyncio.to_thread(dictation_models.start_download, language)
        except dictation_models.ModelDownloadError as err:
            raise HTTPException(status_code=409, detail="Another dictation model is downloading.") from err
        return await asyncio.to_thread(dictation_models.status, language)

    @router.post("/model/cancel", dependencies=signed_in)
    async def cancel_download(language: Annotated[str, Body(embed=True)]) -> dict[str, Any]:
        """Stop the download of a language's model.

        Args:
            language: The language.

        Returns:
            The state of the model, which is ``downloading`` until the download ends.
        """
        dictation_models.cancel_download(_require_language(language))
        return await asyncio.to_thread(dictation_models.status, language)

    @router.delete("/model", dependencies=signed_in)
    async def remove_model(language: str) -> dict[str, Any]:
        """Delete a language's model.

        Args:
            language: The language.

        Returns:
            The state of the model.

        Raises:
            HTTPException: 409 while the model downloads.
        """
        _require_language(language)
        try:
            await asyncio.to_thread(dictation_models.remove, language)
        except dictation_models.ModelDownloadError as err:
            raise HTTPException(status_code=409, detail="The dictation model is downloading.") from err
        return await asyncio.to_thread(dictation_models.status, language)

    @router.post("/start", dependencies=signed_in)
    async def start_take(
        request: Request, language: Annotated[str, Body()], skip_silence: Annotated[bool, Body()] = True
    ) -> dict[str, Any]:
        """Hand out what opens one take.

        Args:
            request: The call, whose address the stream shares.
            language: The language of the take.
            skip_silence: Whether the take leaves silence and background noise out.

        Returns:
            The stream address, its protocol, the single-use key and the time limit.
        """
        _require_language(language)
        return {
            "url": f"ws://{request.url.netloc}{router.prefix}/stream",
            "protocol": STREAM_PROTOCOL,
            "model": "tinyasr",
            "api_key": dictation_engine.issue_key(language, skip_silence),
            "max_seconds": dictation_engine.MAX_TAKE_S,
        }

    @router.websocket("/stream")
    async def stream(socket: WebSocket) -> None:
        """Transcribe one take while the user talks.

        CORS does not cover a WebSocket, so this checks the page's origin itself.

        Args:
            socket: The new stream.
        """
        take = dictation_engine.redeem_key(_offered_key(socket)) if settings.local_mode else None
        if take is None or socket.headers.get("origin") not in settings.cors_origins_list:
            await socket.close(code=_POLICY_VIOLATION)
            return
        await socket.accept(subprotocol=STREAM_PROTOCOL)
        try:
            config = json.loads(await asyncio.wait_for(socket.receive_text(), _CONFIG_TIMEOUT_S))
            if config.get("sample_rate") != dictation_engine.SAMPLE_RATE or config.get("audio_format") != "pcm_s16le":
                raise dictation_engine.DictationError("the audio has another format")
            async with aclosing(dictation_engine.transcribe(*take, _audio(socket))) as messages:
                async for message in messages:
                    await socket.send_text(message)
            await socket.send_text(dictation_engine.FINISHED)
        except (_ScreenLeftError, WebSocketDisconnect):
            return
        except (dictation_engine.DictationError, OSError, ValueError, AttributeError, KeyError, TimeoutError):
            await socket.send_text(dictation_engine.FAILED)
        await socket.close()

    return router
