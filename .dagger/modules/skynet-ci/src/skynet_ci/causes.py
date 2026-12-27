"""Tell why a check failed.

This file imports nothing from Dagger, so its tests need no Dagger SDK.
"""

from __future__ import annotations

import re
from collections import Counter

# A failed Node test in the TAP output. A whole file that fails has an exit code
# and a signal. Node also gives each parent of a failed test an error with no cause.
_NODE = re.compile(
    r"^(?P<i> *)failureType: '(?!subtestsFailed)\w+'\n"
    r"(?:(?P=i)exitCode: (?P<code>.*)\n(?P=i)signal: (?P<signal>.*)\n)?"
    r"(?P=i)error: (?:\|-\n(?P<block>(?:(?P=i)  .*\n)+)|(?P<line>.*))"
    r"(?P<rest>(?:\n?(?P=i)(?!\.\.\.).*)*)",
    re.MULTILINE,
)
# What the test files print: the TAP comments that are not from the test runner.
_PRINTED = re.compile(
    r"^# (?!Subtest: |(?:tests|suites|pass|fail|cancelled|skipped|todo|duration_ms) [\d.]+$)(.*)",
    re.MULTILINE,
)
# The title of a failed test in pytest's report, and the line of its xdist worker.
_TITLE = re.compile(r"^_+ .+ _+$(?:\n\[gw\d+\] .*)?", re.MULTILINE)
_REPORT_END = re.compile(
    r"^=+ (?:FAILURES|warnings summary.*|short test summary info|.* durations) =+$",
    re.MULTILINE,
)
_CAPTURED = re.compile(r"^-+ Captured .* -+$", re.MULTILINE)
_PYTEST_ERROR = re.compile(r"(?:^E  .*\n?)+", re.MULTILINE)
# pytest marks no line of an ``ExceptionGroup`` with ``E``. The start matters,
# because tables, code frames and source code also have lines that start with ``|``.
# A group that was never raised has no header, only the line of its first member.
_GROUP = re.compile(
    r"(?:^ +\+ Exception Group Traceback .*\n"
    r"|(?:\A\n|(?<=\n\n))(?=(?: +\|.*\n)+ +\+-\+-+ 1 -+\n))"
    r"(?: +[|+].*\n?)+",
    re.MULTILINE,
)
_GROUP_LINE = re.compile(r"^ +\| .*\n?", re.MULTILINE)
# The places in a group name the test, so equal failures would look different. The
# source of the last frame stays, because an ``assert`` often has no other text.
_GROUP_FRAME = re.compile(
    r"^ +\|   File .*, line \d+, in .*\n(?:(?: +\|     .*\n)*(?= +\|   File ))?",
    re.MULTILINE,
)
# How the report of a traceback ends: a marked line, the place of the error, the
# note of a recursion, or the words before a group.
_TRACEBACK_END = re.compile(
    r"^(?:E  .*|\S.*:\d+(?:: .*)?|!!! Recursion .*|.*\babove exception\b.*:)\s*\Z",
    re.MULTILINE,
)
# The words before an error with a cause. pytest marks no line of a cause that was
# never raised, and such a cause has no ``Traceback`` line.
_LINK = re.compile(r"^The above exception\b.*:\n", re.MULTILINE)
_TRACED = re.compile(r"^(?:E  |Traceback )", re.MULTILINE)
_MARK = re.compile(r"^E  +", re.MULTILINE)
# Lines that can tell the cause. They only add lines to the start and the end of
# a text, so a wrong guess cannot hide the cause.
_GUESS = re.compile(
    r"^\W*[\w.]*(?:Error|Exception|ExceptionGroup)\b|^exitCode: |(?i:\berror: )"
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


def _excerpt(text: str, end: int = 5) -> list[str]:
    """Return the start and the end of a text, and lines between that can tell more.

    Args:
        text: The text of an error or the output of a process.
        end: The number of lines to keep at the end.

    Returns:
        At most ``end`` + 22 lines. A line tells where lines are left out.
    """
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    keep = {*range(3), *range(max(0, len(lines) - end), len(lines))}
    # A repeated line counts once, so that it does not use all the places.
    places: dict[str, int] = {}
    for number, line in enumerate(lines):
        if number not in keep and _GUESS.search(line):
            places.setdefault(line, number)
    starts: list[int] = []
    for number in places.values():
        if not starts or number >= starts[-1] + 5:
            starts.append(number)
    for number in [*starts[:2], *starts[2:][-1:]]:
        keep |= set(range(number, number + 5))
    shown: list[str] = []
    last = -1
    for number in sorted(keep & set(range(len(lines)))):
        if number > last + 1:
            shown.append(f"... {number - last - 1} more lines in the full log")
        shown.append(lines[number])
        last = number
    return shown


def _node_messages(text: str) -> list[str]:
    """Return the error of each failed Node test.

    Args:
        text: The output of the Node test runner.

    Returns:
        The error that the runner gives. When it gives no stack, the test file
        stopped, hung or threw a text. Then the output since the failure before
        comes first, and the exit code or the signal of a whole file comes last.
    """
    messages = []
    start = 0
    for match in _NODE.finditer(text):
        lines = _excerpt(match["block"] or f"error: {match['line']}")
        if " stack: " not in match["rest"]:
            printed = _PRINTED.findall(text, start, match.start())
            lines = [*_excerpt("\n".join(printed)), *lines]
        if match["code"]:
            code, signal = match["code"], match["signal"]
            ending = f"signal {signal}" if code == "~" else f"exit code {code}"
            lines[-1] = f"the test file ended with {ending}: {lines[-1]}"
        messages.append("\n".join(lines))
        start = match.end()
    return messages


def _pytest_messages(text: str) -> list[str]:
    """Return the error and the captured output of each failed pytest test.

    Args:
        text: The output of pytest.

    Returns:
        The exception groups, the marked lines and the plain text of each test.
        Each kind has its own limits, so that a long one never hides another.
        The plain text of a marked report that ends as a traceback has only the errors
        that were never raised. Also each error that comes outside the report of a
        test, for example from a ``conftest.py``.
    """
    messages = []
    for part in _REPORT_END.split(text):
        before, *reports = _TITLE.split(part)
        messages += [_excerpt(_MARK.sub("", e)) for e in _PYTEST_ERROR.findall(before)]
        for report in reports:
            error, *captured = _CAPTURED.split(report, maxsplit=1)
            group = _GROUP_FRAME.sub("", "".join(_GROUP.findall(error)))
            group = "".join(_GROUP_LINE.findall(group))
            plain = _GROUP.sub("", error)
            marked = _MARK.sub("", "".join(_PYTEST_ERROR.findall(plain)))
            if marked and _TRACEBACK_END.search(plain):
                links = _LINK.split(plain)
                plain = "".join(link for link in links if not _TRACED.search(link))
            kinds = (group, marked, plain, "".join(captured))
            messages.append([line for kind in kinds for line in _excerpt(kind)])
    return ["\n".join(message) for message in messages]


def failure_lines(stdout: str, stderr: str) -> list[str]:
    """Return a few lines that tell why a command failed.

    Each command has its own limits, so that one never hides another.

    Args:
        stdout: The standard output of the command.
        stderr: The standard error of the command.

    Returns:
        The different error messages with their counts, then the failed tests,
        then the end of both streams. When no test has a name, more of both
        streams.
    """
    text = f"{stdout}\n{stderr}"
    messages = Counter([*_node_messages(text), *_pytest_messages(text)])
    # A captured log line can look like the name of a failed test, but it comes
    # before pytest's last summary.
    summary = stdout.rpartition("= short test summary info =")[2]
    names = [name.strip() for name in _NAME.findall(summary)]
    tails = [
        f"{stream}: {line}"
        for stream, text in (("stdout", stdout), ("stderr", stderr))
        for line in (_excerpt(text)[-3:] if names else _excerpt(text, 15))
    ]
    shown = [
        *_first([f"{count}x {text}" for text, count in messages.items()], 3),
        *_first(names, 8),
        *(tails or ["the command wrote no output"]),
    ]
    lines = [line for text in shown for line in text.splitlines()]
    return [
        line if len(line) <= 600 else f"{line[:495]} ... {line[-100:]}"
        for line in lines
    ]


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
