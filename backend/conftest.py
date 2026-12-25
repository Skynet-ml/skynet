"""Guards for every backend test."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

import fast_server_stop
import fast_test_setup
import orphan_worker_guard
from core.local import app_terminal
from core.local.tests import real_cli_guard
from core.service_gateway.agents import local_command_runner
from core.service_gateway.agents.local_command_runner import allow_commands

# pytest reads these hooks from this module.
from fast_test_setup import pytest_collection_finish  # noqa: F401
from pytest_auto_workers import pytest_xdist_auto_num_workers  # noqa: F401
from required_tests import pytest_make_collect_report, pytest_runtest_makereport  # noqa: F401

fast_test_setup.install()
fast_server_stop.install()


def pytest_configure(config: pytest.Config) -> None:
    """Hide this Mac's vendor CLIs before the first test module loads, and end a worker that lost its controller.

    Args:
        config: The pytest configuration.
    """
    real_cli_guard.install()
    orphan_worker_guard.install(config)


@pytest.fixture(autouse=True)
def _no_real_cli() -> Iterator[None]:
    """Fail a test that tried to start a real vendor CLI or a browser, even when the code hid the error.

    Yields:
        Nothing.
    """
    real_cli_guard.blocked.clear()
    yield
    assert not real_cli_guard.blocked, f"this test tried to start {real_cli_guard.blocked}"


@pytest.fixture(autouse=True)
def _no_late_guarded_import() -> Iterator[None]:
    """Fail a test that loads a guarded module itself, because the guards ran before the module was there.

    Yields:
        Nothing.
    """
    missing = fast_test_setup.unloaded_guarded_modules()
    yield
    late = missing - fast_test_setup.unloaded_guarded_modules()
    assert not late, f"this test ran without the guards of {sorted(late)}: import them at the top of the test file"


@pytest.fixture(autouse=True)
def _no_mac_sign_in_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop any test from probing the developer's own gh, git or SSH sign-in, which calls github.com.

    On the Mac, every GitHub read runs these checks (SKY-1272). A test of the
    checks or of the Mac's default method sets its own.

    Args:
        monkeypatch: Pytest monkeypatch.
    """

    def refuse() -> bool:
        """Fail the test that reaches the real sign-in probe.

        Raises:
            AssertionError: Always.
        """
        raise AssertionError("A test must not probe this Mac's real git sign-in.")

    git_access = fast_test_setup.guarded_module("core.local.git_access")
    if git_access is None:
        return
    monkeypatch.setattr(git_access, "_DETECTED", [])
    monkeypatch.setattr(git_access, "gh_signed_in", refuse)
    monkeypatch.setattr(git_access, "ssh_signed_in", refuse)


@pytest.fixture(autouse=True)
def _commands_start_after_a_quit() -> Iterator[None]:
    """Let the next test run commands: a test that ends the app's lifespan stops them for the process.

    Yields:
        Nothing.
    """
    yield
    allow_commands()


@pytest.fixture(autouse=True)
def _no_deleted_chats(monkeypatch: pytest.MonkeyPatch) -> None:
    """Forget the chats that another test deleted: tests share chat ids, but a real chat id never comes back.

    Args:
        monkeypatch: Gives each test its own marks.
    """
    monkeypatch.setattr(local_command_runner, "_deleted_chats", set())
    monkeypatch.setattr(app_terminal, "_DELETED", set())
