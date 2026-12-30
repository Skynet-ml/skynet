"""Tests for the on-device engines of the dictation comparison, with a fake speech library."""

from __future__ import annotations

import ctypes
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts import eval_live_transcription as evaluation
from scripts import local_transcription as local

_SILENCE = bytes(2 * local.RATE)


def _word(text: str, start: float, end: float) -> dict[str, Any]:
    """Build one word as the library reports it."""
    return {"text": text, "start": start, "end": end}


class _FakeLibrary:
    """Answers the TinyASR C calls: a guess, a better guess, then the final words."""

    def __init__(self) -> None:
        """Start with no audio received."""
        self.pushed: list[int] = []
        self.languages: list[bytes] = []
        self.freed = 0

    def tinyasr_load_file(self, *_: object) -> int:
        """Return a model handle."""
        return 1

    def tinyasr_set_threads(self, *_: object) -> None:
        """Accept the thread count."""

    def tinyasr_session_new(self, _models: int, language: bytes, *_: object) -> int:
        """Return a session handle and remember its language."""
        self.languages.append(language)
        return 2

    def tinyasr_session_push(self, _session: int, _samples: object, count: int) -> bytes:
        """Show a first guess in block 2 and correct it in block 4."""
        self.pushed.append(count)
        guesses = {2: [_word("שלוב", 0.0, 0.1)], 4: [_word("שלום", 0.0, 0.1), _word("API", 0.2, 0.3)]}
        guess = guesses.get(len(self.pushed))
        return json.dumps([{"type": "partial", "open": guess, "tail": []}] if guess else []).encode()

    def tinyasr_session_finish(self, _session: int) -> bytes:
        """Commit the final words."""
        return json.dumps([{"type": "commit", "words": [_word("שלום", 0.0, 0.1), _word("API.", 0.2, 0.3)]}]).encode()

    def tinyasr_session_free(self, _session: int) -> None:
        """Count the closed sessions."""
        self.freed += 1


@pytest.fixture
def library(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _FakeLibrary:
    """Replace the native library and put a Hebrew model file in ``tmp_path``."""
    fake = _FakeLibrary()
    monkeypatch.setattr(local, "_library", lambda _path: fake)
    (tmp_path / "he.tzf").touch()
    return fake


def test_tinyasr_streams_microphone_blocks_and_keeps_each_version(library: _FakeLibrary, tmp_path: Path) -> None:
    """The take arrives in 100 ms blocks, and the final text replaces the guesses."""
    result = local.TinyAsr(tmp_path, "he").transcribe(_SILENCE, live=False)

    assert library.pushed == [1600] * 10
    assert library.languages == [b"he"]
    assert library.freed == 1
    assert result["text"] == "שלום API."
    assert result["live_texts"] == ["שלוב", "שלום API", "שלום API."]
    assert result["live_updates"] == 2
    assert result["audio_s"] == 1
    assert "word_lags_s" not in result


def test_tinyasr_live_waits_for_the_microphone(library: _FakeLibrary, tmp_path: Path) -> None:
    """A live take lasts as long as its audio, and a word's lag starts when the word ends."""
    result = local.TinyAsr(tmp_path, "he").transcribe(_SILENCE)

    assert result["first_word_lag_s"] == pytest.approx(0.2, abs=0.09)
    assert result["word_lags_s"] == pytest.approx([0.1, 0.1], abs=0.09)
    assert result["stop_to_text_s"] < 0.1


def test_tinyasr_refuses_a_language_without_a_model(library: _FakeLibrary, tmp_path: Path) -> None:
    """TinyASR does not detect the language, so a missing one is an error."""
    with pytest.raises(RuntimeError, match="no model for en"):
        local.TinyAsr(tmp_path, "en")


def test_whisper_cpp_time_excludes_the_model_load(monkeypatch: pytest.MonkeyPatch) -> None:
    """An app keeps the model loaded, so only the work on the clip counts."""
    log = b"whisper_print_timings:     load time =   400.00 ms\nwhisper_print_timings:    total time =   900.00 ms\n"
    done = subprocess.CompletedProcess([], 0, stdout=" שלום\n".encode(), stderr=log)
    monkeypatch.setattr(local.subprocess, "run", lambda *_a, **_k: done)

    assert local.whisper_cpp(Path("a.wav"), Path("model.bin")) == {"text": "שלום", "stop_to_text_s": 0.5}


def test_rewritten_counts_only_words_that_changed_on_screen() -> None:
    """New words and new punctuation are not corrections."""
    assert evaluation.rewritten(["a", "a b", "a, b. c"]) == 0
    assert evaluation.rewritten(["a b c", "a x c d"]) == 2


def test_local_only_run_needs_no_key(library: _FakeLibrary, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The script writes the TinyASR report without a call to a provider."""
    (tmp_path / "a.wav").touch()
    (tmp_path / "a.txt").write_text("שלום API")
    out = tmp_path / "out.json"
    monkeypatch.setattr(evaluation, "ffmpeg", lambda *_: _SILENCE)
    monkeypatch.setattr(evaluation, "run", lambda *_: pytest.fail("called a provider"))
    arguments = [str(tmp_path), "--out", str(out), "--local-only", "--tinyasr", str(tmp_path), "--language", "he"]
    monkeypatch.setattr(sys, "argv", ["eval", *arguments, "--fast"])

    evaluation.main()

    summary = json.loads(out.read_text())["summary"]["local"]
    assert summary["clips"] == 1
    assert summary["tinyasr"]["wer_pct"] == 0
    assert summary["tinyasr"]["rewritten_words_pct"] == 50


def test_library_declares_pointers_for_the_native_handles(monkeypatch: pytest.MonkeyPatch) -> None:
    """A handle declared as an int loses its upper half on 64-bit computers."""

    class _Native:
        """Holds one object for each C function."""

        def __getattr__(self, name: str) -> Any:
            """Create the function on first use and keep it."""
            function = type("Function", (), {})()
            setattr(self, name, function)
            return function

    native = _Native()
    monkeypatch.setattr(local.ctypes, "CDLL", lambda _path: native)
    lib = local._library(Path("lib"))

    assert lib.tinyasr_load_file.restype is ctypes.c_void_p
    assert lib.tinyasr_session_new.restype is ctypes.c_void_p
    assert lib.tinyasr_session_push.argtypes[0] is ctypes.c_void_p
