"""Offline speech-to-text for one take, in its own process.

The backend starts this file as a script, so it imports only the standard library. It
reads mono 16-bit PCM at 16 kHz from stdin until the end of the stream. It writes one
JSON line per text update to stdout, in the token form that the live dictation screen
reads. A crash in the native library ends this process and not the backend.

Arguments: the library, the speech model, the voice detector, the language, and ``skip`` or ``keep`` for
silence and background noise.
"""

from __future__ import annotations

import ctypes
import json
import os
import struct
import sys
import tempfile
from array import array
from typing import Any

_THREADS = 4
_ERROR_BYTES = 512
_READ_BYTES = 64 * 1024
# The voice detector needs a moment before the first word, or it can drop that word.
_LEAD_IN_SAMPLES = 8_000
_FLOAT = 1  # ONNX's number for 32-bit floats.
# The weights that TinyASR reads from its voice detector, with how many numbers each has.
_DETECTOR_WEIGHTS = {
    "stft.forward_basis_buffer": 258 * 256,
    "encoder.0.reparam_conv.weight": 128 * 129 * 3,
    "encoder.0.reparam_conv.bias": 128,
    "encoder.1.reparam_conv.weight": 64 * 128 * 3,
    "encoder.1.reparam_conv.bias": 64,
    "encoder.2.reparam_conv.weight": 64 * 64 * 3,
    "encoder.2.reparam_conv.bias": 64,
    "encoder.3.reparam_conv.weight": 128 * 64 * 3,
    "encoder.3.reparam_conv.bias": 128,
    "decoder.rnn.weight_ih": 512 * 128,
    "decoder.rnn.weight_hh": 512 * 128,
    "decoder.rnn.bias_ih": 512,
    "decoder.rnn.bias_hh": 512,
    "decoder.decoder.2.weight": 128,
    "decoder.decoder.2.bias": 1,
}
# The detector's answer is the sigmoid of this number, so it is 1.
_CERTAIN = 100.0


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


def _varint(value: int) -> bytes:
    """Write a protobuf integer.

    Args:
        value: Zero or more.

    Returns:
        Its bytes.
    """
    out = bytearray()
    while value > 0x7F:
        out.append(value & 0x7F | 0x80)
        value >>= 7
    return bytes([*out, value])


def _field(number: int, content: bytes) -> bytes:
    """Write a protobuf field that holds bytes.

    Args:
        number: The field's number.
        content: Its bytes.

    Returns:
        The field.
    """
    return _varint(number << 3 | 2) + _varint(len(content)) + content


def speech_everywhere() -> bytes:
    """Build a voice detector that hears speech in all audio.

    TinyASR has no switch for its silence filter and does not load without a detector. All
    weights of this one are zero, except the last one, which makes each answer certain.

    Returns:
        An ONNX file with the weights that TinyASR reads.
    """
    tensors = b""
    for name, count in _DETECTOR_WEIGHTS.items():
        values = struct.pack("<f", _CERTAIN) if name == "decoder.decoder.2.bias" else bytes(4 * count)
        shape = _varint(1 << 3) + _varint(count) + _varint(2 << 3) + _varint(_FLOAT)
        tensors += _field(5, shape + _field(8, f"16k/{name}".encode()) + _field(9, values))
    return _field(7, tensors)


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


def main(library: str, model: str, voice_detector: str, language: str, silence: str) -> int:
    """Transcribe stdin until it ends.

    Args:
        library: The shared library.
        model: The speech model.
        voice_detector: The voice detector.
        language: The one language of the take.
        silence: ``skip`` leaves silence and background noise out, ``keep`` gives the model all audio.

    Returns:
        0 when all audio was transcribed.
    """
    lib = _library(library)
    error = ctypes.create_string_buffer(_ERROR_BYTES)
    with tempfile.NamedTemporaryFile() as always:
        if silence == "keep":
            always.write(speech_everywhere())
            always.flush()
            voice_detector = always.name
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
