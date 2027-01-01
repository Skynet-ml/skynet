"""Compare live Soniox dictation with the current Whisper dictation.

Reads a folder of ``<name>.wav`` clips, each with its true text in ``<name>.txt``.
Soniox gets each clip at speaking speed, as a microphone would send it. Whisper
gets the whole clip when the speech ends, as the composer sends it today. The
keys come from the app settings and are never printed.

Run from ``backend/``::

    .venv/bin/python -m scripts.eval_live_transcription <folder> --out results.json

``--tinyasr`` and ``--whisper-cpp`` add engines that run on this computer. With
``--local-only`` the clips go to no provider and the script needs no key.
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import re
import statistics
import subprocess
import time
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import websockets

from core.api.routers.transcription import (
    _SONIOX_MODEL,
    _SONIOX_STREAM_URL,
    _openrouter_transcribe,
    _soniox_browser_key,
)
from core.config import settings
from scripts.local_transcription import TinyAsr, whisper_cpp

_RATE = 16_000
_CHUNK_S = 0.1


def words(text: str) -> list[str]:
    """Split text into comparable words: no case, punctuation or Hebrew vowel points."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))
    # Hebrew writes abbreviations with an inner quote mark; removing it keeps one word.
    plain = re.sub(r"(?<=\w)['\"’׳״](?=\w)", "", plain)
    return re.findall(r"\w+", plain)


def edits(truth: list[str], heard: list[str]) -> int:
    """Return the Levenshtein distance between two sequences."""
    row = list(range(len(heard) + 1))
    for i, want in enumerate(truth, 1):
        previous, row[0] = row[0], i
        for j, got in enumerate(heard, 1):
            previous, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, previous + (want != got))
    return row[-1]


def ffmpeg(clip: Path, *output: str) -> bytes:
    """Convert a clip to mono 16 kHz with the given output options."""
    command = ["ffmpeg", "-v", "error", "-i", str(clip), "-ac", "1", "-ar", str(_RATE), *output, "pipe:1"]
    return subprocess.run(command, check=True, capture_output=True).stdout


async def whisper(client: httpx.AsyncClient, clip: Path, key: str) -> dict[str, Any]:
    """Send the whole clip to Whisper and time the answer.

    Args:
        client: Open HTTP client, so the time excludes a first connection.
        clip: The clip to send.
        key: OpenRouter key.

    Returns:
        The text and the wait after the speech ends.
    """
    audio = ffmpeg(clip, "-c:a", "libopus", "-b:a", "32k", "-f", "webm")
    start = time.perf_counter()
    text = await _openrouter_transcribe(client, audio, "take.webm", key)
    return {"text": text, "stop_to_text_s": time.perf_counter() - start}


async def soniox(client: httpx.AsyncClient, clip: Path, key: str, hints: list[str]) -> dict[str, Any]:
    """Stream the clip at speaking speed with a browser key and time each token.

    Args:
        client: HTTP client that issues the browser key.
        clip: The clip to stream.
        key: The platform's Soniox key.
        hints: Languages the speaker can use.

    Returns:
        The text, connect time, the lag of each new word and the wait after the speech ends.
    """
    audio = ffmpeg(clip, "-f", "s16le")
    size = int(_RATE * _CHUNK_S) * 2
    opened = time.perf_counter()
    browser_key = await _soniox_browser_key(client, key)
    # A browser cannot set headers on a WebSocket, so the key goes in the protocol list.
    protocols = [websockets.Subprotocol("soniox-api-key"), websockets.Subprotocol(browser_key)]
    async with websockets.connect(_SONIOX_STREAM_URL, subprotocols=protocols) as ws:
        config = {
            "model": _SONIOX_MODEL,
            "audio_format": "pcm_s16le",
            "sample_rate": _RATE,
            "num_channels": 1,
            "language_hints": hints,
        }
        await ws.send(json.dumps(config))
        connect_s = time.perf_counter() - opened
        start = time.perf_counter()
        stopped = 0.0

        async def speak() -> None:
            """Send one chunk when a microphone would have recorded it."""
            nonlocal stopped
            for n, at in enumerate(range(0, len(audio), size), 1):
                await asyncio.sleep(max(0.0, start + n * _CHUNK_S - time.perf_counter()))
                await ws.send(audio[at : at + size])
            stopped = time.perf_counter()
            await ws.send("")

        sender = asyncio.create_task(speak())
        final, lags, first_s, shown_ms, live_updates = "", [], None, 0, 0
        async for raw in ws:
            now = time.perf_counter() - start
            message = json.loads(raw)
            if message.get("error_code"):
                sender.cancel()
                raise RuntimeError(f"soniox stream: {message['error_code']} {message.get('error_type')}")
            tokens = [t for t in message.get("tokens", []) if t.get("text", "").strip("<>") not in {"end", "fin"}]
            final += "".join(t["text"] for t in tokens if t["is_final"])
            fresh = [t["end_ms"] for t in tokens if t.get("end_ms", 0) > shown_ms]
            if fresh:
                first_s = now if first_s is None else first_s
                live_updates += not stopped
                lags += [now - end / 1000 for end in fresh]
                shown_ms = max(fresh)
            if message.get("finished"):
                break
        await sender
        return {
            "text": final,
            "connect_s": connect_s,
            "first_text_s": first_s,
            "word_lags_s": lags,
            "live_updates": live_updates,
            "stop_to_text_s": time.perf_counter() - stopped,
        }


def rewritten(texts: list[str]) -> int:
    """Count the words that were on screen and then changed or moved.

    Args:
        texts: Every version of one take's text, in order.

    Returns:
        The number of words after the first difference, added up over all versions.
    """
    total = 0
    for before, after in itertools.pairwise([words(text) for text in texts]):
        same = sum(1 for _ in itertools.takewhile(lambda pair: pair[0] == pair[1], zip(before, after, strict=False)))
        total += len(before) - same
    return total


def summary(rows: list[dict[str, Any]], name: str) -> dict[str, Any]:
    """Combine one provider's clips into error rates and times.

    Args:
        rows: Result rows that hold the provider.
        name: Provider key inside each row.

    Returns:
        Word and character error rates in percent, and times in seconds.
    """
    pairs = [(words(r["truth"]), words(r[name]["text"])) for r in rows]
    characters = [("".join(a), "".join(b)) for a, b in pairs]
    waits = [r[name]["stop_to_text_s"] for r in rows]
    result: dict[str, Any] = {
        "wer_pct": 100 * sum(edits(a, b) for a, b in pairs) / sum(len(a) for a, _ in pairs),
        "cer_pct": 100 * sum(edits(list(a), list(b)) for a, b in characters) / sum(len(a) for a, _ in characters),
        "stop_to_text_median_s": statistics.median(waits),
        "stop_to_text_max_s": max(waits),
    }
    lags = sorted(lag for r in rows for lag in r[name].get("word_lags_s", []))
    if lags:
        result["word_lag_median_s"] = statistics.median(lags)
        result["word_lag_p95_s"] = lags[int(0.95 * (len(lags) - 1))]
        result["connect_median_s"] = statistics.median(r[name]["connect_s"] for r in rows)
        result["live_updates_median"] = statistics.median(r[name]["live_updates"] for r in rows)
    firsts = [r[name]["first_word_lag_s"] for r in rows if r[name].get("first_word_lag_s") is not None]
    if firsts:
        result["first_word_lag_median_s"] = statistics.median(firsts)
    if "live_texts" in rows[0][name]:
        audio_s = sum(r[name]["audio_s"] for r in rows)
        spoken = sum(len(words(r[name]["text"])) for r in rows)
        result["rewritten_words_pct"] = 100 * sum(rewritten(r[name]["live_texts"]) for r in rows) / max(spoken, 1)
        result["real_time_factor"] = sum(r[name]["busy_s"] for r in rows) / audio_s
        result["cpu_pct_of_one_core"] = 100 * sum(r[name]["cpu_s"] for r in rows) / audio_s
    return {k: round(v, 3) for k, v in result.items()}


def run_local(clips: list[tuple[Path, str]], engines: dict[str, Callable[[Path], dict[str, Any]]]) -> dict[str, Any]:
    """Run every clip through the engines on this computer, one at a time.

    Args:
        clips: Each clip with its true text.
        engines: Each engine's name and the function that transcribes one clip.

    Returns:
        The summary and one row per clip.
    """
    rows = [
        {"clip": clip.name, "truth": truth} | {name: engine(clip) for name, engine in engines.items()}
        for clip, truth in clips
    ]
    return {"summary": {"clips": len(rows)} | {name: summary(rows, name) for name in engines}, "rows": rows}


async def run(clips: list[tuple[Path, str]], hints: list[str]) -> dict[str, Any]:
    """Run every clip through both providers, one at a time.

    Args:
        clips: Each clip with its true text.
        hints: Languages the speaker can use.

    Returns:
        The summary and one row per clip.
    """
    if not settings.soniox_api_key or not settings.transcription_api_key:
        raise SystemExit("Set SONIOX_API_KEY and TRANSCRIPTION_API_KEY first.")
    soniox_key = settings.soniox_api_key.get_secret_value()
    whisper_key = settings.transcription_api_key.get_secret_value()
    rows: list[dict[str, Any]] = []
    failures: list[str] = []
    async with httpx.AsyncClient(timeout=120) as client:
        # Open both connections first; the app keeps them open between takes.
        await client.get("https://openrouter.ai/api/v1/models")
        await _soniox_browser_key(client, soniox_key)
        for clip, truth in clips:
            try:
                live = await soniox(client, clip, soniox_key, hints)
                batch = await whisper(client, clip, whisper_key)
            except (RuntimeError, httpx.HTTPError, websockets.WebSocketException) as err:
                failures.append(f"{clip.name}: {type(err).__name__}: {err}")
                continue
            rows.append({"clip": clip.name, "truth": truth, "soniox": live, "whisper": batch})
    if not rows:
        raise SystemExit("\n".join(["No clip finished.", *failures]))
    report: dict[str, Any] = {"clips": len(rows), "failures": failures}
    report |= {name: summary(rows, name) for name in ("soniox", "whisper")}
    return {"summary": report, "rows": rows}


def main() -> None:
    """Parse the command line and run the comparison."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--hints", default="he,en")
    parser.add_argument("--tinyasr", type=Path, help="folder with libtinyasr.dylib, silero_vad.onnx and .tzf models")
    parser.add_argument(
        "--language", help="the one language of the clips for the local engines; whisper.cpp can detect it"
    )
    parser.add_argument("--fast", action="store_true", help="send audio to TinyASR without waiting; measures no lag")
    parser.add_argument("--whisper-cpp", type=Path, help="GGML model for whisper-cli")
    parser.add_argument("--local-only", action="store_true", help="skip Soniox and hosted Whisper")
    args = parser.parse_args()
    if args.tinyasr and not args.language:
        parser.error("--tinyasr needs --language")
    engines: dict[str, Callable[[Path], dict[str, Any]]] = {}
    if args.tinyasr:
        tiny = TinyAsr(args.tinyasr, args.language)
        engines["tinyasr"] = lambda clip: tiny.transcribe(ffmpeg(clip, "-f", "s16le"), live=not args.fast)
    if args.whisper_cpp:
        engines["whisper_cpp"] = lambda clip: whisper_cpp(clip, args.whisper_cpp, args.language or "auto")
    if args.local_only and not engines:
        parser.error("--local-only needs --tinyasr or --whisper-cpp")
    clips = [(clip, clip.with_suffix(".txt").read_text().strip()) for clip in sorted(args.folder.glob("*.wav"))]
    result: dict[str, Any] = {"summary": {}, "rows": []}
    if not args.local_only:
        result = asyncio.run(run(clips, args.hints.split(",")))
    if engines:
        local = run_local(clips, engines)
        result = {"summary": result["summary"] | {"local": local["summary"]}, "rows": result["rows"] + local["rows"]}
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=1))
    print(json.dumps(result["summary"], ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
