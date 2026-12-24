"""Tests of the failure report. They need no Dagger engine. ``backend-gates`` runs them."""

from __future__ import annotations

import importlib.util
import re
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

_NODE_OUTPUTS = Path(__file__).parent / "node"
_OK = "def test_ok(): pass\n"
_BAD = "def test_bad(): assert 1 == 2\n"
_NOISE = "import sys\nsys.__stderr__.write('noise\\n' * 40)\n"
_INTERNAL = "def pytest_runtestloop(session): raise ValueError('real cause')\n"
_SHARED = {"shared.py": "import no_such\n"} | {
    f"test_{n}.py": "import shared\n" for n in range(60)
}
_FIXTURE = "import pytest\n@pytest.fixture\ndef broken(): raise OSError('no disk')\ndef test_a(broken): pass\n"
_SUBTEST = "def test_a(subtests):\n    with subtests.test('part'): assert 1 == 2\n"
_FIVE = "import pytest\n@pytest.mark.parametrize('n', range(5))\ndef test_n(n): raise OSError(f'error {n}')\n"
_LONG = "def test_a(): raise OSError('x' * 5000)\n"
_LINES = "def test_a(): raise OSError('\\n'.join(f'line {n}' for n in range(50)))\n"
_TWO_LONG = "".join(
    f"def test_{name}(): raise OSError('\\n'.join('{name} {{}}'.format(n) for n in range(5)))\n"
    for name in ("first", "second", "third")
)
_CHILD = (
    "import subprocess, sys\n"
    "def test_a():\n"
    "    code = 'def f(n):\\n  if n: f(n-1)\\n  raise ValueError(\"child cause\")\\nf(6)'\n"
    "    run = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)\n"
    "    assert run.returncode == 0, run.stderr\n"
)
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
        self.stdout = run.stdout
        self.stderr = run.stderr


@pytest.mark.parametrize("workers", [0, 1])
@pytest.mark.parametrize(
    ("files", "options", "expected"),
    [
        pytest.param(
            {"a/test_a.py": _BAD},
            [],
            ["1x assert 1 == 2", "FAILED a/test_a.py::test_bad - ", "1 failed"],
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
            ["1x ModuleNotFoundError: No module named 'no_such'", "ERROR a/test_a.py"],
            id="collection",
        ),
        pytest.param(
            _SHARED,
            [],
            [
                "60x ModuleNotFoundError: No module named 'no_such'",
                "ERROR test_",
                "... 52 more in the full log",
                "60 errors",
            ],
            id="one-cause-in-many-files",
        ),
        pytest.param(
            {"a/test_a.py": _FIVE},
            [],
            [
                "1x OSError: error ",
                "... 2 more in the full log",
                "FAILED a/test_a.py::test_n",
            ],
            id="many-causes",
        ),
        pytest.param(
            {"a/test_a.py": _FIXTURE},
            [],
            ["1x OSError: no disk", "ERROR a/test_a.py::test_a - "],
            id="fixture-error",
        ),
        pytest.param(
            {"a/test_a.py": _SUBTEST},
            [],
            ["1x assert 1 == 2", "\nSUBFAILED[part] a/test_a.py::test_a - "],
            id="subtest",
        ),
        pytest.param({"a/test_a.py": _LONG}, [], ["1x OSError: xxx"], id="long-line"),
        pytest.param(
            {"a/test_a.py": _LINES}, [], ["1x OSError: line 0"], id="long-message"
        ),
        pytest.param(
            {"a/test_a.py": _TWO_LONG},
            [],
            [
                "1x OSError: first 0\nfirst 1\nfirst 2\nfirst 3\nfirst 4\n",
                "1x OSError: second 0\n",
                "1x OSError: third 0\n",
            ],
            id="long-messages",
        ),
        pytest.param(
            {"a/test_a.py": _CHILD},
            [],
            ["1x ValueError: child cause", "FAILED a/test_a.py::test_a - "],
            id="child-traceback",
        ),
        pytest.param(
            {"conftest.py": "import no_such\n"},
            [],
            ["1x ModuleNotFoundError: No module named 'no_such'"],
            id="root-conftest",
        ),
        pytest.param(
            {"a/b/conftest.py": "import no_such\n", "a/b/test_b.py": _OK},
            [],
            ["1x ModuleNotFoundError: No module named 'no_such'", "ERROR a/b - "],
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
            ["ValueError: real cause", "\nstderr: noise" * 15],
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
        expected: Texts that the report must show, in this order.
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
    assert re.search(".*".join(map(re.escape, expected)), report, re.DOTALL), report
    assert "test_log" not in report
    assert "\npytest\n" in report
    assert not re.search(r"^std\w+: *$", report, re.MULTILINE), report
    # The limits keep the cause of another command on the screen.
    assert len(report.splitlines()) <= 40, report
    assert max(map(len, report.splitlines())) <= 300, report


def test_node_failures_show_their_causes() -> None:
    """Real Node test output gives each cause and each failed test.

    ``node_failures.tap`` is the output of Node 22 for a failed test, a failed
    test in a group, a file that does not load, a late error and 21 passed tests.
    """
    output = (Path(__file__).parent / "node_failures.tap").read_text()

    lines = causes.failure_lines(output, "")

    assert lines[:-3] == [
        "1x # Error [ERR_MODULE_NOT_FOUND]: Cannot find module '/src/no-such.ts' imported from /src/b.test.ts",
        '1x # Error: Test "late" at c.test.ts:1:35 generated asynchronous activity after the test ended. This activity created the error "Error: after the end" and would have caused the test to fail, but instead triggered an uncaughtException event.',
        "1x error: 'the real cause'",
        "... 1 more in the full log",
        "not ok 2 - throws",
        "not ok 1 - compares",
        "not ok 3 - group",
        "not ok 2 - b.test.ts",
        "not ok 3 - c.test.ts",
    ]


_NODE = {
    "exit-code": "1x config key FOO is missing: the real cause\nthe test file ended with exit code 1\n",
    "signal": "1x no newline cause\nthe test file ended with signal 'SIGKILL'\n",
    "string-thrown": "^\nstring cause\nthe test file ended with exit code 1\n",
    "object-thrown": "{ code: 7, why: 'object cause' }\nthe test file ended with exit code 1\n",
    "type-error": "1x # TypeError: Cannot read properties of null (reading 'x')\nnot ok",
    "words-after-error": "1x THE LAST WORDS\nthe test file ended with exit code 1\n",
    "crash-after-noise": '1x # Error: A resource generated asynchronous activity after the test ended. This activity created the error "TypeError: THE CRASH"',
    "child-failure-and-noise": "1x error: 'CHILD NOISE CAUSE'\n",
    "child-diff": "1x Expected values to be loosely deep-equal:\n{\na: 1,\n...\n",
    "child-import-error": "1x Error [ERR_MODULE_NOT_FOUND]: Cannot find module '/src/no-such.mjs' imported from /src/cimport.mts\nnot ok",
    "child-exit-code": "1x CHILD EXIT CAUSE\n4 !== 0\n",
    "child-file-exit": "1x CHILD EXIT CAUSE\nthe test file ended with exit code 4\n",
    "child-timeout": "ok 2 - two\nnull !== 0\n",
    "child-timeout-after-error": "1x null !== 0\n",
    "child-words-after-error": "1x CHILD EXIT CAUSE\n4 !== 0\n",
}


@pytest.mark.parametrize(
    "path", sorted(_NODE_OUTPUTS.glob("*.tap")), ids=lambda path: path.stem
)
def test_each_kind_of_node_failure_shows_its_cause(path: Path) -> None:
    """Real Node 22 output gives the cause first.

    In the ``child-*`` files, a test puts the output of a child process in its
    assertion message, as the client tests of the frontend do.

    Args:
        path: The output of one failed ``node --test`` run.
    """
    report = "\n".join(causes.failure_lines(path.read_text(), ""))

    first = report.partition("\n1x ")[0] + "\n"
    assert _NODE[path.stem] in first, report
    assert "\nnot ok 1 - " in report
    assert len(report.splitlines()) <= 40, report


def test_a_node_crash_is_one_message_per_text() -> None:
    """Two files that stop with the same error count as one cause."""
    output = (_NODE_OUTPUTS / "type-error.tap").read_text()

    lines = causes.failure_lines(output * 2, "")

    assert lines[0].startswith("2x # TypeError: ")
    assert lines[1].startswith("not ok ")


def test_the_last_error_of_a_child_shows_once() -> None:
    """The lines of the child's last error are not its last words too."""
    child = ["log 1", "log 2", "log 3", "log 4", "TypeError: wrong", "+ a", "- b", ""]
    block = "".join(f"  {line}\n" for line in [*child, "1 !== 0"])

    lines = causes.failure_lines(f"error: |-\n{block}", "")

    assert lines[:4] == ["1x TypeError: wrong", "+ a", "- b", "1 !== 0"]


def test_indented_last_words_of_a_node_file_show() -> None:
    """Indented lines are a stack only after an error."""
    output = (_NODE_OUTPUTS / "exit-code.tap").read_text()

    lines = causes.failure_lines(output.replace("# config key", "#   config key"), "")

    assert lines[0] == "1x config key FOO is missing: the real cause"


@pytest.mark.parametrize(
    ("count", "shown"),
    [(7, [0, 1, 2, 3, 4, 5, 6]), (8, [0, 1, 2, "...", 5, 6, 7])],
)
def test_only_a_long_message_loses_its_middle(
    count: int, shown: list[int | str]
) -> None:
    """A message shows seven lines, or its start and its end.

    Args:
        count: The number of lines of the message.
        shown: The numbers of the lines that show.
    """
    output = "".join(f"E   {number}\n" for number in range(count))

    lines = causes.failure_lines(output, "")

    assert "\n".join(lines).startswith("1x " + "\n".join(map(str, shown)) + "\n")
    assert lines[7] == f"stdout: E   {max(0, count - 15)}"


def test_equal_lines_of_different_messages_stay_apart() -> None:
    """``just ci`` removes only true copies of a line, so each line is unique."""
    lines = causes.cause_lines("frontend-unit", "1x {\n+ a: 1\n1x {\n+ a: 1")

    assert lines[1] == "CAUSE frontend-unit 2: + a: 1"
    assert len(set(lines)) == 4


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
