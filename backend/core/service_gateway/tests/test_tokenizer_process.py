"""Test the helper process that counts the tokens of open-weight models."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import weakref
from typing import Any

import pytest

from core.service_gateway.agents import open_tokenizers, token_count, tokenizer_process

_BACKEND = tokenizer_process._BACKEND


def test_the_server_counts_exactly_and_loads_no_open_tokenizer_itself() -> None:
    """The load holds the interpreter lock, so it must not run in the process of the event loop."""
    open_tokenizers._load.cache_clear()
    count = token_count.token_counter("openrouter/deepseek/deepseek-v4-pro", 60)
    texts = ["def total(rows):\n    return 12345\n", "שלום עולם", "cut emoji \ud83d"]
    counted = count(texts)
    assert open_tokenizers._load.cache_info().currsize == 0
    own = open_tokenizers.open_tokenizer("deepseek-v4-pro")
    assert own is not None
    assert counted == sum(own(text) for text in texts)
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
    requests = [json.dumps({"model": model, "texts": ["abc", "d"]}).encode() for model in models]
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
        "module.subprocess.DEVNULL = None\n"
        "module.tokenizer_process.load('deepseek-v4-pro', 60)\n"
        "print('loaded', flush=True)\n"
        "os._exit(1)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", script], cwd=_BACKEND, capture_output=True, text=True, timeout=60, check=False
    )
    assert (done.returncode, done.stdout.strip()) == (1, "loaded"), done.stderr
