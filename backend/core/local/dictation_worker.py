"""Offline speech-to-text for one take, in its own process.

The backend starts this file as a script, so it imports only the standard library. It
reads mono 16-bit PCM at 16 kHz from stdin until the end of the stream. It writes one
JSON line per text update to stdout, in the token form that the live dictation screen
reads. A crash in the native library ends this process and not the backend.

Arguments: the library, the speech model, the voice detector, the language.
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
from array import array
from typing import Any

_THREADS = 4
_ERROR_BYTES = 512
_READ_BYTES = 64 * 1024
# The voice detector needs a moment before the first word, or it can drop that word.
_LEAD_IN_SAMPLES = 8_000


def _library(path: str) -> ctypes.CDLL:
    """Load the TinyASR library and declare the C functions this script calls.

    Args:
        path: The shared library.

    Returns:
        The library.
    """
    lib = ctypes.CDLL(path)
    pointer, size, text = ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p
    number, floats = ctypes.c_uint32, ctypes.POINTER(ctypes.c_float)
    signatures: dict[str, tuple[Any, list[Any]]] = {
        "tinyasr_load_file": (pointer, [text, text, text, size]),
        "tinyasr_set_threads": (None, [pointer, number]),
        "tinyasr_session_new": (pointer, [pointer, text, pointer, number, ctypes.c_int, text, size]),
        "tinyasr_session_push": (text, [pointer, floats, size]),
        "tinyasr_session_finish": (text, [pointer]),
    }
    for name, (result, arguments) in signatures.items():
        function = getattr(lib, name)
        function.restype, function.argtypes = result, arguments
    return lib


class Transcript:
    """Turns the library's events into text tokens."""

    def __init__(self) -> None:
        """Start with no text."""
        self._started = False

    def tokens(self, raw: bytes) -> list[dict[str, Any]]:
        """Read one batch of events.

        Args:
            raw: The library's JSON list of events.

        Returns:
            One final and one partial token, or nothing when the text did not change.
        """
        final, partial, changed = "", "", False
        for event in json.loads(raw):
            if event["type"] == "commit":
                final += self._text(event["words"], self._started)
                self._started = self._started or bool(event["words"])
                partial, changed = "", True
            elif event["type"] == "partial":
                partial, changed = self._text(event["open"] + event["tail"], self._started), True
        if not changed:
            return []
        return [{"text": final, "is_final": True}, {"text": partial, "is_final": False}]

    @staticmethod
    def _text(words: list[dict[str, Any]], follows: bool) -> str:
        """Write words as text.

        Args:
            words: The library's words. ``join`` marks one that has no space before it.
            follows: Text stands before the first word.

        Returns:
            The text, with its leading space when it follows other text.
        """
        text = ""
        for word in words:
            text += ("" if word.get("join") or not (text or follows) else " ") + word["text"]
        return text


def main(library: str, model: str, voice_detector: str, language: str) -> int:
    """Transcribe stdin until it ends.

    Args:
        library: The shared library.
        model: The speech model.
        voice_detector: The voice detector.
        language: The one language of the take.

    Returns:
        0 when all audio was transcribed.
    """
    lib = _library(library)
    error = ctypes.create_string_buffer(_ERROR_BYTES)
    models = lib.tinyasr_load_file(os.fsencode(model), os.fsencode(voice_detector), error, _ERROR_BYTES)
    if not models:
        print(error.value.decode(errors="replace"), file=sys.stderr)
        return 1
    lib.tinyasr_set_threads(models, _THREADS)
    session = lib.tinyasr_session_new(models, language.encode(), None, 0, 0, error, _ERROR_BYTES)
    if not session:
        print(error.value.decode(errors="replace"), file=sys.stderr)
        return 1
    transcript = Transcript()

    def show(raw: bytes) -> None:
        """Write the text update of one batch of events.

        Args:
            raw: The library's JSON list of events.
        """
        if tokens := transcript.tokens(raw):
            sys.stdout.write(json.dumps({"tokens": tokens}) + "\n")
            sys.stdout.flush()

    def push(samples: list[float]) -> None:
        """Give samples to the library.

        Args:
            samples: Mono audio from -1 to 1.
        """
        show(lib.tinyasr_session_push(session, (ctypes.c_float * len(samples))(*samples), len(samples)))

    push([0.0] * _LEAD_IN_SAMPLES)
    held = b""
    while data := os.read(0, _READ_BYTES):
        held += data
        whole = len(held) - len(held) % 2
        if whole:
            push([sample / 32768 for sample in array("h", held[:whole])])
            held = held[whole:]
    show(lib.tinyasr_session_finish(session))
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
