"""Test the helper process that counts the tokens of open-weight models."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import threading
import time
import weakref
from pathlib import Path
from typing import Any

import pytest

from core.service_gateway.agents import open_tokenizers, token_count, tokenizer_process
from core.service_gateway.agents.open_tokenizers import source_for

_BACKEND = tokenizer_process._BACKEND


def test_the_server_counts_exactly_and_loads_no_open_tokenizer_itself() -> None:
    """The load holds the interpreter lock, so it must not run in the process of the event loop."""
    open_tokenizers._load.cache_clear()
    texts = ["def total(rows):\n    return 12345\n", "שלום עולם", "cut emoji \ud83d"]
    source = source_for("openrouter/deepseek/deepseek-v4-pro")
    assert source is not None
    counted = token_count.count_parts("deepseek-v4-pro", [texts, [], texts[:1]], 60, source=source)
    assert open_tokenizers._load.cache_info().currsize == 0
    own = open_tokenizers.open_tokenizer(source)
    assert counted == [sum(own(text) for text in texts), 0, own(texts[0])]
    open_tokenizers._load.cache_clear()


def test_the_helper_keeps_at_most_two_tokenizers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Chats on many open-weight models do not each keep a tokenizer of up to 200 MB."""
    alive: weakref.WeakSet[Any] = weakref.WeakSet()

    class FakeTokenizer:
        """A tokenizer that counts characters."""

        @classmethod
        def from_str(cls, _content: str) -> FakeTokenizer:
            """Build and record a tokenizer."""
            tokenizer = cls()
            alive.add(tokenizer)
            return tokenizer

        def encode_batch(self, texts: list[str], add_special_tokens: bool) -> list[Any]:
            """Give one id for each character."""
            return [type("Encoding", (), {"ids": list(text)}) for text in texts]

    monkeypatch.setattr(open_tokenizers, "Tokenizer", FakeTokenizer)
    monkeypatch.setattr(open_tokenizers, "rebuild", lambda _packed, _repo: {})
    open_tokenizers._load.cache_clear()
    models = ["glm-5", "deepseek-v4-pro", "phi-4", "qwen3-14b"]
    late = time.monotonic() + 60
    requests = [
        json.dumps({"source": source_for(model), "parts": [["abc"], ["d"]], "deadline": late}).encode()
        for model in models
    ]
    answers = io.BytesIO()
    tokenizer_process.serve(requests, answers)
    try:
        assert [json.loads(line) for line in answers.getvalue().splitlines()] == [{"tokens": [3, 1]}] * 4
        assert len(alive) == 2
    finally:
        open_tokenizers._load.cache_clear()


def test_the_helper_does_not_import_the_app() -> None:
    """The helper starts fast and runs no startup code of the server."""
    script = (
        "import sys, core.service_gateway.agents.tokenizer_process\n"
        "heavy = {'main', 'core.api', 'core.config', 'core.storage', 'dspy', 'fastapi', 'litellm', 'sqlalchemy'}\n"
        "print(sorted(heavy & set(sys.modules)))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", script], cwd=_BACKEND, capture_output=True, text=True, timeout=60, check=False
    )
    assert done.stdout.strip() == "[]", done.stderr


def test_the_helper_ends_with_a_server_that_crashes() -> None:
    """The helper has the server's standard error here, so that pipe closes only when both ended."""
    script = (
        "import os, subprocess\n"
        "from core.service_gateway.agents import tokenizer_process as module\n"
        "from core.service_gateway.agents.open_tokenizers import source_for\n"
        "module.subprocess.DEVNULL = None\n"
        "module.tokenizer_process.count(source_for('deepseek-v4-pro'), [], 60)\n"
        "print('loaded', flush=True)\n"
        "os._exit(1)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", script], cwd=_BACKEND, capture_output=True, text=True, timeout=60, check=False
    )
    assert (done.returncode, done.stdout.strip()) == (1, "loaded"), done.stderr


def test_a_count_that_is_too_long_stops_at_its_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    """The helper does not finish a count that nobody waits for, and then counts for the next chat."""

    def count(text: str) -> int:
        """Count characters, but never end a long text."""
        if text == "long":
            threading.Event().wait()
        return len(text)

    monkeypatch.setattr(tokenizer_process, "open_tokenizer", lambda _source: count)
    now = time.monotonic()
    requests = [
        json.dumps({"source": source_for("glm-5"), "parts": [[text]], "deadline": now + seconds}).encode()
        for text, seconds in (("long", 0.5), ("late", 0), ("short", 60))
    ]
    answers = io.BytesIO()
    tokenizer_process.serve(requests, answers)
    late = {"error": "TimeoutError"}
    assert [json.loads(line) for line in answers.getvalue().splitlines()] == [late, late, {"tokens": [5]}]


# Keeps two tokenizers and writes each load to a file. It loads the first time only when the file "go" exists.
_TWO_TOKENIZERS = """
import json, pathlib, sys, time
folder, loaded = pathlib.Path(sys.argv[1]), []
for line in sys.stdin:
    request = json.loads(line)
    while not (folder / "go").exists():
        time.sleep(0.01)
    name = request["source"][1]
    if name not in loaded:
        with (folder / "loads").open("a") as loads:
            print(name, file=loads)
    loaded = [name, *(other for other in loaded if other != name)][:2]
    late = time.monotonic() >= request["deadline"]
    print(json.dumps({"error": "TimeoutError"} if late else {"tokens": [1] * len(request["parts"])}), flush=True)
"""


def test_chats_on_three_models_that_end_together_all_get_their_count(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A turn needs one load, and a load for a later turn does not unload a tokenizer that no turn used yet."""
    monkeypatch.setattr(tokenizer_process, "_COMMAND", [sys.executable, "-c", _TWO_TOKENIZERS, str(tmp_path)])
    helper = tokenizer_process.TokenizerProcess()
    monkeypatch.setattr(token_count, "tokenizer_process", helper)
    models = ["glm-5", "deepseek-v4-pro", "kimi-k2"]
    parts = [["system"], ["chat"], *([f"tool {index}"] for index in range(10))]
    try:
        # No tokenizer is ready in time. The loads of the first two go on, and the third does not replace them.
        for model in models:
            with pytest.raises(TimeoutError):
                token_count.count_parts(model, parts, 0, source=source_for(model))
        (tmp_path / "go").touch()
        counted = [token_count.count_parts(model, parts, 60, source=source_for(model)) for model in models]
        assert counted == [[1] * len(parts)] * 3
        assert (tmp_path / "loads").read_text().split() == ["glm", "deepseek", "kimi"]
    finally:
        assert helper._process is not None
        helper._process.kill()
