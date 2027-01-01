"""Tests for the local CLI usage routes (SKY-1209)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ...config import settings
from ...local import cli_quota, cli_session, cli_update
from ...local.cli_token_pricing import RateTable
from ...local.t3.client import T3Client, T3EngineError
from ...local.t3.token_usage import read_engine_usage
from ...service_gateway.agents.cli_turn import CliTurnSettings
from ..auth import AuthenticatedUser, get_authenticated_user
from ..routers import local_cli_usage as local_cli_usage_router
from ..routers.local_cli_usage import create_local_cli_usage_router


@pytest.fixture(autouse=True)
def _no_mac_sign_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer the question about a sign-in on this Mac without a start of the user's own CLIs."""
    monkeypatch.setattr(cli_session, "ready", lambda *_args, **_kwargs: None)


def _client() -> TestClient:
    """Build a client over the usage router only, signed in as the local user.

    Returns:
        The test client.
    """
    app = FastAPI()
    app.include_router(create_local_cli_usage_router(job_store=SimpleNamespace(engine=None)))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username="local@skynet.local", role="user", groups=()
    )
    return TestClient(app)


def test_reset_route_is_404_outside_local_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hosted deployments answer 404, keep the route out of the schema, and never start a CLI."""
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(local_cli_usage_router, "use_cli_reset", lambda *_a: pytest.fail("reset ran"))
    client = _client()
    assert client.post("/local/cli-usage/codex/reset").status_code == 404
    app = client.app
    assert isinstance(app, FastAPI)
    assert "/local/cli-usage/{cli}/reset" not in app.openapi()["paths"]


def test_codex_reset_gives_codex_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    """In local mode the Codex route uses one reset and returns Codex's outcome."""
    monkeypatch.setattr(settings, "local_mode", True)
    calls: list[str] = []
    monkeypatch.setattr(cli_quota, "use_codex_reset", lambda _s: calls.append("codex") or "reset")
    response = _client().post("/local/cli-usage/codex/reset")
    assert response.status_code == 200
    assert response.json() == {"outcome": "reset"}
    assert calls == ["codex"]


def test_claude_reset_names_the_account_and_the_picked_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    """The route passes both on, and gives the reason of a reset that Claude did not confirm."""
    monkeypatch.setattr(settings, "local_mode", True)
    calls: list[tuple[str, str | None]] = []
    monkeypatch.setattr(
        cli_quota,
        "_use_claude_reset",
        lambda _s, account, credit: calls.append((account, credit)) or {"outcome": "error", "reason": "rateLimited"},
    )
    response = _client().post("/local/cli-usage/claude/reset", json={"account": "work", "credit": "weekly_a"})
    assert response.json() == {"outcome": "error", "reason": "rateLimited"}
    assert calls == [("work", "weekly_a")]


def test_antigravity_reset_is_unsupported(monkeypatch: pytest.MonkeyPatch) -> None:
    """Antigravity has no reset, so nothing runs."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(cli_quota, "use_codex_reset", lambda _s: pytest.fail("codex ran"))
    response = _client().post("/local/cli-usage/antigravity/reset")
    assert response.status_code == 200
    assert response.json() == {"outcome": "unsupported"}


def test_unknown_cli_reset_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """A CLI the app does not know gets a validation error."""
    monkeypatch.setattr(settings, "local_mode", True)
    assert _client().post("/local/cli-usage/gemini/reset").status_code == 422


@pytest.mark.parametrize(
    ("method", "path"),
    [("get", "/local/cli-usage/claude/login-folder"), ("post", "/local/cli-usage/claude/install")],
)
def test_login_folder_routes_are_404_outside_local_mode(
    method: str, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hosted deployments answer 404 and keep the login folder routes out of the schema (SKY-1215)."""
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(local_cli_usage_router, "login_state", lambda *_a: pytest.fail("state ran"))
    monkeypatch.setattr(local_cli_usage_router, "install_cli", lambda *_a: pytest.fail("install ran"))
    monkeypatch.setattr(local_cli_usage_router, "submit_login_code", lambda *_a: pytest.fail("code sent"))
    client = _client()
    assert getattr(client, method)(path).status_code == 404
    assert client.post("/local/cli-usage/claude/login/code", json={"code": "x"}).status_code == 404
    app = client.app
    assert isinstance(app, FastAPI)
    paths = app.openapi()["paths"]
    for route in ("login-folder", "install", "login/code"):
        assert f"/local/cli-usage/{{cli}}/{route}" not in paths


def test_login_folder_routes_pass_the_cli_and_the_code(monkeypatch: pytest.MonkeyPatch) -> None:
    """In local mode the routes give the CLI id and the pasted code to the login folders, and answer their result."""
    monkeypatch.setattr(settings, "local_mode", True)
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        local_cli_usage_router, "login_state", lambda cli, _s: calls.append(("state", cli)) or {"status": "signed_in"}
    )
    monkeypatch.setattr(
        local_cli_usage_router, "install_cli", lambda cli, _s: calls.append(("install", cli)) or {"status": "installed"}
    )
    monkeypatch.setattr(
        local_cli_usage_router, "submit_login_code", lambda cli, code: calls.append((cli, code)) or {"status": "sent"}
    )
    client = _client()
    assert client.get("/local/cli-usage/codex/login-folder").json() == {"status": "signed_in"}
    assert client.post("/local/cli-usage/antigravity/install").json() == {"status": "installed"}
    response = client.post("/local/cli-usage/claude/login/code", json={"code": "abc#1"})
    assert response.json() == {"status": "sent"}
    assert calls == [("state", "codex"), ("install", "antigravity"), ("claude", "abc#1")]
    assert client.get("/local/cli-usage/gemini/login-folder").status_code == 422


def test_models_route_is_404_outside_local_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hosted deployments answer 404, keep the model list route out of the schema, and read no list (SKY-1190)."""
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(local_cli_usage_router, "read_cli_models", lambda *_a: pytest.fail("list read"))
    client = _client()
    assert client.get("/local/cli-usage/codex/models").status_code == 404
    app = client.app
    assert isinstance(app, FastAPI)
    assert "/local/cli-usage/{cli}/models" not in app.openapi()["paths"]


def test_models_route_answers_the_cli_model_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """In local mode the route gives the CLI id to the model list reader and answers its list (SKY-1190)."""
    monkeypatch.setattr(settings, "local_mode", True)
    calls: list[str] = []
    listed = {"source": "cli", "models": [{"id": "gpt-6-sol", "label": "GPT-6 Sol"}]}
    monkeypatch.setattr(local_cli_usage_router, "read_cli_models", lambda cli, _s: calls.append(cli) or listed)
    client = _client()
    assert client.get("/local/cli-usage/codex/models").json() == listed
    assert calls == ["codex"]
    assert client.get("/local/cli-usage/gemini/models").status_code == 422


def test_token_usage_route_passes_period_and_zone(monkeypatch: pytest.MonkeyPatch) -> None:
    """The tokens route reads the asked period in the viewer's zone, and refuses other periods."""
    monkeypatch.setattr(settings, "local_mode", True)
    calls: list[tuple[int, str, object]] = []
    monkeypatch.setattr(
        local_cli_usage_router,
        "read_token_usage",
        lambda days, tz, *, state_dir, span=None, account=None, read_id=None, own=None: (
            calls.append((days, tz, span)) or {"days": days}
        ),
    )
    client = _client()
    assert client.get("/local/cli-usage/tokens?days=30&tz=Asia/Jerusalem").json() == {"days": 30}
    assert calls == [(30, "Asia/Jerusalem", None)]
    assert client.get("/local/cli-usage/tokens?days=3").status_code == 422


def test_token_usage_route_passes_a_picked_range(monkeypatch: pytest.MonkeyPatch) -> None:
    """A from/to range overrides the period; a half, reversed or too long range is refused."""
    monkeypatch.setattr(settings, "local_mode", True)
    spans: list[object] = []
    monkeypatch.setattr(
        local_cli_usage_router,
        "read_token_usage",
        lambda days, tz, *, state_dir, span=None, account=None, read_id=None, own=None: spans.append(span) or {},
    )
    client = _client()
    assert client.get("/local/cli-usage/tokens?since=2026-03-01&until=2026-03-10").status_code == 200
    assert spans == [(date(2026, 3, 1), date(2026, 3, 10))]
    for query in ("since=2026-03-01", "since=2026-03-10&until=2026-03-01", "since=2025-01-01&until=2026-03-01"):
        assert client.get(f"/local/cli-usage/tokens?{query}").status_code == 422
    assert len(spans) == 1


def test_token_usage_route_passes_one_account(monkeypatch: pytest.MonkeyPatch) -> None:
    """An account needs its CLI, because every CLI has an account with the id ``first``."""
    monkeypatch.setattr(settings, "local_mode", True)
    asked: list[object] = []
    monkeypatch.setattr(
        local_cli_usage_router,
        "read_token_usage",
        lambda days, tz, *, state_dir, span=None, account=None, read_id=None, own=None: asked.append(account) or {},
    )
    client = _client()
    assert client.get("/local/cli-usage/tokens?cli=codex&account=first").status_code == 200
    assert client.get("/local/cli-usage/tokens").status_code == 200
    for cli in ("pi", "opencode"):
        assert client.get(f"/local/cli-usage/tokens?cli={cli}&account=first").status_code == 200
    assert asked == [("codex", "first"), None, ("pi", "first"), ("opencode", "first")]
    assert client.get("/local/cli-usage/tokens?cli=fx&account=first").status_code == 422


def test_token_progress_route_follows_the_read_of_the_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """The page names its read, asks how far that read is, and gets nothing once it ends."""
    monkeypatch.setattr(settings, "local_mode", True)
    client = _client()
    step = {"done": 1, "total": 4, "elapsed_ms": 900}
    monkeypatch.setattr(local_cli_usage_router, "read_progress", {"r1": step}.get)
    seen: list[object] = []

    def read(_days: int, _tz: str, *, read_id: str, **_rest: object) -> dict[str, object]:
        """Record the id of the read.

        Args:
            _days: Unused.
            _tz: Unused.
            read_id: The page's id.
            **_rest: Unused.

        Returns:
            An empty report.
        """
        seen.append(read_id)
        return {}

    monkeypatch.setattr(local_cli_usage_router, "read_token_usage", read)
    assert client.get("/local/cli-usage/tokens?read=r1").status_code == 200
    assert client.get("/local/cli-usage/tokens?since=2026-03-01&until=2026-03-10&read=r2").status_code == 200
    assert seen == ["r1", "r2"]
    assert client.get("/local/cli-usage/tokens/progress?read=r1").json() == step
    assert client.get("/local/cli-usage/tokens/progress?read=gone").json() is None
    monkeypatch.setattr(settings, "local_mode", False)
    assert client.get("/local/cli-usage/tokens/progress?read=r1").status_code == 404


def test_token_usage_route_is_404_outside_local_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hosted deployments never read local transcripts."""
    monkeypatch.setattr(settings, "local_mode", False)
    monkeypatch.setattr(local_cli_usage_router, "read_token_usage", lambda *_a, **_k: pytest.fail("read ran"))
    assert _client().get("/local/cli-usage/tokens").status_code == 404


def test_prewarm_route_passes_the_composer_options(monkeypatch: pytest.MonkeyPatch) -> None:
    """The prewarm route hands the draft's model, mode and options to the CLI spare."""
    monkeypatch.setattr(settings, "local_mode", True)
    seen: list[tuple[str, object, CliTurnSettings]] = []

    async def fake_prewarm(model: str, mode: object, turn: CliTurnSettings) -> bool:
        """Record one prewarm call.

        Args:
            model: The model.
            mode: The chat mode.
            turn: The turn settings.

        Returns:
            True: a spare is parked.
        """
        seen.append((model, mode, turn))
        return True

    monkeypatch.setattr(local_cli_usage_router, "prewarm_host_cli", fake_prewarm)
    body = {"model": "claude-opus-5-5", "reasoning_effort": "high", "fast_mode": True, "interaction_mode": "plan"}
    body["code_mode"] = True
    response = _client().post("/local/cli-usage/prewarm", json=body)
    assert response.status_code == 200
    assert response.json() == {"ready": True}
    [(model, _mode, turn)] = seen
    assert model == "claude-opus-5-5"
    assert (turn.effort, turn.fast_mode, turn.interaction_mode, turn.code_mode) == ("high", True, "plan", True)


def test_prewarm_route_refuses_an_unknown_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """A trust mode the app does not know gets a validation error and starts no CLI."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(local_cli_usage_router, "prewarm_host_cli", lambda *_a: pytest.fail("prewarm ran"))
    response = _client().post("/local/cli-usage/prewarm", json={"model": "m", "trust_mode": "nope"})
    assert response.status_code == 422


@pytest.mark.parametrize(
    ("cli", "provider_id"), [("claude", "claude-code"), ("codex", "codex-cli"), ("antigravity", "antigravity")]
)
@pytest.mark.parametrize("fails", [False, True])
def test_a_sign_out_stops_the_kept_processes_after_the_login_is_gone(
    cli: str, provider_id: str, fails: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every CLI's sign-out ends its kept processes, last and also when the sign-out fails.

    Antigravity's end before the sign-out too, because one that still runs could write its token file again.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    calls: list[str] = []

    def fake_sign_out(*_args: Any) -> dict[str, str]:
        """Record the sign-out, and fail when the test asks for it."""
        calls.append("sign_out")
        if fails:
            raise RuntimeError("no helper VM")
        return {"status": "signed_out"}

    async def fake_stop(provider: str) -> None:
        """Record one stop call."""
        calls.append(provider)

    monkeypatch.setattr(local_cli_usage_router.kept_clis, "stop_provider", fake_stop)
    monkeypatch.setattr(local_cli_usage_router, "sign_out_cli", fake_sign_out)
    with pytest.raises(RuntimeError) if fails else contextlib.nullcontext():
        assert _client().post(f"/local/cli-usage/{cli}/logout").status_code == 200
    assert calls == [*([provider_id] if cli == "antigravity" else []), "sign_out", provider_id]


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/local/cli-usage/updates"),
        ("POST", "/local/cli-usage/providers/fx/update"),
        ("GET", "/local/cli-usage/providers/fx/update"),
    ],
)
def test_update_routes_are_404_outside_local_mode(method: str, path: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Hosted deployments check and update nothing, and the schema does not show the routes."""
    monkeypatch.setattr(settings, "local_mode", False)
    for name in ("read_updates", "start_update", "read_update"):
        monkeypatch.setattr(cli_update, name, lambda *_a: pytest.fail("update code ran"))
    client = _client()
    assert client.request(method, path).status_code == 404
    app = client.app
    assert isinstance(app, FastAPI)
    assert not [route for route in app.openapi()["paths"] if "update" in route]


def test_update_routes_need_a_user(monkeypatch: pytest.MonkeyPatch) -> None:
    """A call with no sign-in starts no update."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(cli_update, "start_update", lambda *_a: pytest.fail("an update started"))
    client = _client()
    cast(FastAPI, client.app).dependency_overrides.clear()
    assert client.post("/local/cli-usage/providers/fx/update").status_code == 401


def test_update_routes_answer_in_local_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """The routes pass on the check, the start and the progress, and refuse an unknown id."""
    monkeypatch.setattr(settings, "local_mode", True)
    started: list[str] = []

    async def updates() -> list[dict[str, str]]:
        """Return one check.

        Returns:
            One entry.
        """
        return [{"id": "fx"}]

    async def start(provider_id: str) -> dict[str, str]:
        """Record the start.

        Args:
            provider_id: The provider.

        Returns:
            A running update.
        """
        started.append(provider_id)
        return {"status": "running"}

    monkeypatch.setattr(cli_update, "read_updates", updates)
    monkeypatch.setattr(cli_update, "start_update", start)
    client = _client()
    assert client.get("/local/cli-usage/updates").json() == {"updates": [{"id": "fx"}]}
    assert client.get("/local/cli-usage/providers/fx/update").json()["status"] == "idle"
    assert started == []
    assert client.post("/local/cli-usage/providers/fx/update").json() == {"status": "running"}
    assert started == ["fx"]
    assert client.post("/local/cli-usage/providers/nope/update").status_code == 404
    assert client.get("/local/cli-usage/providers/nope/update").status_code == 404


@pytest.mark.parametrize("state", ["ready", "broken", "off"])
def test_the_report_uses_the_prices_that_the_engine_keeps(monkeypatch: pytest.MonkeyPatch, state: str) -> None:
    """The user's own prices reach the report of one account, and an engine that is off or fails does not stop it."""
    monkeypatch.setattr(settings, "local_mode", True)
    asked: list[tuple[str, ...]] = []

    async def call(*method: str) -> dict[str, Any]:
        """Answer as the engine does."""
        asked.append(method)
        if state == "broken":
            raise T3EngineError("failed", "no answer")
        price = {"model": "m", "input": 1, "output": 2, "cacheRead": None, "cacheWrite": None}
        return {"prices": [price], "names": []}

    engine = SimpleNamespace(
        status=lambda: {"state": "off" if state == "off" else "ready"}, client=lambda: SimpleNamespace(call=call)
    )
    monkeypatch.setattr(local_cli_usage_router, "get_engine", lambda: engine)
    monkeypatch.setattr(
        local_cli_usage_router,
        "read_token_usage",
        lambda *_args, own, **_kwargs: {"own": [model for model, _rates in own.rates]},
    )
    answer = _client().get("/local/cli-usage/tokens?cli=codex&account=first")
    assert answer.json() == {"own": ["m"] if state == "ready" else []}
    assert asked == ([] if state == "off" else [("usage", "prices")])


def test_the_price_refresh_reads_new_prices_only_in_local_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """The route asks for new prices and returns their time; a hosted backend has no such route."""
    asked: list[bool] = []

    def rate_table(_state_dir: str, *, refresh: bool = False) -> RateTable:
        """Record the request and answer with an empty table."""
        asked.append(refresh)
        return RateTable({}, "cached", 1_000)

    monkeypatch.setattr(local_cli_usage_router, "rate_table", rate_table)
    monkeypatch.setattr(settings, "local_mode", False)
    assert _client().post("/local/cli-usage/prices/refresh").status_code == 404
    assert asked == []
    monkeypatch.setattr(settings, "local_mode", True)
    assert _client().post("/local/cli-usage/prices/refresh").json() == {
        "status": "cached",
        "fetched_at": "1970-01-01T00:00:01Z",
        "known_models": 0,
    }
    assert asked == [True]


def _engine_that(call: Callable[..., Awaitable[dict[str, Any]]]) -> SimpleNamespace:
    """Build a running chat engine.

    Args:
        call: Answers the engine's calls.

    Returns:
        The engine.
    """
    return SimpleNamespace(status=lambda: {"state": "ready"}, client=lambda: SimpleNamespace(call=call))


_ENGINE_PRICING = {"status": "fresh", "fetchedAt": "2027-01-01T00:00:00Z", "knownModels": 9}
_PAGE_PRICING = {"status": "fresh", "fetched_at": "2027-01-01T00:00:00Z", "known_models": 9}


def test_a_running_engine_gives_the_report_and_the_transcripts_stay_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """The report comes only from the engine, in the page's shape, with the accounts that the user has to allow."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(local_cli_usage_router, "read_token_usage", lambda *_a, **_k: pytest.fail("counted twice"))
    asked: list[Any] = []
    bucket = {
        "day": "2026-03-01",
        "hourStart": None,
        "provider": "claude",
        "model": "m",
        "totals": {
            "uncachedInputTokens": 1,
            "cachedInputTokens": 2,
            "cacheCreationTokens": 3,
            "outputTokens": 4,
            "reasoningTokens": 5,
        },
        "categoryCostUsd": {"input": 1, "cacheRead": 2, "cacheWrite": 3, "output": 4},
        "costUsd": 10,
        "cacheSavingsUsd": 1,
        "fastCostUsd": 0,
        "ultrafastCostUsd": 0,
        "speedPremiumUsd": 0,
        "costSource": "modelPriced",
        "records": 1,
        "unpricedRecords": 0,
        "unpricedTokens": 0,
        "sessions": 1,
    }
    source = {"provider": "claude", "status": "failed", "scannedFiles": 1, "malformedRecords": 2, "sessions": 3}
    request = {"account": "codex", "driver": "codex", "folders": ["/h/.codex"]}

    async def call(*method: Any) -> dict[str, Any]:
        """Answer as the engine does."""
        asked.append(method)
        return {
            "buckets": [bucket],
            "sources": [source, source],
            "pricing": _ENGINE_PRICING,
            "accessRequests": [request],
        }

    monkeypatch.setattr(local_cli_usage_router, "get_engine", lambda: _engine_that(call))
    report = _client().get("/local/cli-usage/tokens?since=2026-03-01&until=2026-03-10&tz=Asia/Jerusalem").json()
    assert asked == [
        (
            "usage",
            "summary",
            {"sinceDay": "2026-03-01", "untilDay": "2026-03-10", "timeZone": "Asia/Jerusalem", "resolution": "day"},
        )
    ]
    assert (report["days"], report["since_day"], report["until_day"]) == (10, "2026-03-01", "2026-03-10")
    row = report["buckets"][0]
    assert row["totals"]["reasoning_tokens"] == 5
    assert row["category_cost_usd"] == {"input": 1, "cache_read": 2, "cache_write": 3, "output": 4}
    assert (row["cost_usd"], row["cost_source"], row["hour_start"]) == (10, "modelPriced", None)
    assert report["sessions"] == {"claude": 6}
    assert report["sources"][0]["status"] == "partial"
    assert report["pricing"] == _PAGE_PRICING
    assert report["access_requests"] == [request]


def test_the_past_day_asks_the_engine_for_24_hour_slots(monkeypatch: pytest.MonkeyPatch) -> None:
    """The hourly window is exactly 24 hours, the longest that the engine takes, in the viewer's days."""
    asked: list[Any] = []

    async def call(*method: Any) -> dict[str, Any]:
        """Answer with an empty report."""
        asked.append(method[2])
        return {"buckets": [], "sources": [], "pricing": _ENGINE_PRICING, "accessRequests": []}

    now = int(datetime(2026, 3, 9, 23, 30, tzinfo=UTC).timestamp() * 1000)
    client = cast(T3Client, SimpleNamespace(call=call))
    report = asyncio.run(read_engine_usage(client, 1, "Asia/Jerusalem", now_ms=now))
    assert asked == [
        {
            "sinceDay": "2026-03-09",
            "untilDay": "2026-03-10",
            "timeZone": "Asia/Jerusalem",
            "resolution": "hour",
            "sinceTime": "2026-03-08T23:30:00.000Z",
            "untilTime": "2026-03-09T23:30:00.000Z",
        }
    ]
    assert (report["since"], report["resolution"]) == ("2026-03-08T23:30:00.000Z", "hour")
    asyncio.run(read_engine_usage(client, 7, "nowhere", now_ms=now))
    assert asked[1] == {"sinceDay": "2026-03-03", "untilDay": "2026-03-09", "timeZone": "UTC", "resolution": "day"}


def test_an_engine_that_fails_gives_an_error_and_no_other_numbers(monkeypatch: pytest.MonkeyPatch) -> None:
    """The page never mixes the engine's numbers with those of the transcripts."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(local_cli_usage_router, "read_token_usage", lambda *_a, **_k: pytest.fail("other numbers"))
    monkeypatch.setattr(local_cli_usage_router, "rate_table", lambda *_a, **_k: pytest.fail("other prices"))

    async def call(*_method: Any) -> dict[str, Any]:
        """Fail as the engine does."""
        raise T3EngineError("failed", "no answer")

    monkeypatch.setattr(local_cli_usage_router, "get_engine", lambda: _engine_that(call))
    assert _client().get("/local/cli-usage/tokens").status_code == 502
    assert _client().post("/local/cli-usage/prices/refresh").status_code == 502


def test_a_running_engine_refreshes_its_own_prices(monkeypatch: pytest.MonkeyPatch) -> None:
    """The refresh reaches the prices that the engine's report uses."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(local_cli_usage_router, "rate_table", lambda *_a, **_k: pytest.fail("other prices"))
    asked: list[Any] = []

    async def call(*method: Any) -> dict[str, Any]:
        """Answer with the new status."""
        asked.append(method)
        return _ENGINE_PRICING

    monkeypatch.setattr(local_cli_usage_router, "get_engine", lambda: _engine_that(call))
    assert _client().post("/local/cli-usage/prices/refresh").json() == _PAGE_PRICING
    assert asked == [("usage", "refreshRates")]


@pytest.mark.parametrize(
    ("row", "status"),
    [
        ({"installed": True, "signIn": "signed_in"}, "signed_in"),
        ({"installed": True, "signIn": "signed_out"}, "signed_out"),
        ({"installed": True, "signIn": "unknown"}, "error"),
        ({"installed": False, "signIn": "unknown"}, "not_installed"),
        (None, "error"),
    ],
)
def test_the_sign_in_of_an_engine_in_wsl_is_the_engines(
    monkeypatch: pytest.MonkeyPatch, row: dict[str, Any] | None, status: str
) -> None:
    """The status and the sign-out of a CLI never ask the CLI of Windows.

    Args:
        monkeypatch: The patcher.
        row: The engine's row of the CLI.
        status: The answer of the route.
    """
    signed_out: list[str] = []

    async def read_row(_client: Any, provider_id: str) -> dict[str, Any] | None:
        """Return the row of Codex."""
        assert provider_id == "codex-cli"
        return row

    async def sign_out(provider_id: str) -> None:
        """Record the sign-out, and refuse it with no row."""
        signed_out.append(provider_id)
        if row is None:
            raise local_cli_usage_router.cli_sign_out.SignOutError("no")

    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "engine_wsl_distro", "Ubuntu")
    monkeypatch.setattr(local_cli_usage_router, "get_engine", lambda: SimpleNamespace(client=lambda: None))
    monkeypatch.setattr(local_cli_usage_router.engine_accounts, "read_row", read_row)
    monkeypatch.setattr(local_cli_usage_router.cli_sign_out, "sign_out", sign_out)
    monkeypatch.setattr(cli_session, "login_folder_state", lambda *_a, **_k: pytest.fail("Windows was asked"))
    monkeypatch.setattr(cli_session, "sign_out_state", lambda *_a, **_k: pytest.fail("Windows was signed out"))
    client = _client()
    assert client.get("/local/cli-usage/codex/login-folder").json() == {"status": status}
    assert client.post("/local/cli-usage/codex/logout").json() == {"status": "signed_out" if row else "error"}
    assert signed_out == ["codex-cli"]


def test_an_engine_in_wsl_never_gives_way_to_the_cli_data_of_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without the engine there are no token counts, one account is refused, and no CLI of Windows starts early."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "engine_wsl_distro", "Ubuntu")
    monkeypatch.setattr(local_cli_usage_router, "read_token_usage", lambda *_a, **_k: pytest.fail("Windows was read"))
    monkeypatch.setattr(local_cli_usage_router, "prewarm_host_cli", lambda *_a: pytest.fail("Windows started"))
    state = {"state": "starting"}
    monkeypatch.setattr(local_cli_usage_router, "get_engine", lambda: SimpleNamespace(status=lambda: state))
    client = _client()
    assert client.get("/local/cli-usage/tokens").status_code == 503
    assert client.get("/local/cli-usage/tokens?cli=codex&account=first").status_code == 501
    assert client.post("/local/cli-usage/prewarm", json={"model": "m"}).json() == {"ready": False}
