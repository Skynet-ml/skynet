"""Share the marks, the junction maker and the cloud folder maker of the tests that need real Windows."""

from __future__ import annotations

import contextlib
import ctypes
import ntpath
import os
import subprocess
from collections.abc import Callable, Generator
from ctypes import wintypes
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, TypeVar

import pytest

from core import safe_paths
from core.platform_compat import IS_WINDOWS, msvcrt

# The Windows error for a symbolic link without the right to make one.
_NO_PRIVILEGE = 1314
# Values from cfapi.h.
_IN_SYNC = 0x1
_DEHYDRATE = 0x2
_NO_ON_DEMAND_ROOT = 0x2
_HYDRATION_FULL = 2
_POPULATION_ALWAYS_FULL = 3
_Test = TypeVar("_Test", bound=Callable[..., object])


class _SyncRegistration(ctypes.Structure):
    """``CF_SYNC_REGISTRATION``: the name of a cloud program."""

    _fields_ = [
        ("StructSize", wintypes.ULONG),
        ("ProviderName", wintypes.LPCWSTR),
        ("ProviderVersion", wintypes.LPCWSTR),
        ("SyncRootIdentity", ctypes.c_void_p),
        ("SyncRootIdentityLength", wintypes.DWORD),
        ("FileIdentity", ctypes.c_void_p),
        ("FileIdentityLength", wintypes.DWORD),
        ("ProviderId", ctypes.c_uint32 * 4),
    ]


class _SyncPolicies(ctypes.Structure):
    """``CF_SYNC_POLICIES``: how Windows gets the files of a cloud folder."""

    _fields_ = [
        ("StructSize", wintypes.ULONG),
        ("Hydration", wintypes.USHORT),
        ("HydrationModifier", wintypes.USHORT),
        ("Population", wintypes.USHORT),
        ("PopulationModifier", wintypes.USHORT),
        ("InSync", wintypes.ULONG),
        ("HardLink", wintypes.ULONG),
        ("PlaceholderManagement", wintypes.ULONG),
    ]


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
        return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=0x410, st_reparse_tag=0xA000_0003)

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


@contextlib.contextmanager
def cloud_folder(root: Path, kept: list[Path], cloud_only: list[Path]) -> Generator[None]:
    """Make a folder a cloud folder as OneDrive does, with no program that can download, and skip where Windows cannot.

    Args:
        root: The folder. Afterwards it is a normal folder again.
        kept: Entries below it that become cloud entries and keep their content on the disk.
        cloud_only: Files below it that become cloud files and lose their content on the disk.

    Yields:
        Nothing, while the cloud folder exists.
    """
    try:
        api = ctypes.WinDLL("cldapi.dll")  # ty: ignore[missing-attribute]
    except OSError:
        pytest.skip("this Windows has no Cloud Files API (cldapi.dll)")
    api.CfRegisterSyncRoot.argtypes = [
        wintypes.LPCWSTR,
        ctypes.POINTER(_SyncRegistration),
        ctypes.POINTER(_SyncPolicies),
        ctypes.c_int,
    ]
    api.CfConvertToPlaceholder.argtypes = [
        wintypes.HANDLE,
        ctypes.c_char_p,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    api.CfUnregisterSyncRoot.argtypes = [wintypes.LPCWSTR]
    registration = _SyncRegistration(ctypes.sizeof(_SyncRegistration), "SkynetTest", "1")
    policies = _SyncPolicies(ctypes.sizeof(_SyncPolicies), _HYDRATION_FULL, 0, _POPULATION_ALWAYS_FULL)
    result = api.CfRegisterSyncRoot(str(root), ctypes.byref(registration), ctypes.byref(policies), _NO_ON_DEMAND_ROOT)
    if result < 0:
        pytest.skip(f"the Cloud Files API makes no cloud folder here (0x{result & 0xFFFF_FFFF:08X})")
    try:
        for path in (*kept, *cloud_only):
            flags = _IN_SYNC | (_DEHYDRATE if path in cloud_only else 0)
            # Windows wants a handle that nobody shares when it takes the content away.
            opened = safe_paths._open_path(str(path), safe_paths._GENERIC_READ | safe_paths._GENERIC_WRITE, 0)
            try:
                handle = msvcrt.get_osfhandle(opened)  # ty: ignore[missing-union-attribute]
                result = api.CfConvertToPlaceholder(handle, b"id", 2, flags, None, None)
            finally:
                os.close(opened)
            assert result >= 0, f"{path.name}: 0x{result & 0xFFFF_FFFF:08X}"
        yield
    finally:
        api.CfUnregisterSyncRoot(str(root))


@contextlib.contextmanager
def placeholder_mode(mode: int) -> Generator[None]:
    """Choose if Windows shows this process that a file is a cloud file.

    Args:
        mode: 1 to hide it, or 2 to show it.

    Yields:
        Nothing, while the mode is set.
    """
    choose = ctypes.WinDLL("ntdll").RtlSetProcessPlaceholderCompatibilityMode  # ty: ignore[missing-attribute]
    choose.argtypes = [ctypes.c_byte]
    choose.restype = ctypes.c_byte
    before = choose(mode)
    assert before >= 0
    try:
        yield
    finally:
        choose(before)
