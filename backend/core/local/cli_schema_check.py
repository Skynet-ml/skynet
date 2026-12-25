"""Check a JSON value against a JSON schema in a process of its own.

The schema comes from the metric's box. A short schema can ask for years of work, and Python cannot end a thread.
:func:`problem` starts this file as a program that the kernel ends.
"""

from __future__ import annotations

import json
import resource
import subprocess
import sys
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from referencing import Registry
from referencing.exceptions import Unresolvable

_CPU_SECONDS = 5
# A busy Mac gives the process little time.
_WALL_SECONDS = 30.0


def problem(value: Any, schema: dict[str, Any]) -> str | None:
    """Say what is wrong with a value.

    Args:
        value: The JSON value.
        schema: The JSON schema.

    Returns:
        The problem, or ``None`` when the value matches.
    """
    try:
        done = subprocess.run(
            [sys.executable, "-I", str(Path(__file__).resolve())],
            input=json.dumps([value, schema]).encode(),
            capture_output=True,
            timeout=_WALL_SECONDS,
            cwd="/",
            check=True,
        )
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError):
        return "The JSON schema takes too long to check."
    return json.loads(done.stdout)


def _check(value: Any, schema: dict[str, Any]) -> str | None:
    """Do the check in this process.

    Args:
        value: The JSON value.
        schema: The JSON schema.

    Returns:
        The problem, or ``None`` when the value matches.
    """
    try:
        # An explicit empty registry: without it the library downloads a remote ``$ref`` from this computer.
        Draft202012Validator(schema, registry=Registry()).validate(value)
    except ValidationError as error:
        return f"The answer does not match the JSON schema: {error.message[:500]}"
    except Unresolvable:
        return "The JSON schema has a reference that does not resolve."
    except RecursionError:
        return "The JSON is too deep."
    return None


if __name__ == "__main__":
    # The process ends by itself, also when the server that started it was killed.
    resource.setrlimit(resource.RLIMIT_CPU, (_CPU_SECONDS, _CPU_SECONDS))
    print(json.dumps(_check(*json.load(sys.stdin.buffer))))
