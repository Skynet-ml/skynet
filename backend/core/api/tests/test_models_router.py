"""Tests for the ``/models``, ``/models/discover`` and ``/models/call-holds`` endpoints."""

from __future__ import annotations

import urllib.error
from decimal import Decimal
from email.message import Message
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ...billing.operation_pricing import ChargePolicy
from ...billing.vercel_usage import sandbox_hold_cents
from ...config import Settings
from ...service_gateway.optimization.blackbox.runner import DEFAULT_MAX_TOKENS
from ...service_gateway.optimization.blackbox.sandbox import COVERAGE_SLICE_SECONDS
from .. import model_router
from ..model_catalog import CatalogModel, CatalogProvider, ModelCatalogResponse
from ..routers import models as models_router_module
from ..routers.models import _validate_discover_url, create_models_router
from .conftest import bypass_auth
from .test_local_mode import _local_submit_client, _run_payload


def _make_catalog(*model_ids: str) -> ModelCatalogResponse:
    """Build a synthetic ``ModelCatalogResponse`` from a list of model ids.

    Args:
        *model_ids: Slash-prefixed model ids to include in the catalog.

    Returns:
        A ``ModelCatalogResponse`` with one OpenAI provider and the given models.
    """
    models = [
        CatalogModel(value=mid, label=mid.split("/")[-1], provider=mid.split("/")[0] if "/" in mid else "openai")
        for mid in model_ids
    ]
    providers = [CatalogProvider(slug="openai", label="OpenAI", has_env_key=True)]
    return ModelCatalogResponse(providers=providers, models=models)


@pytest.fixture
def models_client() -> TestClient:
    """Build a ``TestClient`` exposing only the models router.

    Returns:
        A ``TestClient`` over a minimal FastAPI app.
    """
    app = FastAPI()
    app.include_router(create_models_router())
    bypass_auth(app)
    return TestClient(app, raise_server_exceptions=False)


def test_list_models_returns_200_with_catalog_shape(models_client: TestClient) -> None:
    """``/models`` returns the cached catalog with a ``models``/``providers`` shape."""
    fake_catalog = _make_catalog("openai/gpt-4o-mini", "anthropic/claude-3-5-haiku-20241022")

    with patch("core.api.routers.models.get_catalog_cached", return_value=fake_catalog):
        resp = models_client.get("/models")

    assert resp.status_code == 200
    body = resp.json()
    assert "models" in body
    assert "providers" in body
    assert len(body["models"]) == 2


def test_list_models_returns_model_fields(models_client: TestClient) -> None:
    """Each returned model carries ``value``, ``label``, and ``provider``."""
    fake_catalog = _make_catalog("openai/gpt-4o")

    with patch("core.api.routers.models.get_catalog_cached", return_value=fake_catalog):
        resp = models_client.get("/models")

    assert resp.status_code == 200
    model = resp.json()["models"][0]
    assert model["value"] == "openai/gpt-4o"
    assert "label" in model
    assert "provider" in model
    assert model["zero_retention"] is True


def test_list_models_serializes_per_data_center_entries(models_client: TestClient) -> None:
    """A multi-DC provider round-trips one entry per data center via ``GET /models``."""
    models = [
        CatalogModel(value="openai/gpt-4o", label="gpt-4o", provider="openai"),
        CatalogModel(
            value="openai/gpt-4o",
            label="gpt-4o",
            provider="openai",
            data_center="EU",
        ),
    ]
    providers = [
        CatalogProvider(
            slug="openai",
            label="OpenAI",
            default_base_url="https://api.openai.com/v1",
            has_env_key=True,
        ),
        CatalogProvider(
            slug="openai",
            label="OpenAI",
            data_center="EU",
            default_base_url="https://eu.api.openai.com/v1",
            has_env_key=True,
        ),
    ]
    fake_catalog = ModelCatalogResponse(providers=providers, models=models)

    with patch("core.api.routers.models.get_catalog_cached", return_value=fake_catalog):
        resp = models_client.get("/models")

    assert resp.status_code == 200
    body = resp.json()
    dcs = sorted((p.get("data_center") or "") for p in body["providers"] if p["slug"] == "openai")
    assert dcs == ["", "EU"]
    regional = next(p for p in body["providers"] if p["slug"] == "openai" and p.get("data_center") == "EU")
    assert regional["default_base_url"] == "https://eu.api.openai.com/v1"
    assert any(m.get("data_center") == "EU" for m in body["models"])


def test_list_models_empty_catalog_returns_empty_lists(models_client: TestClient) -> None:
    """An empty catalog round-trips as empty ``models`` and ``providers`` lists."""
    fake_catalog = ModelCatalogResponse(providers=[], models=[])

    with patch("core.api.routers.models.get_catalog_cached", return_value=fake_catalog):
        resp = models_client.get("/models")

    assert resp.status_code == 200
    body = resp.json()
    assert body["models"] == []
    assert body["providers"] == []


def test_discover_models_happy_path_returns_model_list(models_client: TestClient) -> None:
    """Discovery successfully parses ids out of a Llama-stack ``/data`` payload."""
    fake_response_body = b'{"data": [{"id": "llama-3"}, {"id": "mistral-7b"}]}'

    class _FakeResp:
        """Context-manager stand-in for ``urllib.request.urlopen``."""

        @staticmethod
        def read():
            """Return the canned response body."""
            return fake_response_body

        def __enter__(self):
            """Enter the context manager."""
            return self

        def __exit__(self, *args):
            """Exit the context manager."""

    with patch("core.api.routers.models._open_pinned", return_value=_FakeResp()):
        resp = models_client.post("/models/discover", json={"base_url": "http://localhost:11434"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["error"] is None
    assert "llama-3" in body["models"]
    assert "mistral-7b" in body["models"]


def test_discover_models_names_the_models_that_declare_reasoning(models_client: TestClient) -> None:
    """Discovery reports the ids whose listing names ``reasoning_effort``, so only they get a slider.

    A listing that names only the ``reasoning`` object may refuse the
    top-level ``reasoning_effort`` that the slider sends.
    """
    fake_response_body = (
        b'{"data": [{"id": "thinker", "supported_parameters": ["tools", "reasoning"]},'
        b' {"id": "effort", "supported_parameters": ["reasoning_effort"]},'
        b' {"id": "plain", "supported_parameters": ["tools"]}, {"id": "bare"}]}'
    )

    class _FakeResp:
        """Context-manager stand-in for ``urllib.request.urlopen``."""

        @staticmethod
        def read():
            """Return the canned response body."""
            return fake_response_body

        def __enter__(self):
            """Enter the context manager."""
            return self

        def __exit__(self, *args):
            """Exit the context manager."""

    with patch("core.api.routers.models._open_pinned", return_value=_FakeResp()):
        resp = models_client.post("/models/discover", json={"base_url": "http://localhost:11434"})

    assert resp.json()["reasoning_models"] == ["effort"]


def test_discover_models_invalid_body_returns_422(models_client: TestClient) -> None:
    """The discover endpoint requires ``base_url`` in the body."""
    resp = models_client.post("/models/discover", json={})

    assert resp.status_code == 422


def test_discover_models_url_error_returns_200_with_error(models_client: TestClient) -> None:
    """Connection errors surface as a 200 with an error message and no models."""
    with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("connection refused")):
        resp = models_client.post("/models/discover", json={"base_url": "http://nowhere.invalid"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["models"] == []
    assert body["error"] is not None


def test_discover_models_404_fallback_exhausted_returns_error(models_client: TestClient) -> None:
    """A 404 from every fallback path returns a 200 with an error message."""
    http_error = urllib.error.HTTPError(
        url="http://localhost:8080",
        code=404,
        msg="Not Found",
        hdrs=Message(),
        fp=None,
    )
    with patch("core.api.routers.models._open_pinned", side_effect=http_error):
        resp = models_client.post("/models/discover", json={"base_url": "http://localhost:8080"})

    assert resp.status_code == 200
    body = resp.json()
    assert body["models"] == []
    assert body["error"] is not None


def test_validate_discover_url_pins_resolved_ip_for_loopback() -> None:
    """A resolvable host returns a pinned IP and no error."""
    _, pinned_ip, error = _validate_discover_url("http://localhost:11434")
    assert error is None
    assert pinned_ip in {"127.0.0.1", "::1"}


def test_validate_discover_url_blocks_metadata_ip() -> None:
    """The cloud metadata service address is refused with no pinned IP."""
    _, pinned_ip, error = _validate_discover_url("http://169.254.169.254/latest")
    assert pinned_ip is None
    assert error is not None


_PRICED_MODEL = "openai/gpt-test"
_ENDPOINTS = {
    "data": {
        "id": _PRICED_MODEL,
        "endpoints": [
            {
                "tag": "openai",
                "provider_name": "OpenAI",
                "context_length": 1000,
                "pricing": {"prompt": "0.000001", "completion": "0.000002", "input_cache_write_1h": "0.000003"},
            }
        ],
    }
}


def _holds_client(seen: list[str]) -> TestClient:
    """Build a models router whose OpenRouter reads hit a mock catalog.

    Args:
        seen: Collects each requested catalog path.

    Returns:
        A ``TestClient`` over the models router with auth bypassed.
    """

    def provider(request: httpx.Request) -> httpx.Response:
        """Serve the one priced model and refuse the rest."""
        seen.append(request.url.path)
        if request.url.path == f"/api/v1/models/{_PRICED_MODEL}/endpoints":
            return httpx.Response(200, json=_ENDPOINTS)
        return httpx.Response(404, json={"error": "not found"})

    app = FastAPI()
    app.include_router(create_models_router(http_client=lambda: httpx.Client(transport=httpx.MockTransport(provider))))
    bypass_auth(app)
    return TestClient(app, raise_server_exceptions=False)


def test_call_holds_price_one_call_like_the_gateway_reservation() -> None:
    """The hold covers the stand-in body's byte bound at the base input rate plus the llm() output cap."""
    client = _holds_client([])
    resp = client.post(
        "/models/call-holds",
        json={
            "models": [
                {"name": f"openrouter/{_PRICED_MODEL}", "token_source": "managed"},
                {"name": _PRICED_MODEL, "token_source": "byok"},
            ]
        },
    )

    assert resp.status_code == 200
    # The stand-in body plus the 2,048-token wrapper allowance outgrows the 1,000-token window, and
    # no breakpoint asks for the one-hour cache, so the window prices at the base prompt rate.
    provider_usd = (1000 * Decimal("0.000001") + DEFAULT_MAX_TOKENS * Decimal("0.000002")) * Decimal("1.05")
    managed, byok = resp.json()["holds"]
    assert managed["cents"] == float(ChargePolicy("managed_model").convert(provider_usd).total)
    assert byok["cents"] == float(ChargePolicy("byok_model").convert(provider_usd).total)
    assert managed["cents"] > 0
    assert byok["cents"] == 0


def test_call_holds_leave_an_unpriced_model_unknown() -> None:
    """A model the catalog cannot price reports no hold instead of failing the request."""
    resp = _holds_client([]).post("/models/call-holds", json={"models": [{"name": "acme/missing"}]})

    assert resp.status_code == 200
    assert resp.json()["holds"] == [{"name": "acme/missing", "token_source": "managed", "cents": None}]


def test_call_holds_reuse_a_recent_price() -> None:
    """Asking again for the same model does not re-read the provider catalog."""
    seen: list[str] = []
    client = _holds_client(seen)
    for _ in range(2):
        client.post("/models/call-holds", json={"models": [{"name": _PRICED_MODEL}]})

    assert seen == [f"/api/v1/models/{_PRICED_MODEL}/endpoints"]


def test_call_holds_report_the_boxes_open_before_the_first_call() -> None:
    """The boxes' hold is two deny-all boxes, each funded for its first coverage slice."""
    resp = _holds_client([]).post("/models/call-holds", json={"models": []})

    assert resp.status_code == 200
    slice_cents = sandbox_hold_cents(lifetime_ms=COVERAGE_SLICE_SECONDS * 1000, vcpus=2)
    assert resp.json()["box_hold_cents"] == float(2 * slice_cents)
    assert resp.json()["box_hold_cents"] > 0


def _local_agent_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """Build a local-mode models router.

    Args:
        tmp_path: Where the state folder goes.
        monkeypatch: Turns local mode on for the router and the model router.

    Returns:
        A ``TestClient`` over the models router with auth bypassed.
    """
    local = Settings(_env_file=None).model_copy(  # type: ignore[call-arg]
        update={"local_mode": True, "local_state_dir": str(tmp_path / "state")}
    )
    monkeypatch.setattr(models_router_module, "settings", local)
    monkeypatch.setattr(model_router, "settings", local)
    app = FastAPI()
    app.include_router(create_models_router())
    bypass_auth(app)
    return TestClient(app, raise_server_exceptions=False)


def test_agent_models_in_local_mode_list_no_cli_subscription_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """List the catalog in local mode too, never a ``subscription/<cli>/`` id (SKY-1208)."""
    client = _local_agent_client(tmp_path, monkeypatch)
    catalog = _make_catalog("openai/gpt-4o-mini")
    with patch("core.api.routers.models.get_catalog_cached", return_value=catalog):
        body = client.get("/models/for-agent").json()
    assert [row["name"] for row in body["models"]] == ["openai/gpt-4o-mini"]


def test_agent_models_in_hosted_mode_are_the_catalog(models_client: TestClient) -> None:
    """Keep the managed catalog for a hosted agent."""
    fake_catalog = _make_catalog("openai/gpt-4o-mini", "anthropic/claude-3-5-haiku-20241022")
    with patch("core.api.routers.models.get_catalog_cached", return_value=fake_catalog):
        body = models_client.get("/models/for-agent", params={"query": "gpt"}).json()
    assert [row["name"] for row in body["models"]] == ["openai/gpt-4o-mini"]


def _flagged_catalog(*, strongest: bool) -> ModelCatalogResponse:
    """Build a catalog whose first model is the default pick and, if asked, whose second is the strongest.

    Args:
        strongest: Whether the catalog names a strongest model.

    Returns:
        A three-model catalog with the wizard's default flags set.
    """
    catalog = _make_catalog("openai/gpt-4o-mini", "anthropic/claude-opus-5", "openai/gpt-4o")
    default, best, plain = catalog.models
    return catalog.model_copy(
        update={
            "models": [
                default.model_copy(update={"is_default": True}),
                best.model_copy(update={"is_strongest": strongest}),
                plain,
            ]
        }
    )


@pytest.mark.parametrize(
    ("strongest", "expected"),
    [
        (True, [["model_config"], ["reflection_model_config"], []]),
        (False, [["model_config", "reflection_model_config"], [], []]),
    ],
)
def test_agent_models_mark_the_wizard_default_for_each_role(
    models_client: TestClient, strongest: bool, expected: list[list[str]]
) -> None:
    """Mark the wizard defaults: the default pick for the task model, the strongest (else the default) for reflection."""
    with patch("core.api.routers.models.get_catalog_cached", return_value=_flagged_catalog(strongest=strongest)):
        body = models_client.get("/models/for-agent").json()
    assert [row["recommended_for"] for row in body["models"]] == expected


def test_agent_models_keep_the_recommended_rows_under_a_query(models_client: TestClient) -> None:
    """Keep every recommended row and its mark when the query matches other names only."""
    catalog = _flagged_catalog(strongest=True)
    default, best, plain = catalog.models
    catalog = catalog.model_copy(
        update={"models": [default.model_copy(update={"value": "google/gemini-3-flash"}), best, plain]}
    )
    with patch("core.api.routers.models.get_catalog_cached", return_value=catalog):
        body = models_client.get("/models/for-agent", params={"query": "gpt"}).json()
    assert [(row["name"], row["recommended_for"]) for row in body["models"]] == [
        ("google/gemini-3-flash", ["model_config"]),
        ("anthropic/claude-opus-5", ["reflection_model_config"]),
        ("openai/gpt-4o", []),
    ]


@pytest.mark.parametrize("local_mode", [False, True])
def test_submit_refuses_a_subscription_model_id(monkeypatch: pytest.MonkeyPatch, local_mode: bool) -> None:
    """Refuse a ``subscription/<cli>/`` model id with 422 in every deployment (SKY-1208).

    Args:
        monkeypatch: Pytest fixture used to switch local mode.
        local_mode: Whether the deployment runs in local mode.
    """
    client, store = _local_submit_client(monkeypatch, local_mode=local_mode)

    resp = client.post(
        "/blackbox/run",
        json=_run_payload(reflection_model_config={"name": "subscription/claude/anthropic/claude-haiku-4.5"}),
    )

    assert resp.status_code == 422
    assert store.created_ids() == []
