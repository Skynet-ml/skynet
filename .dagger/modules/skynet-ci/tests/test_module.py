"""Tests of the skynet-ci module that need no Dagger engine. ``backend-gates`` runs them."""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import pytest

SOURCE = Path(__file__).parents[1] / "src" / "skynet_ci"
# The package imports Dagger, which the backend environment does not have.
_spec = importlib.util.spec_from_file_location(
    "pytest_output", SOURCE / "pytest_output.py"
)
assert _spec is not None
assert _spec.loader is not None
pytest_output = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pytest_output)


@pytest.mark.parametrize(
    ("line", "is_failure"),
    [
        ("FAILED core/x/test_y.py::test_a - assert 1 == 2", True),
        ("FAILED core/x/test_y.py::TestA::test_a[b c]", True),
        ("ERROR core/x/test_y.py::test_a - RuntimeError: no", True),
        ("ERROR core/x/test_y.py - ImportError: no module", True),
        ("ERROR core/x/test_y.py", True),
        ("ERROR    root:x.py:3 text", False),
        ("ERROR    core.worker:test_y.py:3 it failed", False),
        ("ERROR: the box did not start", False),
        ("ERROR root:x.py:3 text", False),
        ("FAILED to connect", False),
        ("2 failed, 3 passed in 1.00s", False),
    ],
)
def test_only_summary_lines_count_as_failures(line: str, is_failure: bool) -> None:
    """A captured log line is not a failed test, and a collection error is one.

    Args:
        line: A line of pytest's output.
        is_failure: Whether the line names a failed test or file.
    """
    lines = pytest_output.failure_lines(f"{line}\nFAILED core/z.py::test_z", "")

    assert lines == ([line] if is_failure else []) + ["FAILED core/z.py::test_z"]


def test_a_broken_conftest_shows_the_end_of_stderr() -> None:
    """A conftest error leaves stdout empty, so the cause comes from stderr."""
    stderr = "\n".join(
        [
            *(f"old {n}" for n in range(30)),
            "ImportError while loading conftest",
            "",
            "E   No module",
        ]
    )

    lines = pytest_output.failure_lines("", stderr)

    assert lines[-2:] == [
        "pytest output: ImportError while loading conftest",
        "pytest output: E   No module",
    ]
    assert len(lines) == 15


def test_an_empty_stderr_falls_back_to_stdout() -> None:
    """A crash with no summary and no stderr still shows the last output."""
    assert pytest_output.failure_lines("ERROR    root:x.py:3 text\nKilled\n", "\n") == [
        "pytest output: ERROR    root:x.py:3 text",
        "pytest output: Killed",
    ]


def test_run_all_runs_every_check() -> None:
    """A check that run_all does not start would leave ``just ci`` green without it."""
    tree = ast.parse((SOURCE / "__init__.py").read_text())
    module = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "SkynetCi"
    )
    methods = [
        node
        for node in module.body
        if isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef)
    ]
    checks = {
        method.name
        for method in methods
        if any(
            isinstance(decorator, ast.Name) and decorator.id == "check"
            for decorator in method.decorator_list
        )
    }
    run_all = next(method for method in methods if method.name == "run_all")
    started = sorted(
        node.attr
        for node in ast.walk(run_all)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
    )

    assert checks
    assert started == sorted(checks)
