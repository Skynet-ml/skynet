"""Tests that the backend loads on Windows, which has no ``fcntl``, ``pty``, ``resource`` or ``termios``."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).parents[2]
_MODULES = (
    "core.platform_compat",
    "core.config",
    "orphan_worker_guard",
    "core.local.cli_update",
    "core.local.terminal",
    "core.local.cli_model_route",
    "core.local.local_mcp",
    "core.local.vault_key",
    "core.local.cli_reaper",
    "core.local.cli_schema_check",
    "core.local.keychain",
    "core.worker.local_folder",
    "core.service_gateway.optimization.blackbox.harness_bridge",
    "core.service_gateway.optimization.blackbox.harnesses.fabric",
    "core.service_gateway.optimization.blackbox.harnesses.base",
    "core.service_gateway.agents.command_groups",
    "core.service_gateway.agents.tokenizer_process",
    "core.service_gateway.agents.tokenizer_check",
    "core.service_gateway.agents.apply_patch",
    "core.service_gateway.agents.os_sandbox",
    "core.api.app",
)
# Loads every module and shows each failure, not only the first one.
_IMPORT_ALL = """
import importlib, sys, traceback
failed = []
for name in sys.argv[1:]:
    try:
        importlib.import_module(name)
    except Exception:
        traceback.print_exc()
        failed.append(name)
sys.exit(f"these modules did not load: {failed}" if failed else 0)
"""
# Takes the Unix-only names away from Skynet's own modules. The libraries keep the modules, because on Unix they take
# their Unix code. The standard library and ``platformdirs``, which imports ``os.getuid`` on Linux, must
# load before the names of ``os`` and ``signal`` go.
_HIDE_UNIX = """
import asyncio, builtins, ctypes, multiprocessing.util, os, shutil, signal, socketserver, subprocess, sys, tempfile
import platformdirs
real_import, real_library = builtins.__import__, ctypes.CDLL
def without_unix(name, globals=None, locals=None, fromlist=(), level=0):
    owner = str((globals or {}).get("__name__"))
    if name in {"fcntl", "pty", "resource", "termios"} and owner.startswith(("core.", "orphan_worker_guard")):
        raise ModuleNotFoundError(f"No module named {name!r}", name=name)
    return real_import(name, globals, locals, fromlist, level)
class Library(real_library):
    def __init__(self, name, *args, **kwargs):
        if name is None:
            raise TypeError("Windows gives no library for None")
        super().__init__(name, *args, **kwargs)
builtins.__import__, ctypes.CDLL = without_unix, Library
for name in ("O_CLOEXEC", "O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK", "WNOHANG", "fork", "geteuid", "getuid", "killpg"):
    delattr(os, name)
on_windows = {"SIGABRT", "SIGFPE", "SIGILL", "SIGINT", "SIGSEGV", "SIGTERM"}
for name in dir(signal):
    if name.startswith("SIG") and name[3] != "_" and name not in on_windows:
        delattr(signal, name)
import core.platform_compat
core.platform_compat.IS_WINDOWS = True
"""


def _import_all(prelude: str = "") -> None:
    """Load every module in a fresh interpreter.

    Args:
        prelude: Code that runs first.
    """
    done = subprocess.run(
        [sys.executable, "-c", prelude + _IMPORT_ALL, *_MODULES],
        cwd=_BACKEND,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="needs real Windows")
def test_backend_loads_on_windows() -> None:
    """Load the settings, the API and each module that used a Unix-only name."""
    _import_all()


@pytest.mark.skipif(sys.platform == "win32", reason="the test above does the real check")
def test_backend_loads_without_the_unix_names() -> None:
    """Load the same modules on Unix with the names of Unix hidden, so a new direct use fails here first."""
    _import_all(_HIDE_UNIX)
