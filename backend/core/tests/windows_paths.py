"""Share the marks and the junction maker of the tests that need real Windows."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

import pytest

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
