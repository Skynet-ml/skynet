"""The Mac chat tool that saves a command's output as a secret the agent never sees.

``save_secret_from_command`` runs a command on the user's Mac, such as
``gcloud secrets versions access latest --secret=X`` or ``op read ...``, and
saves its standard output as a saved secret on the user's account. The value
goes from the command to the encrypted store on the server: the tool's
result, its stream events and the logs carry the name, the size and the exit
status only. The command's error output goes back only when the command
printed nothing, because it can hold the value in a changed form. The
approval gate guards the call as it guards ``exec_command``: Ask mode asks,
Auto-review judges it (and asks when the turn has no review), and Yolo runs
it. The save keeps the secret's hosts, so a call whose value goes to any
host, current or new, asks in every trust mode (``secret_save_hosts``). The
tool runs nothing when the gate did not check the hosts, and the save refuses
the value when the secret's hosts changed after the gate checked them
(``checked_save_hosts``).
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import threading
from collections.abc import Callable, Sequence
from contextvars import ContextVar
from pathlib import Path
from typing import Any

import dspy

from ...api.errors import DomainError
from ...connectors.saved_secrets import MAX_SECRET_BYTES, clean_allowed_hosts
from .command_groups import end_session
from .host_shell import SCRATCH_PATH_REFUSAL, HostCommandRunner, user_path_outside
from .local_command_runner import CommandSession, run_command_call
from .secret_request import _HOST, _NAME

SAVE_SECRET_FROM_COMMAND_TOOL = "save_secret_from_command"
_TIMEOUT_SECONDS = 60
_STDERR_TAIL_CHARS = 600
# A command that leaves a child holding the pipe open stops the read after this wait.
_DRAIN_SECONDS = 5
# The hosts that the approval gate checked for this call. The model cannot set them, and the
# save refuses when the secret's hosts changed after the check (the command may run 60 seconds).
checked_save_hosts: ContextVar[tuple[str, ...] | None] = ContextVar("checked_save_hosts", default=None)

SECRET_IMPORT_PROMPT = """\
Secrets from commands: to save a secret that a command prints (gcloud secrets \
versions access, aws secretsmanager get-secret-value --query SecretString \
--output text, op read, security find-generic-password -w), call \
save_secret_from_command. The value goes straight to the user's saved \
secrets; you never see it. Never print a secret value with exec_command."""


def save_problem(name: str, command: str, host: str) -> str | None:
    """Check a call before the command runs.

    Args:
        name: The secret's environment variable name.
        command: The shell command that prints the value.
        host: The bare host the secret goes to, or empty.

    Returns:
        What to fix, for the agent, or None when the call is valid.
    """
    if not _NAME.fullmatch(name):
        return (
            "Error: not saved. name must be an environment variable name (letters, digits and _, not starting "
            "with a digit)."
        )
    if not command.strip():
        return "Error: not saved. command must print the secret value."
    if host and not _HOST.fullmatch(host):
        return "Error: not saved. host must be a bare host name such as api.example.com, or empty."
    return None


def read_command_output(runner: HostCommandRunner, session: CommandSession, command: str) -> tuple[int, bytes, str]:
    """Run the command in the chat's folder and read only its own standard output.

    The login shell's setup files can print to standard output too, so the
    command's output goes to a pipe of its own and the shell's own output is
    dropped. A pipe, not a file, carries the value: a file in the shared
    temporary folder can be read by the user's other commands. No output goes
    to the session, because the chat can show a session's output.

    Args:
        runner: The chat's host runner.
        session: The runner's open session, whose stop ends the command.
        command: The shell command.

    Returns:
        The exit code (-1 on timeout, or when the session was stopped before the
        start), the command's standard output, and its error output.
    """
    read_fd, write_fd = os.pipe()
    chunks: list[bytes] = []

    def drain() -> None:
        """Read the pipe until every writer closes it, then close it."""
        with os.fdopen(read_fd, "rb") as pipe:
            chunks.append(pipe.read())

    # A newline before "}" ends a command that ends in a comment.
    wrapped = f"{{ {command}\n}} >| /dev/fd/{write_fd}"
    try:
        proc = runner.spawn(
            session,
            runner._argv(wrapped),
            runner.workspace,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            pass_fds=(write_fd,),
        )
    except BaseException:
        os.close(read_fd)
        raise
    finally:
        os.close(write_fd)
    if proc is None:
        os.close(read_fd)
        return -1, b"", ""
    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    err = b""
    try:
        _, err = proc.communicate(timeout=_TIMEOUT_SECONDS)
        code = proc.returncode
    except subprocess.TimeoutExpired:
        end_session(proc.pid, leader_reaped=proc.returncode is not None)
        # A process that left the session can hold the error output open.
        with contextlib.suppress(subprocess.TimeoutExpired):
            _, err = proc.communicate(timeout=_DRAIN_SECONDS)
        code = -1
    reader.join(_DRAIN_SECONDS)
    # No tool can read or stop what the command left behind, so it ends here.
    end_session(proc.pid, leader_reaped=proc.returncode is not None)
    if reader.is_alive():
        # A child outside the killed group still holds the pipe, so the value may be incomplete.
        return -1, b"", err.decode("utf-8", "replace")
    return code, b"".join(chunks), err.decode("utf-8", "replace")


def save_secret_tool(
    runner: HostCommandRunner,
    save: Callable[[str, str, list[str], Sequence[str]], bool],
    hosts_of: Callable[[str], Sequence[str]],
    scratch_root: Path | None = None,
) -> dspy.Tool:
    """Build ``save_secret_from_command`` for a Mac chat's host shell.

    Args:
        runner: The chat's host runner.
        save: Saves ``(name, value, allowed_hosts, current_hosts)`` on the user's account and replaces the
            secret's hosts, in one transaction with a check that the hosts are still ``current_hosts``.
            It returns False, and saves nothing, when they changed.
        hosts_of: Returns the hosts that the named secret has now, or none when it does not exist.
        scratch_root: For a chat with no folder of the user's, its own folder:
            a command that names a user folder outside it does not run.

    Returns:
        The tool.
    """

    def run(name: str, command: str, host: str) -> dict[str, Any] | str:
        """Run the command and save its output.

        Args:
            name: The secret's name.
            command: The shell command.
            host: The bare host, or empty.

        Returns:
            The result for the model; it never holds the value.
        """
        if problem := save_problem(name, command, host):
            return problem
        checked = checked_save_hosts.get()
        if checked is None:
            return "Error: not saved. The approval check of the secret's hosts did not run."
        if (missing := runner.unavailable()) is not None:
            return missing
        if scratch_root is not None and (named := user_path_outside(command, runner.workspace, scratch_root)):
            return SCRATCH_PATH_REFUSAL.format(path=named)
        session = runner.open()
        session.cmd = command
        try:
            return save_output(session, name, command, host, checked)
        finally:
            # The session stays open during the save, so a stop until then still counts.
            runner.end_process(session, 0)
            runner.drop(session)

    def save_output(
        session: CommandSession, name: str, command: str, host: str, checked: tuple[str, ...]
    ) -> dict[str, Any]:
        """Run the command in its session and save its output, unless the session is stopped.

        Args:
            session: The command's open session.
            name: The secret's name.
            command: The shell command.
            host: The bare host, or empty.
            checked: The hosts that the approval gate checked.

        Returns:
            The result for the model; it never holds the value.
        """
        code, raw, err = read_command_output(runner, session, command)
        stopped = {"name": name, "status": "not_saved", "reason": "The command was stopped, so nothing was saved."}
        if session.reason is not None:
            return stopped
        value = raw.decode("utf-8", "replace")
        value = value.removesuffix("\n")
        failed: dict[str, Any] = {"name": name, "status": "not_saved", "exit_code": code}
        # A scrub finds only exact copies: quoted, encoded or partly printed values pass it.
        if not raw.strip() and (tail := err[-_STDERR_TAIL_CHARS:].strip()):
            failed["stderr"] = tail
        if code != 0:
            failed["reason"] = "The command timed out." if code == -1 else "The command failed."
            return failed
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            return {**failed, "reason": "The command printed bytes that are not UTF-8 text."}
        if not value.strip():
            return {**failed, "reason": "The command printed nothing."}
        if len(value.encode("utf-8")) > MAX_SECRET_BYTES:
            return {**failed, "reason": f"The value is larger than {MAX_SECRET_BYTES} bytes."}
        try:
            # The save replaces the host list, so a new value keeps the approved hosts, as the Settings form does.
            current = list(hosts_of(name))
            hosts = list(dict.fromkeys([*current, *(clean_allowed_hosts([host]) if host else [])]))
            if session.reason is not None:
                return stopped
            if set(hosts) != set(checked) or not save(name, value, hosts, current):
                return {
                    **failed,
                    "reason": "The secret's hosts changed after the check, so the value was not saved. Try again.",
                }
        except DomainError as exc:
            return {**failed, "reason": f"The secret store refused the value ({exc.code})."}
        return {"name": name, "status": "saved", "bytes": len(value.encode("utf-8")), "host": host or None}

    async def save_secret_from_command(name: str, command: str, host: str = "") -> Any:
        """Save the command's output as a secret.

        Args:
            name: The secret's name.
            command: The shell command that prints the value.
            host: The bare host the secret goes to, or empty.

        Returns:
            The result for the model; it never holds the value.
        """
        return await run_command_call(lambda: run(name.strip(), command, host.strip()))

    return dspy.Tool(
        save_secret_from_command,
        name=SAVE_SECRET_FROM_COMMAND_TOOL,
        desc=(
            "Run a shell command on the user's computer that prints one secret value, and save that output as a saved "
            "secret on the user's account. You never see the value: the result is {name, status, bytes} or, on a "
            "failure, the exit code, and the error output when the command printed nothing. A saved secret with "
            "the same name gets the new value."
        ),
        arg_desc={
            "name": "The environment variable name to save it as, e.g. OPENAI_API_KEY.",
            "command": (
                "A command that prints only the value, e.g. gcloud secrets versions access latest --secret=X "
                "--project=P. One trailing newline is removed."
            ),
            "host": "The bare host the secret goes to, e.g. api.openai.com, or empty when it is not known.",
        },
    )


__all__ = [
    "SAVE_SECRET_FROM_COMMAND_TOOL",
    "SECRET_IMPORT_PROMPT",
    "read_command_output",
    "save_problem",
    "save_secret_tool",
]
