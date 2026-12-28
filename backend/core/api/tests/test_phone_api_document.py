"""The document that the iPhone app's API types come from (SKY-1726)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from pydantic import TypeAdapter

from scripts.phone_openapi import UNTYPED_ROUTES, _nodes, has_typed_answer, phone_document

from ..app import create_app
from ..phone_auth import PHONE_ROUTES

# The Swift tests decode these answers with the generated types.
_ANSWERS = Path(__file__).resolve().parents[4] / "ios/Packages/SkynetAPI/Tests/SkynetAPITests/Fixtures/answers.json"


@pytest.fixture(scope="module")
def full_app() -> Iterator[FastAPI]:
    """Build the app with every route, without a database."""
    with patch("core.api.app.get_job_store", return_value=MagicMock()):
        yield create_app()


@pytest.fixture(scope="module")
def document(full_app: FastAPI) -> dict[str, Any]:
    """Return the phone document."""
    return phone_document(full_app.openapi())


def _operation(document: dict[str, Any], route: tuple[str, str]) -> dict[str, Any] | None:
    """Read one route of a document.

    Args:
        document: The OpenAPI document.
        route: The method and the path.

    Returns:
        The operation, or ``None`` when the document does not have the route.
    """
    return document["paths"].get(route[1], {}).get(route[0].lower())


def test_each_phone_route_is_in_the_document_or_is_a_named_exception(
    full_app: FastAPI, document: dict[str, Any]
) -> None:
    """The two lists together are the closed phone list, and no exception is stale."""
    routes = {(method.upper(), path) for path, operations in document["paths"].items() for method in operations}
    assert routes | UNTYPED_ROUTES.keys() == PHONE_ROUTES
    assert not routes & UNTYPED_ROUTES.keys()
    stale = [route for route in UNTYPED_ROUTES if has_typed_answer(_operation(full_app.openapi(), route))]
    assert stale == [], "these routes have a typed answer now, so remove them from UNTYPED_ROUTES"
    assert all(UNTYPED_ROUTES.values())


@pytest.mark.parametrize("route", [("GET", "/brand/new"), ("GET", "/account/usage-as-free-json")])
def test_a_phone_route_with_no_typed_answer_fails(full_app: FastAPI, route: tuple[str, str]) -> None:
    """A new phone route cannot be left out of the app's types by accident.

    Args:
        full_app: The app.
        route: A route that is missing in the full document, or that answers with free JSON.
    """
    full = full_app.openapi()
    free = {"200": {"content": {"application/json": {"schema": {"type": "object", "additionalProperties": True}}}}}
    paths = {**full["paths"], "/account/usage-as-free-json": {"get": {"operationId": "free", "responses": free}}}
    with pytest.raises(ValueError, match=f"{route[1]} has no typed answer"):
        phone_document({**full, "paths": paths}, PHONE_ROUTES | {route})


def test_an_answer_can_get_new_values_and_fields(document: dict[str, Any]) -> None:
    """No type of an answer refuses what a newer server adds, and none has a null branch that the generator drops."""
    text = {"type": "string"}
    answers = {
        node["$ref"].rsplit("/", 1)[-1]
        for operations in document["paths"].values()
        for operation in operations.values()
        for node in _nodes(operation["responses"])
        if "$ref" in node
    }
    waiting = [document["components"]["schemas"][name] for name in answers]
    seen: set[str] = set()
    opened = 0
    while waiting:
        nodes = _nodes(waiting.pop())
        known = [
            branch for node in nodes if text in node.get("anyOf", []) for branch in node["anyOf"] if "enum" in branch
        ]
        opened += len(known)
        for node in nodes:
            assert "const" not in node
            # An enum with no type limits the keys of an object. The generator does not read it.
            assert "enum" not in node or node in known or "type" not in node
            assert node.get("additionalProperties") is not False
            name = node.get("$ref", "").rsplit("/", 1)[-1]
            if name and name not in seen:
                seen.add(name)
                waiting.append(document["components"]["schemas"][name])
    assert opened > 10
    assert {"type": "null"} not in _nodes(document)


def test_the_recorded_answers_are_what_the_server_writes(full_app: FastAPI, document: dict[str, Any]) -> None:
    """Each answer of the Swift decode tests is complete and has the exact form that the route's model writes.

    When a model changes, change ``answers.json`` too: each route has one answer
    with every value, and one with only the fields that the model needs.
    """
    recorded = json.loads(_ANSWERS.read_text("utf-8"))
    adapters: dict[str, TypeAdapter[Any]] = {
        f"{method} {route.path}": TypeAdapter(route.response_model)
        for route in full_app.routes
        if isinstance(route, APIRoute)
        for method in route.methods
        if (operation := _operation(document, (method, route.path)))
        and any(answer.get("content") for answer in operation["responses"].values())
    }
    assert set(recorded) == set(adapters)
    for name, answers in recorded.items():
        adapter = adapters[name]
        assert len(answers) == 2
        for answer in answers:
            written = json.loads(adapter.dump_json(adapter.validate_python(answer), by_alias=True))
            assert written == answer, name
