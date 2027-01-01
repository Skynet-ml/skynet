"""Tests for offline dictation: the model download, the helper process and the local routes.

A small script plays the native helper, and a fake server gives the model files.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from ...config import settings
from ...local import dictation_engine, dictation_models, dictation_worker
from ...local.dictation_models import ModelFile
from ...local.dictation_worker import Transcript
from ..auth import AuthenticatedUser, get_authenticated_user
from ..routers.local_dictation import STREAM_PROTOCOL, create_local_dictation_router

_ORIGIN = "http://127.0.0.1:3000"
_CONFIG = {"audio_format": "pcm_s16le", "sample_rate": 16000, "num_channels": 1}
_CONTENT = {"silero_vad.onnx": b"voice detector" * 500, "he.tzf": b"hebrew model" * 9000}

# Says how much audio came in and which environment the helper sees.
_ECHO = """
import json, os, sys
data = sys.stdin.buffer.read()
seen = [name for name in os.environ if name not in ("LC_CTYPE", "__CF_USER_TEXT_ENCODING")]
text = f"{sys.argv[4]} {sys.argv[5]} {len(data)} {seen}"
print(json.dumps({"tokens": [{"text": text, "is_final": True}, {"text": "", "is_final": False}]}), flush=True)
"""
_CRASH = """
import os
os.read(0, 10)
os.abort()
"""


def _pin(name: str, content: bytes) -> tuple[ModelFile, bytes]:
    """Pack a file and pin it.

    Args:
        name: The unpacked file's name.
        content: The unpacked content.

    Returns:
        The pinned file and its compressed bytes.
    """
    packed = gzip.compress(content, 0)
    return ModelFile(name, len(packed), hashlib.sha256(packed).hexdigest()), packed


@pytest.fixture
def packed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, bytes]:
    """Pin two small files, and return the compressed bytes that the fake server gives.

    Args:
        monkeypatch: Pytest patcher.
        tmp_path: The app's data folder in this test.
    """
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(dictation_models, "_downloads", {})
    pins = {name: _pin(name, content) for name, content in _CONTENT.items()}
    monkeypatch.setattr(dictation_models, "VOICE_DETECTOR", pins["silero_vad.onnx"][0])
    monkeypatch.setattr(dictation_models, "MODELS", {"he": pins["he.tzf"][0]})
    return {f"{name}.gz": data for name, (_, data) in pins.items()}


def _download(answer: Callable[[httpx.Request], httpx.Response]) -> dict[str, Any]:
    """Run the Hebrew download against a fake server and return the state after it.

    Args:
        answer: The fake server.
    """
    download = dictation_models._Download(dictation_models.language_files("he"))
    dictation_models._downloads[dictation_models.MODELS["he"].name] = download
    download.run(httpx.Client(transport=httpx.MockTransport(answer)))
    return dictation_models.status("he")


def _serve(packed: dict[str, bytes]) -> Callable[[httpx.Request], httpx.Response]:
    """Build a server that honors ranges.

    Args:
        packed: The files.
    """

    def _answer(request: httpx.Request) -> httpx.Response:
        """Send the asked part of one file."""
        data = packed[request.url.path.rsplit("/", 1)[1]]
        start = int(request.headers.get("range", "bytes=0-")[6:-1])
        return httpx.Response(206 if start else 200, content=iter([data[start:]]))

    return _answer


def test_a_download_gives_the_pinned_files(packed: dict[str, bytes]) -> None:
    """Both files arrive unpacked, from the pinned revision over HTTPS, and no part file stays."""
    urls: list[str] = []

    def _answer(request: httpx.Request) -> httpx.Response:
        """Note the address and serve the file."""
        urls.append(str(request.url))
        return _serve(packed)(request)

    assert dictation_models.status("he")["model"] == "missing"
    assert _download(_answer)["model"] == "ready"
    assert all(url.startswith(dictation_models._BASE_URL) for url in urls)
    assert dictation_models._BASE_URL.startswith("https://")
    assert dictation_models.MODELS["he"].path.read_bytes() == _CONTENT["he.tzf"]
    assert sorted(p.suffix for p in dictation_models.models_dir().iterdir()) == [".onnx", ".sha256", ".sha256", ".tzf"]


def test_a_file_with_a_wrong_hash_is_dropped_and_a_retry_works(packed: dict[str, bytes]) -> None:
    """A changed file never gets a usable name, and the next download starts clean."""
    changed = packed | {"he.tzf.gz": b"x" * len(packed["he.tzf.gz"])}
    assert _download(_serve(changed))["model"] == "failed"
    assert not dictation_models.MODELS["he"].path.exists()
    assert not list(dictation_models.models_dir().glob("*.part"))
    assert _download(_serve(packed))["model"] == "ready"


def test_a_file_that_is_too_large_is_dropped(packed: dict[str, bytes]) -> None:
    """A server that sends more than the pinned size gets no more disk space."""
    assert _download(_serve(packed | {"silero_vad.onnx.gz": b"x" * 10_000_000}))["model"] == "failed"
    assert not list(dictation_models.models_dir().glob("*.part"))


def test_a_cut_download_continues_where_it_stopped(packed: dict[str, bytes]) -> None:
    """After a cut the next request asks only for the missing bytes."""
    ranges: list[str | None] = []

    def _answer(request: httpx.Request) -> httpx.Response:
        """Cut the first answer for the model in half."""
        whole = _serve(packed)(request)
        if not request.url.path.endswith("he.tzf.gz"):
            return whole
        ranges.append(request.headers.get("range"))
        return httpx.Response(200, content=iter([packed["he.tzf.gz"][:1000]])) if len(ranges) == 1 else whole

    assert _download(_answer)["model"] == "ready"
    assert ranges == [None, "bytes=1000-"]


def test_a_cancelled_download_stops_and_can_continue(packed: dict[str, bytes], monkeypatch: pytest.MonkeyPatch) -> None:
    """Cancel is not a failure, and the next download asks only for the bytes that are not there."""
    ranges: list[str | None] = []
    monkeypatch.setattr(dictation_models, "_CHUNK", 1000)

    def _answer(request: httpx.Request) -> httpx.Response:
        """Cancel after the first piece of the model."""
        ranges.append(request.headers.get("range"))
        data = packed[request.url.path.rsplit("/", 1)[1]]
        if len(ranges) != 2:
            return _serve(packed)(request)

        def _pieces() -> Iterator[bytes]:
            """Give one piece, cancel, then give the rest."""
            yield data[:1000]
            dictation_models.cancel_download("he")
            yield data[1000:]

        return httpx.Response(200, content=_pieces())

    assert _download(_answer)["model"] == "missing"
    assert not dictation_models.MODELS["he"].path.exists()
    assert _download(_answer)["model"] == "ready"
    assert ranges[1] is None
    assert ranges[-1] == "bytes=1000-"


def test_a_removed_model_leaves_no_file(packed: dict[str, bytes]) -> None:
    """The model goes with its note and part file. The voice detector stays, because every language uses it."""
    _download(_serve(packed))
    model = dictation_models.MODELS["he"]
    model.path.with_name(f"{model.path.name}.part").write_bytes(b"old")
    dictation_models.remove("he")
    assert dictation_models.status("he")["model"] == "missing"
    assert sorted(p.suffix for p in dictation_models.models_dir().iterdir()) == [".onnx", ".sha256"]
    dictation_models.remove("he")


def test_a_model_that_downloads_now_is_not_removed(packed: dict[str, bytes]) -> None:
    """The download still writes the files, so the user cancels it first."""
    model = dictation_models.MODELS["he"]
    dictation_models._downloads[model.name] = dictation_models._Download([model])
    with pytest.raises(dictation_models.ModelDownloadError):
        dictation_models.remove("he")


def test_no_connection_fails_and_can_be_tried_again(packed: dict[str, bytes]) -> None:
    """Without a network the state says failed, and a later download works."""

    def _offline(request: httpx.Request) -> httpx.Response:
        """Refuse the connection."""
        raise httpx.ConnectError("offline", request=request)

    assert _download(_offline)["model"] == "failed"
    assert _download(_serve(packed))["model"] == "ready"


def test_a_model_that_changed_on_disk_is_not_used(packed: dict[str, bytes]) -> None:
    """The content is checked again before each take, not only after the download."""
    _download(_serve(packed))
    dictation_models.MODELS["he"].path.write_bytes(b"other")
    assert dictation_models.status("he")["model"] == "missing"


def test_events_become_tokens() -> None:
    """Commits append with a space, a joined word has none, and each update replaces the guess."""
    transcript = Transcript()

    def _word(text: str, **more: Any) -> dict[str, Any]:
        """Build one word of the library."""
        return {"text": text, "start": 0, "end": 1, **more}

    def _tokens(*events: dict[str, Any]) -> list[str]:
        """Return the final and the partial text of one batch."""
        return [token["text"] for token in transcript.tokens(json.dumps(events).encode())]

    assert _tokens({"type": "partial", "open": [_word("hel")], "tail": [_word("lo", join=True)]}) == ["", "hello"]
    assert _tokens({"type": "commit", "words": [_word("hello")]}) == ["hello", ""]
    assert _tokens(
        {"type": "commit", "words": [_word("big"), _word(",", join=True)]},
        {"type": "partial", "open": [], "tail": [_word("world")]},
    ) == [" big,", " world"]
    assert _tokens({"type": "eou"}) == []


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, packed: dict[str, bytes]) -> Iterator[TestClient]:
    """Mount the routes with the Hebrew model ready and a script in place of the native helper.

    Args:
        monkeypatch: Pytest patcher.
        tmp_path: Pytest's temporary folder.
        packed: The pinned files.
    """
    _download(_serve(packed))
    library = tmp_path / "libtinyasr.dylib"
    library.touch()
    monkeypatch.setattr(dictation_engine, "_LIBRARY", library)
    monkeypatch.setattr(dictation_engine, "_keys", {})
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "cors_origins", _ORIGIN)
    app = FastAPI()
    app.include_router(create_local_dictation_router())
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username="local", role="user", groups=()
    )
    with TestClient(app) as test_client:
        yield test_client


def _helper(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, script: str) -> None:
    """Use a script as the helper.

    Args:
        monkeypatch: Pytest patcher.
        tmp_path: The folder for the script.
        script: Its code.
    """
    worker = tmp_path / "worker.py"
    worker.write_text(script, encoding="utf-8")
    monkeypatch.setattr(dictation_engine, "_WORKER", worker)


def _open(client: TestClient, key: str | None = None, origin: str = _ORIGIN) -> Any:
    """Open the stream like the dictation screen.

    Args:
        client: The app.
        key: The key, or ``None`` to ask for one.
        origin: The page's origin.
    """
    key = key or client.post("/local/dictation/start", json={"language": "he"}).json()["api_key"]
    return client.websocket_connect("/local/dictation/stream", [STREAM_PROTOCOL, key], headers={"origin": origin})


def test_a_take_returns_its_text(client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """All audio reaches the helper, and the helper sees none of the backend's environment."""
    monkeypatch.setenv("BACKEND_AUTH_SECRET", "secret")
    _helper(monkeypatch, tmp_path, _ECHO)
    with _open(client) as stream:
        stream.send_text(json.dumps(_CONFIG))
        stream.send_bytes(b"\0" * 3200)
        stream.send_bytes(b"\0" * 800)
        stream.send_text("")
        assert stream.receive_json()["tokens"][0]["text"] == "he skip 4000 []"
        assert stream.receive_json() == {"finished": True}
    assert not dictation_engine._takes


def test_a_take_can_keep_its_silence(client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The screen's choice travels with the key to the helper."""
    _helper(monkeypatch, tmp_path, _ECHO)
    start = client.post("/local/dictation/start", json={"language": "he", "skip_silence": False})
    with _open(client, start.json()["api_key"]) as stream:
        stream.send_text(json.dumps(_CONFIG))
        stream.send_text("")
        assert stream.receive_json()["tokens"][0]["text"].startswith("he keep 0")


@pytest.mark.parametrize("silence", ["skip", "keep"])
def test_the_helper_swaps_the_voice_detector_only_to_keep_silence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, silence: str
) -> None:
    """A fake library gets the downloaded detector, or one that hears speech in all audio."""
    detector = tmp_path / "silero_vad.onnx"
    detector.write_bytes(b"downloaded")
    loaded: list[bytes] = []

    class _Library:
        """Reads the detector and then says that the load failed."""

        @staticmethod
        def tinyasr_load_file(model: bytes, voice_detector: bytes, *_: Any) -> None:
            """Note the detector's content."""
            loaded.append(Path(voice_detector.decode()).read_bytes())

    monkeypatch.setattr(dictation_worker, "_library", lambda _: _Library)
    assert dictation_worker.main("library", "model", str(detector), "he", silence) == 1
    assert loaded == [b"downloaded" if silence == "skip" else dictation_worker.speech_everywhere()]


def test_a_crash_of_the_helper_ends_only_the_take(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The screen gets an error while the user still talks, and the next take works."""
    _helper(monkeypatch, tmp_path, _CRASH)
    with _open(client) as stream:
        stream.send_text(json.dumps(_CONFIG))
        stream.send_bytes(b"\0" * 3200)
        assert "error_code" in stream.receive_json()
    _helper(monkeypatch, tmp_path, _ECHO)
    with _open(client) as stream:
        stream.send_text(json.dumps(_CONFIG))
        stream.send_text("")
        assert stream.receive_json()["tokens"][0]["text"].startswith("he skip 0")


def test_a_closed_screen_stops_the_helper(client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A discarded take leaves no process, also when the helper says nothing."""
    _helper(monkeypatch, tmp_path, "import time\ntime.sleep(60)")
    with _open(client) as stream:
        stream.send_text(json.dumps(_CONFIG))
        stream.send_bytes(b"\0" * 3200)
    until = time.monotonic() + 5
    while dictation_engine._takes and time.monotonic() < until:
        time.sleep(0.02)
    assert not dictation_engine._takes


@pytest.mark.parametrize("limit", ["_MAX_TAKES", "_MAX_TAKE_BYTES"])
def test_the_limits_end_a_take(client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, limit: str) -> None:
    """Too many takes at once, or a take that is too long, gets an error."""
    _helper(monkeypatch, tmp_path, _ECHO)
    monkeypatch.setattr(dictation_engine, limit, 0)
    with _open(client) as stream:
        stream.send_text(json.dumps(_CONFIG))
        stream.send_bytes(b"\0" * 3200)
        assert "error_code" in stream.receive_json()


def test_the_stream_needs_a_fresh_key_from_the_app(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A made-up key, a used key, another origin and hosted mode are all refused."""
    _helper(monkeypatch, tmp_path, _ECHO)

    def _refused(*args: Any) -> None:
        """Check that the stream does not open."""
        with pytest.raises(WebSocketDisconnect), _open(client, *args):
            pass

    _refused("made-up")
    _refused(None, "https://evil.example")
    key = client.post("/local/dictation/start", json={"language": "he"}).json()["api_key"]
    with _open(client, key):
        pass
    _refused(key)
    fresh = client.post("/local/dictation/start", json={"language": "he"}).json()["api_key"]
    monkeypatch.setattr(settings, "local_mode", False)
    _refused(fresh)
    assert client.get("/local/dictation?language=he").status_code == 404


def test_the_routes_need_the_signed_in_app(client: TestClient) -> None:
    """Without the app's own login every HTTP route refuses."""
    client.app.dependency_overrides.clear()  # ty: ignore
    answers = [
        client.get("/local/dictation?language=he"),
        client.post("/local/dictation/model", json={"language": "he"}),
        client.post("/local/dictation/model/cancel", json={"language": "he"}),
        client.delete("/local/dictation/model?language=he"),
        client.post("/local/dictation/start", json={"language": "he"}),
    ]
    assert [answer.status_code for answer in answers] == [401] * 5


def test_the_routes_cancel_and_remove_a_model(client: TestClient) -> None:
    """Both answer with the new state, and a model that downloads is cancelled before it is removed."""
    model = dictation_models.MODELS["he"]
    download = dictation_models._downloads[model.name] = dictation_models._Download([model])
    assert client.delete("/local/dictation/model?language=he").status_code == 409
    assert client.post("/local/dictation/model/cancel", json={"language": "he"}).json()["model"] == "downloading"
    assert download.cancelled
    download.running = False
    assert client.delete("/local/dictation/model?language=he").json()["model"] == "missing"
    assert client.delete("/local/dictation/model?language=xx").status_code == 422


def test_a_language_without_a_model_says_so(client: TestClient) -> None:
    """The status names the gap, and no download or take starts."""
    status = client.get("/local/dictation?language=xx").json()
    assert (status["model"], status["languages"]) == ("unsupported", ["he"])
    assert client.post("/local/dictation/model", json={"language": "xx"}).status_code == 422
    assert client.post("/local/dictation/start", json={"language": "xx"}).status_code == 422


def test_a_computer_without_the_library_has_no_dictation(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows has no library, so the screen hides the microphone."""
    monkeypatch.setattr(dictation_engine, "_LIBRARY", Path("/nowhere"))
    assert client.get("/local/dictation?language=he").json()["available"] is False
    assert client.post("/local/dictation/start", json={"language": "he"}).status_code == 404


def test_every_app_language_has_a_pinned_model() -> None:
    """The languages of the app's own screens are all covered."""
    app_languages = [
        "ar",
        "de",
        "en",
        "es",
        "fa",
        "fr",
        "he",
        "hi",
        "it",
        "ja",
        "ko",
        "pt",
        "ru",
        "tr",
        "uk",
        "yue",
        "zh",
    ]
    assert set(app_languages) <= set(dictation_models.MODELS)


def test_a_download_can_start_again_right_after_its_cancel(
    packed: dict[str, bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The new download waits for the cancelled one, because both write the same part files."""
    old = dictation_models._Download(dictation_models.language_files("he"))
    name = dictation_models.MODELS["he"].name
    dictation_models._downloads[name] = old
    ran = threading.Event()
    monkeypatch.setattr(dictation_models._Download, "run", lambda _download: ran.set())
    dictation_models.start_download("he")
    assert dictation_models._downloads[name] is old
    dictation_models.cancel_download("he")
    dictation_models.start_download("he")
    assert dictation_models._downloads[name] is not old
    assert not ran.wait(0.1)
    old.ended.set()
    assert ran.wait(5)
