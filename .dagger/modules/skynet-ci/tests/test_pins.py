"""Tests that the check image has the tool versions of the product. ``backend-gates`` runs them in ``backend/``."""

from __future__ import annotations

import ast
from pathlib import Path

_MODULE = Path(__file__).parents[1] / "src" / "skynet_ci" / "__init__.py"


def _constant(name: str) -> object:
    """Read a constant of the module, which imports Dagger and so cannot load here.

    Args:
        name: The name of the constant.

    Returns:
        Its literal value.
    """
    for node in ast.parse(_MODULE.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == name:
            return ast.literal_eval(node.value)
    raise AssertionError(f"{name} is not in {_MODULE}")


def test_the_check_image_has_the_github_mcp_server_of_the_backend_image() -> None:
    """A new version in backend/Dockerfile must also reach the check image."""
    dockerfile = Path("Dockerfile").read_text(encoding="utf-8")
    assert f"ARG GITHUB_MCP_VERSION={_constant('GITHUB_MCP_VERSION')}\n" in dockerfile
    checksums = _constant("GITHUB_MCP_SHA256")
    assert isinstance(checksums, dict)
    for arch, checksum in checksums.items():
        assert f"GH_MCP_ARCH={arch}; GH_MCP_SHA256={checksum} " in dockerfile


def test_the_postgres_check_sets_each_variable_that_a_core_shard_may_miss() -> None:
    """A core shard may skip a database test only when the PostgreSQL check starts that database."""
    source = Path("required_tests.py").read_text(encoding="utf-8")
    names = next(
        ast.literal_eval(node.value.args[0])
        for node in ast.parse(source).body
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Call)
        and getattr(node.targets[0], "id", "") == "DATABASE_VARIABLES"
    )
    databases = _constant("POSTGRES_DATABASES")
    assert isinstance(databases, dict)
    assert names == set(databases)
    assert len(set(databases.values())) == len(databases)
