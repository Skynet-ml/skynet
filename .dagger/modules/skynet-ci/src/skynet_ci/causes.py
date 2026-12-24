"""Tell why a check failed.

This file imports nothing from Dagger, so its tests need no Dagger SDK.
"""

from __future__ import annotations

import re

_SUMMARY = re.compile(r"=+ short test summary info =+")
_TAIL_LINES = 15


def failure_lines(stdout: str, stderr: str, exit_code: int) -> list[str]:
    """Return the lines that tell why a command failed.

    Args:
        stdout: The standard output of the command.
        stderr: The standard error of the command.
        exit_code: The exit code of the command.

    Returns:
        The failed tests, files and folders that pytest's summary names, the
        text of errors outside a test, and the counts. Without them, or when
        pytest did not end normally, also the last lines of both streams,
        because each can hold the cause.
    """
    output = stdout.splitlines()
    # A captured log line can look like a summary line, but it comes before the
    # last summary header.
    headers = [n for n, line in enumerate(output) if _SUMMARY.fullmatch(line)]
    summary = output[headers[-1] :] if headers else []
    failed = [
        line for line in summary if line.startswith(("FAILED ", "ERROR ", "SUBFAILED"))
    ]
    if any(line.startswith("ERROR ") for line in failed):
        # The summary cuts a long import error before its cause.
        errors = [line for line in output[: headers[-1]] if line.startswith("E  ")]
        failed += errors[:_TAIL_LINES]
    if failed and exit_code == 1:
        return [*failed, output[-1]]
    tails = [
        f"{name}: {line}"
        for name, text in (("stdout", stdout), ("stderr", stderr))
        for line in [line for line in text.splitlines() if line.strip()][-_TAIL_LINES:]
    ]
    return [*failed, *(tails or ["the command wrote no output"])]


def describe(error: BaseException) -> str:
    """Return the cause of an error. It is never empty.

    Args:
        error: The error of a check or of one part of a check.

    Returns:
        The text of the error, with its type when the text alone can be
        unclear. For a failed command (``dagger.ExecError``), also the command
        and the lines that tell why it failed.
    """
    text = str(error).strip()
    if not text or not isinstance(error, RuntimeError):
        text = f"{type(error).__name__}: {text or 'no text'}"
    command = getattr(error, "command", None)
    if command is None:
        return text
    lines = failure_lines(error.stdout, error.stderr, error.exit_code)
    return "\n".join([text, " ".join(command), *lines])
