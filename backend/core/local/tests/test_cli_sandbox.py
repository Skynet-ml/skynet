"""Tests for the ``sandbox-exec`` profile around a CLI that works for a run. They start a real sandbox with a fake CLI."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from core.config import settings
from core.local import cli_sandbox

# Tries each "read <path>" or "write <path>" argument and prints the ones that worked.
_FAKE = """#!/bin/sh
while [ $# -gt 1 ]; do
    case "$1" in
        read) /bin/cat "$2" > /dev/null 2>&1 && echo "read $2" ;;
        write) (echo changed >> "$2") 2> /dev/null && echo "write $2" ;;
    esac
    shift 2
done
"""
_TURN = "-the-turn"

macos = pytest.mark.skipif(sys.platform != "darwin", reason="needs macOS sandbox-exec")


@pytest.fixture
def mac(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Build a home folder with the user's files, and a run's folders beside it.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Moves the home folder and Skynet's own folders.

    Returns:
        The folder that holds everything.
    """
    root = tmp_path.resolve()
    for name in (
        "home/.claude/settings.json",
        "home/.claude/CLAUDE.md",
        "home/.claude/history.jsonl",
        "home/.claude/projects/-other/chat.jsonl",
        f"home/.claude/projects/{_TURN}/turn.jsonl",
        "home/.codex/auth.json",
        "home/.ssh/id_test",
        "home/Documents/notes.txt",
        "skynet/runs/metric.py",
        "logs/run.log",
        "repository/hidden_metric.py",
        "work/candidate.py",
        "temp/file",
    ):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("text\n")
    program = root / "home/tools/fake/cli"
    program.parent.mkdir(parents=True)
    program.write_text(_FAKE)
    program.chmod(0o755)
    (root / "launcher").mkdir()
    monkeypatch.setenv("HOME", str(root / "home"))
    monkeypatch.setattr(settings, "local_state_dir", str(root / "skynet"))
    monkeypatch.setattr(settings, "logs_dir", str(root / "logs"))
    return root


def _launcher(mac: Path) -> Path:
    """Write the launcher of a Claude Code turn on the fake CLI.

    Args:
        mac: The folder of the ``mac`` fixture.

    Returns:
        The launcher.
    """
    program = mac / "home/tools/fake/cli"
    profile = cli_sandbox.turn_profile(
        "claude-code",
        program,
        workspace=mac / "work",
        temp=mac / "temp",
        env={},
        port=9,
        transcript=_TURN,
        closed=[mac / "repository"],
    )
    return cli_sandbox.write_launcher(mac / "launcher", [str(program)], profile)


@macos
def test_the_cli_reaches_the_turn_and_none_of_the_users_or_runs_other_files(mac: Path) -> None:
    """The agent cannot read a hidden metric or the user's chats, and cannot change the user's setup.

    Args:
        mac: The home folder and the run's folders.
    """
    allowed = [
        ("read", "work/candidate.py"),
        ("write", "work/candidate.py"),
        ("write", "temp/file"),
        ("write", f"home/.claude/projects/{_TURN}/turn.jsonl"),
        ("read", "home/.claude/settings.json"),
        ("read", "home/.claude/CLAUDE.md"),
    ]
    refused = [
        ("read", "repository/hidden_metric.py"),
        ("write", "repository/hidden_metric.py"),
        ("read", "skynet/runs/metric.py"),
        ("write", "skynet/runs/metric.py"),
        ("read", "logs/run.log"),
        ("read", "home/.claude/projects/-other/chat.jsonl"),
        ("write", "home/.claude/projects/-other/chat.jsonl"),
        ("read", "home/.claude/history.jsonl"),
        ("write", "home/.claude/settings.json"),
        ("write", "home/.claude/CLAUDE.md"),
        ("read", "home/.codex/auth.json"),
        ("read", "home/.ssh/id_test"),
        ("read", "home/Documents/notes.txt"),
    ]
    words = [word for action, name in [*allowed, *refused] for word in (action, str(mac / name))]
    done = subprocess.run([str(_launcher(mac)), *words], capture_output=True, text=True, timeout=30, check=False)
    assert done.stdout.splitlines() == [f"{action} {mac / name}" for action, name in allowed], done.stderr


def test_an_added_opencode_account_opens_only_its_sign_in(mac: Path) -> None:
    """The profile opens the account's folder but not its chats, and closes the first account's sign-in.

    Args:
        mac: The folder of the ``mac`` fixture.
    """
    data = mac / "skynet/cli-accounts/opencode/work/opencode"
    data.mkdir(parents=True)

    def rules(sign_in: Path | None) -> list[str]:
        """Write the profile of a turn.

        Args:
            sign_in: The account's data folder.

        Returns:
            Its lines.
        """
        return cli_sandbox.turn_profile(
            "opencode",
            mac / "home/tools/fake/cli",
            workspace=mac / "work",
            temp=mac / "temp",
            env={},
            port=9,
            sign_in_folder=sign_in,
        ).splitlines()

    added = [line for line in rules(data) if line not in rules(None)]
    first = mac / "home/.local/share/opencode/auth.json"
    closed = next(at for at, line in enumerate(added) if line.startswith("(deny") and str(first) in line)
    opened = next(at for at, line in enumerate(added) if line.startswith("(allow") and f'"{data}/auth.json"' in line)
    chats = next(at for at, line in enumerate(added) if line.startswith("(deny") and f'"{data}/storage"' in line)
    assert closed < opened < chats
    assert not any(
        line.startswith("(allow file-read-data") and str(data.parent.parent) in line and str(data) not in line
        for line in added
    )


@macos
def test_a_link_in_the_workspace_opens_no_closed_file(mac: Path) -> None:
    """A link in the workspace does not open the closed repository.

    Args:
        mac: The home folder and the run's folders.
    """
    (mac / "work/link.py").symlink_to(mac / "repository/hidden_metric.py")
    done = subprocess.run(
        [str(_launcher(mac)), "read", str(mac / "work/link.py")],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.stdout == ""


@macos
def test_a_profile_that_does_not_load_starts_no_cli(mac: Path) -> None:
    """With a profile that macOS refuses, the CLI does not run at all.

    Args:
        mac: The home folder and the run's folders.
    """
    launcher = _launcher(mac)
    (mac / "launcher/profile.sb").write_text("(version 1)\n(allow no-such-operation)\n")
    done = subprocess.run(
        [str(launcher), "write", str(mac / "work/candidate.py")],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode != 0
    assert (mac / "work/candidate.py").read_text() == "text\n"


def test_a_mac_without_the_sandbox_gets_no_launcher(mac: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without ``sandbox-exec`` the turn fails, and no launcher runs the CLI in the open.

    Args:
        mac: The home folder and the run's folders.
        monkeypatch: Takes the program away.
    """
    monkeypatch.setattr(cli_sandbox, "SANDBOX_EXEC", mac / "missing")
    with pytest.raises(cli_sandbox.CliSandboxError, match="no sandbox-exec"):
        _launcher(mac)
    assert list((mac / "launcher").iterdir()) == []


def test_windows_refuses_a_cli_step_before_it_starts(mac: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With no sandbox there is no profile and no launcher, so the CLI has nothing to start from.

    Args:
        mac: The home folder and the run's folders.
        monkeypatch: Simulates Windows.
    """

    def no_process(*_args: object, **_kwargs: object) -> None:
        """Refuse each process."""
        raise AssertionError("a process started")

    monkeypatch.setattr(cli_sandbox, "IS_WINDOWS", True)
    monkeypatch.setattr(subprocess, "Popen", no_process)
    # A ``sandbox-exec`` from elsewhere must not count as protection.
    monkeypatch.setattr(cli_sandbox, "SANDBOX_EXEC", Path(sys.executable))
    with pytest.raises(cli_sandbox.CliSandboxError, match="not available on Windows yet"):
        _launcher(mac)
    with pytest.raises(cli_sandbox.CliSandboxError, match="not available on Windows yet"):
        cli_sandbox.write_launcher(mac / "launcher", ["cli.exe"], "(version 1)")
    assert not (mac / "launcher").exists() or not list((mac / "launcher").iterdir())
