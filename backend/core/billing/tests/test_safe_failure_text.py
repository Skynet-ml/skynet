"""Tests that the cause of a failed setup check is shown without secrets, private paths or stack frames."""

from __future__ import annotations

import pytest

from ..credential_safety import MAX_FAILURE_WORDS, safe_failure_text

_FAKE_KEY = "sk-" + "Ab1" * 10
_TRACEBACK = (
    "Traceback (most recent call last):\n"
    '  File "/Users/someone/work/run.py", line 3, in main\n'
    "    load()\n"
    "KeyError: 'rows'\n"
)


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("Auto needs at least 6 scorer runs.", "Auto needs at least 6 scorer runs."),
        ("The run needs the secret JIRA_TOKEN: add it.", "The run needs the secret JIRA_TOKEN: add it."),
        ("skills_directory_of_the_repository is empty", "skills_directory_of_the_repository is empty"),
        ("GET /v1/models failed at https://api.example.com/v1", "GET /v1/models failed at https://api.example.com/v1"),
        (f"The provider refused {_FAKE_KEY}.", "The provider refused [REDACTED]."),
        (f"The provider refused {_FAKE_KEY[:9]}\u200b{_FAKE_KEY[9:]}.", "The provider refused [REDACTED]."),
        ("DB_PASSWORD=hunter2secret is wrong", "DB_PASSWORD=[REDACTED] is wrong"),
        ("{'api_key': 'plainwords'}", "{'api_key=[REDACTED]}"),
        ("Authorization: Bearer abc123def456", "Authorization: Bearer [REDACTED]"),
        ("cannot clone https://me:pw@host.example/r.git", "cannot clone https://[REDACTED]@host.example/r.git"),
        ("GET https://host.example/f?sig=abc failed", "GET https://host.example/f[REDACTED] failed"),
        (
            "bad key -----BEGIN PRIVATE KEY-----\nMIIabc\n-----END PRIVATE KEY----- here",
            "bad key [REDACTED] here",
        ),
        ("No file /Users/someone/work/metric.py here", "No file metric.py here"),
        ("No file '/Users/someone/My work/metric.py'.", "No file 'metric.py'."),
        ("Cannot open ~/work/data.csv: missing", "Cannot open data.csv: missing"),
        ("Cannot open file:///private/var/folders/x/data.csv", "Cannot open data.csv"),
        ("The folder /Users/someone is not a repository", "The folder [path] is not a repository"),
        (_TRACEBACK, "KeyError: 'rows'"),
        (f"Setup failed: {_TRACEBACK}", "Setup failed: KeyError: 'rows'"),
        (
            f"{_TRACEBACK}\nDuring handling of the above exception, another exception occurred:\n\n"
            'Traceback (most recent call last):\n  File "/tmp/a/b.py", line 1, in <module>\nValueError: no rows',
            "ValueError: no rows",
        ),
        (" ".join(_TRACEBACK.split()), "KeyError: 'rows'"),
        ('Traceback (most recent call last):\n  File "/tmp/a/b.py", line 1', ""),
    ],
)
def test_the_cause_stays_and_private_parts_go(raw: str, shown: str) -> None:
    """A plain cause does not change; a key, a private path and stack frames do not reach the user.

    Args:
        raw: The recorded cause.
        shown: The text that the user sees.
    """
    assert safe_failure_text(raw) == shown


def test_a_long_cause_keeps_its_end() -> None:
    """The last lines of a long command output name the error, so the cut is in the middle."""
    shown = safe_failure_text("Setup command failed. " + "building part one " * 200 + "ld: library not found")

    assert shown.startswith("Setup command failed.")
    assert shown.endswith("ld: library not found")
    assert len(shown) <= MAX_FAILURE_WORDS + 3
