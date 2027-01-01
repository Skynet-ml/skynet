"""Runs offline dictation takes, each in its own helper process.

A take's process starts with the take and ends with it, so nothing stays in memory
between takes. The helper loads its model in about 0.15 seconds. It gets a clean
environment, so it holds no secret of the backend.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import sys
import time
from collections.abc import AsyncGenerator, AsyncIterator
from pathlib import Path

from . import dictation_models

logger = logging.getLogger(__name__)

_WORKER = Path(__file__).with_name("dictation_worker.py")
# The packaged app names its library here. A checkout has it in the desktop stage folder, which git ignores.
_LIBRARY = Path(
    os.environ.get("APP_TINYASR_LIB")
    or Path(__file__).resolve().parents[3] / "desktop" / "stage" / "tinyasr" / "libtinyasr.dylib"
)

SAMPLE_RATE = 16_000
MAX_TAKE_S = 600
# The screen ends a take at the limit, so its last words need a little more room here.
_MAX_TAKE_BYTES = (MAX_TAKE_S + 15) * SAMPLE_RATE * 2
_MAX_TAKES = 2
_KEY_TTL_S = 60
_STDERR_CHARS = 300


class DictationError(Exception):
    """A take could not start, or its helper stopped before the end."""


def library() -> Path | None:
    """Find the native speech library.

    Returns:
        Its path, or ``None`` on a computer whose app has none.
    """
    return _LIBRARY if _LIBRARY.is_file() else None


_keys: dict[str, tuple[str, bool, float]] = {}
_takes: set[object] = set()


def issue_key(language: str, skip_silence: bool) -> str:
    """Make a key that opens one take.

    A browser cannot send the bearer token with a WebSocket, so the authenticated start call hands out this key.

    Args:
        language: The language of the take.
        skip_silence: Whether the take leaves silence and background noise out.

    Returns:
        The key. It works once and for one minute.
    """
    now = time.monotonic()
    for old in [key for key, (_, _, until) in _keys.items() if until < now]:
        del _keys[old]
    key = secrets.token_urlsafe(32)
    _keys[key] = (language, skip_silence, now + _KEY_TTL_S)
    return key


def redeem_key(key: str) -> tuple[str, bool] | None:
    """Use up a key.

    Args:
        key: The key that the client sent.

    Returns:
        The language of the take and whether it skips silence, or ``None`` for an unknown, used or old key.
    """
    language, skip_silence, until = _keys.pop(key, ("", True, 0.0))
    return (language, skip_silence) if language and time.monotonic() <= until else None


def _worker_env() -> dict[str, str]:
    """Build the helper's environment.

    Returns:
        Only the variable without which Python does not start on Windows.
    """
    return {name: os.environ[name] for name in ("SYSTEMROOT",) if name in os.environ}


async def _feed(process: asyncio.subprocess.Process, audio: AsyncIterator[bytes]) -> None:
    """Write a take's audio to its helper and then close the stream.

    Args:
        process: The helper.
        audio: 16-bit PCM pieces, until the user stops.

    Raises:
        DictationError: The take is longer than the limit.
    """
    assert process.stdin is not None
    sent = 0
    try:
        async for piece in audio:
            sent += len(piece)
            if sent > _MAX_TAKE_BYTES:
                raise DictationError("the take is too long")
            process.stdin.write(piece)
            await process.stdin.drain()
    except (BrokenPipeError, ConnectionResetError):
        # The helper ended; its exit code tells the reader why.
        return
    except Exception:
        # The reader waits for the helper's output, so the end of the helper wakes it.
        process.kill()
        raise
    process.stdin.close()


async def transcribe(language: str, skip_silence: bool, audio: AsyncIterator[bytes]) -> AsyncGenerator[str]:
    """Transcribe one take while the user talks.

    Args:
        language: The language of the take.
        skip_silence: Whether the take leaves silence and background noise out.
        audio: 16-bit PCM pieces at 16 kHz, until the user stops.

    Yields:
        One JSON message with text tokens per update.

    Raises:
        DictationError: The take cannot start, or the helper failed.
    """
    lib = library()
    if lib is None:
        raise DictationError("the speech library is missing")
    detector, model = dictation_models.language_files(language)
    for file in (detector, model):
        if not await asyncio.to_thread(dictation_models.is_ready, file):
            raise DictationError("the speech model is missing")
    if len(_takes) >= _MAX_TAKES:
        raise DictationError("too many takes run")
    take = object()
    _takes.add(take)
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            str(_WORKER),
            str(lib),
            str(model.path),
            str(detector.path),
            language,
            "skip" if skip_silence else "keep",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=_worker_env(),
        )
        feeding = asyncio.create_task(_feed(process, audio))
        assert process.stdout is not None
        assert process.stderr is not None
        try:
            async for line in process.stdout:
                # A crash can cut the last line.
                if line.endswith(b"\n"):
                    yield line.decode().rstrip("\n")
            if feeding.done():
                feeding.result()
            code = await process.wait()
            if code != 0:
                reason = (await process.stderr.read()).decode(errors="replace")[-_STDERR_CHARS:]
                logger.warning("dictation helper ended with %s: %s", code, reason)
                raise DictationError("the speech helper stopped")
        finally:
            feeding.cancel()
            if process.returncode is None:
                process.kill()
                await process.wait()
    finally:
        _takes.discard(take)


FINISHED = json.dumps({"finished": True})
FAILED = json.dumps({"error_code": 500})
