"""Child processes for the black-box tests, forked from a server that already did the imports.

A new interpreter needs 0.1 s of CPU time for the runner and more for the validator, and a test
file starts up to 1500 of them. A forked child is still a process of its own. The server imports
only what the children need, so this module must stay as light as ``safe_exec``.
"""

from __future__ import annotations

import contextlib
import multiprocessing
import os
import signal
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from core.service_gateway import safe_exec
from core.service_gateway.optimization.blackbox import runner

# Windows has no fork server, so there each child is a new interpreter.
_FORKS = "forkserver" in multiprocessing.get_all_start_methods()
_SERVER = multiprocessing.get_context("forkserver") if _FORKS else multiprocessing.get_context("spawn")

Queue = _SERVER.Queue
ERROR_FILE = "stderr.txt"


def preload() -> None:
    """Name the modules that the fork server imports when it starts.

    A pytest process has one fork server list, and other test folders set their own. A call at
    import would replace theirs during collection.
    """
    if _FORKS:
        _SERVER.set_forkserver_preload([safe_exec.__name__, __name__])


def _run_with_environment(environment: dict[str, str], target: Callable[..., None], *args: Any) -> None:
    """Run a target with the environment that its parent chose.

    A forked child has the environment of the server, which is the one of the first test.

    Args:
        environment: The environment variables of the child.
        target: What the child runs.
        *args: The arguments of the target.
    """
    os.environ.clear()
    os.environ.update(environment)
    target(*args)


def process(target: Callable[..., None], args: tuple[Any, ...], env: Mapping[str, str] | None = None) -> Any:
    """Make a child process that is not started yet.

    Args:
        target: A module-level function, which the child imports by name.
        args: Its arguments.
        env: The child's environment, or ``None`` for the one of the current test.

    Returns:
        The process.
    """
    environment = dict(os.environ if env is None else env)
    return _SERVER.Process(target=_run_with_environment, args=(environment, target, *args))


def _score(folder: str, call_dir: str) -> None:
    """Run ``app_runner.py <call_dir>`` in a box folder, with its error output in ``ERROR_FILE``.

    Args:
        folder: The box.
        call_dir: The call's folder, relative to the box.
    """
    # Its own process group, as in a box, so a timeout also ends the programs that the scorer started.
    os.setsid()
    os.chdir(folder)
    with Path(os.devnull).open("r+b") as null, Path(call_dir, ERROR_FILE).open("wb") as errors:
        for stream, target in enumerate((null, null, errors)):
            os.dup2(target.fileno(), stream)
    runner.main([call_dir])


def score(folder: Path, call_dir: str, *, env: Mapping[str, str], timeout_seconds: float) -> bool:
    """Score one call in a child process.

    It does not return the exit code: multiprocessing can report 255 for a good child when threads start others.

    Args:
        folder: The box. ``input.json`` of the call holds the scorer's code.
        call_dir: The call's folder, relative to the box.
        env: The box's environment.
        timeout_seconds: Longest time that the call may run.

    Returns:
        Whether the child ended in time. If not, it and its programs were killed.
    """
    child = process(_score, (str(folder), call_dir), env)
    child.start()
    child.join(timeout_seconds)
    ended = child.exitcode is not None
    if not ended:
        # The child has no group of its own in its first moments.
        with contextlib.suppress(ProcessLookupError):
            os.killpg(child.pid, signal.SIGKILL)
        child.kill()
        child.join()
    child.close()
    return ended
