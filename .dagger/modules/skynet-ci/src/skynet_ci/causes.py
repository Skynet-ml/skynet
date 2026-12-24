"""Tell why a check failed.

This file imports nothing from Dagger, so its tests need no Dagger SDK.
"""

from __future__ import annotations

import re
import textwrap
from collections import Counter

# An error that a process prints when it stops, without its stack. Node's test
# runner puts "# " before each line that a test file prints.
_ENDS = r"(?! *at |Node\.js v|Subtest: |[\w.]*Error\b)"
_PRINTED = rf"^# [\w.]*Error\b.*(?:\n# {_ENDS}.*){{0,9}}"
_RAW = rf"^ *[\w.]*Error\b.*(?:\n(?!# ){_ENDS}.*){{0,9}}"
# The error blocks of pytest and of a failed Node test. Node also gives each
# parent of a failed test an error with no cause.
_BLOCK = (
    r"(?P<pytest>(?:^E  .*\n?)+)"
    r"|^(?P<indent> *)error: (?!'(?:test failed|\d+ subtests? failed)')"
    r"(?:\|-\n(?P<node>(?:(?P=indent)  .*\n|\n)+)|.*)"
)
_MESSAGE = re.compile(f"{_BLOCK}|{_PRINTED}", re.MULTILINE)
_CHILD_MESSAGE = re.compile(f"{_BLOCK}|{_PRINTED}|{_RAW}", re.MULTILINE)
# A Node test file that failed as a whole. Its own error is only 'test failed'.
_FILE = re.compile(
    r"^not ok .*\n  ---\n(?:  .*\n)*?  exitCode: (.*)\n  signal: (.*)\n", re.MULTILINE
)
# Lines after a printed error, and lines at the end of a process, that do not
# tell the cause.
_STACK = re.compile(r"  |[{}\]]+$| *at |Node\.js v|\(Use `node ")
_TRAILER = re.compile(r" +at |Node\.js v|\(Use `node ")
# Lines of test output that do not tell the cause.
_TAP_DETAIL = re.compile(
    r" *(?:---|\.\.\.|duration_ms: .*|type: '.*'|\d+\.\.\d+"
    r"|# (?:tests|suites|pass|fail|cancelled|skipped|todo|duration_ms) [\d.]+)$"
)
_MESSAGE_LINES = 7
# Where the last own words of a child process begin: after a stack or an error.
_BEFORE_WORDS = re.compile(r" *(?:at |Node\.js v|[\w.]*Error\b|(?:not )?ok \d)")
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


def _short(lines: list[str]) -> str:
    """Join the lines of one message, without the middle of a long message.

    Args:
        lines: The lines of the message.

    Returns:
        The text of the message.
    """
    lines = [line.strip() for line in lines if line.strip()]
    if len(lines) > _MESSAGE_LINES:
        lines = [line for line in lines if not _TAP_DETAIL.match(line)]
    if len(lines) > _MESSAGE_LINES:
        lines = [*lines[:3], "...", *lines[-3:]]
    return "\n".join(lines)


def _file_messages(text: str) -> list[str]:
    """Return the last words of each Node test file that failed as a whole.

    A file can stop with no error text, for example with ``process.exit(1)``,
    ``throw "text"`` or a signal.

    Args:
        text: The output of the Node test runner.

    Returns:
        For each such file, the error that it printed last. When it printed
        something else after that error, or no error: its last lines.
    """
    lines = text.split("\n")
    messages = []
    for match in _FILE.finditer(text):
        # The line before "not ok" is the "# Subtest:" line of the file.
        end = start = text.count("\n", 0, match.start()) - 1
        while start > 0 and lines[start - 1].startswith("# "):
            start -= 1
        printed = "\n".join(lines[start : max(end, 0)])
        errors = list(re.finditer(_PRINTED, printed, re.MULTILINE))
        after = printed[errors[-1].end() :] if errors else printed
        noise = _STACK if errors else _TRAILER
        own = [line.removeprefix("# ") for line in after.split("\n") if line]
        own = [line for line in own if not noise.match(line)]
        if errors and not own:
            messages.append(_short(errors[-1][0].split("\n")))
            continue
        exit_code, signal = match.groups()
        ending = f"signal {signal}" if exit_code == "~" else f"exit code {exit_code}"
        messages.append(_short([*own[-5:], f"the test file ended with {ending}"]))
    return messages


def _last_words(lines: list[str]) -> str:
    """Return what a child process wrote after its last printed error.

    A child can print a harmless error and then stop for another reason.

    Args:
        lines: The lines of an assertion message that holds the child's output.

    Returns:
        The last lines. Empty when a test of the child failed, or when the error
        came last. Then the messages of the child tell the cause.
    """
    if any(line.lstrip().startswith("not ok ") for line in lines):
        return ""
    words: list[str] = []
    for line in reversed(lines):
        if _BEFORE_WORDS.match(line):
            break
        # The assertion adds "1 !== 0" for each child that ends with an error.
        if line.strip() not in {"", "1 !== 0"} and not _TAP_DETAIL.match(line):
            words.insert(0, line)
    return _short(words[-3:])


def _messages(text: str, pattern: re.Pattern[str]) -> list[str]:
    """Return the error messages in the output of a command.

    A test can put the output of a child process in its message. Then the
    messages of the child replace the long message.

    Args:
        text: The output of the command or of the child process.
        pattern: The pattern of the messages.

    Returns:
        The messages, each with a few lines.
    """
    files = _file_messages(text)
    messages = []
    for match in pattern.finditer(text):
        block = match["node"] or match["pytest"]
        lines = [line.removeprefix("E  ") for line in (block or match[0]).splitlines()]
        if block and len(lines) > _MESSAGE_LINES:
            # The first line of a pytest message is the error of the test.
            child = lines[1:] if match["pytest"] else lines
            inner = _messages(textwrap.dedent("\n".join(child)) + "\n", _CHILD_MESSAGE)
            if inner:
                words = _last_words(lines) if match["node"] else ""
                if words and words not in inner[-1]:
                    messages.append(words)
                messages += inner
                continue
        message = _short(lines)
        if message not in files:
            messages.append(message)
    return files + messages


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
    messages = Counter(_messages(f"{stdout}\n{stderr}", _MESSAGE))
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


def cause_lines(name: str, cause: str) -> list[str]:
    """Return the lines of a cause that ``just ci`` shows.

    The Dagger log can print a line twice, and ``just ci`` removes the copy. The
    number keeps equal lines of different messages apart.

    Args:
        name: The name of the check.
        cause: The cause of the failure.

    Returns:
        One numbered line for each line of the cause.
    """
    return [
        f"CAUSE {name} {number}: {line}"
        for number, line in enumerate(cause.splitlines(), 1)
    ]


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
