"""Tell why a check failed.

This file imports nothing from Dagger, so its tests need no Dagger SDK.
"""

from __future__ import annotations

import re
from collections import Counter

# The error blocks of pytest, of a Node test file that did not load, and of a
# failed Node test. Node also gives each parent of a failed test an error with
# no cause.
_MESSAGE = re.compile(
    r"(?:^E  .*\n?)+"
    r"|^# \w*Error\b.*"
    r"|^( *)error: (?!'(?:test failed|\d+ subtests? failed)')(?:\|-\n(?:\1  .*\n)+|.*)",
    re.MULTILINE,
)
_NAME = re.compile(r"^(?:FAILED|ERROR|SUBFAILED| *not ok)\b.*", re.MULTILINE)


def _first(items: list[str], limit: int) -> list[str]:
    """Return the first items and tell how many more there are.

    Args:
        items: All items.
        limit: The number of items to keep.

    Returns:
        The items to show.
    """
    more = len(items) - limit
    return [*items[:limit], *([f"... {more} more in the full log"] if more > 0 else [])]


def failure_lines(stdout: str, stderr: str) -> list[str]:
    """Return a few lines that tell why a command failed.

    Each command has its own limits, so that one never hides another.

    Args:
        stdout: The standard output of the command.
        stderr: The standard error of the command.

    Returns:
        The different error messages with their counts, then the failed tests,
        then the end of both streams. The end is longer when no test has a name.
    """
    messages = Counter(
        "\n".join(
            [
                line.removeprefix("E  ").strip()
                for line in match[0].splitlines()
                if line.removeprefix("E  ").strip()
            ][:6]
        )
        for match in _MESSAGE.finditer(f"{stdout}\n{stderr}")
    )
    # A captured log line can look like the name of a failed test, but it comes
    # before pytest's last summary.
    summary = stdout.rpartition("= short test summary info =")[2]
    names = [name.strip() for name in _NAME.findall(summary)]
    tails = [
        f"{stream}: {line}"
        for stream, text in (("stdout", stdout), ("stderr", stderr))
        for line in [line for line in text.splitlines() if line.strip()][
            -3 if names else -15 :
        ]
    ]
    shown = [
        *_first([f"{count}x {text}" for text, count in messages.items()], 3),
        *_first(names, 8),
        *(tails or ["the command wrote no output"]),
    ]
    return [line[:300] for text in shown for line in text.splitlines()]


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
    lines = failure_lines(error.stdout, error.stderr)
    return "\n".join([text, " ".join(command), *lines])
