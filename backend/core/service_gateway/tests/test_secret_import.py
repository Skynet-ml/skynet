"""Tests for saving a Mac command's output as a secret that the agent never sees."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from core.api.errors import DomainError
from core.service_gateway.agents.generalist import _needs_approval, chat_rule_allowed
from core.service_gateway.agents.host_shell import HostCommandRunner
from core.service_gateway.agents.secret_import import (
    SAVE_SECRET_FROM_COMMAND_TOOL,
    checked_save_hosts,
    save_secret_tool,
)

on_mac = pytest.mark.skipif(sys.platform != "darwin" or not Path("/bin/zsh").exists(), reason="needs macOS zsh")

VALUE = "s3cr3t-value-9f2c"


@pytest.fixture
def runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HostCommandRunner:
    """Make a runner whose shell setup prints noise to standard output.

    Args:
        tmp_path: Pytest's temporary directory.
        monkeypatch: Pytest's patcher.

    Returns:
        The runner.
    """
    home = tmp_path / "home"
    home.mkdir()
    (home / ".zshrc").write_text("echo RC-NOISE\n", encoding="utf-8")
    folder = tmp_path / "folder"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("ZDOTDIR", str(home))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    return HostCommandRunner(folder)


def no_hosts(name: str) -> tuple[str, ...]:
    """Report that the named secret has no hosts yet.

    Args:
        name: The secret's name.

    Returns:
        No hosts.
    """
    return ()


def recorder(saved: list[Any]) -> Callable[[str, str, list[str], Sequence[str]], bool]:
    """Build a save callback that records ``(name, value, hosts)`` and saves.

    Args:
        saved: The list that receives each save.

    Returns:
        The callback.
    """

    def save(name: str, value: str, hosts: list[str], _current: Sequence[str]) -> bool:
        """Record one save.

        Args:
            name: The secret's name.
            value: The value.
            hosts: The new hosts.
            _current: The hosts the tool read.

        Returns:
            True: the save went through.
        """
        saved.append((name, value, hosts))
        return True

    return save


def call(tool: Any, checked: tuple[str, ...] | None = (), **kwargs: Any) -> Any:
    """Run the tool's coroutine with the hosts that the approval gate checked.

    Args:
        tool: The dspy tool.
        checked: The checked hosts, or ``None`` for a call that the gate did not check.
        **kwargs: The call's arguments.

    Returns:
        The tool's result.
    """
    token = checked_save_hosts.set(checked)
    try:
        return asyncio.run(tool.func(**kwargs))
    finally:
        checked_save_hosts.reset(token)


@on_mac
def test_the_value_is_saved_and_never_returned(runner: HostCommandRunner) -> None:
    """Check that only the command's own output is saved, and the result holds no value."""
    saved: list[tuple[str, str, list[str]]] = []
    tool = save_secret_tool(runner, recorder(saved), no_hosts)
    result = call(tool, ("api.example.com",), name="MY_KEY", command=f"printf '%s\\n' {VALUE}", host="api.example.com")
    assert saved == [("MY_KEY", VALUE, ["api.example.com"])]
    assert result == {"name": "MY_KEY", "status": "saved", "bytes": len(VALUE), "host": "api.example.com"}
    assert VALUE not in json.dumps(result)


@on_mac
def test_the_value_goes_through_a_pipe_not_a_file(runner: HostCommandRunner) -> None:
    """Check that the command writes its value to a pipe, so no other command can read it from a file."""
    saved: list[tuple[str, str, list[str]]] = []
    tool = save_secret_tool(runner, recorder(saved), no_hosts)
    call(tool, name="MY_KEY", command="if [ -p /dev/stdout ]; then printf piped; else printf file; fi", host="")
    assert saved == [("MY_KEY", "piped", [])]


@on_mac
@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("", ["a.example.com", "b.example.com"]),
        ("new.example.com", ["a.example.com", "b.example.com", "new.example.com"]),
    ],
)
def test_a_new_value_keeps_the_hosts_that_the_secret_has(
    runner: HostCommandRunner, host: str, expected: list[str]
) -> None:
    """Check that a re-import keeps the approved hosts, and adds a new host to them."""
    saved: list[tuple[str, str, list[str]]] = []
    asked: list[str] = []

    def hosts_of(name: str) -> list[str]:
        """Return the saved secret's current hosts.

        Args:
            name: The secret's name.

        Returns:
            Two approved hosts.
        """
        asked.append(name)
        return ["a.example.com", "b.example.com"]

    tool = save_secret_tool(runner, recorder(saved), hosts_of)
    call(tool, tuple(expected), name="MY_KEY", command=f"printf %s {VALUE}", host=host)
    assert saved == [("MY_KEY", VALUE, expected)]
    assert asked == ["MY_KEY"]


@on_mac
@pytest.mark.parametrize(
    ("checked", "saves"), [(("b.example.com", "a.example.com"), True), (("a.example.com",), False)]
)
def test_the_save_uses_only_the_hosts_that_the_gate_checked(
    runner: HostCommandRunner, checked: tuple[str, ...], saves: bool
) -> None:
    """Check that a host added after the approval check stops the save, and the same hosts in any order save."""
    saved: list[tuple[str, str, list[str]]] = []
    tool = save_secret_tool(runner, recorder(saved), lambda name: ["a.example.com", "b.example.com"])
    result = call(tool, checked, name="MY_KEY", command=f"printf %s {VALUE}", host="")
    assert bool(saved) is saves
    assert result["status"] == ("saved" if saves else "not_saved")
    assert VALUE not in json.dumps(result)


@on_mac
def test_a_failed_command_that_printed_a_value_returns_no_error_output(runner: HostCommandRunner) -> None:
    """Check that a failure after output gives the exit code only: the errors can hold the value in another form."""
    saved: list[Any] = []
    tool = save_secret_tool(runner, recorder(saved), no_hosts)
    result = call(tool, name="MY_KEY", command=f"echo {VALUE}; echo '\"{VALUE[::-1]}\"' >&2; exit 3")
    assert saved == []
    assert result["status"] == "not_saved"
    assert result["exit_code"] == 3
    assert "stderr" not in result
    assert VALUE[::-1] not in json.dumps(result)


@on_mac
def test_a_failed_command_that_printed_nothing_returns_its_error_output(runner: HostCommandRunner) -> None:
    """Check that a command with no output gives its error output, so the agent can fix the command."""
    result = call(
        save_secret_tool(runner, recorder([]), no_hosts), name="MY_KEY", command="echo 'no such secret' >&2; exit 4"
    )
    assert result["exit_code"] == 4
    assert result["stderr"] == "no such secret"


@on_mac
def test_empty_output_saves_nothing(runner: HostCommandRunner) -> None:
    """Check that a command that prints nothing saves nothing."""
    saved: list[Any] = []
    result = call(save_secret_tool(runner, recorder(saved), no_hosts), name="MY_KEY", command="true")
    assert saved == []
    assert result["reason"] == "The command printed nothing."


@on_mac
def test_a_store_refusal_is_reported(runner: HostCommandRunner) -> None:
    """Check that a store error becomes a result, not a crash."""

    def refuse(*_: Any) -> bool:
        """Refuse the save as a full store does.

        Raises:
            DomainError: Always.
        """
        raise DomainError("secrets.limit_reached", status=422, limit=200)

    result = call(save_secret_tool(runner, refuse, no_hosts), name="MY_KEY", command=f"echo {VALUE}")
    assert result["status"] == "not_saved"
    assert "secrets.limit_reached" in result["reason"]


def test_a_bad_name_or_host_runs_nothing(tmp_path: Path) -> None:
    """Check that the arguments are checked before the command runs."""
    marker = tmp_path / "ran"
    tool = save_secret_tool(HostCommandRunner(tmp_path), lambda *_: pytest.fail("saved"), no_hosts)
    assert call(tool, name="1BAD", command=f"touch {marker}").startswith("Error: not saved. name")
    assert call(tool, name="OK", command=f"touch {marker}", host="https://x").startswith("Error: not saved. host")
    assert not marker.exists()


def test_a_scratch_command_that_names_a_user_folder_does_not_run(tmp_path: Path) -> None:
    """Check that a chat with no folder cannot read the user's files through this tool."""
    tool = save_secret_tool(
        HostCommandRunner(tmp_path), lambda *_: pytest.fail("saved"), no_hosts, scratch_root=tmp_path
    )
    result = call(tool, name="OK", command="cat ~/Documents/key.txt")
    assert result.startswith("Error: the command did not run.")


@on_mac
def test_a_store_that_sees_new_hosts_saves_nothing(runner: HostCommandRunner) -> None:
    """Check that a host change between the tool's read and the store's write stops the save."""
    seen: list[tuple[list[str], Sequence[str]]] = []

    def changed(_name: str, _value: str, hosts: list[str], current: Sequence[str]) -> bool:
        """Refuse the save as the store does when the hosts changed.

        Args:
            _name: The secret's name.
            _value: The value.
            hosts: The new hosts.
            current: The hosts the tool read.

        Returns:
            False: the hosts changed.
        """
        seen.append((hosts, current))
        return False

    tool = save_secret_tool(runner, changed, lambda name: ["a.example.com"])
    result = call(tool, ("a.example.com",), name="MY_KEY", command=f"printf %s {VALUE}")
    assert seen == [(["a.example.com"], ["a.example.com"])]
    assert result["status"] == "not_saved"
    assert "hosts changed" in result["reason"]


def test_a_call_that_the_gate_did_not_check_runs_nothing(tmp_path: Path) -> None:
    """Check that the tool refuses, and runs no command, when no approval check set the hosts."""
    marker = tmp_path / "ran"
    tool = save_secret_tool(HostCommandRunner(tmp_path), lambda *_: pytest.fail("saved"), no_hosts)
    result = call(tool, None, name="OK", command=f"touch {marker}")
    assert result.startswith("Error: not saved.")
    assert not marker.exists()


def test_the_trust_mode_gates_the_tool() -> None:
    """Check that Ask mode asks, Auto-review reviews, Yolo runs, and no chat rule covers it."""
    assert _needs_approval(SAVE_SECRET_FROM_COMMAND_TOOL, "supervised")
    assert not _needs_approval(SAVE_SECRET_FROM_COMMAND_TOOL, "auto")
    assert not _needs_approval(SAVE_SECRET_FROM_COMMAND_TOOL, "full_access")
    assert not chat_rule_allowed(SAVE_SECRET_FROM_COMMAND_TOOL)
