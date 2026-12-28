"""Tests for how the API serves the OpenAPI document of all routes."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import patch

import httpx

from .test_app_integration import app_client, mock_job_store, mock_worker

__all__ = ["app_client", "mock_job_store", "mock_worker"]


async def test_the_full_document_is_built_one_time_and_not_on_the_event_loop(app_client) -> None:
    """The first document requests share one build in a worker thread, so other requests can go on.

    Args:
        app_client: The real app with patched dependencies.
    """
    app = app_client[0].app
    # The start can store the document already, for example to make the MCP tools.
    app.openapi_schema = None
    real = app.openapi
    on_loop: list[bool] = []

    def build() -> dict[str, Any]:
        """Record if a real build runs on an event loop thread, then return the document."""
        if app.openapi_schema is None:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                on_loop.append(False)
            else:
                on_loop.append(True)
        return real()

    with patch.object(app, "openapi", build):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
            paths = ("/openapi.json", "/openapi.public.json", "/openapi.json")
            full, public, again = await asyncio.gather(*(client.get(path) for path in paths))
            head = await client.head("/openapi.json")

    assert on_loop == [False]
    assert full.json() == again.json() == app.openapi()
    assert [public.status_code, head.status_code] == [200, 200]


def test_the_document_has_no_route_of_phone_control(app_client) -> None:
    """The routes for the limits of phone control exist, but no document lists them (SKY-1739).

    Args:
        app_client: The real app with patched dependencies.
    """
    client = app_client[0]
    assert client.get("/local/remote-control").status_code in {401, 404}
    assert "/local/remote-control" not in client.get("/openapi.json").text


def test_the_mobile_config_route_is_open_and_only_in_the_full_document(app_client) -> None:
    """The real app serves the route with no sign-in, and the public reference does not list it.

    Args:
        app_client: The real app with patched dependencies.
    """
    client = app_client[0]
    assert client.get("/mobile/config").status_code == 200
    document = client.get("/openapi.json").json()
    operation = document["paths"]["/mobile/config"]["get"]
    assert "parameters" not in operation
    assert "security" not in operation
    assert document["components"]["schemas"]["MobileConfigResponse"]["required"] == ["minimum_version"]
    assert "/mobile/config" not in client.get("/openapi.public.json").json()["paths"]


def test_the_setup_submit_takes_no_user_and_needs_a_key(app_client) -> None:
    """The document shows clients that the run's owner is the session and that a submit has a dedup key.

    Args:
        app_client: The real app with patched dependencies.
    """
    document = app_client[0].app.openapi()
    assert "get" in document["paths"]["/wizard/setup-draft/review"]
    submit = document["paths"]["/wizard/setup-draft/submit"]["post"]
    keys = [item["required"] for item in submit["parameters"] if item["name"] == "Idempotency-Key"]
    assert keys == [True]
    body = document["components"]["schemas"]["SetupSubmitRequest"]
    assert "username" not in body["properties"]
    assert body["additionalProperties"] is False


def test_the_document_shows_how_a_client_leaves_and_follows_a_turn(app_client) -> None:
    """``detach`` and the running turn are optional, and the route that follows a turn names its resume header.

    Args:
        app_client: The real app with patched dependencies.
    """
    document = app_client[0].app.openapi()
    schemas = document["components"]["schemas"]
    assert schemas["GeneralistAgentRequest"]["properties"]["detach"]["default"] is False
    for name, field in (
        ("GeneralistAgentRequest", "detach"),
        ("ConversationSummary", "turn_id"),
        ("ConversationDetail", "turn_id"),
    ):
        assert field in schemas[name]["properties"]
        assert field not in schemas[name]["required"]
    route = document["paths"]["/optimizations/generalist-agent/turns/{turn_id}/events"]["get"]
    assert {item["name"]: item["required"] for item in route["parameters"] if item["in"] != "header"} == {
        "turn_id": True
    }
    assert "last-event-id" in {item["name"] for item in route["parameters"]}


async def test_the_paged_read_of_a_chat_adds_only_optional_parts(app_client) -> None:
    """An old client sends neither parameter and never has to expect the fields of a page.

    Args:
        app_client: The real app with patched dependencies.
    """
    document = app_client[0].app.openapi()

    parameters = document["paths"]["/agent/conversations/{conversation_id}"]["get"]["parameters"]
    paging = {p["name"]: p for p in parameters if p["in"] == "query"}
    assert {name: p["required"] for name, p in paging.items()} == {"limit": False, "before_id": False}
    limit = next(option for option in paging["limit"]["schema"]["anyOf"] if option["type"] == "integer")
    assert (limit["minimum"], limit["maximum"]) == (1, 200)
    detail = document["components"]["schemas"]["ConversationDetail"]
    assert {"has_more", "open_from"} <= detail["properties"].keys()
    assert not {"has_more", "open_from"} & set(detail["required"])


def test_the_relay_routes_describe_their_streams_and_batches(app_client) -> None:
    """The relay reads its bodies itself and streams, so its routes must name both forms (SKY-1700).

    Args:
        app_client: The real app with patched dependencies.
    """
    paths = app_client[0].app.openapi()["paths"]
    for path in ("commands", "events"):
        route = paths[f"/remote-control/computers/{{computer_id}}/{path}"]
        assert list(route["get"]["responses"]["200"]["content"]) == ["text/event-stream"]
        assert "Last-Event-ID" in {parameter["name"] for parameter in route["get"]["parameters"]}
        assert route["post"]["requestBody"]["content"]["application/json"]["schema"]["required"] == ["messages"]
    batches = {
        path: paths[f"/remote-control/computers/{{computer_id}}/{path}"]["post"]["requestBody"]["content"][
            "application/json"
        ]["schema"]["properties"]["messages"]
        for path in ("commands", "events")
    }
    # An empty batch of a computer is its heartbeat. A phone has no use for one, and the server refuses it.
    assert batches["commands"]["minItems"] == 1
    assert "minItems" not in batches["events"]
    assert list(paths["/remote-control/pairing"]["get"]["responses"]["200"]["content"]) == ["text/event-stream"]
