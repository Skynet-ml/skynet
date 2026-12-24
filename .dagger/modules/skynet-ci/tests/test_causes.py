"""Tests of the failure report. They need no Dagger engine. ``backend-gates`` runs them."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

_PATH = Path(__file__).parents[1] / "src" / "skynet_ci" / "causes.py"
# The package imports Dagger, which the backend environment does not have.
_spec = importlib.util.spec_from_file_location("causes", _PATH)
assert _spec is not None
assert _spec.loader is not None
causes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(causes)

_OK = "def test_ok(): pass\n"
_BAD = "def test_bad(): assert 1 == 2\n"
_NOISE = "import sys\nsys.__stderr__.write('noise\\n' * 40)\n"
_INTERNAL = "def pytest_runtestloop(session): raise ValueError('real cause')\n"
_LOG = "import logging\ndef test_bad():\n    logging.error('ERROR a/test_a.py::test_log - x')\n    assert 1 == 2\n"


class _CommandError(RuntimeError):
    """The fields of ``dagger.ExecError`` that the report reads."""

    def __init__(self, run: subprocess.CompletedProcess[str]) -> None:
        """Copy the result of a command.

        Args:
            run: The finished command.
        """
        super().__init__(f"exit code: {run.returncode}")
        self.command = ["pytest"]
        self.exit_code = run.returncode
        self.stdout = run.stdout
        self.stderr = run.stderr


@pytest.mark.parametrize("workers", [0, 1])
@pytest.mark.parametrize(
    ("files", "options", "expected"),
    [
        pytest.param(
            {"a/test_a.py": _BAD},
            [],
            ["FAILED a/test_a.py::test_bad - "],
            id="one-failure",
        ),
        pytest.param(
            {"a/test_a.py": _BAD, "b/test_b.py": _BAD},
            [],
            [
                "FAILED a/test_a.py::test_bad - ",
                "FAILED b/test_b.py::test_bad - ",
                "2 failed",
            ],
            id="several-failures",
        ),
        pytest.param(
            {"a/test_a.py": _LOG},
            [],
            ["FAILED a/test_a.py::test_bad - "],
            id="captured-error-log",
        ),
        pytest.param(
            {"a/test_a.py": "import no_such\n"},
            [],
            ["ERROR a/test_a.py", "No module named 'no_such'"],
            id="collection",
        ),
        pytest.param(
            {"conftest.py": "import no_such\n"},
            [],
            ["No module named 'no_such'"],
            id="root-conftest",
        ),
        pytest.param(
            {"a/b/conftest.py": "import no_such\n", "a/b/test_b.py": _OK},
            [],
            ["ERROR a/b - ", "No module named 'no_such'"],
            id="folder-conftest",
        ),
        pytest.param(
            {
                "a/b/conftest.py": "import no_such\n",
                "a/b/test_b.py": _OK,
                "c/test_c.py": _BAD,
            },
            ["--continue-on-collection-errors"],
            ["ERROR a/b - ", "FAILED c/test_c.py::test_bad - "],
            id="folder-conftest-and-failure",
        ),
        pytest.param(
            {"conftest.py": _INTERNAL},
            ["-p", "no:xdist"],
            ["ValueError: real cause"],
            id="internal-error",
        ),
        pytest.param(
            {"conftest.py": _NOISE + _INTERNAL},
            ["-p", "no:xdist"],
            ["ValueError: real cause", "stderr: noise"],
            id="internal-error-and-noise",
        ),
        pytest.param(
            {"a/test_a.py": _OK},
            ["--no-such"],
            ["unrecognized arguments: --no-such"],
            id="usage-error",
        ),
        pytest.param({"a/test_a.py": ""}, [], ["no tests ran"], id="no-tests"),
        pytest.param(
            {"conftest.py": _NOISE, "a/test_a.py": ""},
            [],
            ["no tests ran"],
            id="no-tests-and-noise",
        ),
        pytest.param(
            {"conftest.py": _NOISE, "a/test_a.py": _BAD},
            [],
            ["FAILED a/test_a.py::"],
            id="failure-and-noise",
        ),
        pytest.param(
            {"conftest.py": "import os\nos._exit(1)\n"},
            [],
            ["the command wrote no output"],
            id="crash-with-no-text",
        ),
    ],
)
def test_each_kind_of_pytest_failure_shows_its_cause(
    files: dict[str, str],
    options: list[str],
    expected: list[str],
    workers: int,
    tmp_path: Path,
) -> None:
    """Real pytest output gives the cause, with xdist as in the shards and without it as in the gates.

    Args:
        files: The files of the test folder and their text.
        options: More pytest options.
        expected: Texts that the report must show.
        workers: The number of xdist workers.
        tmp_path: The test folder.
    """
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    if "no:xdist" not in options:
        options = [*options, "-n", str(workers)]

    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", *options],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    report = causes.describe(_CommandError(run))

    assert run.returncode != 0
    assert [text for text in expected if text not in report] == [], report
    assert "test_log" not in report


def test_a_crashed_worker_names_its_test(tmp_path: Path) -> None:
    """A test that ends its xdist worker is a failed test in the report.

    Args:
        tmp_path: The test folder.
    """
    (tmp_path / "test_a.py").write_text("import os\ndef test_crash(): os._exit(1)\n")

    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-n", "1"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )

    assert run.returncode != 0
    assert "FAILED test_a.py::test_crash" in causes.describe(_CommandError(run))


@pytest.mark.parametrize(
    ("error", "text"),
    [
        (TimeoutError(), "TimeoutError: no text"),
        (RuntimeError(" "), "RuntimeError: no text"),
        (KeyError("shard"), "KeyError: 'shard'"),
        (RuntimeError("shards differ"), "shards differ"),
    ],
)
def test_an_error_always_has_a_cause(error: Exception, text: str) -> None:
    """An error with no text gives its type.

    Args:
        error: The error of a check.
        text: The report of the error.
    """
    assert causes.describe(error) == text
