"""Check that every box of a chat gets the network of its environment, from the start and while it runs (SKY-1408)."""

from __future__ import annotations

import asyncio
import logging
import re
import threading
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any, cast

import pytest

from core.billing.vercel_usage import SANDBOX_NETWORK_BYTES_CAP
from core.sandbox.environment import ExecResult, NetworkPolicy
from core.service_gateway.agents import attachment_sandbox
from core.service_gateway.agents.attachment_sandbox import (
    CUT_TRIES,
    PLAIN_IDLE_CLOSE_SECONDS,
    SandboxCommandRunner,
)
from core.service_gateway.agents.chat_box_environment import ChatBoxEnvironment
from core.service_gateway.agents.chat_box_hold import HOLD_SECONDS
from core.service_gateway.agents.chat_environment import environment_of_chat
from core.service_gateway.agents.chat_environment_setup import _SCRIPT_PATH
from core.service_gateway.agents.chat_network import BLOCKED_SUBNETS, PACKAGE_MANAGER_HOSTS, NetworkSecret
from core.service_gateway.agents.chat_workspace import WorkspaceError
from core.service_gateway.agents.local_command_runner import CommandSession
from core.service_gateway.tests.chat_repo_rig import RepoChat
from core.service_gateway.tests.chat_shell_box import box_cents, fund, open_holds
from core.service_gateway.tests.test_chat_environment_setup import Rig, hook, run
from core.storage.models import ChatEnvironmentModel

HOSTS = ["*.example.org", "api.example.com"]
CLOSED = NetworkPolicy(disabled=True)
SECRET = NetworkSecret(name="API", header="Authorization", hosts=("api.example.com",), value="Bearer tok-1234567890")
LEVELS = [
    ("none", False, CLOSED),
    ("limited", False, NetworkPolicy(disabled=False, allowed_hosts=("*.example.org", "api.example.com"))),
    ("full", False, NetworkPolicy(disabled=False)),
    ("a level of a newer server", True, CLOSED),
]


def start_long(rig: Rig, runner: SandboxCommandRunner) -> int:
    """Start a command that runs until :func:`end_long`.

    Args:
        rig: The rig.
        runner: The runner.

    Returns:
        Its session id.
    """
    rig.boxes[-1].hangs = "long-command"
    text = str(runner.exec_command("true long-command", yield_time_ms=250, variables=True))
    found = re.search(r"session[^0-9]*(\d+)", text)
    assert found, text
    return int(found[1])


def end_long(rig: Rig, runner: SandboxCommandRunner, session: int) -> None:
    """Let the long command end.

    Args:
        rig: The rig.
        runner: The runner.
        session: The command's session.
    """
    for box in rig.boxes:
        box.hangs = ""
    runner.write_stdin(session, yield_time_ms=5000)


def level_rig(tmp_path: Path, level: str, packages: bool, script: str = "") -> Rig:
    """Store an environment that names hosts at any level.

    Args:
        tmp_path: The test's folder.
        level: The network level.
        packages: Whether it allows the package hosts.
        script: The setup script.

    Returns:
        The rig.
    """
    rig = Rig(tmp_path, script=script)
    rig.edit(network_level=level, allow_package_managers=packages, allowed_hosts=HOSTS)
    return rig


def real_factories(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, dict[str, Any]]]:
    """Open the rig's boxes through the backend's own factories.

    Args:
        rig: The rig.
        monkeypatch: Replaces the provider.

    Returns:
        The spec and the options of each box, in the order of their starts.
    """
    opened: list[tuple[Any, dict[str, Any]]] = []
    open_box, setup = rig.open_box, rig.setup

    def provider(_kind: str, spec: Any, **options: Any) -> Any:
        """Make a box from the spec that the provider gets.

        Args:
            _kind: The provider.
            spec: The spec.
            **options: Its options.

        Returns:
            The box.
        """
        opened.append((spec, options))
        policy = NetworkPolicy(disabled=spec.network_disabled, allowed_hosts=spec.allowed_hosts)
        return open_box("box", options.get("snapshot_id"), network=policy)

    monkeypatch.setattr(attachment_sandbox, "create_environment", provider)
    built = attachment_sandbox.environment_setup(
        rig.engine, "alice", partial(environment_of_chat, rig.engine, "alice", "chat-1")
    )
    rig.setup = lambda **changes: setup(**{"factory": built.factory, **changes})  # type: ignore[method-assign]
    cast(Any, rig).open_box = attachment_sandbox._vercel_environment
    return opened


@pytest.mark.parametrize(("level", "packages", "policy"), LEVELS)
def test_each_way_to_open_a_box_uses_the_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, level: str, packages: bool, policy: NetworkPolicy
) -> None:
    """The setup box, a chat from the saved copy and a fresh chat never read the host list on their own."""
    rig = level_rig(tmp_path, level, packages, script="true")
    opened = real_factories(rig, monkeypatch)
    first = rig.runner()
    run(first, "true")
    first.close()
    rig.edit(setup_script="")
    second = rig.runner()
    run(second, "true")
    second.close()

    assert [options.get("snapshot_id") for _spec, options in opened] == [None, "snap-1", None]
    assert [options["headers_in_snapshot"] for _spec, options in opened] == [False, True, True]
    for spec, options in opened:
        assert (spec.network_disabled, spec.allowed_hosts) == (policy.disabled, policy.allowed_hosts)
        assert options["denied_subnets"] == BLOCKED_SUBNETS
    assert open_holds(rig.engine) == 0


@pytest.mark.parametrize(("level", "packages", "policy"), LEVELS)
def test_a_replaced_box_of_a_repository_chat_uses_the_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, level: str, packages: bool, policy: NetworkPolicy
) -> None:
    """A box that starts from the image of the chat's last one gets the same settings, also the secret's header."""
    chat = RepoChat(tmp_path, monkeypatch)
    (tmp_path / "rig").mkdir()
    rig = level_rig(tmp_path / "rig", level, packages)
    chat.runner = chat.open_runner(environment=ChatBoxEnvironment(rig.setup(), lambda: (SECRET,)))
    chat.select("dev")
    chat.run("echo one > repo/new.txt")
    chat.advance(attachment_sandbox.IDLE_CLOSE_SECONDS + 1)
    assert chat.boxes[0].stopped

    assert "one" in chat.run("cat repo/new.txt")

    assert len(chat.boxes) == 2
    assert [options["network"] for options in chat.box_options] == [policy, policy]
    sent = [box.network_policy for box in chat.boxes]
    assert sent[0] == sent[1]
    assert sent[0] is not None
    assert (sent[0].disabled, sent[0].allowed_hosts) == (policy.disabled, policy.allowed_hosts)
    assert bool(sent[0].inject_headers) == (not policy.disabled)


@pytest.mark.parametrize(("level", "packages", "policy"), LEVELS)
def test_an_open_box_follows_the_level(tmp_path: Path, level: str, packages: bool, policy: NetworkPolicy) -> None:
    """A change that only adds access reaches the open box before its next command, with no new sandbox."""
    rig = level_rig(tmp_path, "none", False)
    runner = rig.runner()
    run(runner, "true")

    rig.edit(network_level=level, allow_package_managers=packages)
    text = run(runner, "true")

    assert len(rig.boxes) == 1
    assert rig.boxes[0].network_policy == policy
    assert "restarted the sandbox" not in text
    runner.close()


@pytest.mark.parametrize(("level", "packages", "policy"), [case for case in LEVELS if case[0] != "full"])
def test_a_stricter_level_ends_the_open_connections(
    tmp_path: Path, level: str, packages: bool, policy: NetworkPolicy
) -> None:
    """The firewall checks only new connections, so the old box ends before the next command (NW-l-1)."""
    rig = level_rig(tmp_path, "full", False)
    runner = rig.runner()
    run(runner, "true")
    assert rig.boxes[0].connect("evil.example.net")

    rig.edit(network_level=level, allow_package_managers=packages)
    text = run(runner, "echo ran")

    assert rig.boxes[0].connections == []
    assert len(rig.boxes) == 2
    assert rig.options[1]["network"] == policy
    assert not rig.boxes[1].connect("evil.example.net")
    assert "restarted the sandbox" in text
    assert "ran" in text
    assert "restarted the sandbox" not in run(runner, "true")
    runner.close()
    assert open_holds(rig.engine) == 0


def test_a_removed_host_ends_its_open_connection(tmp_path: Path) -> None:
    """One host less is a stricter network too, and a host that the user adds back does not save the old box."""
    rig = level_rig(tmp_path, "limited", False)
    runner = rig.runner()
    run(runner, "true")
    assert rig.boxes[0].connect("api.example.com")
    session = start_long(rig, runner)

    rig.edit(allowed_hosts=["*.example.org"])
    runner._on_timer()
    rig.edit(allowed_hosts=HOSTS)
    runner._on_timer()
    assert not rig.boxes[0].stopped
    end_long(rig, runner, session)
    runner._on_timer()

    assert rig.boxes[0].connections == []
    run(runner, "true")
    assert len(rig.boxes) == 2
    runner.close()


def test_a_restart_keeps_the_files_of_a_repository_chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The new box starts from the image of the old one, and the agent reads that background programs stopped."""
    chat = RepoChat(tmp_path, monkeypatch)
    (tmp_path / "rig").mkdir()
    rig = level_rig(tmp_path / "rig", "full", False)
    chat.runner = chat.open_runner(environment=ChatBoxEnvironment(rig.setup()))
    chat.select("dev")
    chat.run("echo one > repo/new.txt; echo tool > outside.txt")
    assert chat.boxes[0].connect("evil.example.net")

    rig.edit(network_level="none")
    text = chat.run("cat repo/new.txt outside.txt")

    assert chat.boxes[0].connections == []
    assert "The files were saved first" in text
    assert "background stopped" in text
    assert "one" in text
    assert "tool" in text
    assert len(chat.boxes) == 2
    assert chat.box_options[1]["network"] == CLOSED


def test_a_restart_with_no_save_still_ends_the_box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The old access never goes on, also when the files cannot be saved, and the agent reads what is lost."""
    chat = RepoChat(tmp_path, monkeypatch)
    (tmp_path / "rig").mkdir()
    rig = level_rig(tmp_path / "rig", "full", False)
    chat.runner = chat.open_runner(environment=ChatBoxEnvironment(rig.setup()))
    chat.select("dev")
    chat.run("echo one > repo/new.txt")
    assert chat.boxes[0].connect("evil.example.net")
    (chat.boxes[0].root / "repo/late.txt").write_text("late\n")
    chat.objects.down = True

    rig.edit(network_level="none")
    chat.runner._on_timer()
    chat.objects.down = False

    assert chat.boxes[0].connections == []
    text = chat.run("cat repo/new.txt; ls repo")
    assert "could not be saved" in text
    assert "restarted the sandbox" in text
    assert "one" in text
    assert "late.txt" not in text


def test_a_box_that_does_not_stop_is_halted(tmp_path: Path) -> None:
    """One refused stop does not leave a box with the old access."""
    rig = level_rig(tmp_path, "full", False)
    runner = rig.runner()
    run(runner, "true")
    box = rig.boxes[0]
    box.connect("evil.example.net")
    box.stop_failures = 1

    rig.edit(network_level="none")
    run(runner, "true")

    assert box.connections == []
    assert box.halts == 1
    assert len(rig.boxes) == 2
    runner.close()


def test_a_restart_gives_no_second_reserve(tmp_path: Path) -> None:
    """The traffic of the replaced box counts for the next one, so many changes cannot spend many reserves."""
    rig = level_rig(tmp_path, "full", False)
    runner = rig.runner()
    run(runner, "true")
    rig.boxes[0].transferred = SANDBOX_NETWORK_BYTES_CAP - 10
    rig.edit(network_level="limited")
    run(runner, "true")
    assert not rig.boxes[1].stopped

    rig.boxes[1].transferred = 10
    runner._on_timer()

    assert rig.boxes[1].stopped
    assert "2 GB of network traffic" in run(runner, "true")
    runner.close()


def test_limited_with_package_managers_names_them_once(tmp_path: Path) -> None:
    """The box can reach the fixed list, and the agent reads a short sentence in place of it."""
    rig = level_rig(tmp_path, "limited", True)
    runner = rig.runner()

    text = run(runner, "true")

    assert set(rig.options[0]["network"].allowed_hosts) == {*HOSTS, *PACKAGE_MANAGER_HOSTS}
    assert "only these hosts: *.example.org, api.example.com, the usual package registries" in text
    assert "sandbox can reach" not in run(runner, "true")
    rig.edit(network_level="none")
    assert "this sandbox has no network" in run(runner, "true")
    runner.close()


def test_a_change_reaches_an_open_box_while_a_command_runs(tmp_path: Path) -> None:
    """The new rules go out at once, no other command starts, and the box restarts when the command ends."""
    rig = level_rig(tmp_path, "full", False)
    runner = rig.runner()
    run(runner, "true")
    assert runner._timer is not None
    assert runner._timer.interval <= 60
    assert rig.boxes[0].connect("evil.example.net")
    session = start_long(rig, runner)

    rig.edit(network_level="none")
    runner._on_timer()

    assert rig.boxes[0].network_policy == CLOSED
    assert not rig.boxes[0].stopped
    text = run(runner, "echo second > proof")
    assert "restarts when the command that runs now ends" in text
    assert not (rig.boxes[0].root / "proof").exists()

    end_long(rig, runner, session)
    runner._on_timer()
    assert rig.boxes[0].connections == []
    assert "restarted the sandbox" in run(runner, "true")
    assert len(rig.boxes) == 2
    runner.close()


@pytest.mark.parametrize(("away", "full"), [(PLAIN_IDLE_CLOSE_SECONDS - 60, False), (86_400, True)])
def test_a_restart_that_nobody_followed_gives_a_full_reserve(tmp_path: Path, away: float, full: bool) -> None:
    """After an idle close the next box has a full reserve, so a restart by the timer must not differ (NW-b-1)."""
    rig = level_rig(tmp_path, "full", False)
    runner = rig.runner()
    run(runner, "true")
    rig.boxes[0].transferred = SANDBOX_NETWORK_BYTES_CAP - 10
    rig.edit(network_level="limited")
    runner._on_timer()
    assert rig.boxes[0].stopped

    rig.seconds += away
    run(runner, "true")
    rig.boxes[1].transferred = 10
    runner._on_timer()

    assert rig.boxes[1].stopped is not full
    runner.close()


def test_the_traffic_of_a_replaced_box_counts_once(tmp_path: Path) -> None:
    """The box after the next one has a full reserve again (NW-b-3)."""
    rig = level_rig(tmp_path, "full", False)
    runner = rig.runner()
    run(runner, "true")
    rig.boxes[0].transferred = SANDBOX_NETWORK_BYTES_CAP - 10
    rig.edit(network_level="limited")
    run(runner, "true")
    rig.boxes[1].transferred = 10
    runner._on_timer()
    assert rig.boxes[1].stopped

    runner.start_turn()
    run(runner, "true")
    rig.boxes[2].transferred = 10
    runner._on_timer()

    assert not rig.boxes[2].stopped
    runner.close()


def test_a_wider_level_with_no_answer_still_counts_as_access(tmp_path: Path) -> None:
    """The provider can take rules and lose the answer, so going back from them ends the box (NW-b-3)."""
    rig = level_rig(tmp_path, "limited", False)
    runner = rig.runner()
    run(runner, "true")
    rig.boxes[0].policy_failures = 1
    rig.edit(network_level="full")
    assert "its network is off" in run(runner, "true")

    rig.edit(network_level="limited")
    run(runner, "true")

    assert rig.boxes[0].stopped
    assert len(rig.boxes) == 2
    runner.close()


@pytest.mark.parametrize("by", ["command", "timer"])
def test_a_restart_reads_the_counters_with_no_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, by: str) -> None:
    """The read can take half a minute, and a chat delete or a user stop must not wait for it (NW-b-4)."""
    rig = level_rig(tmp_path, "full", False)
    runner = rig.runner()
    run(runner, "true")
    box, free = rig.boxes[0], []
    read = box.read_network_use

    async def look() -> None:
        """Try the lock of the chat from another thread, and then read."""

        def try_lock() -> bool:
            """Take the lock for a moment.

            Returns:
                Whether it was free.
            """
            if taken := runner._box_lock.acquire(blocking=False):
                runner._box_lock.release()
            return taken

        free.append(await asyncio.to_thread(try_lock))
        await read()

    monkeypatch.setattr(box, "read_network_use", look)
    rig.edit(network_level="limited")
    if by == "timer":
        runner._on_timer()
    else:
        run(runner, "true")

    assert box.stopped
    assert free
    assert all(free)
    runner.close()


def test_a_change_reaches_a_running_setup(tmp_path: Path) -> None:
    """A lower level ends the setup's box, because its script can keep a connection, and says why."""
    rig = level_rig(tmp_path, "full", False, script="echo made > tool.txt")

    def clock() -> float:
        """Move the time by more than one sign step for each look, and let the script end after the change.

        Returns:
            The seconds.
        """
        rig.seconds += 31
        return rig.seconds

    def edit() -> None:
        """Hold the script, and save the lower level."""
        rig.boxes[0].hangs = _SCRIPT_PATH
        rig.boxes[0].connect("evil.example.net")
        rig.edit(network_level="none")

    hook(rig, on_start=edit)
    with pytest.raises(WorkspaceError, match="got stricter while its setup script ran"):
        rig.setup(clock=clock, lifetime=36_000).prepare()

    assert rig.boxes[0].connections == []
    assert rig.boxes[0].halts == 1
    assert rig.row().saved_copy is None
    assert open_holds(rig.engine) == 0


def test_an_added_level_reaches_a_running_setup(tmp_path: Path) -> None:
    """More access needs no new run of the script."""
    rig = level_rig(tmp_path, "none", False, script="echo made > tool.txt")

    def clock() -> float:
        """Move the time by more than one sign step for each look, and let the script end after the change.

        Returns:
            The seconds.
        """
        rig.seconds += 31
        if rig.boxes and rig.boxes[0].policies:
            rig.boxes[0].hangs = ""
        return rig.seconds

    def edit() -> None:
        """Hold the script, and save the higher level."""
        rig.boxes[0].hangs = _SCRIPT_PATH
        rig.edit(network_level="full")

    hook(rig, on_start=edit)
    rig.setup(clock=clock, lifetime=36_000).prepare()

    assert rig.boxes[0].policies == [NetworkPolicy(disabled=False)]


def test_a_secret_goes_to_the_firewall_only(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """The value is in no spec, no variable, no file, no command, no log and no output, also when its host echoes it."""
    caplog.set_level(logging.DEBUG)
    rig = level_rig(tmp_path, "limited", False)
    runner = secret_runner(rig, lambda: (SECRET,))
    token = SECRET.value.removeprefix("Bearer ")

    outputs = [run(runner, "env; ls -aR; grep -r tok- . ; true")]
    # A host that sends the request's headers back, in two parts and in one.
    outputs += [run(runner, "printf 'got: Bearer tok-12345'; sleep 0.1; printf '67890 done'")]

    box = rig.boxes[0]
    rules = cast(NetworkPolicy, box.network_policy).inject_headers["api.example.com"]
    assert SECRET.value in repr(dict(rules))
    assert "network" in rig.options[0]
    assert rig.options[0]["network"].inject_headers == NetworkPolicy(disabled=True).inject_headers
    assert "got:" in outputs[1]
    assert " done" in outputs[1]
    everything = "\n".join(
        [*outputs, repr(rig.options), caplog.text, *(seen for seen in box.seen if "got:" not in seen)]
    )
    assert token not in everything
    runner.close()
    assert not any(token in path.read_text(errors="replace") for path in box.root.rglob("*") if path.is_file())


def secret_runner(rig: Rig, secrets: Callable[[], tuple[NetworkSecret, ...]]) -> SandboxCommandRunner:
    """Open a chat whose owner has network secrets.

    Args:
        rig: The rig.
        secrets: Reads the secrets.

    Returns:
        Its runner.
    """
    runner = rig.runner()
    runner._environment = ChatBoxEnvironment(rig.setup(), secrets)
    return runner


def test_a_removed_secret_leaves_the_open_box(tmp_path: Path) -> None:
    """The next box has no header, and the old value stays hidden in later output."""
    rig = level_rig(tmp_path, "limited", False)
    secrets: list[NetworkSecret] = [SECRET]
    runner = secret_runner(rig, lambda: tuple(secrets))
    run(runner, "true")

    secrets.clear()
    text = run(runner, "printf 'tok-%s' 1234567890")

    assert rig.boxes[0].stopped
    assert not cast(NetworkPolicy, rig.boxes[1].network_policy).inject_headers
    assert "tok-1234567890" not in text
    runner.close()


def test_a_command_that_may_use_no_secret_keeps_the_level(tmp_path: Path) -> None:
    """The box sends no header while the command of a follow-up turn runs, and its hosts stay the same (SKY-1409)."""
    rig = level_rig(tmp_path, "limited", False)
    runner = secret_runner(rig, lambda: (SECRET,))
    run(runner, "true")
    before = cast(NetworkPolicy, rig.boxes[0].network_policy)

    runner.exec_command("sleep 2", yield_time_ms=250, variables=False)
    alone = cast(NetworkPolicy, rig.boxes[0].network_policy)
    run(runner, "true")
    beside = cast(NetworkPolicy, rig.boxes[0].network_policy)
    for call in list(runner._calls.values()):
        run(runner, "sleep 3")
        assert not call.running
    run(runner, "true")

    assert before.inject_headers
    assert (alone.disabled, alone.allowed_hosts) == (before.disabled, before.allowed_hosts)
    assert not alone.inject_headers
    assert not beside.inject_headers
    assert rig.boxes[0].network_policy == before
    assert len(rig.boxes) == 1
    runner.close()


def test_a_program_of_the_repository_gets_no_secret(tmp_path: Path) -> None:
    """A hook or server runs with the hosts of the level only, and the next command has the headers again (SKY-1438)."""
    rig = level_rig(tmp_path, "limited", False)
    runner = secret_runner(rig, lambda: (SECRET,))
    run(runner, "true")
    box = rig.boxes[0]
    before = cast(NetworkPolicy, box.network_policy)
    launch, seen = runner._launch, []

    def record(*args: Any, **options: Any) -> Any:
        """Keep the rules that the box has when a program starts.

        Args:
            args: The arguments.
            options: The options.

        Returns:
            The result of the start.
        """
        result = launch(*args, **options)
        seen.append(box.network_policy)
        return result

    runner._launch = record
    assert runner.run_program("a hook", "printf done", 20) == "done"
    run(runner, "true")

    assert seen == [replace(before, inject_headers={}), before]
    # Skynet held the headers back itself, so nothing was removed and the box did not restart.
    assert len(rig.boxes) == 1
    runner.close()


@pytest.mark.parametrize("program", [True, False])
def test_work_without_secrets_gets_the_new_box_after_a_stricter_level(tmp_path: Path, program: bool) -> None:
    """A hook, a repository server and a follow-up command never use the box that had the open network."""
    rig = level_rig(tmp_path, "full", False)
    runner = secret_runner(rig, lambda: (SECRET,))
    run(runner, "true")
    rig.edit(network_level="limited")

    if program:
        assert runner.run_program("a hook", "printf done", 20) == "done"
    else:
        assert "done" in runner.exec_command("printf done", yield_time_ms=20_000, variables=False)

    assert len(rig.boxes) == 2
    assert rig.boxes[0].stopped
    assert not cast(NetworkPolicy, rig.boxes[1].network_policy).inject_headers
    run(runner, "true")
    assert len(rig.boxes) == 2
    runner.close()


def test_a_background_command_gets_the_secrets_back_after_a_program(tmp_path: Path) -> None:
    """The watch of the box restores the headers when no program that may use no secret runs."""
    rig = level_rig(tmp_path, "limited", False)
    runner = secret_runner(rig, lambda: (SECRET,))
    run(runner, "true")
    before = rig.boxes[0].network_policy
    runner.exec_command("sleep 8", yield_time_ms=250, variables=True)
    runner.run_program("a hook", "true", 20)
    assert not cast(NetworkPolicy, rig.boxes[0].network_policy).inject_headers

    runner._look()

    assert rig.boxes[0].network_policy == before
    runner.close()


@pytest.mark.parametrize(
    "parts", [["Bearer tok-1234567890"], list("Bearer tok-1234567890"), ["x Bea", "rer tok-1", "234567890 y"]]
)
def test_a_value_in_parts_is_hidden(parts: list[str]) -> None:
    """A value that the box sends in small chunks never reaches the session, and other text is complete."""
    session, shown = CommandSession(1), []
    session.listen(shown.append)
    output = attachment_sandbox._CommandOutput(session, lambda: (SECRET.value, SECRET.value.removeprefix("Bearer ")))
    for part in ["head Bea", "tly ", *parts, " tok-1"]:
        output.chunk("stdout", part)
    output.end(ExecResult(stdout="", stderr="", exit_code=0))

    text = "".join(shown)
    assert "1234567890" not in text
    assert text.startswith("head Beatly ")
    assert text.endswith(" tok-1")


def test_a_level_that_was_open_for_a_moment_ends_a_running_setup(tmp_path: Path) -> None:
    """The script can hold a connection of the short time with more access (NW-b-3)."""
    rig = level_rig(tmp_path, "none", False, script="echo made > tool.txt")

    def clock() -> float:
        """Move the time by more than one sign step for each look, and take the access back when the box has it.

        Returns:
            The seconds.
        """
        rig.seconds += 31
        if rig.boxes and rig.boxes[0].policies:
            # The script stays held: one that ends before the next look needs no stop.
            rig.edit(network_level="none")
        return rig.seconds

    def edit() -> None:
        """Hold the script, and save the higher level."""
        rig.boxes[0].hangs = _SCRIPT_PATH
        rig.edit(network_level="full")

    hook(rig, on_start=edit)
    with pytest.raises(WorkspaceError, match="got stricter while its setup script ran"):
        rig.setup(clock=clock, lifetime=36_000).prepare()

    assert rig.boxes[0].halts == 1


def test_a_change_that_fails_turns_the_network_off(tmp_path: Path) -> None:
    """Nobody knows which rules the box has after a failure, so its network goes off until they are sent again."""
    rig = level_rig(tmp_path, "none", False)
    runner = rig.runner()
    run(runner, "true")
    rig.boxes[0].policy_failures = 1
    rig.edit(network_level="limited")

    text = run(runner, "echo ran")

    assert "its network is off" in text
    assert "ran" in text
    assert rig.boxes[0].cut
    run(runner, "true")
    assert cast(NetworkPolicy, rig.boxes[0].network_policy).allowed_hosts == tuple(HOSTS)
    runner.close()


def test_a_box_that_never_takes_its_rules_closes(tmp_path: Path) -> None:
    """No command runs with old rules, and the box is stopped until the provider confirms."""
    rig = level_rig(tmp_path, "full", False)
    runner = rig.runner()
    run(runner, "true")
    session = start_long(rig, runner)
    box = rig.boxes[0]
    box.policy_failures = box.cut_failures = 99
    rig.edit(network_level="none")

    for _ in range(CUT_TRIES - 1):
        runner._on_timer()
        assert "did not run" in run(runner, "echo ran > proof")
    runner._on_timer()
    end_long(rig, runner, session)

    assert not (box.root / "proof").exists()
    assert "mine" in run(runner, "echo mine")
    assert len(rig.boxes) == 2
    assert rig.boxes[1].network_policy == CLOSED
    for thread in threading.enumerate():
        if thread.name == "chat-sandbox-drop":
            thread.join(10)
    assert box.halts == 1, "a box with old rules is stopped until the provider confirms"
    runner.close()


def test_a_command_does_not_run_when_the_settings_cannot_be_read(tmp_path: Path) -> None:
    """A storage failure gives no command the old rules."""
    rig = level_rig(tmp_path, "full", False)
    runner = secret_runner(rig, lambda: ())
    run(runner, "true")

    def broken() -> tuple[NetworkSecret, ...]:
        """Fail like a database.

        Raises:
            ConnectionError: Always.
        """
        raise ConnectionError("down")

    cast(Any, runner._environment)._secrets = broken
    assert "the command did not run" in run(runner, "echo ran > proof")
    assert not (rig.boxes[0].root / "proof").exists()
    runner.close()


def test_the_network_opens_only_with_paid_transfer(tmp_path: Path) -> None:
    """A user with no credit for the transfer keeps a box with no network, and the agent learns why."""
    rig = Rig(tmp_path, script="", cents=box_cents(HOLD_SECONDS, vcpus=8))
    rig.edit(network_level="none", allowed_hosts=HOSTS)
    runner = rig.runner()
    run(runner, "true")
    rig.edit(network_level="full")

    text = run(runner, "echo ran")

    assert "the balance cannot pay for its transfer" in text
    assert "ran" in text
    assert rig.boxes[0].network_policy == CLOSED

    fund(rig.engine, 100_000)
    run(runner, "true")
    assert rig.boxes[0].network_policy == NetworkPolicy(disabled=False)
    runner.close()


def test_a_blocked_host_gets_a_clear_error(tmp_path: Path) -> None:
    """The firewall only cuts the connection, so the command's result names the host."""
    rig = level_rig(tmp_path, "limited", False)
    runner = rig.runner()

    text = run(
        runner,
        "echo 'curl: (35) Recv failure: Connection reset by peer' >&2; : curl https://blocked.example.net/x; false",
    )

    assert "Host not allowed: blocked.example.net" in text
    assert "Host not allowed" not in run(runner, "echo fine")
    runner.close()


def test_the_model_never_loads_an_unknown_level_as_open(tmp_path: Path) -> None:
    """A row from a newer server or a missing value gives no network."""
    rig = level_rig(tmp_path, "FULL", True)
    loaded = environment_of_chat(rig.engine, "alice", "chat-1")
    assert loaded.network() == CLOSED
    assert replace(loaded, network_level="").network() == CLOSED  # type: ignore[arg-type]
    assert ChatEnvironmentModel.__table__.c.network_level.server_default is not None


def test_a_box_that_the_wallet_cut_stays_cut(tmp_path: Path) -> None:
    """The refresh never gives an unpaid box its network back."""
    rig = level_rig(tmp_path, "full", False)
    runner = rig.runner()
    run(runner, "true")
    runner._refused = runner._env
    rig.boxes[0].network_policy = CLOSED

    assert runner._follow_network(cast(Any, rig.boxes[0])) == ""

    assert rig.boxes[0].network_policy == CLOSED
    runner._refused = None
    runner.close()
