"""Count the tokens of open-weight models in one helper process (SKY-1456).

The load of such a tokenizer holds the interpreter lock for up to a second, so
in a thread of the server it would stop every open chat. The helper runs this
module as a script and not with ``multiprocessing``, which would run the
server's main file again, and with it the whole app. It ends when the server
does, also after a crash, because its input then ends. Only a load or a count
that runs at that time goes on first, and a count has its deadline. Its error
output is dropped, because an error can hold the text of a prompt.

Nothing can stop a tokenizer inside a long text, and no cut of a text keeps the
count of every vendor's tokenizer. So the helper counts in a fork of itself,
which has the loaded tokenizer and ends at the deadline.

Windows has no fork. There the helper counts in itself, and the server ends the
helper at the deadline and starts the next one. When the server crashed, the
helper ends itself one second after the deadline.
"""

from __future__ import annotations

import contextlib
import faulthandler
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from queue import SimpleQueue
from typing import Any

from ...platform_compat import IS_WINDOWS, kill_tree, new_group_kwargs, resource
from .open_tokenizers import _LOADED_TOKENIZERS, Source, open_tokenizer

logger = logging.getLogger(__name__)

_BACKEND = Path(__file__).parents[3]
_COMMAND = [sys.executable, "-m", __name__]

# The memory that a count with a downloaded tokenizer can add. Nobody at Skynet read that file.
_STORED_COUNT_BYTES = 1 << 30


def serve(requests: Iterable[bytes], answers: Any) -> None:
    """Answer the requests of the server until its end of the pipe closes.

    This keeps no counter: ``open_tokenizers`` limits how many tokenizers stay loaded.

    Args:
        requests: One JSON object in each line, with a ``source``, its ``parts`` and the ``deadline``.
        answers: The binary stream for one JSON line for each request.
    """
    for line in requests:
        request = json.loads(line)
        try:
            source = Source(*request["source"])
            if IS_WINDOWS and source.kind == "stored":
                # No memory limit exists here for a file that nobody at Skynet read. Only the hosted servers store them.
                raise NotImplementedError
            count = open_tokenizer(source)
            # Every process of a computer reads the same monotonic clock.
            seconds = request["deadline"] - time.monotonic()
            memory = _STORED_COUNT_BYTES if source.kind == "stored" else None
            if IS_WINDOWS:
                answer = _count_here(count, request["parts"], seconds)
            else:
                answer = _count_in_fork(count, request["parts"], seconds, memory)
        except Exception as error:  # one bad file or text must not end the helper
            answer = {"error": type(error).__name__}
        answers.write(json.dumps(answer).encode() + b"\n")
        answers.flush()


def _limit_memory(added: int) -> None:
    """Limit how much this process can grow. Only Linux, where the servers run, keeps such a limit.

    Args:
        added: The bytes that it can add to what it has now.
    """
    if sys.platform == "linux":
        pages = int(Path("/proc/self/statm").read_text(encoding="ascii").split()[0])
        limit = pages * os.sysconf("SC_PAGE_SIZE") + added
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))


def _count_here(count: Callable[[str], int], parts: list[list[str]], seconds: float) -> dict[str, Any]:
    """Count the parts in this process, for Windows. The server ends the process when the time is over.

    A panic of the tokenizer library is not an ``Exception``. It must not end the helper, which has no fork here.

    Args:
        count: The counter of a loaded tokenizer.
        parts: The texts of each part.
        seconds: The time for the count.

    Returns:
        The ``tokens`` of each part, or an ``error``, which is ``TimeoutError`` when no time is left.
    """
    if seconds <= 0:
        return {"error": TimeoutError.__name__}
    # A server that crashed cannot end this process. This timer needs no interpreter lock, so no count can block it.
    # It is a second late, so that a server that still runs acts first.
    faulthandler.dump_traceback_later(seconds + 1, exit=True)
    try:
        return {"tokens": [sum(count(text) for text in texts) for texts in parts]}
    except BaseException as error:
        return {"error": type(error).__name__}
    finally:
        faulthandler.cancel_dump_traceback_later()


def _count_in_fork(
    count: Callable[[str], int], parts: list[list[str]], seconds: float, memory: int | None = None
) -> dict[str, Any]:
    """Count the parts in a fork that ends when the time is over.

    Args:
        count: The counter of a loaded tokenizer.
        parts: The texts of each part.
        seconds: The time for the count.
        memory: The bytes that the count can add, or ``None`` for no limit.

    Returns:
        The ``tokens`` of each part, or the type name of the ``error``.
    """
    if seconds <= 0:
        return {"error": TimeoutError.__name__}
    reader, writer = os.pipe()
    child = os.fork()
    if child == 0:
        try:
            # The default action also ends a tokenizer that runs no Python code.
            signal.signal(signal.SIGALRM, signal.SIG_DFL)
            signal.setitimer(signal.ITIMER_REAL, seconds)
            # The server must see at once when the helper dies, so only the helper holds its pipes.
            os.closerange(0, 2)
            try:
                if memory is not None:
                    _limit_memory(memory)
                answer: dict[str, Any] = {"tokens": [sum(count(text) for text in texts) for texts in parts]}
            except Exception as error:
                answer = {"error": type(error).__name__}
            with os.fdopen(writer, "wb") as pipe:
                pipe.write(json.dumps(answer).encode())
        finally:
            os._exit(0)
    os.close(writer)
    with os.fdopen(reader, "rb") as pipe:
        counted = pipe.read()
    _, status = os.waitpid(child, 0)
    if os.WIFSIGNALED(status):
        stopped = os.WTERMSIG(status) == signal.SIGALRM
        return {"error": TimeoutError.__name__ if stopped else ChildProcessError.__name__}
    return json.loads(counted)


@dataclass(eq=False)
class _Request:
    """One turn's texts.

    Attributes:
        source: The tokenizer to use.
        parts: The texts of each part.
        deadline: When the turn stops waiting, on the monotonic clock.
        answer: The tokens of each part, later.
    """

    source: Source
    parts: list[list[str]]
    deadline: float
    answer: Future[list[int]] = field(default_factory=Future)


class TokenizerProcess:
    """The server's side of the helper process, which starts at the first request."""

    def __init__(self) -> None:
        """Prepare the queue. Nothing starts yet."""
        self._requests: SimpleQueue[_Request] = SimpleQueue()
        self._lock = threading.Lock()
        self._unanswered = 0
        self._thread: threading.Thread | None = None
        self._process: subprocess.Popen[bytes] | None = None
        # The tokenizers that the helper keeps, the last used one last, and whether each one gave a turn its count.
        self._loaded: dict[Source, bool] = {}

    def count(
        self, source: Source, parts: list[list[str]], seconds: float, ready: threading.Event | None = None
    ) -> list[int]:
        """Count the tokens of a turn's parts, in one request, so the turn needs at most one load.

        A load goes on after a ``TimeoutError``, so a later turn finds the tokenizer ready.

        Args:
            source: The tokenizer of an open-weight model.
            parts: The texts of each part.
            seconds: The time to wait.
            ready: Set when the count starts at once with a loaded tokenizer.
                Then only the length of the texts can make it too slow.

        Returns:
            The tokens of each part.

        Raises:
            TimeoutError: If the time is over.
        """
        request = _Request(source, parts, time.monotonic() + seconds)
        with self._lock:
            if self._thread is None:
                # A daemon thread, so a load that still runs does not delay the end of the server.
                self._thread = threading.Thread(target=self._work, name="tokenizer-process", daemon=True)
                self._thread.start()
            if ready is not None and not self._unanswered and self._alive() and source in self._loaded:
                ready.set()
            self._unanswered += 1
            self._requests.put(request)
        return request.answer.result(max(0, seconds))

    def _alive(self) -> bool:
        """Tell whether the helper runs.

        Returns:
            ``False`` before the first request, and after the helper died.
        """
        return self._process is not None and self._process.poll() is None

    def _work(self) -> None:
        """Send the requests one by one."""
        while True:
            request = self._requests.get()
            tokens: list[int] | None = None
            error: Exception | None = None
            try:
                tokens = self._ask(request)
            except Exception as problem:
                error = problem
            # Before the answer, so the next turn of the same chat finds the helper free.
            with self._lock:
                self._unanswered -= 1
            if tokens is None:
                request.answer.set_exception(error)
            else:
                request.answer.set_result(tokens)

    def _start(self) -> subprocess.Popen[bytes]:
        """Start a helper, which has no tokenizer yet.

        Returns:
            The helper.
        """
        self._loaded = {}
        group: dict[str, Any] = new_group_kwargs() if IS_WINDOWS else {}
        # A type checker cannot see through the extra arguments that this Popen gives bytes.
        process: subprocess.Popen[Any] = subprocess.Popen(
            _COMMAND,
            cwd=_BACKEND,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            **group,
        )
        return process

    def _ask_on_windows(
        self, process: subprocess.Popen[bytes], request: _Request, parts: list[list[str]]
    ) -> dict[str, Any]:
        """Send one request to a helper that cannot stop its own count.

        Args:
            process: The helper.
            request: The request.
            parts: The texts to count, or an empty list for only the load.

        Returns:
            The answer.
        """
        # The load is a request of its own, because it goes on after the deadline and only the count must end.
        load = _line(request, [])
        answer = _exchange(process, load)
        if not parts or "tokens" not in answer:
            return answer
        with contextlib.suppress(TimeoutError):
            return _exchange_in_time(process, _line(request, parts), request.deadline)
        # Load the tokenizer again now. Else a load that uses most of a turn's time would do so in every turn.
        self._process = self._start()
        _exchange(self._process, load)
        return {"error": TimeoutError.__name__}

    def _ask(self, request: _Request) -> list[int]:
        """Send one request to the helper, and start the helper again when it died.

        Args:
            request: The request.

        Returns:
            The tokens of each part.

        Raises:
            TimeoutError: If the time is over.
            RuntimeError: If the tokenizer failed.
        """
        if self._process is None or not self._alive():
            self._process = self._start()
        source = request.source
        parts = request.parts
        if time.monotonic() >= request.deadline:
            # Nobody waits for this count, but the load lets the next turn count. It must not unload a tokenizer that
            # still waits for its own next turn. Else chats on many models would only load, turn after turn.
            full = len(self._loaded) == _LOADED_TOKENIZERS
            if source not in self._loaded and full and not next(iter(self._loaded.values())):
                raise TimeoutError
            parts = []
        try:
            if IS_WINDOWS:
                answer = self._ask_on_windows(self._process, request, parts)
            else:
                answer = _exchange(self._process, _line(request, parts))
        except Exception:
            self._process.kill()
            logger.warning("The tokenizer process ended with code %s", self._process.wait())
            raise
        tokens = answer.get("tokens")
        self._loaded[source] = self._loaded.pop(source, False) or tokens is not None
        if len(self._loaded) > _LOADED_TOKENIZERS:
            del self._loaded[next(iter(self._loaded))]
        if tokens is not None:
            return tokens
        if answer.get("error") == TimeoutError.__name__:
            raise TimeoutError
        raise RuntimeError(f"The tokenizer failed: {answer.get('error')}")


def _line(request: _Request, parts: list[list[str]]) -> bytes:
    """Write a request for the helper.

    Args:
        request: The request.
        parts: The texts to count.

    Returns:
        One JSON line.
    """
    return json.dumps({"source": request.source, "parts": parts, "deadline": request.deadline}).encode() + b"\n"


def _exchange(process: subprocess.Popen[bytes], line: bytes) -> dict[str, Any]:
    """Send one request to the helper and wait for its answer.

    Args:
        process: The helper.
        line: The request.

    Returns:
        The answer.

    Raises:
        ConnectionError: If the helper died.
    """
    assert process.stdin is not None
    assert process.stdout is not None
    try:
        process.stdin.write(line)
        process.stdin.flush()
        answer = process.stdout.readline()
    except OSError:
        answer = b""
    if not answer:
        # The unsent rest of the request would raise again when the stream closes.
        with contextlib.suppress(OSError):
            process.stdin.close()
        raise ConnectionError("The tokenizer process ended")
    return json.loads(answer)


def _exchange_in_time(process: subprocess.Popen[bytes], line: bytes, deadline: float) -> dict[str, Any]:
    """Send one request to the helper, and end the helper when it does not answer in time.

    Args:
        process: The helper, from :func:`new_group_kwargs`.
        line: The request.
        deadline: The end of the time, on the monotonic clock.

    Returns:
        The answer.

    Raises:
        TimeoutError: If the time is over. The helper has ended then.
        ConnectionError: If the helper died before that.
    """
    late = threading.Event()

    def stop() -> None:
        """End the helper, which also ends the wait for its answer."""
        late.set()
        kill_tree(process)

    timer = threading.Timer(max(0, deadline - time.monotonic()), stop)
    timer.daemon = True
    timer.start()
    try:
        return _exchange(process, line)
    finally:
        timer.cancel()
        timer.join()
        # Also when the answer came just as the time ended, because the helper is lost then too.
        if late.is_set():
            process.wait()
            raise TimeoutError


tokenizer_process = TokenizerProcess()

if __name__ == "__main__":
    serve(sys.stdin.buffer, sys.stdout.buffer)
