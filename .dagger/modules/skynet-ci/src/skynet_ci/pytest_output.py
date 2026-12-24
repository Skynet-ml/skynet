"""Find the cause of a failed pytest run in its output.

This file imports nothing from Dagger, so its tests need no Dagger SDK.
"""

from __future__ import annotations

import re

# A line of pytest's short summary: a test, or a file that failed at collection
# and so has no "::". A captured log line ("ERROR    root:x.py:3 text") does not match.
_FAILED = re.compile(r"(?:FAILED|ERROR) [^\s:]+\.py(?:::.*| - .*)?")
_CAUSE_LINES = 15


def failure_lines(stdout: str, stderr: str) -> list[str]:
    """Return the lines that tell why a pytest run failed.

    Args:
        stdout: The standard output of pytest.
        stderr: The standard error of pytest.

    Returns:
        The failed tests and files. When there is none, the last lines of
        stderr (a broken conftest writes its cause only there) or of stdout,
        each with the prefix ``pytest output: ``, which ``just ci`` shows.
    """
    failed = [line for line in stdout.splitlines() if _FAILED.fullmatch(line)]
    if failed:
        return failed
    output = [
        line
        for line in (stderr if stderr.strip() else stdout).splitlines()
        if line.strip()
    ]
    return [f"pytest output: {line}" for line in output[-_CAUSE_LINES:]]
