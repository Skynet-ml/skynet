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
_OWN_MESSAGE = (
    "def test_a():\n"
    "    log = ['ConnectionError: retry 1 of 3, trying again', *(f'step {n}' for n in range(12))]\n"
    "    raise RuntimeError('scorer sandbox failed (exit 9):\\n' + '\\n'.join(log))\n"
)
_GROUP = (
    "def test_a():\n"
    "    raise ExceptionGroup('two parts failed', [ValueError('one'), KeyError('two')])\n"
)
_CAUGHT_GROUP = (
    "def test_a():\n"
    "    try:\n"
    "        raise ExceptionGroup('two parts failed', [TypeError('REAL CAUSE'), KeyError('two')])\n"
    "    except ExceptionGroup as error:\n"
    "        raise ValueError('the tool request failed') from error\n"
)
_NO_TRACE = "import pytest\ndef test_a(): pytest.fail('plain cause', pytrace=False)\n"
_TABLE = (
    "import pytest\n"
    "def test_table():\n"
    "    lines = ['FIRST LINE', '  |', '5 |     return no_such', '  |            ^^^^^^^']\n"
    "    pytest.fail('\\n'.join(lines), pytrace=False)\n"
)
_TABLE_AFTER_BLANK = (
    "import pytest\n"
    "def test_a(): pytest.fail('the scores:\\n\\n  | alpha | 1 |\\ntoo low', pytrace=False)\n"
)
_GROUP_THEN_LONG_ERROR = (
    "def test_a():\n"
    "    members = []\n"
    "    for n in range(4):\n"
    "        try:\n            raise ValueError(f'member {n}')\n"
    "        except ValueError as error:\n            members.append(error)\n"
    "    try:\n"
    "        try:\n"
    "            raise ExceptionGroup('parts', members)\n"
    "        except ExceptionGroup as error:\n"
    "            raise OSError('MIDDLE CAUSE') from error\n"
    "    except OSError as error:\n"
    "        steps = [f'step {n}' for n in range(16)]\n"
    "        log = '\\n'.join([*steps[:8], 'ValueError: child', *steps[8:]])\n"
    "        raise RuntimeError(f'run failed:\\n{log}') from error\n"
)
_NESTED_GROUP = (
    "def test_a():\n"
    "    inner = ExceptionGroup('inner', [TypeError('DEEP CAUSE'), KeyError('two')])\n"
    "    try:\n"
    "        raise ExceptionGroup('outer', [inner, OSError('LAST MEMBER')])\n"
    "    except ExceptionGroup as error:\n"
    "        raise RuntimeError('LAST ERROR') from error\n"
)
# The message of a failure holds the output of a child process with a group.
_GROUP_IN_TEXT = (
    "import pytest, subprocess, sys\n"
    "def test_a():\n"
    "    code = \"raise ExceptionGroup('parts', [ValueError(f'member {n}') for n in range(30)])\"\n"
    "    run = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)\n"
    "    pytest.fail(f'FIRST LINE\\n{run.stderr}LAST LINE', pytrace=False)\n"
)
_MARKS_IN_TEXT = (
    "import pytest\n"
    "def test_a():\n"
    "    lines = ['FIRST LINE', *(f'E       child {n}' for n in range(30)), '', 'LAST LINE']\n"
    "    pytest.fail('\\n'.join(lines), pytrace=False)\n"
)
_PLACE_IN_TEXT = (
    "import pytest\n"
    "def test_a(): pytest.fail('FIRST LINE\\na.py:5: LAST LINE', pytrace=False)\n"
)
_UNION = (
    "def test_a():\n"
    "    assert (\n        {1}\n        | {2}\n        | {3}\n        | {4}\n    ) == 5, 'OWN CAUSE'\n"
)
_DEEP = (
    "import warnings\n"
    "def fail():\n    raise OSError('deep')\n"
    "def test_a():\n    warnings.warn('old')\n    print('last words')\n    fail()\n"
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


def _run_pytest(folder: Path, *options: str) -> subprocess.CompletedProcess[str]:
    """Run real pytest in a folder.

    It has its own temporary folder. In the shared one, pytest can find old folders
    that it cannot delete, and then it writes warnings that change the report.

    Args:
        folder: The folder with the tests.
        options: More pytest options.

    Returns:
        The finished command.
    """
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            f"--basetemp={folder / 'tmp'}",
            *options,
        ],
        cwd=folder,
        capture_output=True,
        text=True,
        check=False,
    )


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
            [
                "1x assert 1 == 2\n",
                "ERROR a/test_a.py::test_log - x\nFAILED a/test_a.py::test_bad - ",
            ],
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
            ["\nValueError: child cause\n", "FAILED a/test_a.py::test_a - "],
            id="child-traceback",
        ),
        pytest.param(
            {"a/test_a.py": _DEEP},
            [],
            ["\npytest\n1x OSError: deep\nlast words\nFAILED a/test_a.py::test_a - "],
            id="stack-output-and-warning",
        ),
        pytest.param(
            {"a/test_a.py": _DEEP},
            ["--durations=1", "--disable-warnings"],
            ["\npytest\n1x OSError: deep\nlast words\nFAILED a/test_a.py::test_a - "],
            id="stack-output-and-durations",
        ),
        pytest.param(
            {"a/test_a.py": _OWN_MESSAGE},
            [],
            [
                "1x RuntimeError: scorer sandbox failed (exit 9):\n",
                "\nstep 11\n",
                "FAILED a/test_a.py::test_a - ",
            ],
            id="own-message-and-child-log",
        ),
        pytest.param(
            {"a/test_a.py": _GROUP},
            [],
            [
                "| ExceptionGroup: two parts failed (2 sub-exceptions)\n",
                "| ValueError: one\n",
                "| KeyError: 'two'\n",
                "FAILED a/test_a.py::test_a - ",
            ],
            id="exception-group",
        ),
        pytest.param(
            {"a/test_a.py": _CAUGHT_GROUP},
            [],
            [
                "| TypeError: REAL CAUSE\n",
                "| KeyError: 'two'\n",
                "ValueError: the tool request failed\n",
                "FAILED a/test_a.py::test_a - ",
            ],
            id="caught-exception-group",
        ),
        pytest.param(
            {"a/test_a.py": _NO_TRACE},
            [],
            ["1x plain cause\nFAILED a/test_a.py::test_a - "],
            id="no-marked-line",
        ),
        pytest.param(
            {"a/test_a.py": _TABLE},
            [],
            ["FIRST LINE\n|\n5 |     return no_such\n|            ^^^^^^^\n"],
            id="table-in-text",
        ),
        pytest.param(
            {"a/test_a.py": _TABLE_AFTER_BLANK},
            [],
            ["1x the scores:\n", "| alpha | 1 |\ntoo low\n"],
            id="table-after-blank-line",
        ),
        pytest.param(
            {"a/test_a.py": _GROUP_THEN_LONG_ERROR},
            [],
            [
                "| ValueError: member 0\n",
                "| ValueError: member 3\nOSError: MIDDLE CAUSE\nRuntimeError: run failed:\n",
                "\nValueError: child\n",
                "\nstep 15\n",
            ],
            id="group-then-long-error",
        ),
        pytest.param(
            {"a/test_a.py": _NESTED_GROUP},
            [],
            [
                "| ExceptionGroup: outer (2 sub-exceptions)\n",
                "| TypeError: DEEP CAUSE\n| KeyError: 'two'\n",
                "| OSError: LAST MEMBER\nRuntimeError: LAST ERROR\n",
            ],
            id="nested-group",
        ),
        pytest.param(
            {"a/test_a.py": _GROUP_IN_TEXT},
            [],
            [
                "| ValueError: member 0\n",
                "| and 15 more exceptions\n",
                "FIRST LINE\nLAST LINE\n",
            ],
            id="group-in-text",
        ),
        pytest.param(
            {"a/test_a.py": _GROUP_IN_TEXT.replace("LINE\\n{run", "LINE: {run")},
            [],
            ["1x FIRST LINE:   + Exception Group Traceback", "\nLAST LINE\n"],
            id="group-header-inside-a-line",
        ),
        pytest.param(
            {"a/test_a.py": _MARKS_IN_TEXT},
            [],
            ["child 0\n", "child 29\n", "FIRST LINE\n", "\nLAST LINE\n"],
            id="marks-in-text",
        ),
        pytest.param(
            {"a/test_a.py": _PLACE_IN_TEXT},
            [],
            ["1x FIRST LINE\na.py:5: LAST LINE\nFAILED "],
            id="place-in-text",
        ),
        pytest.param(
            {"a/test_a.py": _FIXTURE + _BAD},
            [],
            ["1x OSError: no disk\n1x assert 1 == 2\nFAILED "],
            id="setup-error-and-failure",
        ),
        pytest.param(
            {"a/test_a.py": _GROUP_THEN_LONG_ERROR + _TABLE},
            [],
            ["\nOSError: MIDDLE CAUSE\n", "FIRST LINE\n|\n5 |     return no_such\n"],
            id="group-and-table",
        ),
        pytest.param(
            {"a/test_a.py": _UNION},
            [],
            ["1x AssertionError: OWN CAUSE\n"],
            id="union-in-source",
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

    run = _run_pytest(tmp_path, *options)
    report = causes.describe(_CommandError(run))

    assert run.returncode != 0
    assert re.search(".*".join(map(re.escape, expected)), report, re.DOTALL), report
    # A captured log line is output, not the name of a failed test.
    assert report.count("test_log") <= 1, report
    assert "\npytest\n" in report
    assert not re.search(r"^std\w+: *$", report, re.MULTILINE), report
    # The limits keep the cause of another command on the screen.
    assert len(report.splitlines()) <= 40, report
    assert max(map(len, report.splitlines())) <= 600, report


_SHAPES = {
    "assert": ("def test_it():\n    assert 1 == 2, 'CAUSE A'\n", ["CAUSE A"]),
    "chain": (
        """
def test_it():
    try:
        try:
            raise ValueError('CAUSE A')
        except ValueError as error:
            raise KeyError('CAUSE B') from error
    except KeyError as error:
        raise RuntimeError('CAUSE C') from error
""",
        ["CAUSE A", "CAUSE B", "CAUSE C"],
    ),
    "cause-that-was-never-raised": (
        """
def test_it():
    raise RuntimeError('CAUSE C') from KeyError('CAUSE B')
""",
        ["CAUSE C", "CAUSE B"],
    ),
    "raised-group": (
        """
import asyncio, helper
async def main():
    async with asyncio.TaskGroup() as group:
        group.create_task(helper.fail())
        group.create_task(helper.check(1))
def test_it():
    asyncio.run(main())  # test_it
""",
        ["2 sub-exceptions", "CAUSE A", "assert number == 2"],
    ),
    "group-that-was-never-raised": (
        """
def test_it():
    group = ExceptionGroup('CAUSE G', [ValueError('CAUSE A'), KeyError('CAUSE B')])
    raise RuntimeError('CAUSE C') from group
""",
        ["CAUSE G", "CAUSE A", "CAUSE B", "CAUSE C"],
    ),
    "never-raised-group-in-a-chain": (
        """
def test_it():
    group = ExceptionGroup('CAUSE G\\nLINE 2', [ValueError('CAUSE A')])
    group.__cause__ = KeyError('CAUSE B')
    raise RuntimeError('CAUSE C') from group
""",
        ["CAUSE G", "LINE 2", "CAUSE A", "CAUSE C", "CAUSE B"],
    ),
    "group-in-group": (
        """
def test_it():
    inner = ExceptionGroup('CAUSE H', [ValueError('CAUSE A')])
    raise ExceptionGroup('CAUSE G', [inner, KeyError('CAUSE B')])
""",
        ["CAUSE G", "CAUSE H", "CAUSE A", "CAUSE B"],
    ),
    "group-after-an-error": (
        """
def test_it():
    try:
        raise ValueError('CAUSE A')
    except ValueError as error:
        raise ExceptionGroup('CAUSE G', [KeyError('CAUSE B')]) from error
""",
        ["CAUSE G", "CAUSE B", "CAUSE A"],
    ),
    "group-while-an-error-is-handled": (
        """
def test_it():
    try:
        raise ValueError('CAUSE A')
    except ValueError:
        raise ExceptionGroup('CAUSE G', [KeyError('CAUSE B')])
""",
        ["CAUSE G", "CAUSE B", "CAUSE A"],
    ),
    "missing-fixture": (
        "def test_it(session_db): pass\n",
        ["fixture 'session_db' not found"],
    ),
    "recursive-fixture": (
        """
import pytest
@pytest.fixture
def one(two): pass
@pytest.fixture
def two(one): pass
def test_it(one): pass
""",
        ["recursive dependency involving fixture 'one'"],
    ),
    "recursion": (
        "def again(): again()\ndef test_it(): again()\n",
        ["RecursionError: maximum recursion depth exceeded"],
    ),
    "setup": (
        """
import pytest
@pytest.fixture
def broken(): raise OSError('CAUSE A')
def test_it(broken): pass
""",
        ["CAUSE A"],
    ),
    "teardown-after-a-failure": (
        """
import pytest
@pytest.fixture
def broken():
    yield
    raise OSError('CAUSE A')
def test_it(broken): assert 0, 'CAUSE B'
""",
        ["CAUSE A", "CAUSE B"],
    ),
    "import": ("import no_such\n", ["No module named 'no_such'"]),
    "collection": ("raise OSError('CAUSE A')\n", ["CAUSE A"]),
    "syntax": ("import bad_syntax\n", ["bad_syntax.py", "SyntaxError: invalid syntax"]),
    "fail": ("import pytest\ndef test_it(): pytest.fail('CAUSE A')\n", ["CAUSE A"]),
    "fail-with-no-traceback": (
        "import pytest\ndef test_it(): pytest.fail('CAUSE A', pytrace=False)\n",
        ["CAUSE A"],
    ),
    "captured-output": (
        """
import sys
def test_it():
    print('CAUSE B')
    print('CAUSE C', file=sys.stderr)
    assert 0, 'CAUSE A'
""",
        ["CAUSE A", "CAUSE B", "CAUSE C"],
    ),
}


@pytest.mark.parametrize("workers", [0, 2])
@pytest.mark.parametrize(("source", "expected"), _SHAPES.values(), ids=_SHAPES)
def test_equal_failures_count_as_one_and_hide_no_other(
    source: str, expected: list[str], workers: int, tmp_path: Path
) -> None:
    """Each shape of a real pytest failure shows its cause one time, with the count.

    The equal failures are in two files, on other lines and in tests with other names.

    Args:
        source: The text of a test file that fails.
        expected: The texts of the cause, in this order.
        workers: The number of xdist workers.
        tmp_path: The test folder.
    """
    files = {
        "pytest.ini": "[pytest]\n",
        "bad_syntax.py": "def broken(:\n",
        "helper.py": "async def fail(): raise ValueError('CAUSE A')\n"
        "async def check(number):\n    assert number == 2\n",
        "test_a.py": source,
        "test_b.py": "\n\n" + source.replace("test_it", "test_other"),
        "test_c.py": "def test_c(): raise OSError('SECOND CAUSE')\n",
    }
    for name, text in files.items():
        (tmp_path / name).write_text(text)

    run = _run_pytest(tmp_path, "-n", str(workers), "--continue-on-collection-errors")
    lines = causes.failure_lines(run.stdout, run.stderr)

    names = [
        n for n, line in enumerate(lines) if re.match("(FAILED|ERROR) test_", line)
    ]
    messages = re.split(r"^(\d+)x ", "\n".join(lines[: names[0]]), flags=re.MULTILINE)
    counts = [int(count) for count in messages[1::2]]
    texts = messages[2::2]
    # Each xdist worker collects each file, so an error there can count more often.
    assert [text for count, text in zip(counts, texts, strict=True) if count == 1] == [
        "OSError: SECOND CAUSE"
    ], lines
    equal = "".join(
        text for count, text in zip(counts, texts, strict=True) if count > 1
    )
    assert re.search(".*".join(map(re.escape, expected)), equal, re.DOTALL), lines


def test_node_failures_show_their_causes() -> None:
    """Real Node test output gives each cause and each failed test.

    ``node_failures.tap`` is the output of Node 22 for a failed test, a failed
    test in a group, a file that does not load, a late error and 21 passed tests.
    """
    output = (Path(__file__).parent / "node_failures.tap").read_text()

    lines = causes.failure_lines(output, "")

    assert lines[:-3] == [
        "1x error: 'the real cause'",
        "1x Expected values to be strictly deep-equal:",
        "+ actual - expected",
        "{",
        "+   a: 1",
        "-   a: 2",
        "}",
        "1x node:internal/modules/esm/resolve:275",
        "throw new ERR_MODULE_NOT_FOUND(",
        "^",
        "Error [ERR_MODULE_NOT_FOUND]: Cannot find module '/src/no-such.ts' imported from /src/b.test.ts",
        "at finalizeResolution (node:internal/modules/esm/resolve:275:11)",
        "at moduleResolve (node:internal/modules/esm/resolve:865:10)",
        "at defaultResolve (node:internal/modules/esm/resolve:989:11)",
        "at \\#cachedDefaultResolve (node:internal/modules/esm/loader:747:20)",
        "... 2 more lines in the full log",
        "at ModuleJob._link (node:internal/modules/esm/module_job:182:49) {",
        "code: 'ERR_MODULE_NOT_FOUND',",
        "url: 'file:///src/no-such.ts'",
        "}",
        "Node.js v22.23.4",
        "the test file ended with exit code 1: error: 'test failed'",
        "... 1 more in the full log",
        "not ok 2 - throws",
        "not ok 1 - compares",
        "not ok 3 - group",
        "not ok 2 - b.test.ts",
        "not ok 3 - c.test.ts",
    ]


_EXIT_1 = "\nthe test file ended with exit code 1: "
_NODE = {
    "exit-code": ["1x config key FOO is missing: the real cause", _EXIT_1],
    "signal": ["1x no newline cause\nthe test file ended with signal 'SIGKILL': "],
    "string-thrown": ["\nstring cause\n", _EXIT_1],
    "object-thrown": ["\n{ code: 7, why: 'object cause' }\n", _EXIT_1],
    "type-error": ["\nTypeError: Cannot read properties of null", _EXIT_1],
    "words-after-error": ["1x Error: handled\n", "\nTHE LAST WORDS", _EXIT_1],
    "crash-after-noise": ['created the error "TypeError: THE CRASH"', _EXIT_1],
    "error-then-signal": [
        "1x Error: harmless\nthe test file ended with signal 'SIGKILL': "
    ],
    "error-then-exit-code": [
        "1x Error: harmless\nthe test file ended with exit code 7: "
    ],
    "words-then-signal": [
        "1x Error: harmless\ndone step 1\nthe test file ended with signal 'SIGTERM': "
    ],
    "out-of-memory": [
        "\nFATAL ERROR: Reached heap limit Allocation failed - JavaScript heap out of memory\n",
        "\nthe test file ended with signal 'SIGABRT': ",
    ],
    "own-message": [
        "1x THE REAL CAUSE: no banner\nstarting\nwaiting\n",
        "\nError: retry 1 of 3\n",
        "\nstep 11\n",
    ],
    "child-failure-and-noise": ["\nerror: 'CHILD NOISE CAUSE'\n", "\n1 !== 0\n"],
    "child-diff": [
        "\nerror: |-\nExpected values to be loosely deep-equal:\n{\na: 1,\n",
        "\n1 !== 0\n",
    ],
    "child-import-error": [
        "\nError [ERR_MODULE_NOT_FOUND]: Cannot find module '/src/no-such.mjs'",
        "\n1 !== 0\n",
    ],
    "late-error": [
        """created the error "TypeError: Cannot set properties of undefined (setting 'scrollTop')" and would have caused the test to fail, but instead triggered an uncaughtException event."""
        + _EXIT_1,
    ],
    "output-then-assert": ["1x error: '1 == 2'\n"],
    "child-exit-code": ["1x CHILD EXIT CAUSE\n4 !== 0\n"],
    "child-file-exit": ["\n# CHILD EXIT CAUSE\n", "\nexitCode: 4\n", "\n1 !== 0\n"],
    "child-timeout": ["\nok 1 - one\n", "\nnull !== 0\n"],
    "child-timeout-after-error": ["\nError: handled\n", "\nnull !== 0\n"],
    "child-words-after-error": ["Error: handled\n", "\nCHILD EXIT CAUSE\n4 !== 0\n"],
}


@pytest.mark.parametrize(
    "path", sorted(_NODE_OUTPUTS.glob("*.tap")), ids=lambda path: path.stem
)
def test_each_kind_of_node_failure_shows_its_cause(path: Path) -> None:
    """Real Node 22 output gives the cause, and the exit code or the signal of a file.

    In the ``child-*`` files, a test puts the output of a child process in its
    assertion message, as the client tests of the frontend do.

    Args:
        path: The output of one failed ``node --test`` run.
    """
    report = "\n".join(causes.failure_lines(path.read_text(), ""))

    first = report.partition("\n1x ")[0] + "\n"
    pattern = ".*".join(map(re.escape, _NODE[path.stem]))
    assert re.search(pattern, first, re.DOTALL), report
    assert "\nnot ok 1 - " in report
    assert len(report.splitlines()) <= 40, report


def test_a_node_crash_is_one_message_per_text() -> None:
    """Two files that stop with the same error count as one cause."""
    output = (_NODE_OUTPUTS / "type-error.tap").read_text()

    lines = causes.failure_lines(output * 2, "")

    assert lines[0].startswith("2x ")
    assert sum("TypeError: " in line for line in lines) == 1


def test_a_failed_file_shows_only_the_output_after_the_failure_before() -> None:
    """The output of one failed file is not in the message of the next one."""
    first, second = (
        (_NODE_OUTPUTS / f"{name}.tap").read_text() for name in ("exit-code", "signal")
    )

    report = "\n".join(causes.failure_lines(first + second, ""))

    assert "\n1x no newline cause\nthe test file ended with signal " in report


def test_a_command_with_no_test_shows_its_start_and_its_end() -> None:
    """A Node process with no memory left writes its cause before its long stack."""
    output = (Path(__file__).parent / "node_out_of_memory.txt").read_text()

    lines = causes.failure_lines("", output)

    assert any(
        line.startswith("stderr: FATAL ERROR: Reached heap limit") for line in lines
    )
    assert " start [" in lines[-1]
    assert len(lines) <= 40


@pytest.mark.parametrize(
    ("count", "shown"),
    [
        (8, [0, 1, 2, 3, 4, 5, 6, 7]),
        (9, [0, 1, 2, "... 1 more lines in the full log", 4, 5, 6, 7, 8]),
    ],
)
def test_only_a_long_message_loses_its_middle(
    count: int, shown: list[int | str]
) -> None:
    """A message shows eight lines, or its start and its end.

    Args:
        count: The number of lines of the message.
        shown: The lines that show.
    """
    output = "".join(f"E   {number}\n" for number in range(count))

    lines = causes.failure_lines(output, "")

    assert "\n".join(lines).startswith("1x " + "\n".join(map(str, shown)) + "\nstdout")


def test_many_error_lines_do_not_hide_the_start_or_the_end() -> None:
    """Between the start and the end, the first two and the last error show, each one time."""
    middle = "".join(
        f"ValueError: {number}\nTypeError: near\nw\nx\ny\nz\n"
        for number in [0, 0, 0, 1, 2, 3]
    )
    text = f"Error: start\na\nb\n{middle}1\n2\n3\n4\nError: end\n"

    lines = causes.failure_lines(re.sub("^(?=.)", "E   ", text, flags=re.MULTILINE), "")
    message = lines[: next(n for n, x in enumerate(lines) if x.startswith("stdout"))]

    assert message[:4] == ["1x Error: start", "a", "b", "ValueError: 0"]
    assert message[-5:] == ["1", "2", "3", "4", "Error: end"]
    assert [x for x in message if re.match(r"ValueError: \d", x)] == [
        "ValueError: 0",
        "ValueError: 1",
        "ValueError: 3",
    ]
    assert len(message) <= 27


def test_the_report_has_a_limit() -> None:
    """Many failures with much output do not push other checks off the screen."""
    log = "".join(f"{{0}} Error: {number}\n" + "x\n" * 9 for number in range(50))
    tests = "".join(
        f"____ test_{number} ____\n"
        + re.sub("^", "E   ", log.format(number), flags=re.MULTILINE)
        + "\n--- Captured stdout call ---\n"
        + log.format(number)
        for number in range(5)
    )
    names = "= short test summary info =\n" + "FAILED test_a.py\n" * 30

    lines = causes.failure_lines(tests + names, log)

    assert "... 2 more in the full log" in lines
    assert "... 22 more in the full log" in lines
    assert len(lines) <= 180


def test_a_long_line_keeps_its_end() -> None:
    """The end of a long line can hold the cause."""
    lines = causes.failure_lines("", "start " + "x" * 5000 + " the cause")

    assert lines[0].startswith("stderr: start xxx")
    assert lines[0].endswith("xxx the cause")
    assert len(lines[0]) == 600


def test_ruff_output_is_not_a_pytest_error() -> None:
    """Ruff starts lines with ``|``, as pytest does for an ``ExceptionGroup``."""
    output = (
        "F821 Undefined name `no_such`\n --> a.py:5:12\n  |\n4 | def f():\n"
        "5 |     return no_such\n  |            ^^^^^^^\n\nFound 1 error.\n"
    )

    lines = causes.failure_lines(output, "")

    assert lines[0] == "stdout: F821 Undefined name `no_such`"


def test_equal_lines_of_different_messages_stay_apart() -> None:
    """``just ci`` removes only true copies of a line, so each line is unique."""
    lines = causes.cause_lines("frontend-unit", "1x {\n+ a: 1\n1x {\n+ a: 1")

    assert lines[1] == "CAUSE frontend-unit 2: + a: 1"
    assert len(set(lines)) == 4


def test_a_crashed_worker_names_its_test(tmp_path: Path) -> None:
    """A test that ends its xdist worker is a failed test, and hides no other failure.

    Args:
        tmp_path: The test folder.
    """
    (tmp_path / "test_a.py").write_text("import os\ndef test_crash(): os._exit(1)\n")
    (tmp_path / "test_b.py").write_text(_BAD)

    run = _run_pytest(tmp_path, "-n", "1")
    report = causes.describe(_CommandError(run))

    assert run.returncode != 0
    assert "crashed while running 'test_a.py::test_crash'" in report
    assert "FAILED test_a.py::test_crash" in report
    assert "1x assert 1 == 2" in report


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
