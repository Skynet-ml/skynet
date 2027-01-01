"""Tests for fetching lab icons from the LobeHub icon set and the ``/models/logos`` route."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ..lab_logos import ICON_CDN, REGISTRY_ICON_CDN, LabLogoCache, lab_slug
from ..routers import models as models_router
from ..routers.models import create_models_router

COLOR_SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><path fill="#0866FF" d="M0 0h1v1z"/></svg>'
MONO_SVG = b'<svg fill="currentColor" xmlns="http://www.w3.org/2000/svg"><path d="M0 0h1v1z"/></svg>'


CATALOG = SimpleNamespace(
    models=[
        SimpleNamespace(value=value)
        for value in (
            "openrouter/meta-llama/llama-4",
            "openrouter/moonshotai/kimi-k2",
            "mistral/mistral-large",
            "openrouter/thinkingmachines/tinker",
        )
    ],
    providers=[SimpleNamespace(slug="openai")],
)


@pytest.fixture(autouse=True)
def _catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    """Serve a small fixed catalog, so the route knows meta, moonshotai, mistral, thinkingmachines and openai.

    Args:
        monkeypatch: Pytest's patch fixture.
    """
    monkeypatch.setattr(models_router, "get_catalog_cached", lambda: CATALOG)


def _svg(body: bytes) -> httpx.Response:
    """Build a CDN response that carries an SVG body.

    Args:
        body: The SVG bytes.

    Returns:
        The response.
    """
    return httpx.Response(200, content=body, headers={"content-type": "image/svg+xml; charset=utf-8"})


def _client_factory(handler: Callable[[httpx.Request], httpx.Response]) -> Callable[[], httpx.Client]:
    """Build a client factory over a mock transport.

    Args:
        handler: Maps each request to its canned response.

    Returns:
        A factory for clients that never touch the network.
    """
    return lambda: httpx.Client(transport=httpx.MockTransport(handler))


def _app(cache: LabLogoCache) -> TestClient:
    """Build a test client over a models router that uses ``cache``.

    Args:
        cache: The logo cache under test.

    Returns:
        The test client.
    """
    app = FastAPI()
    app.include_router(create_models_router(logo_cache=cache))
    return TestClient(app)


def test_color_icon_is_served_as_is_with_safe_headers_and_cached() -> None:
    """Serve the full-color icon unchanged, and fetch it once."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Record the URL and serve the color icon."""
        seen.append(str(request.url))
        return _svg(COLOR_SVG)

    client = _app(LabLogoCache(_client_factory(handler)))
    response = client.get("/models/logos/meta")
    assert response.status_code == 200
    assert response.content == COLOR_SVG
    assert response.headers["content-type"] == "image/svg+xml"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "public, max-age=86400"
    assert response.headers["vary"] == "Origin", "a copy cached without CORS headers must not answer the page's fetch"
    assert client.get("/models/logos/meta").content == COLOR_SVG
    assert seen == [f"{ICON_CDN}meta-color.svg"], "a second request within a day reuses the cached icon"


def test_mono_icon_is_tagged_for_the_text_color() -> None:
    """Fall back to the one-color icon and tag it, so the page paints it in the text color."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Record the icon name and serve only the one-color icon."""
        seen.append(request.url.path.rsplit("/", 1)[-1])
        return httpx.Response(404) if request.url.path.endswith("-color.svg") else _svg(MONO_SVG)

    body = _app(LabLogoCache(_client_factory(handler))).get("/models/logos/moonshotai").content
    assert seen == ["moonshot-color.svg", "moonshot.svg"], "the slug maps onto its LobeHub icon name"
    assert body.startswith(b'<svg data-tone="mono" fill="currentColor"')


def test_lab_without_a_cdn_icon_is_404_so_the_frontend_draws_its_mark() -> None:
    """Return 404 for Thinking Machines, which LobeHub lacks, so the page shows its bundled framed mark."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Record the icon name and serve no icon, as LobeHub does for this lab."""
        seen.append(request.url.path.rsplit("/", 1)[-1])
        return httpx.Response(404)

    assert _app(LabLogoCache(_client_factory(handler))).get("/models/logos/thinkingmachines").status_code == 404
    assert seen == ["thinkingmachines-color.svg", "thinkingmachines.svg"], "a known lab tries both CDN icons"


@pytest.mark.parametrize("slug", ["Bad_Slug", "x" * 41, "not-a-catalog-lab"])
def test_invalid_slug_is_404_without_any_fetch(slug: str) -> None:
    """Fetch nothing for a malformed slug or a lab the catalog does not know."""

    def handler(request: httpx.Request) -> httpx.Response:
        """Fail the test on any fetch."""
        raise AssertionError(f"unexpected fetch of {request.url}")

    assert _app(LabLogoCache(_client_factory(handler))).get(f"/models/logos/{slug}").status_code == 404


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, html="<html>not an icon</html>"),
        httpx.Response(200, content=b"<svg>" + b"x" * (300 * 1024), headers={"content-type": "image/svg+xml"}),
        httpx.Response(200, content=b"not svg", headers={"content-type": "image/svg+xml"}),
        httpx.Response(500),
    ],
)
def test_bad_icon_responses_are_404_and_cached(response: httpx.Response) -> None:
    """Return 404 for a non-SVG, oversized or failed icon, and do not refetch."""
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Record the call and return the bad response."""
        calls.append(request.url.path)
        return response

    client = _app(LabLogoCache(_client_factory(handler)))
    assert client.get("/models/logos/mistral").status_code == 404
    assert len(calls) == 2
    assert client.get("/models/logos/mistral").status_code == 404
    assert len(calls) == 2


@pytest.mark.parametrize(
    ("model_id", "slug"),
    [
        ("openrouter/meta-llama/llama-4", "meta"),
        ("openrouter/x-ai/grok-4", "xai"),
        ("anthropic/claude-haiku-5-5", "anthropic"),
        ("openrouter/auto", "openrouter"),
    ],
)
def test_lab_slug_matches_the_frontend_rule(model_id: str, slug: str) -> None:
    """Derive the same lab slug as the frontend's ``modelProviderSlug``."""
    assert lab_slug(model_id) == slug


class _Registry:
    """A registry index with two agents: one with an icon on the registry CDN, one pointing elsewhere."""

    def agent(self, agent_id: str) -> dict[str, str] | None:
        """Find one agent.

        Args:
            agent_id: The registry id.

        Returns:
            The agent, or None.
        """
        icons = {"goose": f"{REGISTRY_ICON_CDN}goose.svg", "rogue": "https://example.com/rogue.svg"}
        return {"id": agent_id, "icon": icons[agent_id]} if agent_id in icons else None


def test_registry_agent_gets_its_own_registry_icon_as_a_mono_mark(monkeypatch: pytest.MonkeyPatch) -> None:
    """An ACP agent's logo is the icon its registry entry names, fetched once and tagged mono."""
    monkeypatch.setattr(models_router.acp_registry, "default_catalog", _Registry)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Record the fetched URL and serve a one-color logo."""
        seen.append(str(request.url))
        return _svg(MONO_SVG)

    client = _app(LabLogoCache(_client_factory(handler)))
    for _ in range(2):
        response = client.get("/models/logos/acp%3Agoose")
        assert response.status_code == 200
        assert response.content.startswith(b'<svg data-tone="mono"')
    assert seen == [f"{REGISTRY_ICON_CDN}goose.svg"]


@pytest.mark.parametrize("slug", ["acp%3Arogue", "acp%3Amissing", "acp%3A"])
def test_registry_icon_outside_the_registry_cdn_or_unknown_agent_is_404_without_a_fetch(
    monkeypatch: pytest.MonkeyPatch, slug: str
) -> None:
    """Only agents in the index, with an icon in the registry's own folder, cause a fetch."""
    monkeypatch.setattr(models_router.acp_registry, "default_catalog", _Registry)

    def handler(request: httpx.Request) -> httpx.Response:
        """Fail the test: this logo must not be fetched."""
        raise AssertionError(f"unexpected fetch {request.url}")

    assert _app(LabLogoCache(_client_factory(handler))).get(f"/models/logos/{slug}").status_code == 404


def test_an_added_agent_gets_the_icon_that_the_engine_tells(monkeypatch: pytest.MonkeyPatch) -> None:
    """The engine's address wins over the registry index, and only an address in the registry's folder loads."""
    monkeypatch.setattr(models_router.acp_registry, "default_catalog", _Registry)
    rows = [
        {"account": "acp-goose", "icon": f"{REGISTRY_ICON_CDN}goose-new.svg"},
        {"account": "acp-moved", "icon": "https://example.com/moved.svg"},
    ]
    client = SimpleNamespace(call=AsyncMock(return_value=rows))
    monkeypatch.setattr(models_router, "get_engine", lambda: SimpleNamespace(client=lambda: client))
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        """Record the fetched URL and serve a one-color logo."""
        seen.append(str(request.url))
        return _svg(MONO_SVG)

    app = _app(LabLogoCache(_client_factory(handler)))
    assert app.get("/models/logos/acp%3Agoose").status_code == 200
    assert app.get("/models/logos/acp%3Amoved").status_code == 404
    assert seen == [f"{REGISTRY_ICON_CDN}goose-new.svg"]


def test_registry_icon_is_404_outside_the_mac_app(monkeypatch: pytest.MonkeyPatch) -> None:
    """With no local registry (the hosted app), an ACP slug has no logo."""
    monkeypatch.setattr(models_router.acp_registry, "default_catalog", lambda: None)

    def handler(request: httpx.Request) -> httpx.Response:
        """Fail the test: this logo must not be fetched."""
        raise AssertionError(f"unexpected fetch {request.url}")

    assert _app(LabLogoCache(_client_factory(handler))).get("/models/logos/acp%3Agoose").status_code == 404
