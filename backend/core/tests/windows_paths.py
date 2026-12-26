"""Share the marks and the junction maker of the tests that need real Windows."""

from __future__ import annotations

import ctypes
import ntpath
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, TypeVar

import pytest

from core import safe_paths
from core.platform_compat import IS_WINDOWS

# The Windows error for a symbolic link without the right to make one.
_NO_PRIVILEGE = 1314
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

    monkeypatch.setattr(safe_paths, "os", SimpleNamespace(**{**vars(os), "lstat": lstat}))


def short_name(path: Path) -> str:
    """Give the short name that the disk made for an entry, and skip the test on a disk that makes none.

    Args:
        path: The entry.

    Returns:
        The short name, such as ``GIT~1``.
    """
    buffer = ctypes.create_unicode_buffer(1024)
    ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, 1024)  # ty: ignore[missing-attribute]
    short = ntpath.basename(buffer.value)
    if "~" not in short:
        pytest.skip("this disk makes no short names")
    return short


def make_server_link(monkeypatch: pytest.MonkeyPatch, link: Path, *modules: ModuleType) -> None:
    """Make a link to a server, and fail the test when Python follows it.

    On another system than Windows a dead link stands for it, and ``check_links`` of the modules refuses it.

    Args:
        monkeypatch: Restores Python after the test.
        link: The path of the link.
        modules: The modules under test that import ``check_links``.
    """

    def is_below(path: object) -> bool:
        """Tell if a path is the link or goes through it.

        Args:
            path: A path, or an open file.

        Returns:
            True for such a path.
        """
        return isinstance(path, str | Path) and (Path(path) == link or link in Path(path).parents)

    def refuse(path: str | Path) -> None:
        """Stand in for ``check_links``.

        Args:
            path: The path.

        Raises:
            OSError: When the path is the link or goes through it.
        """
        if is_below(path):
            raise OSError("a link to a server")

    def guard(real: Callable[..., Any]) -> Callable[..., Any]:
        """Wrap a function that follows links.

        Args:
            real: The function.

        Returns:
            The function that fails the test for the link.
        """

        def call(path: Any = ".", *args: Any, **options: Any) -> Any:
            """Fail for the link, and call the real function for another path.

            Args:
                path: The path.
                *args: Passed on.
                **options: Passed on.

            Returns:
                The real result.
            """
            if is_below(path) and options.get("follow_symlinks", True):
                pytest.fail("A look followed the link to the server")
            return real(path, *args, **options)

        return call

    if IS_WINDOWS:
        try:
            # The name never resolves, so no login leaves the computer when a test fails.
            os.symlink("\\\\skynet-test.invalid\\share", link, target_is_directory=True)  # noqa: PTH211
        except OSError as exc:
            if getattr(exc, "winerror", None) == _NO_PRIVILEGE:
                pytest.skip("a symbolic link needs admin rights or Developer Mode")
            raise
    else:
        link.symlink_to("/skynet-test.invalid/share")
        for module in modules:
            monkeypatch.setattr(module, "check_links", refuse)
    for name in ("stat", "scandir", "listdir"):
        monkeypatch.setattr(os, name, guard(getattr(os, name)))
    monkeypatch.setattr(os.path, "realpath", guard(os.path.realpath))
