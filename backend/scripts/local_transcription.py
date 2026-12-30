"""On-device speech engines for the dictation comparison: TinyASR and whisper.cpp.

Both run on this computer with no key and no network. This module imports nothing
from the app, so a measurement of its memory shows the engine and not the backend.
"""

from __future__ import annotations

import ctypes
import json
import re
import subprocess
import time
from array import array
from pathlib import Path
from typing import Any

import numpy as np

RATE = 16_000
CHUNK_S = 0.1
_THREADS = 4
_ERROR_BYTES = 512


def _library(path: Path) -> ctypes.CDLL:
    """Load the TinyASR library and declare the C functions this module calls.

    Args:
        path: The shared library.

    Returns:
        The library.
    """
    lib = ctypes.CDLL(str(path))
    pointer, size, text = ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p
    number, floats = ctypes.c_uint32, ctypes.POINTER(ctypes.c_float)
    signatures: dict[str, tuple[Any, list[Any]]] = {
        "tinyasr_load_file": (pointer, [text, text, text, size]),
        "tinyasr_set_threads": (None, [pointer, number]),
        "tinyasr_session_new": (pointer, [pointer, text, pointer, number, ctypes.c_int, text, size]),
        "tinyasr_session_push": (text, [pointer, floats, size]),
        "tinyasr_session_finish": (text, [pointer]),
        "tinyasr_session_free": (None, [pointer]),
    }
    for name, (result, arguments) in signatures.items():
        function = getattr(lib, name)
        function.restype, function.argtypes = result, arguments
    return lib


class TinyAsr:
    """One loaded TinyASR model that transcribes takes in one language."""

    def __init__(self, folder: Path, language: str) -> None:
        """Load the library, the speech model and the voice detector.

        Args:
            folder: Holds ``libtinyasr.dylib``, ``silero_vad.onnx`` and ``.tzf`` models named by their languages.
            language: The one language of every take. TinyASR does not detect it.

        Raises:
            RuntimeError: When no model has the language, or the model does not load.
        """
        model = next((f for f in sorted(folder.glob("*.tzf")) if language in f.stem.split("-")), None)
        if model is None:
            raise RuntimeError(f"tinyasr: no model for {language} in {folder}")
        self._lib = _library(folder / "libtinyasr.dylib")
        self._language = language.encode()
        self._error = ctypes.create_string_buffer(_ERROR_BYTES)
        vad = str(folder / "silero_vad.onnx").encode()
        self._models = self._lib.tinyasr_load_file(str(model).encode(), vad, self._error, _ERROR_BYTES)
        if not self._models:
            raise RuntimeError(f"tinyasr: {self._error.value.decode()}")
        self._lib.tinyasr_set_threads(self._models, _THREADS)

    def transcribe(self, pcm: bytes, live: bool = True) -> dict[str, Any]:
        """Stream one take and record what the user would see and when.

        Args:
            pcm: Mono 16-bit audio at 16 kHz.
            live: Send the audio at speaking speed. Without it only the text and the compute cost mean something.

        Returns:
            The text, its live versions, the lag of each new word, the wait after the speech ends and the compute cost.
        """
        audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
        size = int(RATE * CHUNK_S)
        opened = time.perf_counter()
        session = self._lib.tinyasr_session_new(self._models, self._language, None, 0, 0, self._error, _ERROR_BYTES)
        if not session:
            raise RuntimeError(f"tinyasr: {self._error.value.decode()}")
        cpu, start = time.process_time(), time.perf_counter()
        connect_s, busy_s, stopped = start - opened, 0.0, start
        committed: list[dict[str, Any]] = []
        texts, lags, first_lag, shown_s = [""], array("d"), None, 0.0

        def show(raw: bytes) -> None:
            """Apply one batch of events and time the words that are new on screen."""
            nonlocal committed, first_lag, shown_s
            now, waiting = time.perf_counter() - start, []
            events = json.loads(raw)
            for event in events:
                if event["type"] == "commit":
                    committed += event["words"]
                elif event["type"] == "partial":
                    waiting = event["open"] + event["tail"]
            if not any(event["type"] in {"commit", "partial"} for event in events):
                return
            words = committed + waiting
            texts.append(" ".join(word["text"] for word in words))
            fresh = [word for word in words if word["end"] > shown_s]
            if fresh:
                first_lag = now - fresh[0]["start"] if first_lag is None else first_lag
                lags.extend(now - word["end"] for word in fresh)
                shown_s = max(word["end"] for word in fresh)

        try:
            for n, at in enumerate(range(0, len(audio), size), 1):
                if live:
                    time.sleep(max(0.0, start + n * CHUNK_S - time.perf_counter()))
                stopped = time.perf_counter()
                chunk = audio[at : at + size]
                samples = chunk.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
                show(self._lib.tinyasr_session_push(session, samples, len(chunk)))
                busy_s += time.perf_counter() - stopped
            finishing = time.perf_counter()
            live_updates = len(texts) - 1
            show(self._lib.tinyasr_session_finish(session))
            ended = time.perf_counter()
        finally:
            self._lib.tinyasr_session_free(session)
        result = {
            "text": texts[-1],
            "live_texts": texts[1:],
            "live_updates": live_updates,
            "connect_s": connect_s,
            "stop_to_text_s": ended - stopped,
            "audio_s": len(audio) / RATE,
            "busy_s": busy_s + ended - finishing,
            "cpu_s": time.process_time() - cpu,
        }
        return result | ({"word_lags_s": list(lags), "first_word_lag_s": first_lag} if live else {})


def whisper_cpp(clip: Path, model: Path, language: str = "auto") -> dict[str, Any]:
    """Transcribe a whole clip with whisper.cpp, as the hosted Whisper gets it.

    Args:
        clip: A mono 16 kHz WAV file.
        model: The GGML model file.
        language: The spoken language, or ``auto`` to let Whisper detect it, as the app does today.

    Returns:
        The text and the compute time. The time excludes the model load, because an app keeps the model loaded.
    """
    command = ["whisper-cli", "-m", str(model), "-f", str(clip), "-l", language, "-nt"]
    done = subprocess.run(command, check=True, capture_output=True)
    log = done.stderr.decode(errors="replace")
    load_ms, total_ms = (float(re.findall(rf"{name} time = +([\d.]+) ms", log)[-1]) for name in ("load", "total"))
    return {"text": done.stdout.decode().strip(), "stop_to_text_s": (total_ms - load_ms) / 1000}
