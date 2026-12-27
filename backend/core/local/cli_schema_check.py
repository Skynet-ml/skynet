"""Check a JSON schema, and a JSON value against it, in a process of its own.

The schema comes from the metric's box. A short schema can ask for years of work, and Python cannot end a thread.
:func:`schema_problem` and :func:`problem` start this file as a program that the kernel ends.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from referencing import Registry
from referencing.exceptions import Unresolvable

try:
    import resource
except ImportError:
    # Windows does not have this module.
    resource: Any = None

_CPU_SECONDS = 5
# A busy Mac gives the process little time.
_WALL_SECONDS = 30.0


def schema_problem(schema: dict[str, Any]) -> str | None:
    """Say what is wrong with a schema.

    Args:
        schema: The JSON schema.

    Returns:
        The problem, or ``None`` when the schema is valid.
    """
    return _run(schema)


def problem(value: Any, schema: dict[str, Any]) -> str | None:
    """Say what is wrong with a value.

    Args:
        value: The JSON value.
        schema: The JSON schema, which :func:`schema_problem` accepted.

    Returns:
        The problem, or ``None`` when the value matches.
    """
    return _run(schema, value)


def _run(*check: Any) -> str | None:
    """Do one check in a new process with a time limit.

    Args:
        *check: The schema, then the value when there is one to check.

    Returns:
        The problem, or ``None`` when there is none.
    """
    try:
        done = subprocess.run(
            [sys.executable, "-I", str(Path(__file__).resolve())],
            input=json.dumps(check).encode(),
            capture_output=True,
            timeout=_WALL_SECONDS,
            cwd="/",
            check=True,
        )
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError):
        return "The JSON schema takes too long to check."
    return json.loads(done.stdout)


def _check_schema(schema: dict[str, Any]) -> str | None:
    """Do the check of a schema in this process.

    Args:
        schema: The JSON schema.

    Returns:
        The problem, or ``None`` when the schema is valid.
    """
    try:
        Draft202012Validator.check_schema(schema)
    except (SchemaError, RecursionError):
        return "The JSON schema is not valid."
    return None


def _check(schema: dict[str, Any], value: Any) -> str | None:
    """Do the check of a value in this process.

    Args:
        schema: The JSON schema.
        value: The JSON value.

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
    # Windows has no such limit. There, only the wall time of the server ends the process.
    if resource is not None:
        resource.setrlimit(resource.RLIMIT_CPU, (_CPU_SECONDS, _CPU_SECONDS))
    check = json.load(sys.stdin.buffer)
    print(json.dumps(_check(*check) if len(check) == 2 else _check_schema(*check)))
