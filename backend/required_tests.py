"""Fail a test in CI that skips because the check image lacks its tool or its database.

A developer's machine can lack Pi, PostgreSQL or Docker, so a plain run skips those tests. The CI
checks set ``APP_TEST_STRICT_SKIPS``. Then each skip fails, except the skips with a reason below
(SKY-1437). The list names the allowed reasons, so a new kind of skip fails until somebody decides.
"""

from __future__ import annotations

import re
from collections.abc import Generator
from pathlib import Path

import pytest

from core.config import app_env

# The databases that the backend-postgres check starts. Each core shard skips the tests that need one.
DATABASE_VARIABLES = frozenset(
    {
        "APP_BUDGET_TEST_DB_URL",
        "APP_DESKTOP_LINK_TEST_DB_URL",
        "APP_TEST_DB_URL",
        "APP_TEST_SHARD_DB_URL",
        "SKYNET_SCHEDULE_TEST_DB_URL",
    }
)
# backend-postgres runs each test file of core/ that has this text. Keep it the same as its grep.
DATABASE_FILE_MARK = "TEST_DB_URL"

_ALLOWED = [
    # The test needs a Mac, or a host that the Linux image is not.
    r"needs macOS (?:sandbox-exec|zsh|ps -E .*)",
    r"needs the macOS system folders",
    r"macOS only",
    # The test needs a real Windows computer. The Windows CI job runs these.
    r"needs real Windows",
    r"only a Windows disk has short names",
    r"needs the sandbox runtime on a Mac",
    r"the local shells run in the Mac app only",
    r"the file system is case-sensitive",
    r"case needs newer Python syntax than this interpreter",
    r"Needs the real container CLI on macOS 26 and SKYNET_APPLE_CONTAINER_E2E=1\.",
    # One case of a parametrized test has nothing to check.
    r"Row locks need PostgreSQL\.",
    r"SQLite has no row locks\b.*",
    r"only PostgreSQL has schemas",
    r"The migrations are written for PostgreSQL",
    r"the (?:budget )?row lock on PostgreSQL makes .*",
    r"The provider sets no vCPU limit\.",
    r"The provider cannot change its network policy after start\.",
    r"a CLI turn needs no balance",
    r"a CLI chat (?:runs its turns one after the other|has one server process|has no summary of Skynet)",
    r"a host CLI's subagent never waits",
    r"A task that quits takes no message\.",
    r"Nothing shows that this run still worked\.",
    r"the bridge repairs the arguments, and the in-process stand-in has none",
    # Known gaps: the core shards have no Docker engine and none of these optional packages.
    # The provider checks install some of the packages, and backend-providers-main has an empty Docker
    # engine. They fail on a skip for an extra that they install and for a missing engine.
    r"Docker or (?:a|the) local \S+ image (?:with python3 )?is missing\.",
    r"needs a running Docker engine",
    r"The (?:e2b|kernel|langsmith) extra is not installed\.",
    r"The kubernetes package is not installed\.",
    r"could not import '(?:kubernetes|prime_sandboxes|shinka)(?:\.[\w.]+)?': .*",
    # The core shards run as a normal user. backend-gates runs these three as root.
    r"only root can give (?:the|a) (?:folder|file) (?:another owner|to another user)",
]
_ALLOWED_PATTERN = re.compile("|".join(f"(?:{reason})" for reason in _ALLOWED), re.DOTALL)
_DATABASE_VARIABLE = re.compile(r"\b[A-Z_]+_DB_URL\b")


def skip_error(reason: str, path: Path, mode: str | None) -> str | None:
    """Say why a skip is not allowed in a CI check.

    Args:
        reason: The reason of the skip.
        path: The test file.
        mode: The value of ``APP_TEST_STRICT_SKIPS``: ``core`` where the PostgreSQL tests may skip,
            because another check runs them, ``all`` where they may not, or nothing outside CI.

    Returns:
        The error text, or ``None`` for an allowed skip.

    Raises:
        ValueError: The mode is not known.
    """
    if not mode:
        return None
    if mode not in {"all", "core"}:
        raise ValueError(f"APP_TEST_STRICT_SKIPS must be all or core, not {mode!r}")
    if _ALLOWED_PATTERN.fullmatch(reason):
        return None
    variables = set(_DATABASE_VARIABLE.findall(reason))
    if (
        mode == "core"
        and variables
        and variables <= DATABASE_VARIABLES
        and DATABASE_FILE_MARK in path.read_text(encoding="utf-8")
    ):
        return None
    return f"This test must not skip in CI: {reason}\nInstall what it needs in the check, or see required_tests.py."


def _fail_forbidden_skip(report: pytest.TestReport | pytest.CollectReport, path: Path) -> None:
    """Change the report of a skip that is not allowed into a failure.

    Args:
        report: The report of one test phase, or of one collected file.
        path: The test file.
    """
    # An expected failure is also a skip for pytest. It ran, so it stays.
    if not report.skipped or hasattr(report, "wasxfail"):
        return
    reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else str(report.longrepr)
    error = skip_error(reason.removeprefix("Skipped: "), path, app_env("APP_TEST_STRICT_SKIPS"))
    if error:
        report.outcome = "failed"
        report.longrepr = error


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """Fail a test that skips for a reason that CI does not allow.

    Args:
        item: The test.

    Yields:
        Nothing.

    Returns:
        The report of the test phase.
    """
    report = yield
    _fail_forbidden_skip(report, item.path)
    return report


@pytest.hookimpl(wrapper=True)
def pytest_make_collect_report(
    collector: pytest.Collector,
) -> Generator[None, pytest.CollectReport, pytest.CollectReport]:
    """Fail a test file that skips as a whole for a reason that CI does not allow.

    Args:
        collector: The collected file, class or folder.

    Yields:
        Nothing.

    Returns:
        The report of the collection.
    """
    report = yield
    _fail_forbidden_skip(report, collector.path)
    return report
