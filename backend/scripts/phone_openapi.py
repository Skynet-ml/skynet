"""Write the OpenAPI document of the phone routes, for the Swift type generator.

``ios/scripts/generate.d/api.sh`` runs it as ``python -m scripts.phone_openapi <file>``.
It needs no database, no server and no secret: the app is built with a mock job store.

The document holds only the JSON routes of :data:`~core.api.phone_auth.PHONE_ROUTES`.
It is changed where ``swift-openapi-generator`` cannot read ours, or where its types
would break an installed app when the server adds something. See :func:`phone_document`.
"""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Iterable
from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from core.api.app import create_app
from core.api.phone_auth import PHONE_ROUTES

Route = tuple[str, str]

_EVENTS = "an event stream"
_CHAT_EVENTS = "an event stream; contracts/chat-stream has its schema"
_RELAY_EVENTS = "an event stream; contracts/remote-control/relay.md has its events"
_BYTES = "the bytes of a file"

# The phone routes with no generated type, each with its reason. A route that gets a typed answer must leave.
UNTYPED_ROUTES: dict[Route, str] = {
    ("POST", "/optimizations/generalist-agent"): _CHAT_EVENTS,
    ("POST", "/optimizations/generalist-agent/compact"): _CHAT_EVENTS,
    ("GET", "/optimizations/generalist-agent/turns/{turn_id}/events"): _CHAT_EVENTS,
    ("GET", "/optimizations/stream"): _EVENTS,
    ("GET", "/optimizations/{optimization_id}/stream"): _EVENTS,
    ("GET", "/optimizations/{optimization_id}/logs/stream"): _EVENTS,
    ("GET", "/remote-control/computers/{computer_id}/events"): _RELAY_EVENTS,
    ("GET", "/remote-control/pairing"): _RELAY_EVENTS,
    ("GET", "/agent/media/{media_id}"): _BYTES,
    ("GET", "/models/logos/{slug}"): _BYTES,
    ("GET", "/account/export"): "a file that the person saves; the app does not read it",
    ("GET", "/optimizations/{optimization_id}/usage"): "a free object with no response model",
    ("POST", "/agent/optimization/start"): "a free object with no response model",
}

_LIMITS = ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")
_REF = "#/components/schemas/"


def _nodes(schema: Any) -> list[dict[str, Any]]:
    """List every object of a JSON tree, so that the caller can change each one.

    Args:
        schema: The tree.

    Returns:
        The objects, each before the ones inside it.
    """
    if isinstance(schema, dict):
        return [schema, *(node for value in schema.values() for node in _nodes(value))]
    if isinstance(schema, list):
        return [node for value in schema for node in _nodes(value)]
    return []


def _reachable(roots: Iterable[Any], schemas: dict[str, Any]) -> set[str]:
    """Find the named schemas that some JSON trees use.

    Args:
        roots: The trees.
        schemas: Every named schema.

    Returns:
        The names, also those that a used schema uses.
    """
    found: set[str] = set()
    waiting = list(roots)
    while waiting:
        for node in _nodes(waiting.pop()):
            name = str(node.get("$ref", "")).removeprefix(_REF)
            if name in schemas and name not in found:
                found.add(name)
                waiting.append(schemas[name])
    return found


def _answers(operation: dict[str, Any]) -> dict[str, Any]:
    """Read the success answers of a route.

    Args:
        operation: The route's operation.

    Returns:
        The answers by status.
    """
    return {status: answer for status, answer in operation["responses"].items() if status.startswith("2")}


def has_typed_answer(operation: dict[str, Any] | None) -> bool:
    """Tell whether a route answers with JSON of a known form, or with no body.

    Args:
        operation: The route's operation, or ``None`` when the full document leaves it out.

    Returns:
        False also for a free object and an event stream: a generated type for it would say nothing.
    """
    if operation is None:
        return False
    contents = [item for answer in _answers(operation).values() for item in answer.get("content", {}).items()]
    if any(media_type == "text/event-stream" for media_type, _ in contents):
        return False
    schemas = [content.get("schema", {}) for _, content in contents]
    return all(schema and schema.get("additionalProperties") is not True for schema in schemas)


def _drop_null(schema: dict[str, Any]) -> None:
    """Write "a value or null" as a value that can be missing.

    The generator drops the null branch, and its type then fails on a null.
    A Swift optional reads a missing field and a null in the same way.

    Args:
        schema: The object to change.
    """
    null = {"type": "null"}
    for name, field in schema.get("properties", {}).items():
        if null in field.get("anyOf", []) and name in schema.get("required", []):
            schema["required"].remove(name)
    if null in schema.get("anyOf", []):
        branches = [branch for branch in schema.pop("anyOf") if branch != null]
        if len(branches) > 1:
            schema["anyOf"] = branches
        elif "$ref" in branches[0]:
            # The generator reads no other key next to a reference.
            schema.clear()
            schema.update(branches[0])
        else:
            schema.update(branches[0])


def _open_answer(schema: dict[str, Any]) -> None:
    """Let an installed app read a value and a field that a newer server adds.

    A generated Swift enum refuses a value that it does not know, and the whole
    answer with it. ``anyOf`` gives the known value and the plain text. A
    constant is an enum of one value.

    Args:
        schema: The object of an answer to change.
    """
    if schema.get("additionalProperties") is False:
        del schema["additionalProperties"]
    if schema.get("type") == "string" and ("enum" in schema or "const" in schema):
        known = {"type": schema.pop("type"), "enum": [schema.pop("const")] if "const" in schema else schema.pop("enum")}
        schema["anyOf"] = [known, {"type": "string"}]


def phone_document(full: dict[str, Any], routes: Iterable[Route] = PHONE_ROUTES) -> dict[str, Any]:
    """Make the document of the phone routes from the document of all routes.

    Args:
        full: The document that the server gives at ``/openapi.json``.
        routes: The phone routes.

    Returns:
        The document, in a form that ``swift-openapi-generator`` reads.

    Raises:
        ValueError: When a route has no typed answer and no line in :data:`UNTYPED_ROUTES`.
    """
    full = deepcopy(full)
    paths: dict[str, Any] = {}
    for method, path in sorted(set(routes) - UNTYPED_ROUTES.keys(), key=lambda route: (route[1], route[0])):
        operation = full["paths"].get(path, {}).get(method.lower())
        if not has_typed_answer(operation):
            raise ValueError(
                f"{method} {path} has no typed answer: give it a response model, or a reason in UNTYPED_ROUTES"
            )
        # FastAPI adds the path and the method to the function's name.
        suffix = "_" + "_".join(re.sub(r"\W", "_", part) for part in (path.lstrip("/"), method.lower()))
        operation["operationId"] = operation["operationId"].removesuffix(suffix)
        # The full document names another form for the errors than the server's handlers write.
        operation["responses"] = _answers(operation)
        paths.setdefault(path, {})[method.lower()] = operation
    schemas = full["components"]["schemas"]
    schemas = {name: schemas[name] for name in sorted(_reachable([paths], schemas))}
    document = {
        "openapi": full["openapi"],
        "info": {"title": "Skynet phone routes", "version": full["info"]["version"]},
        "paths": paths,
        "components": {"schemas": schemas},
    }
    for node in _nodes(document):
        if node.get("type") == "integer":
            # Swift has no type for a limit, and the generator refuses one that is written as a float.
            for limit in _LIMITS:
                node.pop(limit, None)
        _drop_null(node)
    answers = [operation["responses"] for operations in paths.values() for operation in operations.values()]
    for node in _nodes([*answers, *(schemas[name] for name in _reachable(answers, schemas))]):
        _open_answer(node)
    return document


def main() -> None:
    """Write the document to the file that the command line names."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="the JSON file to write")
    output: Path = parser.parse_args().output
    with patch("core.api.app.get_job_store", return_value=MagicMock()):
        full = create_app().openapi()
    output.write_text(json.dumps(phone_document(full), indent=1, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
