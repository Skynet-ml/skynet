"""Checks of the forked scorer process that the engine tests use."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

from .. import runner
from . import forked_children

_CALL = "calls/000001"


def _box(folder: Path, payload: str) -> None:
    """Write the input of one call.

    Args:
        folder: The box.
        payload: The text of ``input.json``.
    """
    call = folder / _CALL
    call.mkdir(parents=True)
    (call / runner.INPUT_FILE).write_text(payload, encoding="utf-8")


def test_a_timeout_also_ends_the_programs_of_the_scorer(tmp_path: Path) -> None:
    """A program that the scorer started does not stay after the time limit.

    Args:
        tmp_path: The box.
    """
    code = (
        "import pathlib, subprocess\n"
        "def score(candidate):\n"
        "    child = subprocess.Popen(['sleep', '300'])\n"
        "    pathlib.Path('part').write_text(str(child.pid))\n"
        "    pathlib.Path('part').rename('pid')\n"
        "    child.wait()\n"
    )
    _box(tmp_path, json.dumps({"code": code, "candidate": "a"}))
    # Warm the server first, so the short limit is only for the scorer.
    warm = forked_children.process(time.sleep, (0,))
    warm.start()
    warm.join()

    assert not forked_children.score(tmp_path, _CALL, env=dict(os.environ), timeout_seconds=5)

    pid = int(next(tmp_path.rglob("pid")).read_text())
    deadline = time.monotonic() + 20
    while _runs(pid):
        assert time.monotonic() < deadline, "the scorer's program outlived the time limit"
        time.sleep(0.05)


def _runs(pid: int) -> bool:
    """Tell whether a process still runs.

    Args:
        pid: The process id.

    Returns:
        ``False`` when it ended, also when no parent collected it yet.
    """
    state = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False
    ).stdout.strip()
    return bool(state) and not state.startswith("Z")


def test_a_crash_of_the_runner_leaves_its_cause(tmp_path: Path) -> None:
    """The error file tells why a call has no output.

    Args:
        tmp_path: The box.
    """
    _box(tmp_path, "not json")

    assert forked_children.score(tmp_path, _CALL, env=dict(os.environ), timeout_seconds=60)

    assert not (tmp_path / _CALL / runner.OUTPUT_FILE).exists()
    assert "JSONDecodeError" in (tmp_path / _CALL / forked_children.ERROR_FILE).read_text(encoding="utf-8")
