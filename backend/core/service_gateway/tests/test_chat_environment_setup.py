"""Prove the setup script, its saved copy, its payer and the environment of a chat's sandbox (SKY-1406)."""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import update
from sqlalchemy.orm import Session
from vercel.sandbox import SandboxApiError

from core.billing.vercel_usage import snapshot_storage_cents
from core.config import settings
from core.sandbox.environment import ExecResult, NetworkPolicy
from core.sandbox.errors import SandboxTransientError
from core.service_gateway.agents import attachment_sandbox
from core.service_gateway.agents.attachment_sandbox import SandboxCommandRunner
from core.service_gateway.agents.chat_box_environment import ChatBoxEnvironment, start_docker
from core.service_gateway.agents.chat_box_hold import (
    HOLD_SECONDS,
    BoxHold,
    BoxHoldError,
    settle_lost_holds,
)
from core.service_gateway.agents.chat_box_image import ChatBoxImages
from core.service_gateway.agents.chat_environment import environment_of_chat, new_default, seal_variables
from core.service_gateway.agents.chat_environment_setup import (
    COPY_LIFE,
    FAILURE_KEPT,
    OUTPUT_KEPT_CHARS,
    EnvironmentSetup,
    SetupFailedError,
    SetupStoppedError,
    drop_old_copies,
)
from core.service_gateway.agents.chat_network import BLOCKED_SUBNETS
from core.service_gateway.agents.chat_storage_hold import PaidSnapshots, settle_ended_storage
from core.service_gateway.tests.chat_shell_box import (
    FolderSnapshots,
    ShellBox,
    box_cents,
    chat_database,
    fund,
    no_thread,
    open_holds,
    wait_for_deletes,
    wallet_charges,
)
from core.storage.models import ChatEnvironmentModel, ExecutionOperationModel

VALUE = "s3cret value $HOME 'x'"


@pytest.fixture(autouse=True)
def _vault(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the variables a key to seal them.

    Args:
        monkeypatch: Replaces the setting.
    """
    monkeypatch.setattr(settings, "byok_vault_key", SecretStr(Fernet.generate_key().decode()))


def _no_sudo() -> SandboxApiError:
    """Build the answer of the provider to a root command in an image with no ``sudo``, as a real box gave it.

    Returns:
        The SDK's error.
    """
    return SandboxApiError(
        httpx.Response(400),  # ty: ignore[invalid-argument-type]
        "HTTP 400: [invalid_argument] executable file not found in $PATH: sudo (code=executable_not_found)",
        data={"error": {"code": "executable_not_found"}},
    )


class RootBox(ShellBox):
    """A shell box that keeps which commands ran as root, and has a pretended Docker."""

    def __init__(self, root: Path, image: Path | None, docker: str) -> None:
        """Use a folder as the box.

        Args:
            root: The folder.
            image: The folder to start from.
            docker: ``""`` for no Docker, ``"up"`` or ``"broken"``.
        """
        super().__init__(root, image)
        self.docker = docker
        self.as_root: list[str] = []
        self.has_sudo = True
        self.start_error: Exception | None = None

    async def start(self) -> None:
        """Make the folder and the pretended tools.

        Raises:
            Exception: The error that the test wants in place of a start.
        """
        if self.start_error is not None:
            raise self.start_error
        await super().start()
        if not self.docker:
            return
        for folder in ("var/run", "var/log"):
            (self.root / folder).mkdir(parents=True, exist_ok=True)
        (self.root / "var/run/docker.sock").touch()
        tools = Path(self.path.split(":")[0])
        scripts = {
            "setsid": '#!/bin/bash\nexec "$@"\n',
            "sleep": "#!/bin/bash\n",
            "dockerd": '#!/bin/bash\necho "no kernel module" >&2\n',
            "docker": f'#!/bin/bash\n[ "$1" = info ] && exit {int(self.docker != "up")}\nprintf "db\\nweb\\n"\n',
        }
        for name, script in scripts.items():
            (tools / name).write_text(script)
            (tools / name).chmod(0o755)

    async def exec(self, command: str, *, on_output: Any = None, sudo: bool = False, **options: Any) -> ExecResult:
        """Run a command, and keep every system path inside the box's folder.

        Args:
            command: The command.
            on_output: Takes the output.
            sudo: Whether it runs as root.
            **options: The other options.

        Returns:
            The result.
        """
        assert "env" not in options, "a sandbox that got values in its environment keeps no image"
        if sudo:
            self.as_root.append(command)
            if not self.has_sudo:
                raise _no_sudo()
        inside = command.replace("/var/", f"{self.root}/var/").replace("/run/docker/", f"{self.root}/run/docker/")
        return await super().exec(inside, on_output=on_output, **options)

    async def upload_files(self, files: Mapping[str, str]) -> None:
        """Write text files, which the real provider does as root.

        Args:
            files: Maps paths to their text.
        """
        if not self.has_sudo:
            raise _no_sudo()
        await super().upload_files(files)


class Rig:
    """One user with an environment, a wallet, shell boxes and fake clocks."""

    def __init__(self, tmp_path: Path, *, cents: int = 10_000, script: str = "echo made > tool.txt") -> None:
        """Store the environment.

        Args:
            tmp_path: The test's folder.
            cents: The user's credit.
            script: The setup script.
        """
        self.path = tmp_path
        self.engine = chat_database(tmp_path)
        fund(self.engine, cents)
        self.boxes: list[RootBox] = []
        self.options: list[dict[str, Any]] = []
        self.snapshots = FolderSnapshots(tmp_path)
        self.seconds = 1000.0
        self.today = datetime(2026, 12, 24, tzinfo=UTC)
        self.docker = ""
        self.has_sudo = True
        self.broken_starts = 0
        self.start_error: Exception = ConnectionError("no answer")
        # The transfer of each new box: what the provider counts while it runs, and what it adds after the stop.
        self.transferred = 0
        self.late = 0
        row = new_default("alice")
        row.network_level, row.allow_package_managers = "none", False
        row.setup_script = script
        self.id = row.id
        with Session(self.engine) as session:
            session.add(row)
            session.commit()

    def edit(self, **values: Any) -> None:
        """Change the stored environment.

        Args:
            **values: The columns.
        """
        with Session(self.engine) as session:
            row = session.get_one(ChatEnvironmentModel, self.id)
            for name, value in values.items():
                setattr(row, name, value)
            session.commit()

    def row(self) -> ChatEnvironmentModel:
        """Read the stored environment.

        Returns:
            The detached row.
        """
        with Session(self.engine) as session:
            row = session.get_one(ChatEnvironmentModel, self.id)
            session.expunge(row)
            return row

    def open_box(self, _name: str, snapshot_id: str | None = None, **options: Any) -> Any:
        """Make a stopped box.

        Args:
            _name: The chat, or the setup.
            snapshot_id: The image.
            **options: The other options.

        Returns:
            The box.
        """
        self.options.append({"snapshot_id": snapshot_id, **options})
        image = None if snapshot_id is None else self.path / snapshot_id
        self.boxes.append(RootBox(self.path / f"box-{len(self.boxes)}", image, self.docker))
        self.boxes[-1].network_policy = options.get("network", NetworkPolicy(disabled=True))
        self.boxes[-1].transferred, self.boxes[-1].late = self.transferred, self.late
        self.boxes[-1].has_sudo = self.has_sudo
        if self.broken_starts:
            self.broken_starts -= 1
            self.boxes[-1].start_error = self.start_error
        return self.boxes[-1]

    def setup(self, **changes: Any) -> EnvironmentSetup:
        """Build the setup as a backend does.

        Args:
            **changes: Replaced fields.

        Returns:
            The setup.
        """
        fields: dict[str, Any] = {
            "engine": self.engine,
            "username": "alice",
            "load": partial(environment_of_chat, self.engine, "alice", "chat-1"),
            "factory": lambda environment, _image_options: self.open_box("setup", network=environment.network()),
            "images": ChatBoxImages(self.engine, "alice", "base"),
            "snapshots": PaidSnapshots(self.engine, "alice", self.snapshots),
            "hold": partial(BoxHold, self.engine, "alice", 8),
            "lifetime": 3600,
            "clock": lambda: self.seconds,
            "now": lambda: self.today,
            "tick": 0.01,
        }
        return EnvironmentSetup(**{**fields, **changes})

    def runner(self) -> SandboxCommandRunner:
        """Open a chat of the environment.

        Returns:
            Its runner.
        """
        return SandboxCommandRunner(
            "chat-1",
            lambda _skip: (set(), []),
            environment_factory=self.open_box,
            clock=lambda: self.seconds,
            snapshots=self.snapshots,
            hold=partial(BoxHold, self.engine, "alice", 8),
            environment=ChatBoxEnvironment(self.setup()),
        )


def run(runner: SandboxCommandRunner, command: str) -> str:
    """Run one agent command.

    Args:
        runner: The chat's runner.
        command: The command.

    Returns:
        What the agent reads.
    """
    return runner.exec_command(command, yield_time_ms=20_000, variables=True)


def hook(rig: Rig, **hooks: Callable[[], None]) -> None:
    """Run other work inside the image copy or the start of each new box.

    Args:
        rig: The rig whose boxes get the hooks.
        **hooks: ``on_prepare`` and ``on_start``.
    """
    open_box = rig.open_box

    def hooked(_name: str, snapshot_id: str | None = None, **options: Any) -> Any:
        """Make a box with the hooks.

        Args:
            _name: The chat, or the setup.
            snapshot_id: The image.
            **options: The other options.

        Returns:
            The box.
        """
        box = open_box(_name, snapshot_id, **options)
        for hook_name, action in hooks.items():
            setattr(box, hook_name, action)
        return box

    rig.open_box = hooked


def start_box(rig: Rig, place: str) -> str:
    """Start the box of a chat or of a setup.

    Args:
        rig: The rig; its script is empty for a chat, so no setup runs first.
        place: ``chat`` or ``setup``.

    Returns:
        The reason why no box opened, or the output of the first command.
    """
    if place == "chat":
        return run(rig.runner(), "echo works")
    try:
        rig.setup().prepare()
    except BoxHoldError as error:
        return str(error)
    return "works"


PLACES = [("chat", ""), ("setup", "true")]


@pytest.mark.parametrize(("place", "script"), PLACES)
def test_the_hold_opens_after_the_image_copy_and_before_the_box(tmp_path: Path, place: str, script: str) -> None:
    """A slow copy uses no box time, and the provider makes no box without a hold."""
    rig = Rig(tmp_path, script=script)
    holds: list[tuple[str, int]] = []
    hook(
        rig,
        on_prepare=lambda: holds.append(("copy", open_holds(rig.engine))),
        on_start=lambda: holds.append(("start", open_holds(rig.engine))),
    )
    assert "works" in start_box(rig, place)
    assert holds == [("copy", 0), ("start", 1)]


@pytest.mark.parametrize("cause", ["swept", "aged"])
@pytest.mark.parametrize(("place", "script"), PLACES)
def test_a_box_whose_hold_died_while_it_started_is_closed(tmp_path: Path, place: str, script: str, cause: str) -> None:
    """No command runs in a box that nobody pays, and nothing is charged for it."""
    rig = Rig(tmp_path, script=script)

    def spoil() -> None:
        """End the hold, or make it older than the time that it covers."""
        if cause == "swept":
            settle_lost_holds(rig.engine, datetime.now(UTC) + timedelta(hours=1))
            return
        with Session(rig.engine) as session:
            old = datetime.now(UTC) - timedelta(seconds=HOLD_SECONDS)
            session.execute(update(ExecutionOperationModel).values(updated_at=old))
            session.commit()

    hook(rig, on_start=spoil)
    assert "took too long to start" in start_box(rig, place)
    assert [(box.stopped, box.seen) for box in rig.boxes] == [(True, [])]
    assert (open_holds(rig.engine), wallet_charges(rig.engine)) == (0, [])


def test_a_start_that_the_wallet_stops_keeps_the_saved_copy(tmp_path: Path) -> None:
    """An empty wallet says nothing about the copy, so the user does not pay the setup again."""
    rig = Rig(tmp_path)
    rig.setup().prepare()
    kept = rig.row().saved_copy
    fund(rig.engine, 0)
    assert "did not run" in run(rig.runner(), "echo works")
    assert rig.row().saved_copy == kept is not None
    assert not [event for event in rig.snapshots.events if event.startswith("drop")]


def test_a_long_image_copy_keeps_the_claim_of_the_setup(tmp_path: Path) -> None:
    """Another chat must not take the setup while this one still copies the image."""
    rig = Rig(tmp_path)
    signed: list[bool] = []

    def copy_slowly() -> None:
        """Let two minutes pass, and wait for a sign of life."""
        rig.today += timedelta(minutes=2)
        rig.seconds += 120
        until = time.monotonic() + 5
        while time.monotonic() < until and (rig.row().setup or {}).get("at") != rig.today.isoformat():
            time.sleep(0.02)
        signed.append((rig.row().setup or {}).get("at") == rig.today.isoformat())

    hook(rig, on_prepare=copy_slowly)
    rig.setup().prepare()
    assert signed == [True]


def test_a_chat_that_closes_during_the_image_copy_opens_no_box(tmp_path: Path) -> None:
    """The user left, so no box and no hold follow the copy."""
    rig = Rig(tmp_path)
    stopped = threading.Event()
    hook(rig, on_prepare=stopped.set)
    with pytest.raises(SetupStoppedError):
        rig.setup().prepare(stopped=stopped)
    assert [box.seen for box in rig.boxes] == [[]]
    assert (open_holds(rig.engine), wallet_charges(rig.engine)) == (0, [])


def test_the_setup_runs_first_and_a_second_chat_starts_from_its_copy(tmp_path: Path) -> None:
    """The script ran before the first command, and the next chat has its files with no second run."""
    rig = Rig(tmp_path, script="echo ran >> tool.txt")
    first, second = rig.runner(), rig.runner()

    assert "ran\n" in run(first, "cat tool.txt")
    assert run(second, "cat tool.txt").count("ran") == 1

    assert [box.as_root != [] for box in rig.boxes][:1] == [True]
    assert [options["snapshot_id"] for options in rig.options] == [None, "snap-1", "snap-1"]
    assert not (rig.boxes[1].root / ".skynet-setup.sh").exists()
    first.close()
    second.close()
    assert open_holds(rig.engine) == 0


def test_a_setup_that_cannot_start_a_thread_still_keeps_its_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The user paid for the script, so the next chat starts from its copy and runs it no second time."""
    rig = Rig(tmp_path, script="echo ran >> tool.txt")
    failed = no_thread(monkeypatch, "chat-box-work")
    first, second = rig.runner(), rig.runner()

    assert "ran\n" in run(first, "cat tool.txt")
    assert run(second, "cat tool.txt").count("ran") == 1

    assert failed
    assert [options["snapshot_id"] for options in rig.options] == [None, "snap-1", "snap-1"]
    first.close()
    second.close()
    assert open_holds(rig.engine) == 0


def test_the_script_runs_as_root_and_gets_no_variable(tmp_path: Path) -> None:
    """The variables reach each agent command, and never the setup, its sandbox or its copy."""
    rig = Rig(tmp_path, script='printf "[%s]" "$TOKEN" > seen.txt')
    rig.edit(variables=seal_variables(f'TOKEN="{VALUE}"'))
    runner = rig.runner()

    assert f"[]{VALUE}" in run(runner, 'cat seen.txt; printf "%s" "$TOKEN"')

    assert "/bin/bash .skynet-setup.sh" in rig.boxes[0].as_root[0]
    assert not any("s3cret" in text for text in rig.boxes[0].seen)
    assert not any(b"s3cret" in file.read_bytes() for file in (tmp_path / "snap-1").rglob("*") if file.is_file())
    runner.close()


def test_a_command_can_run_without_the_variables(tmp_path: Path) -> None:
    """A follow-up turn asks for this, also in a box whose earlier commands had them."""
    rig = Rig(tmp_path, script="")
    rig.edit(variables=seal_variables(f'TOKEN="{VALUE}"'))
    runner = rig.runner()
    show = 'printf "[%s]" "$TOKEN"'

    assert "[]" in runner.exec_command(show, yield_time_ms=20_000, variables=False)
    assert f"[{VALUE}]" in run(runner, show)
    assert "[]" in runner.exec_command(show, yield_time_ms=20_000, variables=False)

    assert len(rig.boxes) == 1
    runner.close()
    restarted = rig.runner()
    assert "[]" in restarted.exec_command(show, yield_time_ms=20_000, variables=False)
    assert len(rig.boxes) == 2
    restarted.close()


def test_a_command_that_runs_again_in_a_new_box_still_gets_no_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The box can close just before the command, and the second try must keep the turn's rule."""
    rig = Rig(tmp_path, script="")
    rig.edit(variables=seal_variables(f'TOKEN="{VALUE}"'))
    runner = rig.runner()
    runner.set_workspace(None)
    launch, tries = runner._launch, []

    def closed_once(*args: Any, **options: Any) -> str:
        """Close the box before the first try.

        Args:
            *args: The arguments of the launch.
            **options: Its options.

        Returns:
            Why the command did not start, or an empty string.
        """
        tries.append(options)
        return attachment_sandbox._CLOSED_FIRST if len(tries) == 1 else launch(*args, **options)

    monkeypatch.setattr(runner, "_launch", closed_once)
    assert "[]" in runner.exec_command('printf "[%s]" "$TOKEN"', yield_time_ms=20_000, variables=False)
    assert len(tries) == 2
    runner.close()


@pytest.mark.parametrize(
    ("change", "runs"),
    [
        ({"setup_script": "echo other > tool.txt"}, 2),
        ({"network_level": "limited", "allowed_hosts": ["pypi.org"]}, 2),
        ({"name": "Renamed"}, 1),
        ({"variables": "sealed"}, 1),
    ],
)
def test_what_makes_the_copy_again(tmp_path: Path, change: dict[str, Any], runs: int) -> None:
    """A changed script or allowed host makes a new copy and deletes the old one; other edits do not."""
    rig = Rig(tmp_path)
    if "variables" in change:
        change = {"variables": seal_variables("A=1")}
    rig.setup().prepare()
    rig.edit(**change)

    prepared = rig.setup().prepare()

    assert len(rig.boxes) == runs
    assert prepared.ran == (runs == 2)
    wait_for_deletes()
    assert rig.snapshots.events == (["take"] if runs == 1 else ["take", "take", "drop snap-1"])


def test_a_copy_is_made_again_after_two_days(tmp_path: Path) -> None:
    """An old copy does not stand, and the sweep deletes one that no chat asked for."""
    rig = Rig(tmp_path)
    rig.setup().prepare()
    rig.today += COPY_LIFE - timedelta(seconds=1)
    assert not rig.setup().prepare().ran
    assert drop_old_copies(rig.engine, rig.snapshots, rig.today) == 0

    rig.today += timedelta(seconds=1)
    assert rig.setup().prepare().ran
    rig.today += COPY_LIFE

    assert drop_old_copies(rig.engine, rig.snapshots, rig.today) == 1
    assert rig.row().saved_copy is None
    assert not (tmp_path / "snap-2").exists()


@pytest.mark.parametrize("code", [0, 3])
def test_a_noisy_script_keeps_only_the_end_of_its_output(tmp_path: Path, code: int) -> None:
    """Skynet never reads the whole output into its memory, and the copy has no log file."""
    rig = Rig(tmp_path, script=f"yes 0123456789 | head -c 30000000; echo; echo the last line >&2; exit {code}")

    with nullcontext() if code == 0 else pytest.raises(SetupFailedError, match="the last line"):
        rig.setup().prepare()

    assert max(len(text) for text in rig.boxes[0].seen) <= 4 * OUTPUT_KEPT_CHARS
    output = (rig.row().setup or {})["output"]
    assert output.endswith("the last line\n")
    assert len(output) == OUTPUT_KEPT_CHARS
    assert not list(rig.boxes[0].root.glob(".skynet-setup*"))


def test_a_running_setup_shows_its_output_so_far(tmp_path: Path) -> None:
    """The user can read the output while the script still runs."""
    # The limit ends the script of a failed test, because the end of its box's shell does not reach it.
    wait = "for _ in {1..1200}; do [ -e go ] && break; sleep 0.05; done"
    rig = Rig(tmp_path, script=f"echo first; {wait}; echo second")
    seen: list[str] = []

    def clock() -> float:
        """Pass the time of one sign with each read, and let the script end when its output is stored.

        Returns:
            The time.
        """
        rig.seconds += 31
        if rig.boxes and "first" in (text := (rig.row().setup or {}).get("output", "")):
            seen.append(text)
            (rig.boxes[0].root / "go").touch()
        return rig.seconds

    rig.setup(clock=clock, lifetime=10**6).prepare()

    assert seen[0] == "first\n"
    assert (rig.row().setup or {})["output"] == "first\nsecond\n"


def test_a_failed_setup_shows_its_output_and_opens_no_sandbox(tmp_path: Path) -> None:
    """The agent reads the exit code and the output; the next command does not pay for the same failure."""
    rig = Rig(tmp_path, script="echo no such package; exit 7")
    runner = rig.runner()

    text = run(runner, "echo hello")

    assert "exit code 7" in text
    assert "no such package" in text
    assert "hello" not in text.replace("echo hello", "")
    assert rig.snapshots.events == []
    setup = rig.row().setup or {}
    assert (setup["state"], setup["reason"]) == ("failed", "exit code 7")
    assert "no such package" in run(runner, "echo hello")
    assert len(rig.boxes) == 1
    rig.today += FAILURE_KEPT
    run(runner, "echo hello")
    assert len(rig.boxes) == 2
    runner.close()
    assert open_holds(rig.engine) == 0


def test_an_image_with_no_sudo_opens_the_chat_without_its_setup(tmp_path: Path) -> None:
    """The user reads the cause, the chat still has a sandbox, and no other chat pays for the same failure."""
    rig = Rig(tmp_path)
    rig.has_sudo = False
    runner = rig.runner()

    text = run(runner, "echo hello; cat tool.txt")

    assert "has no `sudo`" in text
    assert "hello" in text.replace("echo hello", "")
    assert "made" not in text
    setup = rig.row().setup or {}
    assert (setup["state"], "no `sudo`" in setup["reason"]) == ("failed", True)
    assert len(rig.boxes) == 2, "one box for the setup and one for the chat"
    assert "`sudo`" not in run(runner, "echo again")
    runner.close()

    rig.today += FAILURE_KEPT
    other = rig.runner()
    assert "has no `sudo`" in run(other, "echo hello")
    assert len(rig.boxes) == 3, "the image cannot change, so its failure is kept longer than a script's"
    other.close()

    rig.has_sudo = True
    assert rig.setup().prepare(again=True).snapshot_id, "the user's test always runs"
    assert open_holds(rig.engine) == 0


def test_another_refusal_of_the_provider_is_tried_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a missing ``sudo`` is a fault of the image; a refusal for another reason keeps no failure."""
    rig = Rig(tmp_path)
    rig.has_sudo = False
    refused = SandboxApiError(httpx.Response(400), "bad")  # ty: ignore[invalid-argument-type]
    monkeypatch.setattr(f"{__name__}._no_sudo", lambda: refused)

    with pytest.raises(attachment_sandbox.WorkspaceError, match="did not run"):
        rig.setup().prepare()

    assert (rig.row().setup or {})["state"] == "stopped"


def test_a_correct_script_runs_at_once_after_a_failure(tmp_path: Path) -> None:
    """A kept failure stands only for the script that failed, and never stops the user's test run."""
    rig = Rig(tmp_path, script="exit 1")
    for again in (False, True):
        with pytest.raises(SetupFailedError):
            rig.setup().prepare(again=again)
    assert len(rig.boxes) == 2
    rig.edit(setup_script="echo ok > tool.txt")

    assert rig.setup().prepare().ran


def test_a_test_run_replaces_a_fresh_copy(tmp_path: Path) -> None:
    """The user's test runs the script also when a copy exists."""
    rig = Rig(tmp_path)
    rig.setup().prepare()

    assert rig.setup().prepare(again=True).snapshot_id == "snap-2"
    wait_for_deletes()
    assert rig.snapshots.events == ["take", "take", "drop snap-1"]


def _age_images(rig: Rig, days: float) -> None:
    """Let the provider store every image for some days.

    Args:
        rig: The rig.
        days: The time.
    """
    then = datetime.now(UTC) - timedelta(days=days)
    with Session(rig.engine) as session:
        session.execute(
            update(ExecutionOperationModel)
            .where(ExecutionOperationModel.cost_kind == "storage")
            .values(created_at=then, dispatched_at=then)
        )
        session.commit()


def test_the_user_pays_for_the_setup_and_the_storage(tmp_path: Path) -> None:
    """The wallet pays the setup's box at once, and the copy's storage for the time that it existed, each once."""
    rig = Rig(tmp_path)
    rig.snapshots.size = 200_000_000_000
    setup = rig.setup()
    take = rig.snapshots.take

    def slow(env: Any, stopped: Callable[[], None] = lambda: None) -> dict[str, Any]:
        """Let the setup's sandbox live 100 seconds.

        Args:
            env: The box.
            stopped: Hears that the box is stopped.

        Returns:
            The snapshot.
        """
        rig.seconds += 100
        return take(env, stopped)

    rig.snapshots.take = slow  # type: ignore[method-assign]
    setup.prepare()

    boxes = wallet_charges(rig.engine)
    assert len(boxes) == 1
    assert setup.take_cents() == sum(boxes)
    assert setup.take_cents() == 0
    assert open_holds(rig.engine) == 1

    _age_images(rig, 5)
    now = datetime.now(UTC)
    rig.edit(saved_copy={**(rig.row().saved_copy or {}), "created_at": (now - timedelta(days=5)).isoformat()})
    assert settle_ended_storage(rig.engine) == 0, "a copy that an environment names is still stored"
    # The sweep comes three days late, and the user pays only the two days in which a chat could use the copy.
    assert drop_old_copies(rig.engine, rig.snapshots, now) == 1
    assert settle_ended_storage(rig.engine) == 0
    storage = snapshot_storage_cents(rig.snapshots.size, int(COPY_LIFE.total_seconds() * 1000))
    assert abs(sum(wallet_charges(rig.engine)) - sum(boxes) - storage) <= 1
    assert open_holds(rig.engine) == 0


def test_the_wait_for_the_last_count_of_a_setup_costs_no_box_time(tmp_path: Path) -> None:
    """The image of the setup stopped the box, so the user pays the box only until then."""
    rig = Rig(tmp_path)
    open_box = rig.open_box

    def slow_count(*args: Any, **options: Any) -> Any:
        """Make a box whose final count takes ten minutes.

        Args:
            *args: The positional arguments of the factory.
            **options: The keyword arguments of the factory.

        Returns:
            The box.
        """
        box = open_box(*args, **options)
        box.on_stop = lambda: setattr(rig, "seconds", rig.seconds + 600)
        return box

    rig.open_box = slow_count  # type: ignore[method-assign]
    rig.setup().prepare()

    assert rig.boxes[-1].receipt
    assert wallet_charges(rig.engine) == [], "no time passed before the stop"


def test_a_copy_that_no_environment_names_is_settled(tmp_path: Path) -> None:
    """A backend that stopped between the image and the row leaves no hold on the user's funds."""
    rig = Rig(tmp_path)
    rig.snapshots.size = 200_000_000_000
    rig.setup().prepare()
    rig.edit(saved_copy=None)
    _age_images(rig, 1)

    assert settle_ended_storage(rig.engine, keeper=rig.snapshots) == 1
    assert open_holds(rig.engine) == 0


def test_a_copy_that_ended_before_is_never_used_and_costs_nothing_more(tmp_path: Path) -> None:
    """An edit ends a copy, so the replacement charges it only until the edit."""
    rig = Rig(tmp_path)
    rig.snapshots.size = 200_000_000_000
    rig.setup().prepare()
    _age_images(rig, 1)
    now = datetime.now(UTC)
    copy = {**(rig.row().saved_copy or {}), "created_at": (now - timedelta(days=1)).isoformat()}
    rig.edit(saved_copy={**copy, "ended": (now - timedelta(hours=12)).isoformat()})
    rig.today = now
    before = sum(wallet_charges(rig.engine))
    rig.snapshots.size = 0

    assert rig.setup().prepare().ran

    wait_for_deletes()
    assert rig.snapshots.events == ["take", "take", "drop snap-1"]
    storage = snapshot_storage_cents(200_000_000_000, 12 * 3_600_000)
    assert abs(sum(wallet_charges(rig.engine)) - before - storage) <= 1


@pytest.mark.parametrize("failure", ["wallet", "crash"])
def test_a_copy_stays_named_until_its_charge_ended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """The next sweep ends what a failed wallet or a stopped backend left, at the first end time."""
    rig = Rig(tmp_path)
    rig.setup().prepare()
    rig.today += COPY_LIFE + timedelta(hours=1)
    with monkeypatch.context() as broken:
        if failure == "wallet":
            broken.setattr(PaidSnapshots, "drop", lambda *_: False)
            assert drop_old_copies(rig.engine, rig.snapshots, rig.today) == 0
        else:
            broken.setattr(PaidSnapshots, "drop", Mock(side_effect=KeyboardInterrupt))
            with pytest.raises(KeyboardInterrupt):
                drop_old_copies(rig.engine, rig.snapshots, rig.today)
    left = rig.row().saved_copy or {}
    assert datetime.fromisoformat(left["ended"]) == datetime.fromisoformat(left["created_at"]) + COPY_LIFE

    assert drop_old_copies(rig.engine, rig.snapshots, rig.today + timedelta(hours=1)) == 1
    assert rig.row().saved_copy is None
    assert rig.snapshots.events == ["take", "drop snap-1"]


def test_a_provider_that_does_not_answer_holds_the_sweep_for_one_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sweep starts no delete after its time limit, and a copy that failed before does not go first."""
    rig = Rig(tmp_path)
    made = (rig.today - COPY_LIFE).isoformat()
    rig.edit(saved_copy={"id": "failed-before", "created_at": made, "ended": made})
    with Session(rig.engine) as session:
        row = new_default("bob")
        row.saved_copy = {"id": "not-tried", "created_at": made}
        session.add(row)
        session.commit()
    tried: list[str] = []
    monotonic = time.monotonic
    # Each delete fails after two minutes.
    monkeypatch.setattr(time, "monotonic", lambda: monotonic() + 120 * len(tried))
    keeper = Mock(drop=lambda copy: tried.append(copy["id"]))

    assert drop_old_copies(rig.engine, keeper, rig.today) == 0

    assert tried == ["not-tried"]


def test_a_wallet_that_cannot_hold_the_storage_keeps_no_copy(tmp_path: Path) -> None:
    """The setup stops with a clear reason, and the provider stores nothing."""
    rig = Rig(tmp_path)
    rig.snapshots.size = 10**16

    with pytest.raises(BoxHoldError, match="storage"):
        rig.setup().prepare()

    assert rig.row().saved_copy is None
    assert rig.snapshots.events == ["take", "drop snap-1"]
    assert open_holds(rig.engine) == 0


def test_a_copy_with_no_reported_size_costs_nothing(tmp_path: Path) -> None:
    """The user never pays for a guess."""
    rig = Rig(tmp_path)
    rig.setup().prepare()

    assert sum(wallet_charges(rig.engine)) == 0
    assert open_holds(rig.engine) == 0


def _no_storage(monkeypatch: pytest.MonkeyPatch, rig: Rig) -> None:
    """Fail the provider's snapshot.

    Args:
        monkeypatch: Unused.
        rig: The rig.
    """
    rig.snapshots.fails = True


def _no_row(monkeypatch: pytest.MonkeyPatch, rig: Rig) -> None:
    """Fail the write of the copy.

    Args:
        monkeypatch: Replaces the write.
        rig: Unused.
    """

    def fail(*_: Any) -> None:
        """Fail like a database.

        Raises:
            ConnectionError: Always.
        """
        raise ConnectionError("no database")

    monkeypatch.setattr(EnvironmentSetup, "_store", fail)


def _no_start(monkeypatch: pytest.MonkeyPatch, rig: Rig) -> None:
    """Fail the start of the sandbox.

    Args:
        monkeypatch: Unused.
        rig: The rig.
    """
    rig.broken_starts = 1


@pytest.mark.parametrize("fault", [_no_storage, _no_row, _no_start])
def test_a_fault_that_is_not_the_scripts_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: Callable[[pytest.MonkeyPatch, Rig], None]
) -> None:
    """No hold stays open, no copy stays stored, and the next command tries again."""
    rig = Rig(tmp_path)
    with monkeypatch.context() as patch:
        fault(patch, rig)
        with pytest.raises(attachment_sandbox.WorkspaceError):
            rig.setup().prepare()
    rig.snapshots.fails = False
    wait_for_deletes()

    assert open_holds(rig.engine) == 0
    assert all(box.stopped for box in rig.boxes)
    assert not [path for path in tmp_path.glob("snap-*") if path.is_dir()]
    assert (rig.row().setup or {})["state"] == "stopped"
    assert rig.setup().prepare().ran


def test_an_empty_wallet_starts_no_setup(tmp_path: Path) -> None:
    """The wallet pays before the sandbox starts."""
    rig = Rig(tmp_path, cents=0)

    with pytest.raises(BoxHoldError):
        rig.setup().prepare()

    # The object of the box exists for the copy of its image, but nothing started at the provider.
    assert [box.root.exists() for box in rig.boxes] == [False]


def test_an_edit_while_the_script_runs_makes_the_new_copy(tmp_path: Path) -> None:
    """A copy of an old script is deleted, and the chat gets the new one."""
    rig = Rig(tmp_path)
    edits = iter(["echo new > tool.txt"])

    def edit() -> None:
        """Change the script at the first run."""
        for script in edits:
            rig.edit(setup_script=script)
            break

    prepared = rig.setup().prepare(on_run=edit)

    wait_for_deletes()
    assert (tmp_path / str(prepared.snapshot_id) / "tool.txt").read_text() == "new\n"
    assert "drop snap-1" in rig.snapshots.events


def test_two_chats_share_one_run(tmp_path: Path) -> None:
    """A chat that finds a running setup waits for its copy."""
    rig = Rig(tmp_path)
    second: list[Any] = []
    waiter = threading.Thread(target=lambda: second.append(rig.setup().prepare()))

    first = rig.setup().prepare(on_run=waiter.start)
    waiter.join(20)

    assert second[0].snapshot_id == first.snapshot_id
    assert not second[0].ran
    assert len(rig.boxes) == 1


def test_a_lost_backends_claim_ends(tmp_path: Path) -> None:
    """A claim with no sign of life does not stop the environment for ever."""
    rig = Rig(tmp_path)
    rig.edit(setup={"state": "running", "token": "gone", "at": (rig.today - timedelta(minutes=4)).isoformat()})

    assert rig.setup().prepare().ran


def test_a_close_ends_a_running_setup(tmp_path: Path) -> None:
    """A chat that closes does not wait for the script, and pays only for the time until then."""
    rig = Rig(tmp_path, script="sleep 30")
    stopped = threading.Event()

    with pytest.raises(SetupStoppedError):
        rig.setup().prepare(stopped=stopped, on_run=lambda: threading.Timer(0.5, stopped.set).start())

    assert rig.boxes[0].stopped
    assert open_holds(rig.engine) == 0


def test_another_users_copy_is_out_of_reach(tmp_path: Path) -> None:
    """A setup for bob that names alice's environment finds no row and starts nothing."""
    rig = Rig(tmp_path)
    rig.setup().prepare()
    fund(rig.engine, 1000, "bob")

    with pytest.raises(attachment_sandbox.WorkspaceError):
        rig.setup(username="bob").prepare()

    assert len(rig.boxes) == 1


def _answer(status: int) -> SandboxApiError:
    """Build an error answer of the sandbox provider.

    Args:
        status: The HTTP status.

    Returns:
        The SDK's error.
    """
    return SandboxApiError(httpx.Response(status), "refused")  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize(
    ("error", "kept"),
    [
        (_answer(400), False),
        (_answer(404), False),
        (_answer(410), False),
        (_answer(422), False),
        (_answer(401), True),
        (_answer(403), True),
        (_answer(429), True),
        (_answer(500), True),
        (_answer(503), True),
        (ConnectionError("no answer"), True),
        (TimeoutError(), True),
        (SandboxTransientError("busy"), True),
    ],
    ids=lambda value: str(getattr(value, "status_code", "") or type(value).__name__) if value is not True else "kept",
)
def test_only_a_copy_that_is_gone_or_unusable_is_made_again(tmp_path: Path, error: Exception, kept: bool) -> None:
    """The user does not pay a second setup because the provider had an outage at one start."""
    rig = Rig(tmp_path)
    first = rig.setup().prepare().snapshot_id
    runner = rig.runner()
    rig.broken_starts, rig.start_error = 1, error

    failed = run(runner, "cat tool.txt")

    assert "made" not in failed
    wait_for_deletes()
    assert ((rig.row().saved_copy or {}).get("id") == first) is kept
    assert (tmp_path / str(first)).is_dir() is kept
    assert "made" in run(runner, "cat tool.txt")
    setups = [box for box in rig.boxes if any(".skynet-setup.sh" in command for command in box.as_root)]
    assert len(setups) == (1 if kept else 2)
    runner.close()


@pytest.mark.parametrize("step", ["replaced", "edited", "not stored", "lost"])
def test_no_step_of_the_user_waits_for_the_delete_of_a_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """The provider answers the delete late; the chat has its new copy before that, and the old one goes after it."""
    rig = Rig(tmp_path)
    rig.snapshots.size = 200_000_000_000
    answered = threading.Event()
    waited: list[bool] = []
    drop = rig.snapshots.drop

    def slow(snapshot: Mapping[str, Any]) -> bool:
        """Delete only when the provider answers."""
        waited.append(answered.wait(5))
        return drop(snapshot)

    monkeypatch.setattr(rig.snapshots, "drop", slow)
    setup = rig.setup()
    if step == "edited":
        edits = iter(["echo new > tool.txt"])

        def edit() -> None:
            """Change the script at the first run."""
            for script in edits:
                rig.edit(setup_script=script)

        setup.prepare(on_run=edit)
    elif step == "not stored":
        with monkeypatch.context() as broken:
            broken.setattr(setup, "_store", Mock(side_effect=ConnectionError))
            with pytest.raises(attachment_sandbox.WorkspaceError):
                setup.prepare()
    else:
        first = str(setup.prepare().snapshot_id)
        if step == "lost":
            setup.forget_copy(first)
            assert "ended" in (rig.row().saved_copy or {})
        setup.prepare(again=True)
    assert waited == []

    answered.set()
    wait_for_deletes()

    assert set(waited) == {True}
    assert "drop snap-1" in rig.snapshots.events
    assert open_holds(rig.engine) == (0 if step == "not stored" else 1)
    assert (rig.row().saved_copy or {}).get("id") == (None if step == "not stored" else "snap-2")


def test_the_agent_learns_the_hosts_once(tmp_path: Path) -> None:
    """The hosts reach the sandbox's firewall and the agent."""
    rig = Rig(tmp_path, script="")
    rig.edit(network_level="limited", allowed_hosts=["pypi.org"])
    runner = rig.runner()

    assert "only these hosts: pypi.org." in run(runner, "true")
    assert "pypi.org" not in run(runner, "true")
    assert rig.options == [{"snapshot_id": None, "network": NetworkPolicy(disabled=False, allowed_hosts=("pypi.org",))}]
    runner.close()


def test_docker_starts_as_root_and_names_the_stopped_containers(tmp_path: Path) -> None:
    """Skynet starts the daemon in each new sandbox; the agent's own commands never run as root."""
    rig = Rig(tmp_path, script="")
    rig.docker = "up"
    runner = rig.runner()

    assert "these containers do not run: db, web." in run(runner, "echo mine")
    assert len(rig.boxes[0].as_root) == 1
    assert "dockerd" in rig.boxes[0].as_root[0]
    runner.close()


def test_the_box_cannot_fill_the_note_with_container_names() -> None:
    """Root in the box chooses what ``docker`` prints, and the note goes to the model."""
    answers = iter([ExecResult(stdout="1000", stderr="", exit_code=0)])

    async def answer(*_args: Any, **_kwargs: Any) -> ExecResult:
        """Answer the group first, and then one very long name.

        Returns:
            The result.
        """
        return next(answers, ExecResult(stdout="ready\n" + "x" * 1_000_000, stderr="", exit_code=0))

    env: Any = SimpleNamespace(exec=answer)
    assert len(start_docker(env)) < 3000


@pytest.mark.parametrize(
    ("docker", "has_sudo", "noted"), [("", False, False), ("", True, False), ("up", False, True), ("up", True, False)]
)
def test_only_an_image_with_docker_names_a_docker_failure(
    tmp_path: Path, docker: str, has_sudo: bool, noted: bool
) -> None:
    """An image with no Docker gets no note, also when it has no ``sudo`` to look for Docker as root."""
    rig = Rig(tmp_path, script="")
    rig.docker, rig.has_sudo = docker, has_sudo
    runner = rig.runner()

    assert ("Docker did not start" in run(runner, "echo mine")) is noted
    runner.close()


def test_a_docker_failure_is_named(tmp_path: Path) -> None:
    """A daemon that does not start never looks like a working one, and other commands still work."""
    rig = Rig(tmp_path, script="")
    rig.docker = "broken"
    runner = rig.runner()

    text = run(runner, "echo mine")

    assert "Docker did not start" in text
    assert "no kernel module" in text
    assert "mine" in text
    runner.close()


def test_the_default_machine_has_claudes_size(monkeypatch: pytest.MonkeyPatch) -> None:
    """The box has 8 virtual CPUs and 16 GB, the wallet hold prices the same size, and each read has a limit."""
    specs: list[Any] = []
    options: list[dict[str, Any]] = []
    monkeypatch.setattr(
        attachment_sandbox, "create_environment", lambda _kind, spec, **more: specs.append(spec) or options.append(more)
    )
    attachment_sandbox._vercel_environment("chat-1")
    attachment_sandbox._vercel_environment(
        "setup", None, NetworkPolicy(disabled=False, allowed_hosts=("pypi.org",)), shared=True
    )

    assert [(spec.resources.cpus, spec.resources.memory_mb) for spec in specs] == [(8, 16 * 1024)] * 2
    assert [spec.network_disabled for spec in specs] == [True, False]
    assert specs[1].allowed_hosts == ("pypi.org",)
    # Only the box of one chat may hold a secret's trace; the setup's copy starts other chats too.
    assert [more.pop("headers_in_snapshot") for more in options] == [True, False]
    limit = {"read_limit_bytes": 16 * 1024 * 1024, "count_network": True, "denied_subnets": BLOCKED_SUBNETS}
    assert options == [limit, limit]
    runner: Any = attachment_sandbox.chat_runner(None, "alice", "size-chat")
    try:
        assert runner._make_hold.args[2] == 8
        assert runner._environment._setup.hold.args[2] == 8
    finally:
        attachment_sandbox.stop_chat_runner("size-chat", "alice")


GB = 1_000_000_000


@pytest.mark.parametrize("hosts", [[], ["pypi.org"]])
def test_the_user_pays_the_transfer_of_a_chat_box_with_a_network(tmp_path: Path, hosts: list[str]) -> None:
    """The last count comes after the stop, and it is paid too; a box with no network pays no transfer."""
    rig = Rig(tmp_path, script="")
    rig.edit(network_level="limited", allowed_hosts=hosts)
    rig.transferred, rig.late = GB, GB // 2
    runner = rig.runner()
    run(runner, "true")
    rig.seconds += 100

    runner.close()

    paid = rig.transferred + rig.late if hosts else 0
    assert sum(wallet_charges(rig.engine)) == box_cents(100, vcpus=8, transferred=paid)
    assert open_holds(rig.engine) == 0


@pytest.mark.parametrize("hosts", [[], ["pypi.org"]])
@pytest.mark.parametrize("script", ["true", "exit 3"])
def test_the_user_pays_the_transfer_of_a_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hosts: list[str], script: str
) -> None:
    """A setup pays what it downloaded, also when it failed."""
    rig = Rig(tmp_path, script=script)
    rig.edit(network_level="limited", allowed_hosts=hosts)
    rig.transferred, rig.late = GB, GB // 2

    def script_takes(seconds: float = 100) -> None:
        """Move the clock while the script runs."""
        rig.seconds += seconds

    monkeypatch.setattr(EnvironmentSetup, "_read_output", lambda *_args, **_options: script_takes())
    with contextlib.suppress(SetupFailedError):
        rig.setup().prepare()

    paid = rig.transferred + rig.late if hosts else 0
    assert sum(wallet_charges(rig.engine)) == box_cents(100, vcpus=8, transferred=paid)
    assert open_holds(rig.engine) == 0


def test_a_setup_stops_when_its_reserved_transfer_is_used_up(tmp_path: Path) -> None:
    """A download above the reserve does not run on, and the user pays the reserve and no more."""
    rig = Rig(tmp_path, script="sleep 5")
    rig.edit(network_level="limited", allowed_hosts=["pypi.org"])
    rig.transferred = 5 * GB

    def clock() -> float:
        """Move one second at each look."""
        rig.seconds += 1
        return rig.seconds

    with pytest.raises(SetupFailedError, match="2 GB of network traffic"):
        rig.setup(clock=clock).prepare()

    assert rig.boxes[0].stopped
    assert rig.row().saved_copy is None
    assert open_holds(rig.engine) == 0
    assert 0 < sum(wallet_charges(rig.engine)) <= box_cents(rig.seconds, vcpus=8, transferred=2 * GB)


def test_a_setup_stops_when_its_traffic_cannot_be_counted(tmp_path: Path) -> None:
    """An unreadable counter is not 0, so the script does not run on; the script is not to blame (NW-l-2, NW-b-6)."""
    rig = Rig(tmp_path, script="sleep 5")
    rig.edit(network_level="limited", allowed_hosts=["pypi.org"])

    def clock() -> float:
        """Move one second at each look."""
        rig.seconds += 1
        return rig.seconds

    hook(rig, on_start=lambda: setattr(rig.boxes[0], "unreadable", True))
    with pytest.raises(attachment_sandbox.WorkspaceError, match="could not measure the network traffic") as caught:
        rig.setup(clock=clock).prepare()

    assert not isinstance(caught.value, SetupFailedError)
    setup = rig.row().setup or {}
    assert (setup["state"], setup["reason"]) == ("stopped", str(caught.value))
    assert rig.boxes[0].stopped
    assert rig.row().saved_copy is None
    assert open_holds(rig.engine) == 0
