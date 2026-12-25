"""Tests of the file that turns off React's profiling in ``frontend-unit``."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

_PRELOAD = Path(__file__).parents[1] / "src" / "skynet_ci" / "react-profiling-off.cjs"
_INTERNALS = "__CLIENT_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE"


def _run(folder: Path, module: str, script: str) -> object:
    """Load the file in Node, then run a script beside a stand-in for React.

    Args:
        folder: An empty folder.
        module: The source of ``react.js``.
        script: The script, which prints JSON.

    Returns:
        The printed value.
    """
    (folder / "react.js").write_text(module, encoding="utf-8")
    result = subprocess.run(
        ["node", "--require", str(_PRELOAD), "-e", script],
        cwd=folder,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def test_react_sees_no_profiler_and_a_reached_stack_limit(tmp_path: Path) -> None:
    """React resets and counts the stacks. Neither may turn them on again."""
    script = (
        "const internals = require('./react.js')." + _INTERNALS + ";"
        "internals.recentlyCreatedOwnerStacks = 0;"
        "console.log(JSON.stringify([typeof console.timeStamp, typeof console.createTask,"
        " 1e4 > internals.recentlyCreatedOwnerStacks++, internals.other]))"
    )
    react = f"exports.{_INTERNALS} = {{ recentlyCreatedOwnerStacks: 0, other: 1 }};"
    assert _run(tmp_path, react, script) == ["undefined", "undefined", False, 1]


def test_other_modules_and_a_react_without_the_counter_load_unchanged(
    tmp_path: Path,
) -> None:
    """A new React can drop the counter. Then the tests run as before, only slower."""
    script = (
        "console.log(JSON.stringify([require('./react.js'), require('node:path').sep]))"
    )
    react = f"exports.{_INTERNALS} = {{ other: 1 }};"
    assert _run(tmp_path, react, script) == [{_INTERNALS: {"other": 1}}, "/"]


def test_a_circular_import_prints_no_warning(tmp_path: Path) -> None:
    """The warning would hide the cause of a failed test, which prints its stderr."""
    (tmp_path / "other.js").write_text("require('./react.js');", encoding="utf-8")
    script = (
        "const warnings = []; process.on('warning', (warning) => warnings.push(warning.message));"
        "require('./react.js'); setImmediate(() => console.log(JSON.stringify(warnings)))"
    )
    assert _run(tmp_path, "require('./other.js');", script) == []
