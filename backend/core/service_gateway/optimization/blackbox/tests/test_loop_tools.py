"""Unit tests for the contract file's proposer command in the engine loop (SKY-816).

A fake command call stands in for the boxes, so each test sets one box result or failure and needs no
database, no tree store and no subprocess.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import tempfile
import threading
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.billing.guest_model_proxy import MCP_TOKEN_ENV
from core.billing.model_gateway import MCP_RELAY_ROUTE_KEY
from core.exceptions import ServiceError
from core.models import blackbox as blackbox_models
from core.models.blackbox import (
    BLACKBOX_ENGINE_BEST_OF_N,
    BLACKBOX_ENGINE_SHINKA_EVOLVE,
    BLACKBOX_HARNESS_CUSTOM,
    STORED_PAYLOAD_CONTEXT,
    BlackboxProposer,
)
from core.sandbox.grants import Grant
from core.sandbox.trees import BoxFailureError, TreeRejectedError
from core.service_gateway.optimization.blackbox import loop_tools
from core.service_gateway.optimization.blackbox.harness import (
    harness_step_mcp_unsupported,
    harness_step_unsupported,
    reads_harness_dir,
)
from core.service_gateway.optimization.blackbox.harnesses import REGISTRY, HarnessSpec
from core.service_gateway.optimization.blackbox.protocol import (
    EngineContext,
    FileTooLargeError,
    RepoSeed,
    step_entry_refusal,
)
from core.service_gateway.optimization.blackbox.sandbox_contract import CommandResult

_LAB = ".autoresearch"
_SETUP = ["sh", "-c", "mkdir deps"]


class _Commands:
    """Record each box command, its grants and its time limit, and give one result or failure for a command."""

    def __init__(self, outcomes: dict[str, CommandResult | Exception] | None = None) -> None:
        """Set the outcome of the commands that start with a key; every other command exits 0.

        Args:
            outcomes: The result or the error, keyed by the start of the command.
        """
        self.outcomes = outcomes or {}
        self.calls: list[tuple[str, tuple[Grant, ...]]] = []
        self.timeouts: list[tuple[str, float | None]] = []
        self.envs: list[tuple[str, Mapping[str, str] | None]] = []
        self.logins: list[tuple[str, bool]] = []

    def __call__(
        self,
        tree: str,
        command: str,
        grants: tuple[Grant, ...] = (),
        *,
        timeout_seconds: float | None = None,
        env: Mapping[str, str] | None = None,
        login: bool = False,
    ) -> tuple[CommandResult, str]:
        """Run one fake box command.

        Args:
            tree: The tree the command starts from.
            command: The shell command.
            grants: The box's grants.
            timeout_seconds: The command's time limit; ``None`` keeps the box's limit.
            env: The command's extra environment.
            login: Whether the box mounts the CLI login.

        Returns:
            The result and one fixed tree id, so each box round trip gives the same tree.

        Raises:
            Exception: The error that the test set for the command.
        """
        del tree
        self.calls.append((command, grants))
        self.timeouts.append((command, timeout_seconds))
        self.envs.append((command, env))
        self.logins.append((command, login))
        for start, outcome in self.outcomes.items():
            if command.startswith(start):
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome, "after"
        return CommandResult(0), "after"

    def grants(self, part: str) -> list[tuple[Grant, ...]]:
        """Return the grants of each command that holds a text.

        Args:
            part: The text.

        Returns:
            The grants, in call order.
        """
        return [grants for command, grants in self.calls if part in command]


def _proposer(
    commands: _Commands,
    *,
    setup: list[str] | None = None,
    hosts: list[str] | None = None,
    gateway: str = "",
    budget_route: dict[str, str] | None = None,
) -> loop_tools.FileProposer:
    """Build a proposer over the fake command call.

    Args:
        commands: The fake command call.
        setup: The ``[proposer] setup`` argv; none when ``None``.
        hosts: The proposer's hosts.
        gateway: The run's model gateway URL.
        budget_route: The protected run's route; its token is the gateway key. ``None`` for an unprotected run,
            whose gateway holds the managed key.

    Returns:
        The proposer.
    """
    ctx = SimpleNamespace(
        repo_seed=RepoSeed(tree_id="seed"),
        run_command=commands,
        read_file=lambda tree, path, limit=None: b"",
        list_files=lambda tree, path="", executable=False: [],
    )
    options: Any = SimpleNamespace(
        model="m",
        proposer=BlackboxProposer(harness=BLACKBOX_HARNESS_CUSTOM, run_command="my-agent"),
        reasoning_effort=None,
        gateway=SimpleNamespace(url=gateway, api_key=budget_route["token"] if budget_route else "managed-key"),
        budget_route=budget_route,
        repo={"file_proposer": True, "proposer_setup": setup or [], "proposer_hosts": hosts or []},
    )
    return loop_tools.FileProposer(ctx, options, _LAB)  # type: ignore[arg-type]


def test_the_setup_and_the_entry_get_the_proposer_hosts_without_the_model_gateway() -> None:
    """The gateway holds the managed key, so its host never gets a grant; the other hosts do, in both boxes."""
    commands = _Commands()
    proposer = _proposer(commands, setup=_SETUP, hosts=["pypi.org", "gw.example"], gateway="https://gw.example/v1")

    proposer.base("seed")
    proposer.run("start")

    assert commands.grants("mkdir deps") == [(Grant("pypi.org"),)]
    assert commands.grants("my-agent") == [(Grant("pypi.org"),)]
    # The lab removal and the check boxes get no network.
    assert all(
        grants == () for command, grants in commands.calls if "mkdir deps" not in command and "my-agent" not in command
    )


@pytest.mark.parametrize(
    ("budget_route", "env"),
    [({"token": "route-key"}, {"ASCENT_MODEL_KEY": "route-key", "ASCENT_MODEL": "m"}), (None, None)],
)
def test_only_a_protected_run_gives_the_setup_and_the_entry_its_route_key_and_never_in_the_script(
    budget_route: dict[str, str] | None, env: dict[str, str] | None
) -> None:
    """The step log keeps each script, so the key goes in the box's environment; the managed key never goes in.

    Args:
        budget_route: The run's route, or ``None`` for an unprotected run.
        env: The environment that the setup and the entry get.
    """
    commands = _Commands()
    proposer = _proposer(commands, setup=_SETUP, budget_route=budget_route)

    proposer.base("seed")
    proposer.run("start")

    assert [given for command, given in commands.envs if "mkdir deps" in command or "my-agent" in command] == [env] * 2
    assert all(
        given is None for command, given in commands.envs if "mkdir deps" not in command and "my-agent" not in command
    )
    assert not any("route-key" in command or "managed-key" in command for command, _ in commands.calls)


def test_an_entry_that_runs_out_of_time_gives_no_version() -> None:
    """A timed-out command keeps ``start`` and names the timeout, also when its exit code is 0."""
    proposer = _proposer(_Commands({"export ASCENT_MODEL": CommandResult(0, timed_out=True)}))

    tree, failure = proposer.run("start")

    assert tree == "start"
    assert failure is not None
    assert "[proposer] entry command ran out of time" in failure


@pytest.mark.parametrize(
    ("outcomes", "message"),
    [
        (
            {"export ASCENT_MODEL": BoxFailureError("s", "box died")},
            r"setup command .* could not run in a box\. Start a new run",
        ),
        (
            {"export ASCENT_MODEL": TreeRejectedError("s", "hidden path")},
            r"setup command .* left files that the run refuses",
        ),
        ({"rm -rf --": BoxFailureError("s", "box died")}, r"check of the \[proposer\] setup .* could not run"),
        ({"true": BoxFailureError("s", "box died")}, r"check of the \[proposer\] setup .* could not run"),
        ({"true": TreeRejectedError("s", "refused")}, r"check of the \[proposer\] setup .* could not run"),
        ({"true": CommandResult(1)}, r"check of the \[proposer\] setup .* could not run"),
    ],
)
def test_a_box_failure_in_the_setup_or_its_check_gives_its_own_error(
    outcomes: dict[str, CommandResult | Exception], message: str
) -> None:
    """A box that fails is no proof that the setup changed a seed file, so the error says to try again.

    Args:
        outcomes: The box failure, keyed by the start of the command.
        message: The pattern of the error.
    """
    commands = _Commands(outcomes)
    proposer = _proposer(commands, setup=_SETUP)
    # The setup listing names one added path, so the check also runs the ``rm`` of the added paths.
    proposer._ctx.read_file = lambda tree, path, limit=None: b"./deps\0"  # type: ignore[attr-defined]

    with pytest.raises(ServiceError, match=message) as error:
        proposer.base("seed")

    assert "changed or removed files" not in str(error.value)


def test_a_setup_whose_check_tree_differs_from_the_seed_changed_a_seed_file() -> None:
    """When every box works and the trees differ, the error names the changed files, not the box."""
    commands = _Commands({"true": CommandResult(0)})
    proposer = _proposer(commands, setup=_SETUP)
    original = commands.__call__

    def differ(
        tree: str,
        command: str,
        grants: tuple[Grant, ...] = (),
        *,
        timeout_seconds: float | None = None,
        env: Mapping[str, str] | None = None,
    ) -> tuple[CommandResult, str]:
        """Give the seed's round trip another tree than the setup's.

        Args:
            tree: The tree the command starts from.
            command: The shell command.
            grants: The box's grants.
            timeout_seconds: The command's time limit.
            env: The command's extra environment.

        Returns:
            The result and the tree.
        """
        result, after = original(tree, command, grants, timeout_seconds=timeout_seconds, env=env)
        return result, "seed-again" if command == "true" else after

    proposer._ctx.run_command = differ  # type: ignore[attr-defined]
    proposer._ctx.list_files = lambda tree, path="", executable=False: [] if executable else ["a.py", "b.py"]  # type: ignore[attr-defined]
    proposer._ctx.read_file = lambda tree, path, limit=None: b"new" if (tree, path) == ("after", "a.py") else b""  # type: ignore[attr-defined]

    with pytest.raises(ServiceError, match=r"changed or removed files of the repository: a\.py\. ") as error:
        proposer.base("seed")

    assert "b.py" not in str(error.value)


def test_the_setup_and_the_entry_get_thirty_minutes_and_the_other_boxes_keep_their_limit() -> None:
    """The docs give each proposer command 30 minutes; the lab removal and the check boxes keep the box limit."""
    commands = _Commands()
    proposer = _proposer(commands, setup=_SETUP)

    proposer.base("seed")
    proposer.run("start")

    proposer_limits = [
        limit for command, limit in commands.timeouts if "mkdir deps" in command or "my-agent" in command
    ]
    other_limits = {
        limit for command, limit in commands.timeouts if "mkdir deps" not in command and "my-agent" not in command
    }
    assert proposer_limits == [1800, 1800]
    assert other_limits == {None}


def test_a_seed_file_too_large_to_compare_counts_as_changed_only_when_its_size_changed() -> None:
    """The error reads each file with a byte cap; a file above the cap is compared by its size, not loaded."""
    ctx = SimpleNamespace(
        list_files=lambda tree, path="", executable=False: [] if executable else ["a.bin", "b.bin", "c.py"]
    )
    limits: list[int | None] = []

    def read_file(tree: str, path: str, limit: int | None = None) -> bytes:
        """Refuse the large files, and give the same bytes for every other file.

        Args:
            tree: The tree.
            path: The file.
            limit: The byte cap.

        Returns:
            The file bytes.

        Raises:
            FileTooLargeError: For the large files; only ``b.bin`` has another size after the setup.
        """
        limits.append(limit)
        if path.endswith(".bin"):
            size = 2 * loop_tools._COMPARED_BYTES + (tree == "after" and path == "b.bin")
            raise FileTooLargeError(path, size, loop_tools._COMPARED_BYTES)
        return b"same"

    ctx.read_file = read_file

    assert loop_tools._changed_files(ctx, "seed", "after") == (["b.bin"], False)  # type: ignore[arg-type]
    assert limits
    assert set(limits) == {loop_tools._COMPARED_BYTES}


def test_the_seed_change_error_compares_at_most_the_capped_number_of_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """A large repository reads only the first files, so the error path cannot read every file of it.

    Args:
        monkeypatch: Sets a small file cap.
    """
    monkeypatch.setattr(loop_tools, "_COMPARED_FILES", 3)
    reads: list[str] = []
    ctx = SimpleNamespace(
        list_files=lambda tree, path="", executable=False: [] if executable else [f"f{i}" for i in range(10)],
        read_file=lambda tree, path, limit=None: reads.append(path) or b"",
    )

    assert loop_tools._changed_files(ctx, "seed", "after") == ([], True)  # type: ignore[arg-type]
    assert sorted(set(reads)) == ["f0", "f1", "f2"]


def test_the_seed_change_error_names_at_most_the_capped_number_of_added_files() -> None:
    """A setup that adds many files names only the first ones, and no file is read to compare."""
    reads: list[str] = []
    ctx = SimpleNamespace(
        list_files=lambda tree, path="", executable=False: (
            [] if executable or tree == "seed" else [f"f{i:02}" for i in range(25)]
        ),
        read_file=lambda tree, path, limit=None: reads.append(path) or b"",
    )

    names = [f"f{i:02}" for i in range(20)]
    assert loop_tools._changed_files(ctx, "seed", "after") == (names, True)  # type: ignore[arg-type]
    assert reads == []


def test_the_seed_change_error_stops_reading_at_the_capped_number_of_changed_files() -> None:
    """When many common files differ, the compare stops at the name cap, so it reads two files for each name."""
    reads: list[str] = []
    ctx = SimpleNamespace(
        list_files=lambda tree, path="", executable=False: [] if executable else [f"f{i:02}" for i in range(25)],
        read_file=lambda tree, path, limit=None: reads.append(path) or tree.encode(),
    )

    names = [f"f{i:02}" for i in range(20)]
    assert loop_tools._changed_files(ctx, "seed", "after") == (names, True)  # type: ignore[arg-type]
    assert len(reads) == 40


def test_the_seed_change_error_names_a_changed_file_after_many_large_files_of_the_same_size() -> None:
    """Large files whose size stays the same do not fill the named files, so a later changed file is named."""
    paths = [f"big{i:02}" for i in range(25)] + ["z.py"]
    ctx = SimpleNamespace(list_files=lambda tree, path="", executable=False: [] if executable else paths)

    def read_file(tree: str, path: str, limit: int | None = None) -> bytes:
        """Refuse the large files with one size, and give ``z.py`` other bytes after the setup.

        Args:
            tree: The tree.
            path: The file.
            limit: The byte cap.

        Returns:
            The file bytes.

        Raises:
            FileTooLargeError: For the large files.
        """
        if path.startswith("big"):
            raise FileTooLargeError(path, 2 * loop_tools._COMPARED_BYTES, loop_tools._COMPARED_BYTES)
        return tree.encode()

    ctx.read_file = read_file

    assert loop_tools._changed_files(ctx, "seed", "after") == (["z.py"], False)  # type: ignore[arg-type]


def test_a_complete_list_of_changed_files_is_not_shortened() -> None:
    """When every common file is compared and few differ, the list is whole."""
    ctx = SimpleNamespace(
        list_files=lambda tree, path="", executable=False: [] if executable else ["a.py", "b.py"],
        read_file=lambda tree, path, limit=None: tree.encode() if path == "a.py" else b"",
    )

    assert loop_tools._changed_files(ctx, "seed", "after") == (["a.py"], False)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("changed", "says"),
    [
        ((["a.py"], True), r"of the repository: a\.py \(list shortened\)\. Those changes"),
        (([], False), r"of the repository\. The check names no file: the change is in a link"),
    ],
)
def test_the_seed_change_error_says_when_its_list_is_shortened_or_empty(
    changed: tuple[list[str], bool], says: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A capped list says that it is shortened, and an empty list gives a general sentence, not a bare error.

    Args:
        changed: What ``_changed_files`` gives.
        says: The pattern of the error.
        monkeypatch: Sets what ``_changed_files`` gives.
    """
    monkeypatch.setattr(loop_tools, "_changed_files", lambda ctx, seed, tree: changed)
    commands = _Commands()
    proposer = _proposer(commands, setup=_SETUP)
    original = commands.__call__

    def differ(
        tree: str,
        command: str,
        grants: tuple[Grant, ...] = (),
        *,
        timeout_seconds: float | None = None,
        env: Mapping[str, str] | None = None,
    ) -> tuple[CommandResult, str]:
        """Give the seed's round trip another tree than the setup's.

        Args:
            tree: The tree the command starts from.
            command: The shell command.
            grants: The box's grants.
            timeout_seconds: The command's time limit.
            env: The command's extra environment.

        Returns:
            The result and the tree.
        """
        result, after = original(tree, command, grants, timeout_seconds=timeout_seconds, env=env)
        return result, "seed-again" if command == "true" else after

    proposer._ctx.run_command = differ  # type: ignore[attr-defined]

    with pytest.raises(ServiceError, match=says):
        proposer.base("seed")


@pytest.mark.parametrize(
    "outcome",
    [BoxFailureError("s", "box died"), TreeRejectedError("s", "refused"), CommandResult(1)],
    ids=["box-failure", "refused-tree", "exit-1"],
)
def test_a_failed_lab_removal_for_a_parent_stops_the_run_and_caches_nothing(
    outcome: CommandResult | Exception,
) -> None:
    """A parent's session needs the setup's output, so a failed lab removal raises, and no plain parent is cached.

    Args:
        outcome: The result or the error of the lab removal box.
    """
    commands = _Commands()
    proposer = _proposer(commands, setup=_SETUP)
    proposer._ctx.read_file = lambda tree, path, limit=None: b"./deps\0"  # type: ignore[attr-defined]
    proposer.base("seed")
    version = proposer.version("start", "last", "seed")
    commands.outcomes[f"rm -rf {_LAB}"] = outcome

    with pytest.raises(
        ServiceError,
        match=r"^The removal of the lab folder for the next session could not run in a box\. Start a new run",
    ):
        proposer.base(version)  # type: ignore[arg-type]

    assert version not in proposer._full


def test_a_second_session_from_a_parent_reuses_its_lab_removal() -> None:
    """``base`` caches the parent's tree without the lab, so a second session from it starts no second box."""
    commands = _Commands()
    proposer = _proposer(commands, setup=_SETUP)
    proposer._ctx.read_file = lambda tree, path, limit=None: b"./deps\0"  # type: ignore[attr-defined]
    proposer.base("seed")
    version = proposer.version("start", "last", "seed")
    assert version is not None
    del commands.calls[:]

    first = proposer.base(version)
    second = proposer.base(version)

    assert first == second
    assert [command for command, _ in commands.calls] == [f"rm -rf {_LAB}"]


def test_a_command_failure_keeps_the_end_of_a_long_output() -> None:
    """The end of the output holds the real error, so the message keeps the end and drops the start."""
    stderr = "START-MARKER " + "x" * (2 * loop_tools._COMMAND_ERROR_CHARS) + " END-MARKER"

    message = loop_tools._command_failure("[proposer] entry command", CommandResult(1, stderr=stderr))

    assert message.startswith("The [proposer] entry command failed with exit code 1. ")
    assert message.endswith("END-MARKER")
    assert "START-MARKER" not in message


@pytest.mark.parametrize(
    ("outcome", "says"),
    [
        (CommandResult(1, stderr="rm: .autoresearch/cache: Permission denied"), "Permission denied"),
        (BoxFailureError("s", "box died"), "could not run in a box"),
    ],
    ids=["exit-1", "box-failure"],
)
@pytest.mark.parametrize(("setup", "removed"), [(_SETUP, f"{_LAB} deps"), (None, _LAB)], ids=["setup", "no-setup"])
def test_a_failed_removal_after_the_entry_command_loses_only_that_version(
    outcome: CommandResult | Exception,
    says: str,
    setup: list[str] | None,
    removed: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The entry command can write a path that ``rm`` cannot remove, so the version is lost, the run does not stop
    with an error, and a warning names the entry command, with or without ``[proposer] setup``.

    Args:
        outcome: The result or the error of the removal box.
        says: Text that the warning holds.
        setup: The ``[proposer] setup`` argv; none when ``None``.
        removed: The paths that the removal box removes.
        caplog: Pytest's log capture.
    """
    commands = _Commands()
    proposer = _proposer(commands, setup=setup)
    proposer._ctx.read_file = lambda tree, path, limit=None: b"./deps\0"  # type: ignore[attr-defined]
    proposer.base("seed")
    commands.outcomes[f"rm -rf -- {removed}"] = outcome
    last, full = dict(proposer._last), dict(proposer._full)

    with caplog.at_level(logging.WARNING, logger="app.engine"):
        version = proposer.version("start", "last", "seed")

    assert version is None
    assert (proposer._last, proposer._full) == (last, full)
    warnings = [record.getMessage() for record in caplog.records if record.name == "app.engine"]
    assert len(warnings) == 1
    assert "[proposer] entry command" in warnings[0]
    assert says in warnings[0]


def test_a_session_that_changed_nothing_gives_its_parent_with_no_box() -> None:
    """A session whose last tree is its first tree left the parent unchanged, so no ``rm`` box runs."""
    commands = _Commands()
    proposer = _proposer(commands, setup=_SETUP)
    proposer._ctx.read_file = lambda tree, path, limit=None: b"./deps\0"  # type: ignore[attr-defined]
    proposer.base("seed")
    before = list(commands.calls)

    assert proposer.version("start", "start", "seed") == "seed"
    assert commands.calls == before


def test_a_version_with_no_setup_needs_one_box_and_starts_a_session_with_none() -> None:
    """With no ``[proposer] setup``, the version's ``rm`` box removes only the lab, and a session from it needs no box."""
    commands = _Commands()
    proposer = _proposer(commands)
    proposer.base("seed")

    version = proposer.version("start", "last", "seed")

    assert [command for command, _ in commands.calls] == [f"rm -rf -- {_LAB}"]
    assert proposer.base(version) == version  # type: ignore[arg-type]
    assert len(commands.calls) == 1


def test_a_version_removes_the_lab_and_the_setup_output_in_one_box() -> None:
    """A session's version needs one ``rm`` box; the lab comes off the last tree only when the version is a parent."""
    commands = _Commands()
    proposer = _proposer(commands, setup=_SETUP)
    proposer._ctx.read_file = lambda tree, path, limit=None: b"./deps\0"  # type: ignore[attr-defined]
    proposer.base("seed")
    before = len(commands.calls)

    version = proposer.version("start", "last", "seed")

    assert [command for command, _ in commands.calls[before:]] == [f"rm -rf -- {_LAB} deps"]
    proposer.base(version)  # type: ignore[arg-type]
    assert [command for command, _ in commands.calls[before + 1 :]] == [f"rm -rf {_LAB}"]


def test_a_setup_name_with_a_new_line_is_one_path_of_the_listing() -> None:
    """The setup box lists NUL-separated names, so a name with a new line is removed whole, not as two paths."""
    commands = _Commands()
    proposer = _proposer(commands, setup=_SETUP)
    proposer._ctx.read_file = lambda tree, path, limit=None: b"./deps\0./a\nb\0./.autoresearch\0"  # type: ignore[attr-defined]

    proposer.base("seed")

    assert "find . -mindepth 1 -print0" in commands.calls[0][0]
    assert [command for command, _ in commands.calls if command.startswith("rm -rf --")] == [
        f"rm -rf -- {_LAB} deps 'a\nb'"
    ]


def test_a_setup_output_that_rm_cannot_remove_gives_its_own_error() -> None:
    """A failed ``rm`` is no box failure and no seed change, so the error names the removal and its output."""
    commands = _Commands({f"rm -rf -- {_LAB} deps": CommandResult(1, stderr="rm: deps/x: Permission denied")})
    proposer = _proposer(commands, setup=_SETUP)
    proposer._ctx.read_file = lambda tree, path, limit=None: b"./deps\0"  # type: ignore[attr-defined]

    with pytest.raises(ServiceError) as error:
        proposer.base("seed")

    message = str(error.value)
    assert "removal of the files that [proposer] setup added failed with exit code 1" in message
    assert "Permission denied" in message
    assert "Start a new run" not in message
    assert "changed or removed files" not in message


@pytest.mark.parametrize(
    ("proposer", "refused"),
    [
        (BlackboxProposer(), []),
        (BlackboxProposer(harness="codex"), []),
        (BlackboxProposer(harness=BLACKBOX_HARNESS_CUSTOM, run_command="my-agent"), []),
        (BlackboxProposer(harness="codex", run_command="my-agent"), ["run_command"]),
        (BlackboxProposer(install_command="npm ci"), ["install_command"]),
        (BlackboxProposer.model_construct(harness="nope"), ["harness"]),
    ],
)
def test_the_harness_step_refuses_only_the_settings_that_it_drops(
    proposer: BlackboxProposer, refused: list[str]
) -> None:
    """Every registered harness and the custom entry run as the step; a command for a built-in harness does not.

    Args:
        proposer: The run's proposer settings.
        refused: The settings that the step refuses.
    """
    assert loop_tools.unsupported_proposer_settings(proposer) == refused


@pytest.mark.parametrize("harness", ["pi", "codex"])
def test_a_gepa_run_with_a_harness_choice_passes_the_proposer_check(harness: str) -> None:
    """GEPA writes each version as a harness step (SKY-1093), so a single GEPA run takes the harness settings.

    Args:
        harness: The run's chosen harness.
    """
    proposer = BlackboxProposer(harness=harness)

    assert loop_tools.runs_harness_step("gepa")
    assert loop_tools.unsupported_proposer_settings(proposer) == []
    assert loop_tools.dropped_loop_settings(proposer, "gepa") == []


def test_the_harness_step_refuses_mcp_servers_and_services() -> None:
    """In v1 the step gives the agent no MCP servers and no service relay, so both fail the run."""
    names = loop_tools.unsupported_proposer_settings(BlackboxProposer(), mcp_servers=True, services=True)

    assert names == ["mcp", "services"]


def test_a_harness_step_with_only_mcp_servers_gets_the_mcp_message() -> None:
    """The MCP refusal names the harness and tells the user to remove the servers."""
    options = SimpleNamespace(
        proposer=BlackboxProposer(),
        budget_route={MCP_RELAY_ROUTE_KEY: {"servers": [{"name": "docs"}]}},
        reasoning_effort=None,
    )

    with pytest.raises(ServiceError) as error:
        loop_tools.refuse_unsupported_proposer(options, "AutoResearch", file_proposer=True)  # type: ignore[arg-type]

    assert str(error.value) == harness_step_mcp_unsupported("pi")


def test_a_harness_step_refusal_names_the_settings() -> None:
    """A refused setting other than MCP names every refused setting."""
    options = SimpleNamespace(
        proposer=BlackboxProposer(install_command="npm ci"), budget_route=None, reasoning_effort=None
    )

    with pytest.raises(
        ServiceError, match=r"^AutoResearch runs its proposer as one harness step, .*: install_command\."
    ):
        loop_tools.refuse_unsupported_proposer(options, "AutoResearch", file_proposer=True)  # type: ignore[arg-type]


def test_a_not_ready_harness_with_services_gets_one_refusal_that_names_both(monkeypatch: pytest.MonkeyPatch) -> None:
    """A not-ready harness and services fail in one message, with the harness explanation.

    Args:
        monkeypatch: Pytest fixture for the harness readiness.
    """

    def ready(spec: HarnessSpec) -> bool:
        """Report Aider as not ready, and every other harness as the registry says.

        Args:
            spec: A registered harness.

        Returns:
            Whether the harness step can run the harness.
        """
        return spec is not REGISTRY["aider"] and reads_harness_dir(spec)

    # Later waves make every harness ready (SKY-1099, SKY-1104), so the test marks Aider as not ready itself.
    monkeypatch.setattr(loop_tools, "reads_harness_dir", ready)
    options: Any = SimpleNamespace(
        proposer=BlackboxProposer(harness="aider"),
        budget_route={MCP_RELAY_ROUTE_KEY: {"services": [{"name": "maps"}]}},
        reasoning_effort=None,
    )

    with pytest.raises(ServiceError) as error:
        loop_tools.refuse_unsupported_proposer(options, "AutoResearch", file_proposer=True)

    assert str(error.value).startswith(
        "AutoResearch runs its proposer as one harness step, so it cannot apply these settings: harness, services."
    )
    assert str(error.value).endswith(harness_step_unsupported("aider"))


@pytest.mark.parametrize(
    ("options", "refused"),
    [
        (SimpleNamespace(proposer=BlackboxProposer(), budget_route=None, reasoning_effort=None), None),
        (
            SimpleNamespace(proposer=BlackboxProposer(harness="codex"), budget_route=None, reasoning_effort=None),
            "harness",
        ),
        (SimpleNamespace(proposer=BlackboxProposer(), budget_route=None, reasoning_effort="high"), "reasoning_effort"),
        (
            SimpleNamespace(
                proposer=BlackboxProposer(),
                budget_route={MCP_RELAY_ROUTE_KEY: {"servers": [], "services": ["judge"]}},
                reasoning_effort=None,
            ),
            None,
        ),
    ],
)
def test_the_tool_loop_runs_only_its_built_in_proposer(options: SimpleNamespace, refused: str | None) -> None:
    """With no repository harness step, the tool loop runs, reads the services and refuses every other choice.

    Args:
        options: The run's native options.
        refused: The refused setting, or ``None`` when the run goes on.
    """
    if refused is None:
        loop_tools.refuse_unsupported_proposer(options, "AutoResearch")  # type: ignore[arg-type]
        return
    with pytest.raises(ServiceError, match=rf"in the worker engine loop does not read these settings: .*{refused}"):
        loop_tools.refuse_unsupported_proposer(options, "AutoResearch")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "proposer",
    [
        BlackboxProposer(harness="pi"),
        BlackboxProposer(harness="codex"),
        BlackboxProposer(harness=BLACKBOX_HARNESS_CUSTOM, run_command="my-agent"),
    ],
    ids=["pi", "codex", "custom"],
)
def test_a_shinka_evolve_run_with_a_harness_choice_passes_the_proposer_check(proposer: BlackboxProposer) -> None:
    """ShinkaEvolve writes each version as a harness step, so its run takes the harness choice (SKY-1095).

    Args:
        proposer: The run's harness choice.
    """
    options = SimpleNamespace(proposer=proposer, budget_route=None, reasoning_effort=None)

    loop_tools.refuse_unsupported_proposer(options, "ShinkaEvolve", file_proposer=True)  # type: ignore[arg-type]

    assert loop_tools.runs_harness_step(BLACKBOX_ENGINE_SHINKA_EVOLVE)
    assert loop_tools.dropped_loop_settings(proposer, BLACKBOX_ENGINE_SHINKA_EVOLVE) == []


def test_the_removed_cap_keys_of_a_stored_run_are_dropped_and_never_refused() -> None:
    """A stored proposer from before SKY-1034 loads with its cap keys, and the step does not refuse them."""
    proposer = BlackboxProposer.model_validate(
        {"max_tool_calls": 50, "max_no_eval_seconds": 600}, context=STORED_PAYLOAD_CONTEXT
    )

    assert loop_tools.unsupported_proposer_settings(proposer) == []
    assert "max_tool_calls" not in proposer.model_dump()
    assert "max_no_eval_seconds" not in proposer.model_dump()


@pytest.mark.parametrize(
    "proposer",
    [
        BlackboxProposer(harness="pi"),
        BlackboxProposer(harness="codex"),
        BlackboxProposer(harness=BLACKBOX_HARNESS_CUSTOM, run_command="my-agent"),
    ],
    ids=["pi", "codex", "entry"],
)
def test_a_best_of_n_run_takes_a_harness_proposer_choice(proposer: BlackboxProposer) -> None:
    """Best-of-N writes each sample as a harness step, so staging gives it no "runs its own proposer" refusal.

    Args:
        proposer: The run's harness choice, or the contract file's ``[proposer] entry`` as the custom harness.
    """
    assert loop_tools.runs_harness_step(BLACKBOX_ENGINE_BEST_OF_N)
    assert loop_tools.unsupported_proposer_settings(proposer) == []
    assert loop_tools.dropped_loop_settings(proposer, BLACKBOX_ENGINE_BEST_OF_N) == []


def _harness_ctx(commands: _Commands, *, repo_seed: RepoSeed | None, budget_route: object = None) -> Any:
    """Build an engine context for :class:`loop_tools.HarnessProposer` over the fake command call.

    Args:
        commands: The fake command call.
        repo_seed: The run's repository seed, or ``None``.
        budget_route: The run's budget route.

    Returns:
        The context.
    """
    puts: list[tuple[dict[str, bytes], str]] = []

    def put_files(files: dict[str, bytes], parent: str) -> str:
        """Record one tree write.

        Args:
            files: The files to write.
            parent: The tree they go over.

        Returns:
            A fixed tree id.
        """
        puts.append((files, parent))
        return "start"

    options = SimpleNamespace(
        model="openrouter/m",
        proposer=BlackboxProposer(),
        reasoning_effort=None,
        gateway=SimpleNamespace(url="https://gw.example/v1", api_key="managed-key"),
        budget_route=budget_route,
        repo={"file_proposer": True, "proposer_setup": [], "proposer_hosts": []},
    )
    return SimpleNamespace(
        repo_seed=repo_seed,
        native_options=options,
        run_command=commands,
        put_files=put_files,
        puts=puts,
        remaining_cost_usd=None,
        read_file=lambda tree, path, limit=None: b"",
        list_files=lambda tree, path="", executable=False: [],
        record_cli_call=None,
    )


def test_ctx_propose_runs_the_pi_harness_as_one_step_and_returns_the_tree_without_the_lab() -> None:
    """The default proposer is Pi: one step runs it over the task, and one ``rm`` removes the propose folder."""
    commands = _Commands()
    ctx = _harness_ctx(commands, repo_seed=RepoSeed(tree_id="seed"), budget_route={})

    tree = loop_tools.HarnessProposer()(ctx, "Make it faster.", "parent")  # type: ignore[arg-type]

    assert tree == "after"
    assert ctx.puts == [({f"{loop_tools.PROPOSE_LAB}/{loop_tools.TASK_FILE}": b"Make it faster."}, "parent")]
    steps = [command for command, _ in commands.calls if "--mode json" in command]
    assert len(steps) == 1
    assert f'export APP_HARNESS_DIR="$PWD/{loop_tools.PROPOSE_LAB}/harness"' in steps[0]
    assert "managed-key" not in steps[0]
    # The agent reads the step's time limit with its task (SKY-1222).
    assert f"Step limit: {loop_tools._COMMAND_TIMEOUT_SECONDS} seconds." in steps[0]
    assert commands.calls[-1][0] == f"rm -rf -- {loop_tools.PROPOSE_LAB}"


@pytest.mark.parametrize(
    ("cli", "launch"),
    [
        (None, "--mode json"),
        ("antigravity", "agy "),
        ("claude", "claude "),
        ("codex", "/home/user/.local/bin/codex exec"),
    ],
)
def test_ctx_propose_gives_a_subscription_step_no_gateway_key(
    monkeypatch: pytest.MonkeyPatch, cli: str | None, launch: str
) -> None:
    """A subscription step uses the box's login copy, so it gets no gateway key; a routed step gets the key (SKY-1218).

    Args:
        monkeypatch: Pytest fixture for the Mac app mode that claude_code needs.
        cli: The proposer's subscription, or ``None`` for the routed Pi proposer.
        launch: Text that only the expected launch puts in the step.
    """
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)
    commands = _Commands()
    ctx = _harness_ctx(commands, repo_seed=RepoSeed(tree_id="seed"), budget_route={})
    ctx.native_options.proposer = BlackboxProposer.model_validate({"subscription_cli": cli})

    loop_tools.HarnessProposer()(ctx, "task", "parent")  # type: ignore[arg-type]

    steps = [(command, env) for command, env in commands.envs if "APP_HARNESS_DIR" in command]
    assert len(steps) == 1
    command, env = steps[0]
    assert launch in command
    assert "managed-key" not in command
    if cli is None:
        assert env == {"ASCENT_MODEL_KEY": "managed-key", "ASCENT_MODEL": "openrouter/m"}
    else:
        # The shared launch-file filler still reads ASCENT_MODEL_KEY, so the step must get no such variable.
        assert env is None
        assert "OPENAI_API_KEY=" not in command
        assert "CLAUDE_CODE_OAUTH_TOKEN=" not in command


@pytest.mark.parametrize("cli", [None, "codex", "claude", "antigravity"])
def test_only_the_subscription_agent_step_box_mounts_the_login(
    monkeypatch: pytest.MonkeyPatch, cli: str | None
) -> None:
    """The setup, its checks and the lab removal boxes never mount the CLI login; only the agent step does (SKY-1246).

    Args:
        monkeypatch: Pytest fixture for the Mac app mode that claude_code needs.
        cli: The proposer's subscription, or ``None`` for the routed Pi proposer.
    """
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)
    commands = _Commands()
    ctx = _harness_ctx(commands, repo_seed=RepoSeed(tree_id="seed"), budget_route={})
    ctx.native_options.proposer = BlackboxProposer.model_validate({"subscription_cli": cli})
    ctx.native_options.repo["proposer_setup"] = _SETUP

    loop_tools.HarnessProposer()(ctx, "task", "parent")  # type: ignore[arg-type]

    agent = [login for command, login in commands.logins if "ASCENT_TASK" in command]
    others = [login for command, login in commands.logins if "ASCENT_TASK" not in command]
    assert agent == [cli is not None]
    assert any("mkdir deps" in command for command, _ in commands.logins)
    assert any(command.startswith("rm -rf") for command, _ in commands.logins)
    assert others
    assert not any(others)


@pytest.mark.parametrize(
    ("proposer", "connected"),
    [
        ({"harness": "opencode"}, True),
        ({"harness": "pi"}, False),
        ({"subscription_cli": "codex"}, False),
    ],
)
def test_ctx_propose_gives_an_mcp_harness_the_account_connectors_through_the_relay(
    proposer: dict[str, str], connected: bool
) -> None:
    """An MCP harness gets each connector's relay url and the relay token in its env, never in the script (SKY-1236).

    A harness that writes no MCP config, and a subscription step with no gateway, get neither.

    Args:
        proposer: The proposer settings.
        connected: Whether the step gets the connectors.
    """
    commands = _Commands()
    route = {MCP_RELAY_ROUTE_KEY: {"token": "relay-token", "servers": [], "services": [], "connectors": ["linear"]}}
    ctx = _harness_ctx(commands, repo_seed=RepoSeed(tree_id="seed"), budget_route=route)
    ctx.native_options.proposer = BlackboxProposer.model_validate(proposer)

    loop_tools.HarnessProposer()(ctx, "task", "parent")  # type: ignore[arg-type]

    [(command, env)] = [(command, env) for command, env in commands.envs if "APP_HARNESS_DIR" in command]
    assert ("/mcp/linear" in command) is connected
    assert ((env or {}).get(MCP_TOKEN_ENV) == "relay-token") is connected
    assert "relay-token" not in command


def test_ctx_propose_gives_the_setup_command_no_relay_token() -> None:
    """The repository's ``[proposer] setup`` runs the repository's own code, so it never gets the relay token.

    Only the harness step talks to the connectors (SKY-1236).
    """
    commands = _Commands()
    route = {MCP_RELAY_ROUTE_KEY: {"token": "relay-token", "servers": [], "services": [], "connectors": ["linear"]}}
    ctx = _harness_ctx(commands, repo_seed=RepoSeed(tree_id="seed"), budget_route=route)
    ctx.native_options.proposer = BlackboxProposer.model_validate({"harness": "opencode"})
    ctx.native_options.repo["proposer_setup"] = ["make", "deps"]

    loop_tools.HarnessProposer()(ctx, "task", "parent")  # type: ignore[arg-type]

    setups = [env for command, env in commands.envs if "make deps" in command]
    [harness_env] = [env for command, env in commands.envs if "ASCENT_TASK=" in command]
    assert setups
    assert all(MCP_TOKEN_ENV not in (env or {}) for env in setups)
    assert (harness_env or {}).get(MCP_TOKEN_ENV) == "relay-token"


@pytest.mark.parametrize(
    ("cli", "model"),
    [("antigravity", "gemini-4-neon"), ("claude", "claude-opus-5-5"), ("codex", "gpt-6.3-astra"), ("codex", None)],
)
def test_ctx_propose_passes_the_picked_cli_model(monkeypatch: pytest.MonkeyPatch, cli: str, model: str | None) -> None:
    """A subscription step runs the CLI with the picked ``--model``, and with none it runs the CLI's default (SKY-1190).

    Args:
        monkeypatch: Pytest fixture for the Mac app mode that claude_code needs.
        cli: The proposer's subscription.
        model: The picked CLI model, or ``None`` for the CLI's default.
    """
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)
    commands = _Commands()
    ctx = _harness_ctx(commands, repo_seed=RepoSeed(tree_id="seed"), budget_route={})
    ctx.native_options.proposer = BlackboxProposer.model_validate(
        {"subscription_cli": cli, "subscription_model": model}
    )

    loop_tools.HarnessProposer()(ctx, "task", "parent")  # type: ignore[arg-type]

    [command] = [command for command, _env in commands.envs if "APP_HARNESS_DIR" in command]
    assert '${APP_CLI_MODEL:+--model "$APP_CLI_MODEL"}' in command
    if model is None:
        assert "APP_CLI_MODEL=" not in command
    else:
        assert f"export APP_CLI_MODEL={model}" in command


def test_a_subscription_call_records_the_picked_cli_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """The CLI runs the picked model, so its usage row names that model, not the run's model route (SKY-1190).

    Args:
        monkeypatch: Pytest fixture for the Mac app mode that claude_code needs.
    """
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)
    recorded: list[Mapping[str, Any]] = []
    ctx = _harness_ctx(_Commands(), repo_seed=RepoSeed(tree_id="seed"), budget_route={})
    ctx.native_options.proposer = BlackboxProposer.model_validate(
        {"subscription_cli": "claude", "subscription_model": "claude-opus-5-5"}
    )
    ctx.record_cli_call = lambda _key, evidence: recorded.append(evidence)

    loop_tools.HarnessProposer()(ctx, "task", "parent")  # type: ignore[arg-type]

    [evidence] = recorded
    assert evidence["model"] == "claude-opus-5-5"


_CODEX_JSON = "\n".join(
    [
        json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "done"}}),
        json.dumps({"type": "turn.completed", "usage": {"input_tokens": 120, "output_tokens": 30}}),
    ]
)


@pytest.mark.parametrize(
    ("cli", "result", "status", "tokens"),
    [
        ("codex", CommandResult(0, _CODEX_JSON), "ok", (120, 30)),
        ("claude", CommandResult(0, "done"), "ok", (0, 0)),
        ("antigravity", CommandResult(0, "done"), "ok", (0, 0)),
        ("codex", CommandResult(1, "", "usage limit reached"), "error", (0, 0)),
        ("claude", CommandResult(0, "", "", timed_out=True), "error", (0, 0)),
    ],
)
def test_ctx_propose_records_each_subscription_cli_call(
    monkeypatch: pytest.MonkeyPatch, cli: str, result: CommandResult, status: str, tokens: tuple[int, int]
) -> None:
    """Each subscription proposer step records one CLI call with its status and token counts (SKY-1227).

    Args:
        monkeypatch: Pytest fixture for the Mac app mode that claude_code needs.
        cli: The proposer's subscription.
        result: The step's result.
        status: The recorded status.
        tokens: The recorded prompt and completion tokens.
    """
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)
    recorded: list[tuple[str, Mapping[str, Any]]] = []
    ctx = _harness_ctx(_Commands({"export ASCENT_MODEL": result}), repo_seed=RepoSeed(tree_id="seed"), budget_route={})
    ctx.native_options.proposer = BlackboxProposer.model_validate({"subscription_cli": cli})
    ctx.record_cli_call = lambda key, evidence: recorded.append((key, evidence))

    loop_tools.HarnessProposer()(ctx, "task", "parent")  # type: ignore[arg-type]

    [(key, evidence)] = recorded
    assert len(key) == 64
    assert evidence == {
        "status": status,
        "model": "openrouter/m",
        "usage": {"prompt_tokens": tokens[0], "completion_tokens": tokens[1]},
    }


@pytest.mark.parametrize(
    "stdout",
    [
        json.dumps({"type": "turn.completed", "usage": [1]}),
        json.dumps({"type": "turn.completed", "usage": {"input_tokens": "x", "output_tokens": 1}}),
    ],
)
def test_a_cli_output_with_wrong_types_counts_the_call_with_no_tokens(
    monkeypatch: pytest.MonkeyPatch, stdout: str
) -> None:
    """Codex JSON with wrong types makes the parser raise; the step still gives its version (SKY-1227).

    Args:
        monkeypatch: Pytest fixture for the Mac app mode.
        stdout: The CLI's bad output.
    """
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)
    recorded: list[Mapping[str, Any]] = []
    ctx = _harness_ctx(
        _Commands({"export ASCENT_MODEL": CommandResult(0, stdout)}),
        repo_seed=RepoSeed(tree_id="seed"),
        budget_route={},
    )
    ctx.native_options.proposer = BlackboxProposer.model_validate({"subscription_cli": "codex"})
    ctx.record_cli_call = lambda key, evidence: recorded.append(evidence)

    loop_tools.HarnessProposer()(ctx, "task", "parent")  # type: ignore[arg-type]

    assert recorded == [
        {"status": "ok", "model": "openrouter/m", "usage": {"prompt_tokens": 0, "completion_tokens": 0}}
    ]


def test_a_failing_recorder_does_not_fail_the_proposer_step(monkeypatch: pytest.MonkeyPatch) -> None:
    """The record is best effort: a recorder that raises only logs (SKY-1227).

    Args:
        monkeypatch: Pytest fixture for the Mac app mode.
    """
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)
    plain = _harness_ctx(_Commands(), repo_seed=RepoSeed(tree_id="seed"), budget_route={})
    plain.native_options.proposer = BlackboxProposer.model_validate({"subscription_cli": "codex"})
    ctx = _harness_ctx(_Commands(), repo_seed=RepoSeed(tree_id="seed"), budget_route={})
    ctx.native_options.proposer = BlackboxProposer.model_validate({"subscription_cli": "codex"})

    def broken(key: str, evidence: Mapping[str, Any]) -> None:
        """Fail as a broken database would.

        Args:
            key: The call key.
            evidence: The call's evidence.

        Raises:
            RuntimeError: Always.
        """
        raise RuntimeError("database down")

    ctx.record_cli_call = broken

    assert loop_tools.HarnessProposer()(ctx, "task", "parent") == loop_tools.HarnessProposer()(  # type: ignore[arg-type]
        plain,
        "task",
        "parent",  # type: ignore[arg-type]
    )


@pytest.mark.parametrize(
    ("error", "calls"),
    [(TreeRejectedError("s", "hidden path"), 1), (BoxFailureError("s", "box died"), 0)],
)
def test_a_refused_tree_records_a_failed_call_and_a_box_failure_records_none(
    monkeypatch: pytest.MonkeyPatch, error: Exception, calls: int
) -> None:
    """The box refuses a tree after the CLI ran, so that call counts; a dead box may not have run it (SKY-1227).

    Args:
        monkeypatch: Pytest fixture for the Mac app mode.
        error: The step's failure.
        calls: The calls that the step records.
    """
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)

    def keys() -> list[tuple[str, Mapping[str, Any]]]:
        """Run the failing step twice through a new proposer and return what it recorded.

        Returns:
            The call keys and their evidence, in order.
        """
        recorded: list[tuple[str, Mapping[str, Any]]] = []
        ctx = _harness_ctx(
            _Commands({"export ASCENT_MODEL": error}), repo_seed=RepoSeed(tree_id="seed"), budget_route={}
        )
        ctx.native_options.proposer = BlackboxProposer.model_validate({"subscription_cli": "claude"})
        ctx.record_cli_call = lambda key, evidence: recorded.append((key, evidence))
        proposer = loop_tools.HarnessProposer()
        proposer(ctx, "task", "parent")  # type: ignore[arg-type]
        proposer(ctx, "task", "parent")  # type: ignore[arg-type]
        return recorded

    first = keys()
    assert [evidence for _, evidence in first] == calls * 2 * [
        {"status": "error", "model": "openrouter/m", "usage": {"prompt_tokens": 0, "completion_tokens": 0}}
    ]
    assert len({key for key, _ in first}) == len(first)
    assert keys() == first


def test_two_same_cli_calls_get_two_keys_and_a_resume_gets_the_same_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two calls with the same content count twice, and a new proposer that replays them gives the same keys.

    Args:
        monkeypatch: Pytest fixture for the Mac app mode.
    """
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)

    def keys() -> list[str]:
        """Run two same failed calls through a new proposer and return their call keys.

        Returns:
            The recorded call keys, in order.
        """
        recorded: list[str] = []
        failure = CommandResult(1, "", "usage limit reached")
        ctx = _harness_ctx(
            _Commands({"export ASCENT_MODEL": failure}), repo_seed=RepoSeed(tree_id="seed"), budget_route={}
        )
        ctx.native_options.proposer = BlackboxProposer.model_validate({"subscription_cli": "codex"})
        ctx.record_cli_call = lambda key, evidence: recorded.append(key)
        proposer = loop_tools.HarnessProposer()
        proposer(ctx, "task", "parent")  # type: ignore[arg-type]
        proposer(ctx, "task", "parent")  # type: ignore[arg-type]
        return recorded

    first = keys()
    assert len(set(first)) == 2
    assert keys() == first


@pytest.mark.parametrize("cli", ["codex", "claude", "antigravity"])
def test_a_subscription_proposer_runs_at_most_its_cap_of_cli_sessions(
    monkeypatch: pytest.MonkeyPatch, cli: str
) -> None:
    """Parallel lanes share one proposer, which runs no more CLI sessions than the cap (SKY-1248).

    Args:
        monkeypatch: Pytest fixture for the Mac app mode.
        cli: The proposer's subscription.
    """
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)
    commands = _Commands()
    guard = threading.Lock()
    running = [0]
    peak = [0]

    def cli_step(tree: str, command: str, grants: tuple[Grant, ...] = (), **kwargs: Any) -> tuple[CommandResult, str]:
        """Count the CLI steps that run at the same time.

        Args:
            tree: The tree the command starts from.
            command: The shell command.
            grants: The box's grants.
            **kwargs: The time limit and the environment.

        Returns:
            The fake command's result and tree.
        """
        if not command.startswith("export ASCENT_MODEL"):
            return commands(tree, command, grants, **kwargs)
        with guard:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        threading.Event().wait(0.05)
        with guard:
            running[0] -= 1
        return CommandResult(0, "done"), "after"

    ctx = _harness_ctx(commands, repo_seed=RepoSeed(tree_id="seed"), budget_route={})
    ctx.run_command = cli_step
    ctx.native_options.proposer = BlackboxProposer.model_validate({"subscription_cli": cli})
    proposer = loop_tools.HarnessProposer()

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: proposer(ctx, "task", "parent"), range(4)))

    assert peak[0] == blackbox_models.SUBSCRIPTION_MAX_PARALLEL_SESSIONS[cli]


def test_a_session_that_waits_for_the_cli_cap_is_charged_only_its_own_spend(monkeypatch: pytest.MonkeyPatch) -> None:
    """A session reads the budget room only after the cap lets it in, so it pays no other session's spend.

    Args:
        monkeypatch: Pytest fixture for the harness readiness.
    """
    monkeypatch.setattr(blackbox_models.settings, "local_mode", True)
    commands = _Commands()
    guard = threading.Lock()
    spent = [0.0]
    reads = [0]
    second_read = threading.Event()

    def room() -> float:
        """Return the run budget's room, and flag the second read.

        Returns:
            The room in US dollars.
        """
        with guard:
            reads[0] += 1
            if reads[0] >= 2:
                second_read.set()
            return 10.0 - spent[0]

    def cli_step(tree: str, command: str, grants: tuple[Grant, ...] = (), **kwargs: Any) -> tuple[CommandResult, str]:
        """Spend one dollar per CLI step, after a short wait for the other session to read the room.

        Args:
            tree: The tree the command starts from.
            command: The shell command.
            grants: The box's grants.
            **kwargs: The time limit and the environment.

        Returns:
            The fake command's result and tree.
        """
        if not command.startswith("export ASCENT_MODEL"):
            return commands(tree, command, grants, **kwargs)
        # Before the fix the waiting session read the room here; with it, the wait times out.
        second_read.wait(0.3)
        with guard:
            spent[0] += 1.0
        return CommandResult(0, "done"), "after"

    ctx = _harness_ctx(commands, repo_seed=RepoSeed(tree_id="seed"), budget_route={})
    ctx.run_command = cli_step
    ctx.remaining_cost_usd = room
    ctx.native_options.proposer = BlackboxProposer.model_validate({"subscription_cli": "codex"})
    proposer = loop_tools.HarnessProposer()

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda label: proposer(ctx, "task", "parent", session=label), ["a", "b"]))

    assert proposer.cost_usd("a") == pytest.approx(1.0)
    assert proposer.cost_usd("b") == pytest.approx(1.0)


def test_ctx_propose_records_no_cli_call_without_a_subscription() -> None:
    """A routed proposer step uses no CLI login, so it records no CLI call (SKY-1227)."""
    recorded: list[tuple[str, Mapping[str, Any]]] = []
    ctx = _harness_ctx(_Commands(), repo_seed=RepoSeed(tree_id="seed"), budget_route={})
    ctx.record_cli_call = lambda key, evidence: recorded.append((key, evidence))

    loop_tools.HarnessProposer()(ctx, "task", "parent")  # type: ignore[arg-type]

    assert recorded == []


def test_ctx_propose_gives_back_the_parent_when_the_step_fails() -> None:
    """A failed step leaves no version, so the engine gets the tree it gave."""
    ctx = _harness_ctx(
        _Commands({"export ASCENT_MODEL": CommandResult(1)}), repo_seed=RepoSeed(tree_id="seed"), budget_route={}
    )

    assert loop_tools.HarnessProposer()(ctx, "task", "parent") == "parent"  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("repo_seed", "budget_route", "message"),
    [
        (None, None, "needs a repository run"),
        (RepoSeed(tree_id="seed"), None, "needs the run's model route"),
        (RepoSeed(tree_id="seed"), {MCP_RELAY_ROUTE_KEY: {"servers": [{"name": "docs"}]}}, "mcp"),
    ],
)
def test_ctx_propose_refuses_a_run_that_the_step_cannot_serve(
    repo_seed: RepoSeed | None, budget_route: object, message: str
) -> None:
    """With no repository, no model route for the harness key, or MCP servers, the first call fails before any box.

    Args:
        repo_seed: The run's repository seed.
        budget_route: The run's budget route.
        message: Text of the error.
    """
    commands = _Commands()
    ctx = _harness_ctx(commands, repo_seed=repo_seed, budget_route=budget_route)

    with pytest.raises(ServiceError, match=message):
        loop_tools.HarnessProposer()(ctx, "task", "parent")  # type: ignore[arg-type]
    assert commands.calls == []


class _DirBox:
    """Run box commands in real bash over a temp folder, with trees kept as path-to-bytes maps."""

    def __init__(self, root: Path) -> None:
        """Start with no trees.

        Args:
            root: A temp folder for the command folders.
        """
        self.root = root
        self.trees: dict[str, dict[str, bytes]] = {}
        self.commands: list[str] = []

    def store(self, files: dict[str, bytes]) -> str:
        """Keep a tree and return its content id.

        Args:
            files: The tree's files.

        Returns:
            The tree id; equal files give an equal id.
        """
        tree_id = hashlib.sha256(json.dumps(sorted((k, v.hex()) for k, v in files.items())).encode()).hexdigest()[:12]
        self.trees[tree_id] = dict(files)
        return tree_id

    def run(
        self,
        tree: str,
        command: str,
        grants: tuple[Grant, ...] = (),
        *,
        timeout_seconds: float | None = None,
        env: Mapping[str, str] | None = None,
        login: bool = False,
    ) -> tuple[CommandResult, str]:
        """Write the tree to a folder, run the command there and read the folder back.

        Args:
            tree: The tree the command starts from.
            command: The shell command.
            grants: Not used.
            timeout_seconds: Not used.
            env: The command's extra environment.
            login: Not used.

        Returns:
            The result and the tree that the command left.
        """
        del grants, timeout_seconds, login
        self.commands.append(command)
        work = Path(tempfile.mkdtemp(dir=self.root))
        for path, data in self.trees[tree].items():
            (work / path).parent.mkdir(parents=True, exist_ok=True)
            (work / path).write_bytes(data)
        done = subprocess.run(
            ["bash", "-c", command],
            cwd=work,
            env={"PATH": os.environ["PATH"], **(env or {})},
            capture_output=True,
            text=True,
            check=False,
        )
        files = {str(p.relative_to(work)): p.read_bytes() for p in work.rglob("*") if p.is_file()}
        return CommandResult(done.returncode, stdout=done.stdout, stderr=done.stderr), self.store(files)

    def put_files(self, files: Mapping[str, bytes], parent: str) -> str:
        """Write files over a tree.

        Args:
            files: The files by path.
            parent: The tree.

        Returns:
            The new tree id.
        """
        return self.store({**self.trees[parent], **files})

    def read_file(self, tree: str, path: str, limit: int | None = None) -> bytes | None:
        """Read one file of a tree.

        Args:
            tree: The tree.
            path: The file path.
            limit: Not used.

        Returns:
            The bytes, or ``None`` when the file is missing.
        """
        return self.trees[tree].get(path)


def test_propose_in_lab_keeps_the_setup_output_across_two_rounds(tmp_path: Path) -> None:
    """The second round starts on the first version with the setup's ``deps/``, and no version holds a lab."""
    box: Any = _DirBox(tmp_path)
    seed = box.store({"main.py": b"v0\n"})
    entry = (
        'test -f deps/lib || exit 9; cat "$ASCENT_TASK" >> main.py; '
        'echo seen >> .autoresearch/notebook.md; mkdir -p "$APP_HARNESS_DIR"; echo cfg > "$APP_HARNESS_DIR/c"'
    )
    options: Any = SimpleNamespace(
        model="m",
        proposer=BlackboxProposer(harness=BLACKBOX_HARNESS_CUSTOM, run_command=entry),
        reasoning_effort=None,
        gateway=SimpleNamespace(url="", api_key="managed-key"),
        budget_route=None,
        repo={"file_proposer": True, "proposer_setup": ["sh", "-c", "mkdir deps && echo x > deps/lib"]},
    )
    ctx = EngineContext(
        reflection_lm=lambda prompt: "",
        run_dir=str(tmp_path),
        run_command=box.run,
        put_files=box.put_files,
        read_file=box.read_file,
        list_files=lambda tree_id, path="", *, executable=False: sorted(box.trees[tree_id]),
        repo_seed=RepoSeed(tree_id=seed),
        native_options=options,  # type: ignore[arg-type]
        proposer=loop_tools.HarnessProposer(),
    )

    first, last = ctx.propose_in_lab("r1\n", seed, ".autoresearch", {"notebook.md": b"# notes\n"})
    second, last2 = ctx.propose_in_lab("r2\n", first, ".autoresearch", {"notebook.md": b"# notes 2\n"})

    assert box.trees[first] == {"main.py": b"v0\nr1\n"}
    assert box.trees[second] == {"main.py": b"v0\nr1\nr2\n"}
    assert last is not None
    assert last2 is not None
    assert box.trees[last][".autoresearch/notebook.md"] == b"# notes\nseen\n"
    assert box.trees[last2][".autoresearch/notebook.md"] == b"# notes 2\nseen\n"
    assert sum("mkdir deps" in command for command in box.commands) == 1


def test_two_lanes_that_propose_at_the_same_time_run_the_setup_once(tmp_path: Path) -> None:
    """Auto's lanes share one proposer from their own threads, so a slow setup still runs once."""
    box: Any = _DirBox(tmp_path)
    seed = box.store({"main.py": b"v0\n"})
    options: Any = SimpleNamespace(
        model="m",
        proposer=BlackboxProposer(harness=BLACKBOX_HARNESS_CUSTOM, run_command='cat "$ASCENT_TASK" >> main.py'),
        reasoning_effort=None,
        gateway=SimpleNamespace(url="", api_key="managed-key"),
        budget_route=None,
        repo={"file_proposer": True, "proposer_setup": ["sh", "-c", "sleep 0.3 && mkdir deps"]},
    )
    ctx = EngineContext(
        reflection_lm=lambda prompt: "",
        run_dir=str(tmp_path),
        run_command=box.run,
        put_files=box.put_files,
        read_file=box.read_file,
        list_files=lambda tree_id, path="", *, executable=False: sorted(box.trees[tree_id]),
        repo_seed=RepoSeed(tree_id=seed),
        native_options=options,  # type: ignore[arg-type]
        proposer=loop_tools.HarnessProposer(),
    )
    start = threading.Barrier(2)

    def lane(task: str) -> str:
        """Propose once, after the other lane is ready.

        Args:
            task: The task text.

        Returns:
            The version tree.
        """
        start.wait()
        return ctx.propose(task, seed)

    with ThreadPoolExecutor(max_workers=2) as pool:
        versions = list(pool.map(lane, ["a\n", "b\n"]))

    assert [box.trees[version] for version in versions] == [{"main.py": b"v0\na\n"}, {"main.py": b"v0\nb\n"}]
    assert sum("mkdir deps" in command for command in box.commands) == 1


def test_propose_in_lab_gives_back_the_parent_and_no_last_tree_when_the_step_fails(tmp_path: Path) -> None:
    """A failed step leaves no version and no notes."""
    box: Any = _DirBox(tmp_path)
    seed = box.store({"main.py": b"v0"})
    options: Any = SimpleNamespace(
        model="m",
        proposer=BlackboxProposer(harness=BLACKBOX_HARNESS_CUSTOM, run_command="exit 3"),
        reasoning_effort=None,
        gateway=SimpleNamespace(url="", api_key="k"),
        budget_route=None,
        repo={"file_proposer": True},
    )
    ctx = EngineContext(
        reflection_lm=lambda prompt: "",
        run_dir=str(tmp_path),
        run_command=box.run,
        put_files=box.put_files,
        read_file=box.read_file,
        repo_seed=RepoSeed(tree_id=seed),
        native_options=options,  # type: ignore[arg-type]
        proposer=loop_tools.HarnessProposer(),
    )

    assert ctx.propose_in_lab("t", seed, ".autoresearch", {}) == (seed, None)


def _cost_ctx(
    tmp_path: Path, rooms: list[float], entry: str, wrap: Callable[[_DirBox], Any] | None = None
) -> tuple[EngineContext, str]:
    """Build a repository-run context whose budget room reads come from ``rooms``, in order.

    Args:
        tmp_path: The temp folder.
        rooms: The committed room values, one for each read.
        entry: The custom harness entry.
        wrap: Builds the context's box command call from the box; ``None`` runs the box itself.

    Returns:
        The context and its seed tree.
    """
    box: Any = _DirBox(tmp_path)
    seed = box.store({"main.py": b"v0\n"})
    reads = iter(rooms)
    options: Any = SimpleNamespace(
        model="m",
        proposer=BlackboxProposer(harness=BLACKBOX_HARNESS_CUSTOM, run_command=entry),
        reasoning_effort=None,
        gateway=SimpleNamespace(url="", api_key="k"),
        budget_route=None,
        repo={"file_proposer": True},
    )
    ctx = EngineContext(
        reflection_lm=lambda prompt: "",
        run_dir=str(tmp_path),
        run_command=box.run if wrap is None else wrap(box),
        put_files=box.put_files,
        read_file=box.read_file,
        repo_seed=RepoSeed(tree_id=seed),
        native_options=options,  # type: ignore[arg-type]
        proposer=loop_tools.HarnessProposer(),
        remaining_cost_usd=lambda: next(reads),
    )
    return ctx, seed


def test_each_propose_step_reports_its_spend_by_session_and_a_failure_counts_too(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The spend is the room drop across the step, summed by label; a failed step logs its label."""
    ctx, seed = _cost_ctx(tmp_path, [10.0, 7.5, 7.5, 7.0], "test -f stop && exit 3; echo r >> main.py")

    ctx.propose("t", seed, session="explore")
    assert ctx.put_files is not None
    with caplog.at_level(logging.WARNING):
        failed = ctx.propose_in_lab("t", ctx.put_files({"stop": b""}, seed), ".lab", {}, session="exploit")

    assert failed[1] is None
    assert ctx.propose_cost_usd("explore") == pytest.approx(2.5)
    assert ctx.propose_cost_usd("exploit") == pytest.approx(0.5)
    assert ctx.propose_cost_usd() == pytest.approx(3.0)
    assert ctx.propose_cost_usd("other") == 0.0
    assert any("session exploit" in record.getMessage() for record in caplog.records)


def test_a_resumed_run_gets_the_same_propose_cost_without_running_the_agent_again(tmp_path: Path) -> None:
    """A replay returns each committed step and room read, so the cost repeats and no agent step runs."""
    committed: list[tuple[str, tuple[CommandResult, str]]] = []

    def record(box: _DirBox) -> Callable[..., tuple[CommandResult, str]]:
        """Run each command in the box and commit its result, as the first run does.

        Args:
            box: The first run's box.

        Returns:
            The box command call.
        """

        def run(tree: str, command: str, *args: Any, **kwargs: Any) -> tuple[CommandResult, str]:
            """Run the command and commit its result.

            Args:
                tree: The start tree.
                command: The command.
                *args: The grants.
                **kwargs: The timeout and env.

            Returns:
                The result and the tree.
            """
            result = box.run(tree, command, *args, **kwargs)
            committed.append((command, result))
            return result

        return run

    replays = iter(committed)

    def replay(box: _DirBox) -> Callable[..., tuple[CommandResult, str]]:
        """Give back each committed step and run nothing, as a resume does.

        Args:
            box: The resumed run's box; not used.

        Returns:
            The box command call.
        """
        del box

        def run(tree: str, command: str, *args: Any, **kwargs: Any) -> tuple[CommandResult, str]:
            """Return the committed result of the same step.

            Args:
                tree: The start tree.
                command: The command.
                *args: Not used.
                **kwargs: Not used.

            Returns:
                The committed result and tree.
            """
            del tree, args, kwargs
            command_then, result = next(replays)
            assert command == command_then
            return result

        return run

    first, seed = _cost_ctx(tmp_path, [4.0, 3.25], "echo r >> main.py", record)
    version = first.propose("t", seed, session="s")
    resumed, resumed_seed = _cost_ctx(tmp_path, [4.0, 3.25], "echo r >> main.py", replay)

    assert resumed_seed == seed
    assert resumed.propose("t", seed, session="s") == version
    assert resumed.propose_cost_usd("s") == first.propose_cost_usd("s") == pytest.approx(0.75)
    assert next(replays, None) is None


def test_a_tree_that_no_session_left_gets_the_setup_output_and_its_version_drops_it(tmp_path: Path) -> None:
    """Best-of-N's patched seed or a continuation's tree is unknown to the proposer, so the setup runs over it once."""
    box: Any = _DirBox(tmp_path)
    seed = box.store({"main.py": b"v0\n"})
    patched = box.store({"main.py": b"patched\n"})
    options: Any = SimpleNamespace(
        model="m",
        proposer=BlackboxProposer(
            harness=BLACKBOX_HARNESS_CUSTOM, run_command="test -f deps/lib || exit 9; echo r >> main.py"
        ),
        reasoning_effort=None,
        gateway=SimpleNamespace(url="", api_key="k"),
        budget_route=None,
        repo={"file_proposer": True, "proposer_setup": ["sh", "-c", "mkdir deps && echo x > deps/lib"]},
    )
    ctx = EngineContext(
        reflection_lm=lambda prompt: "",
        run_dir=str(tmp_path),
        run_command=box.run,
        put_files=box.put_files,
        read_file=box.read_file,
        list_files=lambda tree_id, path="", *, executable=False: sorted(box.trees[tree_id]),
        repo_seed=RepoSeed(tree_id=seed),
        native_options=options,  # type: ignore[arg-type]
        proposer=loop_tools.HarnessProposer(),
    )

    first = ctx.propose("t", patched)
    second = ctx.propose("t", patched)

    assert box.trees[first] == {"main.py": b"patched\nr\n"}
    assert second == first
    assert sum("mkdir deps" in command for command in box.commands) == 2


def test_a_setup_that_adds_a_new_top_path_on_an_unknown_tree_is_refused(tmp_path: Path) -> None:
    """A path that the seed's setup did not add would enter every version, so the run stops."""
    box: Any = _DirBox(tmp_path)
    seed = box.store({"main.py": b"v0"})
    other = box.store({"main.py": b"v1", "flag": b""})
    options: Any = SimpleNamespace(
        model="m",
        proposer=BlackboxProposer(harness=BLACKBOX_HARNESS_CUSTOM, run_command="true"),
        reasoning_effort=None,
        gateway=SimpleNamespace(url="", api_key="k"),
        budget_route=None,
        repo={
            "file_proposer": True,
            "proposer_setup": [
                "sh",
                "-c",
                "mkdir deps && echo x > deps/l; if [ -f flag ]; then mkdir more && echo y > more/f; fi",
            ],
        },
    )
    ctx = EngineContext(
        reflection_lm=lambda prompt: "",
        run_dir=str(tmp_path),
        run_command=box.run,
        put_files=box.put_files,
        read_file=box.read_file,
        repo_seed=RepoSeed(tree_id=seed),
        native_options=options,  # type: ignore[arg-type]
    )
    file = loop_tools.FileProposer(ctx, options, ".lab")  # type: ignore[arg-type]

    assert file.base(seed) != seed

    with pytest.raises(ServiceError, match="did not add on the seed: more"):
        file.base(other)


def test_a_setup_that_changes_a_file_of_an_unknown_tree_is_refused(tmp_path: Path) -> None:
    """The setup over a tree that no session left gets the same check as on the seed (SKY-1090).

    Args:
        tmp_path: The folder for the box's trees.
    """
    box: Any = _DirBox(tmp_path)
    seed = box.store({"main.py": b"v0"})
    other = box.store({"main.py": b"v1", "flag": b""})
    options: Any = SimpleNamespace(
        model="m",
        proposer=BlackboxProposer(harness=BLACKBOX_HARNESS_CUSTOM, run_command="true"),
        reasoning_effort=None,
        gateway=SimpleNamespace(url="", api_key="k"),
        budget_route=None,
        repo={
            "file_proposer": True,
            "proposer_setup": ["sh", "-c", "mkdir deps && echo x > deps/l; if [ -f flag ]; then echo z > main.py; fi"],
        },
    )
    ctx = EngineContext(
        reflection_lm=lambda prompt: "",
        run_dir=str(tmp_path),
        run_command=box.run,
        put_files=box.put_files,
        read_file=box.read_file,
        list_files=lambda tree_id, path="", *, executable=False: [] if executable else sorted(box.trees[tree_id]),
        repo_seed=RepoSeed(tree_id=seed),
        native_options=options,  # type: ignore[arg-type]
    )
    file = loop_tools.FileProposer(ctx, options, ".lab")  # type: ignore[arg-type]

    assert file.base(seed) != seed

    with pytest.raises(ServiceError, match=r"changed or removed files of the repository: main\.py\. "):
        file.base(other)


def test_a_failed_listing_check_fails_the_setup_over_an_unknown_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed first check of the setup's new paths fails the setup; it never passes an empty list on (SKY-1090).

    Args:
        tmp_path: The folder for the box's trees.
        monkeypatch: Makes the new-path check fail after the seed's setup.
    """
    box: Any = _DirBox(tmp_path)
    seed = box.store({"main.py": b"v0"})
    other = box.store({"main.py": b"v1"})
    options: Any = SimpleNamespace(
        model="m",
        proposer=BlackboxProposer(harness=BLACKBOX_HARNESS_CUSTOM, run_command="true"),
        reasoning_effort=None,
        gateway=SimpleNamespace(url="", api_key="k"),
        budget_route=None,
        repo={"file_proposer": True, "proposer_setup": ["sh", "-c", "mkdir deps && echo x > deps/l"]},
    )
    ctx = EngineContext(
        reflection_lm=lambda prompt: "",
        run_dir=str(tmp_path),
        run_command=box.run,
        put_files=box.put_files,
        read_file=box.read_file,
        list_files=lambda tree_id, path="", *, executable=False: [] if executable else sorted(box.trees[tree_id]),
        repo_seed=RepoSeed(tree_id=seed),
        native_options=options,  # type: ignore[arg-type]
    )
    file = loop_tools.FileProposer(ctx, options, ".lab")  # type: ignore[arg-type]
    file.base(seed)
    monkeypatch.setattr(loop_tools, "_NEW_ROOTS", "import sys; sys.exit(5)")

    with pytest.raises(ServiceError, match="failed with exit code 5"):
        file.base(other)


_BEFORE = {"main.py": ("file", "a"), "run.sh": ("exec", "b"), "docs/x.md": ("file", "c")}


@pytest.mark.parametrize(
    ("after", "allowed", "reason"),
    [
        ({**_BEFORE, "main.py": ("file", "z")}, None, None),
        ({**_BEFORE, "link": ("symlink", "docs")}, None, "symlink entry at `link`"),
        ({**_BEFORE, "main.py": ("symlink", "a")}, None, "symlink entry at `main.py`"),
        ({**_BEFORE, "vendor/lib": ("commit", "d")}, None, "commit entry at `vendor/lib`"),
        ({**_BEFORE, "empty": ("tree", "e")}, None, "tree entry at `empty`"),
        ({**_BEFORE, "main.py": ("exec", "a")}, lambda path: path != "main.py", "changed `main.py`"),
        ({**_BEFORE, "main.py": ("exec", "a")}, None, None),
        ({k: v for k, v in _BEFORE.items() if k != "docs/x.md"}, lambda path: not path.startswith("docs/"), "docs"),
        ({k: v for k, v in _BEFORE.items() if k != "main.py"}, lambda path: not path.startswith("docs/"), None),
    ],
    ids=[
        "content",
        "new-symlink",
        "file-to-symlink",
        "gitlink",
        "empty-folder",
        "mode-only-at-a-refused-path",
        "mode-only-allowed",
        "delete-at-a-refused-path",
        "delete-allowed",
    ],
)
def test_step_entry_refusal_reads_the_mode_of_every_entry(
    after: dict[str, tuple[str, str]], allowed: Callable[[str], bool] | None, reason: str | None
) -> None:
    """A link, a gitlink, an empty folder and a mode-only change show in the entries, not in the blob ids.

    Args:
        after: The step's version entries.
        allowed: The engine's path rule.
        reason: A part of the expected reason, or ``None`` when the change is allowed.
    """
    refusal = step_entry_refusal(_BEFORE, after, allowed)

    if reason is None:
        assert refusal is None
    else:
        assert refusal is not None
        assert reason in refusal


class _FixedProposer:
    """Give back a fixed version and last tree, with no box."""

    def __call__(self, ctx: EngineContext, task_text: str, tree: str, *, session: str | None = None) -> str:
        """Return the version.

        Args:
            ctx: Not used.
            task_text: Not used.
            tree: Not used.
            session: Not used.

        Returns:
            The fixed version.
        """
        return "linked"

    def in_lab(
        self,
        ctx: EngineContext,
        task_text: str,
        tree: str,
        lab: str,
        lab_files: Mapping[str, bytes],
        *,
        session: str | None = None,
    ) -> tuple[str, str | None]:
        """Return the version and a last tree.

        Args:
            ctx: Not used.
            task_text: Not used.
            tree: Not used.
            lab: Not used.
            lab_files: Not used.
            session: Not used.

        Returns:
            The fixed version and last tree.
        """
        return "linked", "last"

    def cost_usd(self, session: str | None = None) -> float:
        """Return no spend.

        Args:
            session: Not used.

        Returns:
            0.0.
        """
        return 0.0


def test_ctx_propose_and_propose_in_lab_drop_a_version_that_leaves_a_symlink() -> None:
    """The context checks the entries of every version, so both calls give back the parent."""
    entries = {"seed": {"main.py": ("file", "a")}, "linked": {"main.py": ("file", "a"), "l": ("symlink", "x")}}
    ctx = EngineContext(
        reflection_lm=lambda prompt: "",
        run_dir="",
        proposer=_FixedProposer(),
        tree_entries=entries.__getitem__,
    )

    assert ctx.propose("t", "seed") == "seed"
    assert ctx.propose_in_lab("t", "seed", ".lab", {}) == ("seed", None)
    assert ctx.propose_cost_usd() == 0.0
