"""One agent step with the user's own CLI on this Mac.

A local run whose proposer is an installed CLI has no box for its agent step:
the CLI's sign-in stays on the Mac. The step unpacks its tree to a private
folder, runs one CLI turn there, packs the folder as the new tree and deletes
the folder. The engine loop gives it the same tree without hidden files, the
same refusal of hidden paths and the same commit as a box step.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import shutil
import tarfile
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

from ..local.cli_model_route import cli_model_name
from ..local.cli_turn_runner import CliTurnReply, run_turn
from ..models.blackbox import CliSetup
from ..sandbox.trees import (
    ARCHIVE_GZIP_LEVEL,
    MAX_ARCHIVE_BYTES,
    MAX_TREE_BYTES,
    BadArchiveError,
    BoxFailureError,
    TreeRejectedError,
    tar_to_tree,
    tree_to_tar,
)
from ..service_gateway.optimization.blackbox.protocol import escape_surrogates
from ..service_gateway.optimization.blackbox.repo_tree import case_insensitive, check_member, fold_case
from ..service_gateway.optimization.blackbox.sandbox_contract import CommandResult
from ..service_gateway.optimization.blackbox.tree_sandbox import StepRef
from ..storage.tree_store import TreeStore, is_git_part

logger = logging.getLogger(__name__)

# The exit code that ``timeout`` gives, so a turn at its limit reads like a box command at its limit.
_TIMED_OUT_EXIT = 124


class AgentStoppedError(Exception):
    """Signal that the run must end at this step, so the step commits nothing."""


@dataclass(frozen=True)
class CliAgent:
    """Hold the CLI that does a local run's agent steps, and what each turn needs.

    Attributes:
        cli: The chat provider id, or ``acp:<agent id>``.
        model: The CLI's model id, or ``None`` for its default model.
        effort: The effort level, or ``None`` for the CLI's default.
        setup: The parts of the user's setup that a turn uses; ``None`` for all of them.
        cancel: The run's Stop signal.
        record: Gets the usage of each turn under a new key; ``None`` records nothing.
        closed: More paths that the CLI must not read.
    """

    cli: str
    model: str | None
    effort: str | None
    setup: CliSetup | None
    cancel: threading.Event
    record: Callable[[str, Mapping[str, Any]], None] | None
    closed: tuple[Path, ...] = ()


def agent_command(agent: CliAgent, prompt: str) -> str:
    """Return the text that names one agent step in the step log.

    Args:
        agent: The run's CLI.
        prompt: The step's prompt.

    Returns:
        A line that is different for another CLI, model, effort or prompt.
    """
    identity = json.dumps([agent.cli, agent.model, agent.effort, prompt])
    return f"{agent.cli} agent step {hashlib.sha256(identity.encode()).hexdigest()}"


def _record(agent: CliAgent, reply: CliTurnReply, seconds: float) -> None:
    """Record the usage of one turn.

    Args:
        agent: The run's CLI.
        reply: The turn's reply.
        seconds: How long the turn took.
    """
    if agent.record is None:
        return
    try:
        agent.record(
            uuid4().hex,
            {
                "status": "error" if reply.error else "ok",
                "model": reply.model or cli_model_name(agent.cli, agent.model),
                "usage": dict(reply.usage or {}),
                "latency_ms": int(seconds * 1000),
            },
        )
    except Exception:
        # The turn already used the subscription, so a lost usage row must not lose its work too.
        logger.warning("The usage of a CLI turn was not recorded", exc_info=True)


def _result(reply: CliTurnReply) -> CommandResult:
    """Return a turn's reply as a command result.

    Args:
        reply: The turn's reply.

    Returns:
        The result; a turn that failed has a nonzero exit code and its error on stderr.
    """
    # The step commits as UTF-8, which refuses a lone surrogate (SKY-821).
    text, error = escape_surrogates(reply.text), escape_surrogates(reply.error or "")
    if reply.timed_out:
        return CommandResult(_TIMED_OUT_EXIT, text, error, timed_out=True)
    return CommandResult(1 if error else 0, text, error)


def _unpack(data: bytes, folder: Path) -> None:
    """Unpack a stored tree's archive.

    Args:
        data: The gzip tar bytes.
        folder: The empty folder that gets the files.

    Raises:
        AgentStoppedError: When this disk reads two of the tree's names as one, so one would overwrite the other.
    """
    fold = fold_case(case_insensitive(folder))
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        names: dict[str, str] = {}
        for name in archive.getnames():
            first = names.setdefault(fold(name), name)
            if first != name:
                # Each later version starts from this tree too, so the run ends here and not at every version.
                raise AgentStoppedError(
                    f"This computer's disk cannot hold both {first!r} and {name!r}: it reads the two names as one. "
                    "Rename one of them in the repository and start a new run."
                )

        def keep(member: tarfile.TarInfo, path: str) -> tarfile.TarInfo:
            """Refuse an entry that can write git's own files, because the CLI runs git here.

            Args:
                member: The entry.
                path: The folder.

            Returns:
                The entry to write.
            """
            check_member(member, path)
            # The ``data`` filter refuses an absolute link, which a stored tree can hold and a box unpacks.
            return tarfile.tar_filter(member, path)

        archive.extractall(folder, filter=keep)


def _pack(folder: Path) -> bytes:
    """Return a gzip tar archive of the folder without its ``.git`` entries.

    Args:
        folder: The folder to pack.

    Returns:
        The archive.

    Raises:
        BadArchiveError: When the folder is over a size limit or a file cannot be read.
    """
    size = 0

    def keep(member: tarfile.TarInfo) -> tarfile.TarInfo | None:
        """Leave out ``.git`` entries, as a box step does, and stop at the size limit.

        Args:
            member: The entry to pack.

        Returns:
            The entry, or ``None`` to leave it and all below it out.

        Raises:
            BadArchiveError: When the files are over the size limit.
        """
        nonlocal size
        if is_git_part(PurePosixPath(member.name).name):
            return None
        size += member.size
        if size > MAX_TREE_BYTES:
            raise BadArchiveError(f"The tree is larger than {MAX_TREE_BYTES} bytes.")
        return member

    with tempfile.TemporaryFile() as packed:
        try:
            with tarfile.open(fileobj=packed, mode="w:gz", compresslevel=ARCHIVE_GZIP_LEVEL) as archive:
                archive.add(folder, arcname=".", filter=keep)
        except (tarfile.TarError, OSError) as error:
            raise BadArchiveError(f"The tree did not pack ({type(error).__name__}).") from error
        if packed.tell() > MAX_ARCHIVE_BYTES:
            raise BadArchiveError(f"The tree archive is larger than {MAX_ARCHIVE_BYTES} bytes.")
        packed.seek(0)
        return packed.read()


def run_agent_step(
    agent: CliAgent,
    trees: TreeStore,
    step: StepRef,
    tree_id: str,
    prompt: str,
    *,
    timeout_seconds: float,
    refuse: Callable[[str], bool],
    commit: Callable[[dict[str, Any], str], None],
) -> tuple[CommandResult, str]:
    """Run one CLI turn over a tree and commit it as one step.

    Args:
        agent: The run's CLI.
        trees: The run's tree store.
        step: The step.
        tree_id: The tree the turn starts from, without hidden files.
        prompt: The turn's prompt.
        timeout_seconds: The longest time of the turn.
        refuse: Tells whether the new tree holds a path that the turn may not write.
        commit: Commits the step's body and its new tree, and waits until they are durable.

    Returns:
        The turn's result and the tree id after it.

    Raises:
        AgentStoppedError: When the run stopped during the turn, or this disk cannot hold the tree; nothing commits.
        BoxFailureError: When the private folder cannot be made or filled.
        TreeRejectedError: When the new tree is not valid or holds a refused path.
    """
    data = tree_to_tar(trees, step.run_id, tree_id)
    try:
        # The sandbox profile compares real paths, and the Mac's temp folder is behind a link.
        folder = Path(tempfile.mkdtemp(prefix="skynet-agent-")).resolve()
    except OSError as error:
        raise BoxFailureError(step.step_id, f"The agent's private folder could not be made: {error}") from error
    try:
        try:
            _unpack(data, folder)
        except (tarfile.TarError, OSError) as error:
            raise BoxFailureError(step.step_id, f"The agent's private folder could not be filled: {error}") from error
        started = time.monotonic()
        reply = run_turn(
            agent.cli,
            agent.model,
            prompt,
            effort=agent.effort,
            workdir=folder,
            tools=True,
            setup=agent.setup,
            timeout=timeout_seconds,
            cancel=agent.cancel,
            closed=agent.closed,
            discard=[folder],
        )
        # Recorded before the commit: a stopped or refused turn also used the subscription, and a replay runs no turn.
        _record(agent, reply, time.monotonic() - started)
        if reply.cancelled or agent.cancel.is_set():
            raise AgentStoppedError("The run stopped during the agent step.")
        try:
            after = tar_to_tree(trees, step.run_id, _pack(folder))
        except BadArchiveError as error:
            raise TreeRejectedError(step.step_id, str(error)) from error
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if refuse(after):
        raise TreeRejectedError(step.step_id, "The command wrote a path that it may not write.")
    result = _result(reply)
    commit(
        {
            "call": "agent",
            "command": agent_command(agent, prompt),
            "exit_code": result.exit_code,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "timed_out": result.timed_out,
        },
        after,
    )
    return result, after
