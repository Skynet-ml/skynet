"""Share the marks and the junction maker of the tests that need real Windows."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import TypeVar

import pytest

from core import safe_paths
from core.platform_compat import IS_WINDOWS

_Test = TypeVar("_Test", bound=Callable[..., object])


def on_windows(test: _Test) -> _Test:
    """Give a test the ``windows`` marker, and skip it on another system.

    Args:
        test: The test function.

    Returns:
        The marked function.
    """
    return pytest.mark.windows(pytest.mark.skipif(not IS_WINDOWS, reason="needs real Windows")(test))


def make_junction(junction: Path, folder: Path) -> None:
    """Make a junction, which needs no admin rights.

    Args:
        junction: The path of the junction.
        folder: The folder it leads to.
    """
    subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(folder)], check=True, stdout=subprocess.DEVNULL)


def act_as_junction(monkeypatch: pytest.MonkeyPatch, junction: Path) -> None:
    """Make ``lstat`` in ``safe_paths`` show a plain folder as Windows shows a junction: a folder, not a link.

    Args:
        monkeypatch: Restores ``safe_paths`` after the test.
        junction: The folder.
    """

    def lstat(path: str | Path) -> SimpleNamespace | os.stat_result:
        """Give the real result, with the reparse attribute for the one folder.

        Args:
            path: The path.

        Returns:
            The result.
        """
        info = os.lstat(path)
        if Path(path) != junction:
            return info
        return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=0x410)

    monkeypatch.setattr(safe_paths, "os", SimpleNamespace(lstat=lstat))
