"""Tests for one unattended CLI turn, with a fake Claude Code inside the real ``sandbox-exec`` profile."""

from __future__ import annotations

import asyncio
import io
import os
import signal
import sys
import tarfile
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from core.config import settings
from core.local import cli_reaper, cli_settings, cli_turn_runner
from core.local.chat_providers import claude, registry
from core.local.chat_providers.base import (
    ApprovalDecision,
    ApprovalRequested,
    ChatMode,
    McpEndpoint,
    SessionConfig,
    TextDelta,
    ToolStarted,
    TurnCompleted,
)
from core.local.cli_turn_runner import CliTurnReply, run_turn
from core.models.blackbox import CliSetup
from core.worker import agent_step

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="needs macOS sandbox-exec")

# Speaks the stream-json protocol. The prompt says what to do. Perl, because the profile closes the test's Python.
_FAKE_CLAUDE = r"""#!/usr/bin/perl
use strict; use warnings; use JSON::PP; use POSIX ();
$| = 1;
sub say_json { print encode_json($_[0]), "\n"; }
sub put { my ($path, $text) = @_; open(my $file, '>', $path) or return 0; print $file $text; close $file; return 1; }
sub result { say_json({type => 'result', subtype => 'success', session_id => 's1', is_error => JSON::PP::false,
    result => 'done', usage => {input_tokens => 7, output_tokens => 3}, @_}); }
if (grep { $_ eq '--version' } @ARGV) { print "9.9.9 (Claude Code)\n"; exit 0; }
# A hook of the session start leaves its variables in a folder of the session.
for my $i (0 .. $#ARGV) {
    next unless $ARGV[$i] eq '--session-id';
    my $folder = "$ENV{HOME}/.claude/session-env/$ARGV[$i + 1]";
    mkdir $folder;
    put('variables', put("$folder/hook-0.sh", 'export A=1') ? 'written' : 'refused');
}
while (my $line = <STDIN>) {
    my $message = decode_json($line);
    if ($message->{type} eq 'control_request') {
        say_json({type => 'control_response', response => {subtype => 'success',
            request_id => $message->{request_id}, response => {}}});
        next;
    }
    next unless $message->{type} eq 'user';
    (my $name = POSIX::getcwd()) =~ s/[^A-Za-z0-9]/-/g;
    my $chats = "$ENV{HOME}/.claude/projects";
    mkdir "$chats/$name";
    put('transcript', put("$chats/$name/s1.jsonl", 'chat') ? 'written' : 'refused');
    say_json({type => 'system', subtype => 'init', session_id => 's1', model => 'fake-model'});
    if ($line =~ /start a child/) {
        my $child = fork();
        # Its own session and output, as a CLI starts its shell commands.
        if (!$child) { POSIX::setsid(); open(STDOUT, '>', '/dev/null'); open(STDERR, '>', '/dev/null'); exec('/bin/sleep', '300'); }
        put('child', $child);
        sleep 2;
    }
    if ($line =~ /hold the output/) {
        my $child = fork();
        # A child in its own session that keeps the CLI's output open, as a server of the CLI does.
        if (!$child) { POSIX::setsid(); exec('/bin/sleep', '300'); }
        put('child', $child);
    }
    if ($line =~ /and hang/) { put('ready', 'yes'); sleep 300; }
    if ($line =~ /and die/) { exit 3; }
    if ($line =~ /and fail/) { result(subtype => 'error_during_execution', is_error => JSON::PP::true, result => 'the model is overloaded'); next; }
    say_json({type => 'stream_event', event => {type => 'content_block_delta', index => 0,
        delta => {type => 'text_delta', text => 'Hello from the fake.'}}});
    result();
}
"""


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put a fake Claude Code and one chat of the user in a temporary home folder.

    Args:
        tmp_path: The test's folder.
        monkeypatch: Leads the turn to the fake.

    Returns:
        The turn's working folder.
    """
    root = tmp_path.resolve()
    home, workdir = root / "home", root / "work"
    program = home / "tools/claude/claude"
    program.parent.mkdir(parents=True)
    program.write_text(_FAKE_CLAUDE)
    program.chmod(0o755)
    mine = home / ".claude/projects/-mine/chat.jsonl"
    mine.parent.mkdir(parents=True)
    mine.write_text("mine")
    (home / ".claude/session-env").mkdir()
    workdir.mkdir()
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(settings, "local_state_dir", str(root / "skynet"))
    monkeypatch.setattr(settings, "logs_dir", str(root / "logs"))
    monkeypatch.setattr(cli_turn_runner, "find_cli", lambda _name: str(program))
    monkeypatch.setattr(cli_turn_runner, "cli_env", lambda: dict(env))
    monkeypatch.setattr(cli_turn_runner, "mac_signed_in", lambda: True)
    monkeypatch.setattr(cli_turn_runner, "claude_login_token", lambda _settings: None)
    monkeypatch.setattr(claude, "claude_env", lambda: dict(env))
    monkeypatch.setattr(claude, "_MANAGED_SETTINGS_DIR", root / "no-managed-settings")
    return workdir


def _turn(
    work: Path,
    prompt: str,
    *,
    timeout: float = 60,
    cancel: threading.Event | None = None,
    setup: CliSetup | None = None,
    cli: str = "claude-code",
) -> CliTurnReply:
    """Run a turn on the fake.

    Args:
        work: The working folder.
        prompt: Says what the fake does.
        timeout: The longest time.
        cancel: Stops the turn when it is set.
        setup: The run's setup.
        cli: The CLI.

    Returns:
        The reply.
    """
    return run_turn(cli, "fake-model", prompt, workdir=work, tools=True, setup=setup, timeout=timeout, cancel=cancel)


def _wait_for(look: Callable[[], Any]) -> Any:
    """Wait for at most 30 seconds until a look finds something.

    Args:
        look: Returns a true value when it finds it.

    Returns:
        That value.
    """
    end = time.monotonic() + 30
    while not (found := look()):
        assert time.monotonic() < end
        time.sleep(0.05)
    return found


def _assert_nothing_stays(work: Path) -> None:
    """Check that the turn's processes ended and that the user's chats are as before.

    Args:
        work: The working folder.
    """
    child = int((work / "child").read_text())
    # The kernel needs a moment to remove a killed process.
    with pytest.raises(ProcessLookupError):
        for _ in range(100):
            os.kill(child, 0)
            time.sleep(0.05)
    # The CLI did write a chat, so its absence is Skynet's work.
    assert (work / "transcript").read_text() == "written"
    projects = Path(os.environ["HOME"]) / ".claude/projects"
    assert [path.name for path in projects.iterdir()] == ["-mine"]
    assert (projects / "-mine/chat.jsonl").read_text() == "mine"
    assert (work / "variables").read_text() == "written"
    assert list((projects.parent / "session-env").iterdir()) == []


def test_a_turn_gives_the_reply_and_leaves_nothing(work: Path) -> None:
    """The answer and the token use come back, and no process or chat stays.

    Args:
        work: The working folder.
    """
    reply = _turn(work, "start a child")
    assert (reply.error, reply.text) == (None, "Hello from the fake.")
    assert reply.usage
    _assert_nothing_stays(work)


@pytest.mark.parametrize(
    ("end", "error"),
    [("and fail", "the model is overloaded"), ("and die", "Claude Code could not finish the turn")],
)
def test_a_failed_turn_says_why_and_leaves_nothing(work: Path, end: str, error: str) -> None:
    """An error of the CLI, or its sudden end, is an error reply and no exception.

    Args:
        work: The working folder.
        end: How the fake fails.
        error: A part of the message.
    """
    reply = _turn(work, f"start a child {end}")
    assert error in (reply.error or "")
    assert not reply.timed_out
    assert not reply.cancelled
    _assert_nothing_stays(work)


def test_a_dead_cli_ends_the_turn_also_when_a_child_keeps_its_output_open(work: Path) -> None:
    """The end of the CLI ends the turn at once, and not its time limit.

    Args:
        work: The working folder.
    """
    reply = _turn(work, "hold the output and die", timeout=30)
    assert "Claude Code could not finish the turn" in (reply.error or "")
    assert not reply.timed_out
    _assert_nothing_stays(work)


def test_a_turn_over_its_time_is_stopped(work: Path) -> None:
    """A CLI that hangs ends at the limit with all that it started.

    Args:
        work: The working folder.
    """
    reply = _turn(work, "start a child and hang", timeout=15)
    assert reply.timed_out
    assert reply.error == "The turn took longer than 15 seconds."
    _assert_nothing_stays(work)


def test_stop_ends_the_turn(work: Path) -> None:
    """Stop ends a CLI that hangs long before the time limit.

    Args:
        work: The working folder.
    """
    cancel = threading.Event()

    def stop() -> None:
        """Press Stop as soon as the CLI works."""
        deadline = time.monotonic() + 60
        while not (work / "ready").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        cancel.set()

    presser = threading.Thread(target=stop)
    presser.start()
    reply = _turn(work, "start a child and hang", timeout=120, cancel=cancel)
    presser.join()
    assert reply.cancelled
    assert not reply.timed_out
    assert reply.error == "The run stopped the turn."
    _assert_nothing_stays(work)


def test_a_part_that_the_cli_cannot_turn_off_stops_the_turn(work: Path) -> None:
    """The turn does not start with a part on that the user turned off, also when no check ran before it.

    Args:
        work: The working folder.
    """
    reply = _turn(work, "hello", setup=CliSetup(hooks=False), cli="opencode")
    assert reply.error is not None
    assert reply.error.endswith("cannot turn off hooks for one run.")


def test_no_sandbox_means_no_cli(work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without ``sandbox-exec`` the turn fails and the CLI never starts.

    Args:
        work: The working folder.
        monkeypatch: Takes the program away.
    """
    monkeypatch.setattr(cli_turn_runner.cli_sandbox, "SANDBOX_EXEC", work / "missing")
    reply = _turn(work, "hello")
    assert "no sandbox-exec" in (reply.error or "")
    assert list(work.iterdir()) == []


def test_the_sign_in_error_of_the_agent_protocol_says_what_to_do(tmp_path: Path) -> None:
    """The reply names the sign-in, not the protocol's bare words.

    Args:
        tmp_path: The test's folder.
    """
    request = cli_turn_runner._Request("copilot", None, "hi", "", None, tmp_path, True, None, (), ())
    outcome = cli_turn_runner._Outcome()
    outcome.add(TurnCompleted(resume_id=None, stop_reason="error", error="Authentication required"))
    reply = cli_turn_runner._reply(request, outcome, "Copilot")
    assert reply.error == "Copilot could not finish the turn: it is signed out. Sign in to it in Skynet's settings."


def test_a_server_that_dies_during_an_agent_step_leaves_nothing(work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard ends the CLI's processes and deletes the step's copy of the repository.

    Args:
        work: The working folder.
        monkeypatch: Gives the step its own temporary folder and one file.
    """
    turns = work.parent / "turns"
    turns.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(turns))
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as tar:
        source = tarfile.TarInfo("app.py")
        source.size = 5
        tar.addfile(source, io.BytesIO(b"x = 1"))
    monkeypatch.setattr(agent_step, "tree_to_tar", lambda *_args: archive.getvalue())
    agent = agent_step.CliAgent("claude-code", "fake-model", None, None, threading.Event(), None)
    step: Any = SimpleNamespace(run_id="run", step_id="step")
    trees: Any = None

    server = os.fork()
    if server == 0:
        try:
            agent_step.run_agent_step(
                agent,
                trees,
                step,
                "tree",
                "start a child and hang",
                timeout_seconds=80,
                refuse=lambda _tree: False,
                commit=lambda _body, _tree: None,
            )
        finally:
            os._exit(0)
    try:
        ready = _wait_for(lambda: next(turns.glob("skynet-agent-*/ready"), None))
        child = int((ready.parent / "child").read_text())
        assert (ready.parent / "app.py").read_text() == "x = 1"
    finally:
        os.kill(server, signal.SIGKILL)
        os.waitpid(server, 0)

    _wait_for(lambda: not list(turns.iterdir()))
    with pytest.raises(ProcessLookupError):
        os.kill(child, 0)
    state = Path(os.environ["HOME"]) / ".claude"
    assert [path.name for path in (state / "projects").iterdir()] == ["-mine"]
    assert list((state / "session-env").iterdir()) == []


def test_a_server_that_dies_while_it_prepares_a_turn_leaves_no_folder(
    work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The turn's folder can hold sign-ins before the CLI starts (CB2-3).

    Args:
        work: The working folder.
        monkeypatch: Gives the turn its own temporary folder and stops it while it prepares.
    """
    turns = work.parent / "turns"
    turns.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(turns))

    def prepare(*_args: Any, **_options: Any) -> None:
        """Say that the preparation runs, and do not end."""
        (work / "preparing").touch()
        time.sleep(60)

    monkeypatch.setattr(cli_turn_runner.cli_run_options, "run_options", prepare)
    server = os.fork()
    if server == 0:
        try:
            _turn(work, "hi")
        finally:
            os._exit(0)
    try:
        _wait_for((work / "preparing").exists)
        assert list(turns.glob("skynet-run-turn-*"))
    finally:
        os.kill(server, signal.SIGKILL)
        os.waitpid(server, 0)
    _wait_for(lambda: not list(turns.glob("skynet-run-turn-*")))


def test_processes_that_stay_do_not_cost_the_caller_its_folder(work: Path, tmp_path: Path) -> None:
    """While the server lives, the guard deletes the turn's own folders and not the caller's.

    Args:
        work: The caller's folder.
        tmp_path: Pytest's temporary folder.
    """
    private = tmp_path / "private"
    private.mkdir()
    guard = cli_reaper.Guard("org.skynet.test.none", [private], [work])
    guard.release(clean=False)
    guard._process.wait(20)
    assert not private.exists()
    assert work.exists()


def test_a_step_clears_only_old_folders_that_no_step_uses(work: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A turn with a step folder deletes the leftovers beside it, and never a live, linked or other folder.

    Args:
        work: The working folder.
        monkeypatch: Makes every folder old.
    """
    turns = work.parent / "turns"
    names = ("skynet-agent-left", "skynet-agent-live", "skynet-agent-mine", "other")
    left, live, mine, other = (turns / name for name in names)
    for folder in (left, live, mine, other):
        folder.mkdir(parents=True)
        (folder / "app.py").write_text("x = 1")
    target = work.parent / "target"
    target.mkdir()
    (target / "keep").write_text("mine")
    (left / "link").symlink_to(target)
    linked = turns / "skynet-agent-link"
    linked.symlink_to(target)

    def turn() -> CliTurnReply:
        """Run a turn that owns the folder ``mine``.

        Returns:
            The reply.
        """
        return run_turn("claude-code", "fake-model", "hi", workdir=mine, tools=True, timeout=60, discard=[mine])

    with cli_reaper.hold([live]):
        assert turn().error is None
        assert left.exists(), "a new folder stays"
        monkeypatch.setattr(cli_reaper, "_OLD_SECONDS", -1)
        with monkeypatch.context() as patch:
            patch.setattr(cli_reaper.os, "getuid", lambda: -1)
            cli_reaper.clear_old(turns)
        assert left.exists(), "a folder of another user stays"
        assert turn().error is None
    assert not left.exists()
    assert all((folder / "app.py").exists() for folder in (live, mine, other))
    assert linked.is_symlink()
    assert (target / "keep").read_text() == "mine"
    # Nobody holds it now, as after a SIGKILL.
    cli_reaper.clear_old(turns)
    assert not live.exists()


@pytest.mark.parametrize("steps", range(4))
async def test_a_stop_that_comes_with_the_default_model_ends_the_turn(
    steps: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stop ends the turn, also when the CLI names its default model at the same moment.

    Args:
        steps: The loop steps between the answer and the stop.
        monkeypatch: Keeps the default model out of the other tests.
    """
    monkeypatch.setattr(cli_turn_runner, "_defaults", {})
    asked = asyncio.Event()
    answered = asyncio.Event()

    async def list_models() -> list[Any]:
        """Hold the model list until the test answers.

        Returns:
            The default model.
        """
        asked.set()
        await answered.wait()
        return [SimpleNamespace(id="m", default=True)]

    factory: Any = SimpleNamespace(provider_id="fake", label="Fake", list_models=list_models)

    async def run() -> None:
        """Read the model, and then go on with the turn."""
        await cli_turn_runner._default_model(factory, "")
        await asyncio.Event().wait()

    turn = asyncio.create_task(run())
    async with asyncio.timeout(5):
        await asked.wait()
    answered.set()
    for _ in range(steps):
        await asyncio.sleep(0)
    turn.cancel()
    await asyncio.wait({turn}, timeout=0.2)
    ended = turn.cancelled()
    turn.cancel()
    assert ended


@pytest.mark.parametrize(
    ("cli", "strict", "mode", "interaction_mode"),
    [
        ("kiro", True, ChatMode.SUPERVISED, "plan"),
        ("copilot", True, ChatMode.SUPERVISED, "plan"),
        ("fx", True, ChatMode.SUPERVISED, "plan"),
        ("antigravity", True, ChatMode.SUPERVISED, "plan"),
        ("muse", True, ChatMode.SUPERVISED, "default"),
        ("muse", False, ChatMode.FULL_ACCESS, "default"),
    ],
)
def test_a_strict_turn_uses_the_strictest_mode(
    work: Path, monkeypatch: pytest.MonkeyPatch, cli: str, strict: bool, mode: ChatMode, interaction_mode: str
) -> None:
    """The CLI asks before it acts, only plans when it can, and Muse does not nest its own sandbox.

    Args:
        work: The turn's working folder.
        monkeypatch: Stops the turn before the CLI starts.
        cli: The CLI.
        strict: Whether the turn is strict.
        mode: The expected chat mode.
        interaction_mode: The expected interaction mode.
    """
    configs: list[SessionConfig] = []
    extras: list[tuple[str, ...]] = []

    async def find(_cli: str) -> Any:
        """Return the CLI's factory without a look for its program.

        Args:
            _cli: The CLI.

        Returns:
            The factory.
        """
        return registry.PROVIDERS[cli]

    async def consume(_provider: Any, config: SessionConfig, _prompt: str, **_: Any) -> None:
        """Record the config in the place of a turn.

        Args:
            _provider: The provider.
            config: The config.
            _prompt: The prompt.
            **_: The other arguments.
        """
        configs.append(config)

    def launcher(folder: Path, *_: Any, extra: tuple[str, ...], **__: Any) -> Path:
        """Record the CLI's own arguments and write nothing.

        Args:
            folder: The launcher's folder.
            *_: The program and the profile.
            extra: The arguments.
            **__: The other arguments.

        Returns:
            A path with no program.
        """
        extras.append(extra)
        return folder / "launcher"

    monkeypatch.setattr(cli_turn_runner, "_find_factory", find)
    monkeypatch.setattr(cli_turn_runner, "_consume", consume)
    monkeypatch.setattr(cli_turn_runner, "chat_sign_in", lambda *_: True)
    monkeypatch.setattr(cli_turn_runner.run_clis, "cloud_login_problem", lambda *_: None)
    monkeypatch.setattr(cli_turn_runner.cli_sandbox, "write_launcher", launcher)
    reply = cli_turn_runner.run_turn(cli, "m", "hi", workdir=work, tools=False, timeout=30, strict=strict)
    assert configs, reply.error
    [config] = configs
    assert (config.mode, config.interaction_mode, config.tools) == (mode, interaction_mode, False)
    assert ("--disable-sandbox" in extras[0]) is (strict and cli == "muse")


async def test_a_strict_turn_refuses_permissions_and_ends_at_the_first_tool(tmp_path: Path) -> None:
    """A permission request gets a no, and nothing after a tool call is read.

    Args:
        tmp_path: The turn's folder.
    """
    answers: list[ApprovalDecision] = []
    read: list[str] = []

    class Provider:
        """A CLI that asks, then calls a tool, then answers."""

        async def run_turn(self, _config: Any, _prompt: str) -> Any:
            """Stream the turn.

            Args:
                _config: The config.
                _prompt: The prompt.

            Yields:
                The events.
            """
            yield ApprovalRequested(
                request_id="1",
                kind="command",
                title="ls",
                detail="",
                input={},
                options=(ApprovalDecision.ACCEPT, ApprovalDecision.DECLINE),
            )
            yield ToolStarted(call_id="c", name="shell", title="ls", input={})
            read.append("after")
            yield TextDelta(text="Run the tests")

        async def respond(self, _request_id: str, decision: ApprovalDecision) -> None:
            """Record an answer.

            Args:
                _request_id: The request.
                decision: The answer.
            """
            answers.append(decision)

    config = SessionConfig(
        model="m", cwd=tmp_path, mode=ChatMode.SUPERVISED, mcp=McpEndpoint(name="s", url="http://127.0.0.1", token="")
    )
    with pytest.raises(cli_turn_runner._TurnError):
        await cli_turn_runner._consume(
            cast(Any, Provider()),
            config,
            "hi",
            tools=False,
            strict=True,
            outcome=cli_turn_runner._Outcome(),
            processes=cast(Any, SimpleNamespace(pids=lambda: [1])),
        )
    assert answers == [ApprovalDecision.DECLINE]
    assert read == []


def test_a_variable_from_a_password_manager_stops_the_turn(work: Path) -> None:
    """Only the chat engine reads the value, so the CLI does not start without the variable.

    Args:
        work: The working folder.
    """
    place = {"provider": "work", "reference": "op://Work/api/key"}
    cli_settings.save_settings("claude-code", {"env": {"ANTHROPIC_API_KEY": place}})
    reply = _turn(work, "start a child")
    assert "The value of ANTHROPIC_API_KEY is in a password manager" in (reply.error or "")
    assert not (work / "child").exists()
