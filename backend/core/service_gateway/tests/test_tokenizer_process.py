"""Test the helper process that counts the tokens of open-weight models."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import threading
import time
import weakref
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from core.platform_compat import IS_WINDOWS
from core.service_gateway.agents import open_tokenizers, token_count, tokenizer_check, tokenizer_process
from core.service_gateway.agents.open_tokenizers import Source, source_for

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


@pytest.mark.skipif(IS_WINDOWS, reason="needs fork; the windows tests below prove this for Windows")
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


# Runs the real helper as on Windows. Its counter holds the interpreter lock for 40 seconds on the text "held". That is
# longer than each test waits, but it ends, so a test that fails leaves no process.
_ON_WINDOWS = """
import faulthandler, os, pathlib, signal, sys, time
from core.service_gateway.agents import tokenizer_process as module
module.IS_WINDOWS = True
for owner, name in ((os, "fork"), (signal, "SIGALRM"), (signal, "setitimer")):
    if hasattr(owner, name):
        delattr(owner, name)
if "no-own-end" in sys.argv:
    faulthandler.dump_traceback_later = lambda *args, **kwargs: None
real, names = module.open_tokenizer, set()
def open_tokenizer(source):
    if "slow-load" in sys.argv and source.name not in names:
        time.sleep(1.5)
    names.add(source.name)
    with pathlib.Path(sys.argv[1]).open("a") as opened:
        print(source.name, file=opened)
    count = real(source)
    def count_or_fail(text):
        if text == "held":
            pathlib.Path(sys.argv[1] + ".held").touch()
            sys.setswitchinterval(1000)
            end = time.monotonic() + 40
            while time.monotonic() < end:
                pass
        if text == "panic":
            raise BaseException
        return count(text)
    return count_or_fail
module.open_tokenizer = open_tokenizer
module.serve(sys.stdin.buffer, sys.stdout.buffer)
"""


@pytest.fixture(
    params=[
        pytest.param(
            "windows", marks=[pytest.mark.windows, pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")]
        ),
        pytest.param("simulated", marks=pytest.mark.skipif(IS_WINDOWS, reason="the windows case is the real one")),
    ]
)
def windows_helper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tokenizer_process.TokenizerProcess]:
    """Give the server's side of a helper that works as on Windows. It writes what it opens to ``opened``."""
    monkeypatch.setattr(tokenizer_process, "IS_WINDOWS", True)
    monkeypatch.setattr(tokenizer_process, "_COMMAND", [sys.executable, "-c", _ON_WINDOWS, str(tmp_path / "opened")])
    helper = tokenizer_process.TokenizerProcess()
    yield helper
    if helper._process is not None:
        tokenizer_process.kill_tree(helper._process)
        helper._process.wait()


@pytest.mark.windows
@pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")
def test_windows_counts_with_the_real_command() -> None:
    """The command of the app itself, with no test code in the helper, starts and counts on Windows."""
    helper = tokenizer_process.TokenizerProcess()
    source = source_for("glm-5")
    assert source is not None
    try:
        assert helper.count(source, [["hello"]], 60) == [1]
    finally:
        assert helper._process is not None
        tokenizer_process.kill_tree(helper._process)


def test_windows_counts_the_same(windows_helper: tokenizer_process.TokenizerProcess) -> None:
    """The numbers are what Linux and macOS give for the same texts."""
    texts = ["def total(rows):\n    return 12345\n", "שלום עולם, זה טקסט בעברית.\r\n", "cut emoji \ud83d"]
    for model, tokens in (("deepseek-v4-pro", [11, 15, 4]), ("glm-5", [10, 29, 3])):
        source = source_for(model)
        assert source is not None
        assert windows_helper.count(source, [[text] for text in texts], 60) == tokens
        assert windows_helper.count(source, [texts, []], 60) == [sum(tokens), 0]


def test_windows_ends_a_count_at_its_deadline(
    windows_helper: tokenizer_process.TokenizerProcess, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server ends the stuck helper, and the next one loads the tokenizer before a turn asks for it."""
    # Else the helper's own timer would hide a server that does not end it.
    monkeypatch.setattr(tokenizer_process, "_COMMAND", [*tokenizer_process._COMMAND, "no-own-end"])
    source = source_for("glm-5")
    assert source is not None
    assert windows_helper.count(source, [["hello"]], 60) == [1]
    stuck = windows_helper._process
    assert stuck is not None
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        windows_helper.count(source, [["held"]], 1)
    assert time.monotonic() - started < 5
    stuck.wait(20)

    # Not a turn: wait only until the worker has finished with the late request.
    while windows_helper._unanswered:
        assert time.monotonic() - started < 60
        time.sleep(0.05)
    # Each of the two counts asks for the load and then the count. The fifth is the load in the next helper.
    assert (tmp_path / "opened").read_text().split() == ["glm"] * 5
    ready = threading.Event()
    assert windows_helper.count(source, [["hello"]], 60, ready) == [1]
    assert ready.is_set()
    assert windows_helper._process is not stuck


def test_windows_keeps_the_helper_after_a_count(windows_helper: tokenizer_process.TokenizerProcess) -> None:
    """The timer that ends the helper stops with its count. Else most turns would load the tokenizer again."""
    source = source_for("glm-5")
    assert source is not None
    assert windows_helper.count(source, [["hello"]], 60) == [1]
    process = windows_helper._process
    assert process is not None
    assert windows_helper.count(source, [["hello"]], 2) == [1]
    with pytest.raises(subprocess.TimeoutExpired):
        process.wait(4)


def test_windows_finishes_a_load_after_the_deadline(
    windows_helper: tokenizer_process.TokenizerProcess, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a count ends its helper. Else a computer that loads slowly would never count."""
    monkeypatch.setattr(tokenizer_process, "_COMMAND", [*tokenizer_process._COMMAND, "slow-load"])
    first, second = source_for("deepseek-v4-pro"), source_for("glm-5")
    assert first is not None
    assert second is not None
    assert windows_helper.count(first, [["hello"]], 60) == [1]
    process = windows_helper._process
    with pytest.raises(TimeoutError):
        windows_helper.count(second, [["hello"]], 0.5)
    assert windows_helper.count(second, [["hello"]], 60) == [1]
    assert windows_helper._process is process


# A server that crashes in a count of three seconds. The helper gets its standard error.
_CRASH_IN_A_COUNT = """
import json, os, pathlib, sys, threading, time
from core.service_gateway.agents import tokenizer_process as module
from core.service_gateway.agents.open_tokenizers import source_for
module.IS_WINDOWS = True
module._COMMAND = json.loads(sys.argv[1])
module.subprocess.DEVNULL = None
helper, source = module.TokenizerProcess(), source_for("glm-5")
helper.count(source, [["hello"]], 60)
threading.Thread(target=helper.count, args=(source, [["held"]], 3), daemon=True).start()
while not pathlib.Path(sys.argv[2]).exists():
    time.sleep(0.01)
os._exit(7)
"""


@pytest.mark.usefixtures("windows_helper")
def test_windows_ends_a_count_whose_server_crashed(tmp_path: Path) -> None:
    """No server is left to end the helper, so it ends itself, even when the count holds the interpreter lock."""
    command = json.dumps(tokenizer_process._COMMAND)
    started = time.monotonic()
    # The helper has the server's standard error, so this returns only when both ended.
    done = subprocess.run(
        [sys.executable, "-c", _CRASH_IN_A_COUNT, command, str(tmp_path / "opened.held")],
        cwd=_BACKEND,
        capture_output=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 7, done.stderr
    assert time.monotonic() - started < 30


def test_windows_keeps_the_helper_after_a_panic(windows_helper: tokenizer_process.TokenizerProcess) -> None:
    """A panic of the library is no ``Exception``. It costs one count, and not the loaded tokenizers."""
    source = source_for("glm-5")
    assert source is not None
    assert windows_helper.count(source, [["hello"]], 60) == [1]
    process = windows_helper._process
    with pytest.raises(RuntimeError, match="BaseException"):
        windows_helper.count(source, [["panic"]], 60)
    assert windows_helper.count(source, [["hello"]], 60) == [1]
    assert windows_helper._process is process


def test_windows_opens_no_downloaded_tokenizer(
    windows_helper: tokenizer_process.TokenizerProcess, tmp_path: Path
) -> None:
    """Windows gives the helper no memory limit, so a file that nobody read is refused before it opens."""
    with pytest.raises(RuntimeError, match="NotImplementedError"):
        windows_helper.count(Source("stored", "0" * 64, "maker/new"), [["hello"]], 60)
    assert not (tmp_path / "opened").exists()


@pytest.mark.parametrize(
    "simulated",
    [
        pytest.param(
            False, marks=[pytest.mark.windows, pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")]
        ),
        True,
    ],
    ids=["windows", "simulated"],
)
def test_the_check_of_a_downloaded_file_does_not_run_on_windows(
    simulated: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """It stops with a clear message before it opens the file, because it cannot limit itself."""
    if simulated:
        monkeypatch.setattr(tokenizer_check, "resource", None)
    with pytest.raises(SystemExit, match="does not run on Windows"):
        tokenizer_check.main(str(tmp_path / "missing.json"), str(tmp_path / "missing.json"))
