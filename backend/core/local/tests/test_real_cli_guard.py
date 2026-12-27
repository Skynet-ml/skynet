"""Prove that no backend test can start a real vendor CLI or open a browser.

The refused paths do not exist, so a broken guard gives ``FileNotFoundError`` here and starts nothing.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from .. import claude_code
from ..chat_providers import registry
from ..cli_login_folders import VENDORS
from . import real_cli_guard


@pytest.fixture(autouse=True)
def _forget_blocked() -> Iterator[None]:
    """Forget the starts that these tests cause on purpose.

    Yields:
        Nothing.
    """
    yield
    real_cli_guard.blocked.clear()


@pytest.mark.parametrize("name", sorted(real_cli_guard.VENDOR_CLIS))
def test_a_real_cli_never_starts(name: str) -> None:
    """The guard stops a CLI by its path, behind a wrapper and in asyncio, and remembers it.

    Args:
        name: The CLI.
    """
    path = f"/nonexistent/bin/{name}"
    with pytest.raises(real_cli_guard.RealProgramError):
        subprocess.run([path, "acp"], check=False)
    with pytest.raises(real_cli_guard.RealProgramError):
        subprocess.run(["/nonexistent/env", path], check=False)
    with pytest.raises(real_cli_guard.RealProgramError):
        asyncio.run(asyncio.create_subprocess_exec(path))
    assert real_cli_guard.blocked == [path] * 3


def test_a_browser_never_opens() -> None:
    """Neither a system opener nor the shell line of Python's ``webbrowser`` runs."""
    for command in (["/nonexistent/open", "https://example.test"], ["/bin/sh", "-c", "/nonexistent/osascript"]):
        with pytest.raises(real_cli_guard.RealProgramError):
            subprocess.run(command, check=False)


def test_the_guard_covers_each_cli_of_the_app() -> None:
    """A new provider must join the list. Tests may start only the real Pi."""
    binaries = {binary for provider in registry._load().values() if (binary := getattr(provider, "binary", None))}
    binaries |= {login.binary for login in VENDORS.values()}
    assert "agy" in binaries
    assert binaries - real_cli_guard.VENDOR_CLIS == {"pi"}


def test_the_apps_own_search_finds_only_a_fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """PATH, the install folders and the login shell give no real CLI, and a test's fake one still runs.

    Args:
        tmp_path: Holds the fake CLI and a login profile that names a CLI.
        monkeypatch: Replaces PATH.
    """
    found = [path for name in real_cli_guard.VENDOR_CLIS if (path := claude_code.find_cli(name))]
    # A run can have its own fakes on PATH.
    assert [path for path in found if not real_cli_guard._is_fake(path)] == []
    fake = tmp_path / "agy"
    fake.write_text("#!/bin/sh\necho fake\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    assert claude_code.find_cli("agy") == str(fake)
    assert subprocess.run(["agy"], capture_output=True, text=True, check=True).stdout == "fake\n"
    assert real_cli_guard.blocked == []


def test_the_apps_own_search_starts_no_login_shell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A search for a program that PATH does not have, as each turn of a fake provider makes, reads no profile.

    Args:
        tmp_path: Holds a shell that leaves a mark.
        monkeypatch: Replaces the user's shell.
    """
    shell = tmp_path / "shell"
    shell.write_text(f"#!/bin/sh\ntouch {tmp_path}/started\n", encoding="utf-8")
    shell.chmod(0o755)
    monkeypatch.setenv("SHELL", str(shell))
    assert claude_code.find_cli("no-such-cli") is None
    assert not (tmp_path / "started").exists()


def test_a_folder_with_a_real_cli_keeps_its_other_programs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A shell in a test finds ``git`` in Homebrew's folder, and no ``agy``.

    Args:
        tmp_path: Stands in for Homebrew's folder.
        monkeypatch: Makes the folder count as a real one.
    """
    for name in ("agy", "git"):
        (tmp_path / name).write_text("", encoding="utf-8")
    monkeypatch.setattr(real_cli_guard, "_FAKE_ROOTS", ("/nonexistent",))
    path = real_cli_guard.path_without_clis([str(tmp_path), "/usr/bin"]).split(os.pathsep)
    assert [entry.name for entry in Path(path[0]).iterdir()] == ["git"]
    assert path[1] == "/usr/bin"


@pytest.mark.parametrize("name", sorted(real_cli_guard.VENDOR_CLIS))
def test_the_fixed_install_folders_are_hidden(name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``find_cli`` also looks in folders that are not on PATH, so an empty PATH alone hides no CLI.

    Args:
        name: The CLI.
        tmp_path: The home, with a fake CLI in ``~/.local/bin``.
        monkeypatch: Replaces the home and PATH.
    """
    fake = tmp_path / ".local" / "bin" / name
    fake.parent.mkdir(parents=True)
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin")
    assert claude_code.find_cli(name) is None
    # No other fixed folder is left either, such as Homebrew's.
    assert claude_code.search_path().split(os.pathsep) == ["/usr/bin"]
