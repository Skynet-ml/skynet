"""Tests of the rule that a CI check fails when a test skips without an allowed reason."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

import required_tests

_BACKEND = Path(required_tests.__file__).parent
_DATABASE_REASON = "Set APP_TEST_DB_URL to a disposable PostgreSQL database."
_SUITE = """
import pytest

{module}

@pytest.fixture
def database():
    pytest.skip("{database}")

def test_missing_tool():
    pytest.skip("github-mcp-server is not installed")

@pytest.mark.skipif(True, reason="needs the pinned pi binary (set PI_BINARY)")
def test_missing_pi():
    pass

def test_missing_database(database):
    pass

def test_not_on_this_system():
    pytest.skip("needs macOS zsh")

@pytest.mark.xfail(reason="known")
def test_expected_failure():
    assert False
"""


@pytest.mark.parametrize(
    ("reason", "core", "all_"),
    [
        ("needs macOS zsh", True, True),
        ("needs real Windows", True, True),
        ("Row locks need PostgreSQL.", True, True),
        ("Docker or the local ubuntu:24.04 image is missing.", True, True),
        ("could not import 'shinka.core.async_runner': No module named 'shinka'", True, True),
        (_DATABASE_REASON, True, False),
        ("Set APP_TEST_DB_URL and APP_TEST_SHARD_DB_URL to two disposable PostgreSQL databases.", True, False),
        ("SKYNET_SCHEDULE_TEST_DB_URL is not set", True, False),
        ("Set APP_TEST_DB_URL and APP_NEW_TEST_DB_URL to two databases.", False, False),
        ("refusing to create a test database on a non-local server (host='postgres')", False, False),
        ("needs the pinned pi binary (set PI_BINARY)", False, False),
        ("github-mcp-server is not installed", False, False),
        ("git-lfs is not installed, so the LFS pull cannot run.", False, False),
        ("needs zsh", False, False),
        ("could not import 'psycopg2': No module named 'psycopg2'", False, False),
        ("unconditional skip", False, False),
    ],
)
def test_only_the_named_reasons_may_skip_in_ci(tmp_path: Path, reason: str, core: bool, all_: bool) -> None:
    """A local run may skip for any reason, and a CI check only for a named one."""
    path = tmp_path / "test_x.py"
    path.write_text(f"# {required_tests.DATABASE_FILE_MARK}\n")
    assert required_tests.skip_error(reason, path, None) is None
    assert (required_tests.skip_error(reason, path, "core") is None) is core
    assert (required_tests.skip_error(reason, path, "all") is None) is all_


def test_a_database_test_that_the_postgres_check_does_not_find_fails_in_the_core_shards(tmp_path: Path) -> None:
    """The PostgreSQL check selects files by their text, so a skip in another file means that nothing runs the test."""
    path = tmp_path / "test_x.py"
    path.write_text("from helpers import database\n")
    error = required_tests.skip_error(_DATABASE_REASON, path, "core")
    assert error is not None
    assert _DATABASE_REASON in error


def test_an_unknown_mode_is_an_error(tmp_path: Path) -> None:
    """A spelling error in the check must not turn the rule off."""
    with pytest.raises(ValueError, match="APP_TEST_STRICT_SKIPS"):
        required_tests.skip_error("needs macOS zsh", tmp_path, "yes")


@pytest.mark.parametrize(
    ("mode", "whole_file", "counts"),
    [
        ("", False, "4 skipped, 1 xfailed"),
        ("core", False, "1 failed, 2 skipped, 1 xfailed, 1 error"),
        ("all", False, "1 failed, 1 skipped, 1 xfailed, 2 errors"),
        ("", True, "1 skipped"),
        ("all", True, "1 error"),
    ],
)
def test_pytest_fails_on_a_forbidden_skip(tmp_path: Path, mode: str, whole_file: bool, counts: str) -> None:
    """A real pytest run fails for a skip in a test, a mark, a fixture or a whole file.

    Args:
        tmp_path: Pytest temporary folder.
        mode: The value of ``APP_TEST_STRICT_SKIPS``.
        whole_file: Whether the file skips when pytest imports it.
        counts: The counts in the last line of pytest.
    """
    module = 'pytest.importorskip("no_such_module")' if whole_file else ""
    (tmp_path / "test_suite.py").write_text(_SUITE.format(module=module, database=_DATABASE_REASON))
    env = {name: value for name, value in os.environ.items() if not name.startswith("PYTEST_")}
    env |= {"APP_TEST_STRICT_SKIPS": mode, "PYTHONPATH": str(_BACKEND)}
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "required_tests", "-p", "no:cacheprovider", "test_suite.py"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert f"\n{counts} in " in done.stdout, done.stdout + done.stderr
    assert done.returncode in ((0, 5) if mode == "" else (1, 2)), done.stdout + done.stderr
