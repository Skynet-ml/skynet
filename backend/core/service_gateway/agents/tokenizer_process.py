"""Count the tokens of open-weight models in one helper process (SKY-1456).

The load of such a tokenizer holds the interpreter lock for up to a second, so
in a thread of the server it would stop every open chat. The helper runs this
module as a script and not with ``multiprocessing``, which would run the
server's main file again, and with it the whole app. It ends when the server
does, also after a crash, because its input then ends. Its error output is
dropped, because an error can hold the text of a prompt.
"""

from __future__ import annotations

import contextlib
import json
import logging
import subprocess
import sys
import threading
from collections.abc import Iterable
from concurrent.futures import Future
from pathlib import Path
from queue import SimpleQueue
from typing import Any

from .open_tokenizers import open_tokenizer

logger = logging.getLogger(__name__)

_BACKEND = Path(__file__).parents[3]
_COMMAND = [sys.executable, "-m", __name__]


def serve(requests: Iterable[bytes], answers: Any) -> None:
    """Answer the requests of the server until its end of the pipe closes.

    This keeps no counter: ``open_tokenizers`` limits how many tokenizers stay loaded.

    Args:
        requests: One JSON object in each line, with a ``model`` and its ``texts``.
        answers: The binary stream for one JSON line for each request.
    """
    for line in requests:
        request = json.loads(line)
        try:
            count = open_tokenizer(request["model"])
            answer: dict[str, Any] = {"tokens": [count(text) for text in request["texts"]] if count else None}
        except Exception as error:  # one bad file or text must not end the helper
            answer = {"error": type(error).__name__}
        answers.write(json.dumps(answer).encode() + b"\n")
        answers.flush()


class TokenizerProcess:
    """The server's side of the helper process, which starts at the first request."""

    def __init__(self) -> None:
        """Prepare the queue. Nothing starts yet."""
        self._requests: SimpleQueue[tuple[bytes, Future[list[int]]]] = SimpleQueue()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def load(self, model: str, seconds: float) -> None:
        """Wait until the tokenizer of an open-weight model is loaded.

        The load goes on after a ``TimeoutError``, so a later turn finds it ready.

        Args:
            model: The model id.
            seconds: The time to wait.
        """
        self._send(model, []).result(max(0, seconds))

    def count(self, model: str, texts: list[str], seconds: float) -> int:
        """Count the tokens of some texts.

        Args:
            model: The model id.
            texts: The texts.
            seconds: The time to wait.

        Returns:
            The tokens of all texts together.

        Raises:
            TimeoutError: If the time is over.
        """
        future = self._send(model, texts)
        try:
            return sum(future.result(max(0, seconds)))
        except TimeoutError:
            # Nobody reads this answer, so a count that did not start must not delay the next one.
            future.cancel()
            raise

    def _send(self, model: str, texts: list[str]) -> Future[list[int]]:
        """Queue one request for the helper.

        Args:
            model: The model id.
            texts: The texts to count; none only loads the tokenizer.

        Returns:
            The tokens of each text, later.
        """
        with self._lock:
            if self._thread is None:
                # A daemon thread, so a load that still runs does not delay the end of the server.
                self._thread = threading.Thread(target=self._work, name="tokenizer-process", daemon=True)
                self._thread.start()
        future: Future[list[int]] = Future()
        self._requests.put((json.dumps({"model": model, "texts": texts}).encode() + b"\n", future))
        return future

    def _work(self) -> None:
        """Send the requests one by one, and start the helper again when it died."""
        process: subprocess.Popen[bytes] | None = None
        while True:
            line, future = self._requests.get()
            if not future.set_running_or_notify_cancel():
                continue
            try:
                if process is None or process.poll() is not None:
                    process = subprocess.Popen(
                        _COMMAND,
                        cwd=_BACKEND,
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                    )
                answer = _exchange(process, line)
            except Exception as error:
                if process is not None:
                    process.kill()
                    logger.warning("The tokenizer process ended with code %s", process.wait())
                    process = None
                future.set_exception(error)
                continue
            if answer.get("tokens") is None:
                future.set_exception(RuntimeError(f"The tokenizer failed: {answer.get('error')}"))
            else:
                future.set_result(answer["tokens"])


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


tokenizer_process = TokenizerProcess()

if __name__ == "__main__":
    serve(sys.stdin.buffer, sys.stdout.buffer)
