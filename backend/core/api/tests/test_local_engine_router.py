"""The ``/local/engine`` routes over a fake engine process, and one full turn with the real engine."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import uuid
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from ...config import settings
from ...local.picked_folders import PICKED_FOLDERS_FILE
from ...local.t3 import engine as engine_mod
from ...local.t3.engine import T3Engine
from ...local.t3.tests.conftest import engine_data, noted
from ..app import SSEFriendlyGZipMiddleware
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import local_engine as router_mod
from ..routers.local_engine import create_local_engine_router

__all__ = ["engine_data", "noted"]

_USER = "me@example.com"
_ORIGIN = "http://localhost:3000"
# The folder of the adapter with its built chat server. The real engine cannot run without it.
_REAL_ENGINE = os.environ.get("SKYNET_ENGINE_TEST_ADAPTER", "")
Noted = Callable[[str], list[dict[str, Any]]]

# The real app with its lifespan and stop signal. Only the engine process, the database and the worker are fake.
_SERVER = """
import os, sys
from unittest.mock import patch
import uvicorn
from core.api.app import create_app
from core.api.auth import AuthenticatedUser, get_authenticated_user
from core.api.tests.test_app_integration import _make_mock_job_store, _make_mock_worker
from core.config import settings
from core.registry import ServiceRegistry

settings.local_mode = sys.argv[2] == "local"
settings.local_user_email = "u"
settings.worker_enabled = False
entry = "core/local/t3/tests/fake_engine.py"
settings.engine_node, settings.engine_entry, settings.engine_t3_entry = sys.executable, entry, entry
settings.engine_data_dir = sys.argv[3]
with (
    patch("core.api.app.get_job_store", return_value=_make_mock_job_store()),
    patch("core.api.app.get_worker", return_value=_make_mock_worker()),
    patch("core.local.t3.engine.cli_env", lambda: {"PATH": os.environ["PATH"]}),
    patch("core.local.t3.engine.accounts.sync"),
    patch("core.local.t3.engine.keep_awake.sync"),
):
    app = create_app(registry=ServiceRegistry())
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username="u", role="user", groups=())
    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
"""


@asynccontextmanager
async def _served(
    engine: T3Engine, monkeypatch: pytest.MonkeyPatch, user: str = _USER
) -> AsyncGenerator[httpx.AsyncClient]:
    """Serve the routes on a real port, because a test client holds a stream back until its end.

    Args:
        engine: The engine of the routes.
        monkeypatch: Pytest's patcher.
        user: The signed-in caller.

    Yields:
        A client that sends the headers of a browser page.
    """
    monkeypatch.setattr(settings, "local_user_email", "Me@example.com")
    monkeypatch.setattr(router_mod, "get_engine", lambda: engine)
    app = FastAPI()
    app.add_middleware(SSEFriendlyGZipMiddleware, minimum_size=1)
    app.include_router(create_local_engine_router())
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(username=user, role="user", groups=())

    @app.exception_handler(DomainError)
    async def _domain_error(_request: Any, error: DomainError) -> JSONResponse:
        """Answer with the error's code.

        Args:
            _request: The request.
            error: The error.

        Returns:
            The answer.
        """
        return JSONResponse({"code": error.code}, status_code=error.status_code)

    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="error", timeout_graceful_shutdown=1))
    task = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(10):
            while not server.started:  # noqa: ASYNC110 -- the server gives no event
                await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        headers = {"Origin": _ORIGIN, "Authorization": "Bearer browser-token"}
        async with httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}/local/engine", headers=headers, timeout=30, trust_env=False
        ) as client:
            yield client
    finally:
        server.should_exit = True
        await task


async def _ready(engine: T3Engine, seconds: float = 20) -> None:
    """Start the engine and wait for it.

    Args:
        engine: The engine.
        seconds: The longest wait.
    """
    await engine.start()
    async with asyncio.timeout(seconds):
        while engine.status()["state"] != "ready":  # noqa: ASYNC110 -- the state has no event
            await asyncio.sleep(0.02)


@pytest.fixture
async def api(
    engine_data: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncGenerator[httpx.AsyncClient, None]:
    """Serve the routes over the fake engine.

    Args:
        engine_data: The data folder of the engine.
        tmp_path: The test's folder.
        monkeypatch: Pytest's patcher.

    Yields:
        The page's client.
    """
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    (tmp_path / "project").mkdir()
    (tmp_path / PICKED_FOLDERS_FILE).write_text(json.dumps([str(tmp_path / "project")]))
    engine = T3Engine()
    await _ready(engine)
    async with _served(engine, monkeypatch) as client:
        yield client
    await engine.stop()


async def test_a_call_gives_the_result_or_the_engines_own_error(api: httpx.AsyncClient) -> None:
    """A result comes back as it is, and an error keeps its status, code and reason."""
    assert (await api.get("/status")).json() == {"state": "ready", "message": None}
    done = await api.post("/v1/threads/rename", json={"args": ["c1", "New"]})
    assert done.json() == {"result": {"path": "/v1/threads/rename", "args": ["c1", "New"]}}
    refused = await api.post("/v1/turns/stop", json={"args": ["c1"]})
    assert refused.status_code == 409
    assert refused.json() == {"code": "refused", "message": "No turn.", "reason": "idle"}


async def test_a_used_reset_ends_the_saved_limit_of_its_account(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine used the reset, so Skynet's own mark of that account goes too. Without a reset, the mark stays."""
    forgotten = []
    monkeypatch.setattr(router_mod.accounts, "limits_reset", forgotten.append)
    used = await api.post("/v1/usage/redeemReset", json={"args": ["claudeAgent", "grant"]})
    assert used.json() == {"result": {"outcome": "reset", "warning": None}}
    none_left = await api.post("/v1/usage/redeemReset", json={"args": ["codex"]})
    assert none_left.json()["result"]["outcome"] == "noCredit"
    assert forgotten == ["claudeAgent"]


async def test_the_policy_of_the_computer_is_read_only(api: httpx.AsyncClient) -> None:
    """The app can read what an organization locked, but it has no call that changes it."""
    answer = await api.post("/v1/managedPolicy/get", json={"args": []})
    assert answer.json() == {"result": {"path": "/v1/managedPolicy/get", "args": []}}
    assert (await api.post("/v1/managedPolicy/set", json={"args": [{}]})).status_code == 404


@pytest.mark.parametrize("method", ["failures", "signIn", "signInFinished"])
async def test_the_sign_in_of_a_clis_own_server_reaches_the_engine(api: httpx.AsyncClient, method: str) -> None:
    """The browser reads the failures and signs in, but never sees a chat's own tool server."""
    answer = await api.post(f"/v1/mcp/{method}", json={"args": []})
    assert answer.status_code == 200
    assert answer.json()["result"]["path"].endswith(f"/mcp/{method}")


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("setDone", ["c1", True]),
        ("snooze", ["c1"]),
        ("setGroup", ["c1", "Launch"]),
        ("setTag", ["c1", "later", False]),
        ("settings", []),
        ("changeSettings", [{"doneAfterDays": None}]),
    ],
)
async def test_the_organise_calls_reach_the_engine(api: httpx.AsyncClient, method: str, args: list[object]) -> None:
    """Each call that organises the chat list goes to the engine with its arguments."""
    answer = await api.post(f"/v1/organise/{method}", json={"args": args})
    assert answer.json() == {"result": {"path": f"/v1/organise/{method}", "args": args}}


@pytest.mark.parametrize(
    ("path", "args"),
    [
        ("textGeneration/get", []),
        ("textGeneration/set", [{"account": "codex", "model": "small"}]),
        ("threads/regenerateTitle", ["c1"]),
    ],
)
async def test_the_title_calls_reach_the_engine(api: httpx.AsyncClient, path: str, args: list[object]) -> None:
    """The model for titles and a new title go to the engine with their arguments."""
    answer = await api.post(f"/v1/{path}", json={"args": args})
    assert answer.json() == {"result": {"path": f"/v1/{path}", "args": args}}


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("diagnostics/read", []),
        ("diagnostics/read", [True]),
        ("diagnostics/stopProcess", [4242, "2026-12-01T09:08:07.000Z"]),
        ("diagnostics/openLogs", []),
        ("wrapped/read", ["Asia/Jerusalem"]),
        ("handoff/linked", []),
        ("handoff/options", ["c1"]),
        ("handoff/start", ["c1", "env-2"]),
        ("handoff/start", ["c1", "env-2", "p1"]),
        ("handoff/retry", ["c1"]),
        ("handoff/cancel", ["c1"]),
        ("homeWidgets/track", [{"kind": "new", "chatId": "c1", "request": "My open pull requests"}]),
        ("homeWidgets/track", [{"kind": "changing", "chatId": "c1", "request": "Add a bar", "widgetId": "w1"}]),
        ("homeWidgets/refresh", ["w1", "c1", "Read the data again."]),
        ("homeWidgets/dismiss", ["r1"]),
        ("homeWidgets/remove", ["w1"]),
    ],
)
async def test_diagnostics_and_the_year_reach_the_engine(
    api: httpx.AsyncClient, method: str, args: list[object]
) -> None:
    """Each call goes to the engine with its arguments."""
    answer = await api.post(f"/v1/{method}", json={"args": args})
    assert answer.json() == {"result": {"path": f"/v1/{method}", "args": args}}


_PULL = {"project": "p", "host": "github.com", "repository": "acme/demo", "number": 7}


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("pullReviews/list", []),
        ("pullReviews/locate", ["https://github.com/acme/demo/pull/7", None]),
        ("pullReviews/get", [_PULL, True]),
        ("pullReviews/merge", [_PULL, {"method": "squash", "head": "abc"}]),
        ("pullReviews/run", [_PULL, {"action": "close", "head": None}]),
        ("pullReviews/comment", [_PULL, "Thanks"]),
        ("pullReviews/reply", [_PULL, "T_1", "Yes"]),
        ("pullReviews/setResolved", [_PULL, "T_1", True]),
        ("pullReviews/setViewed", [_PULL, "a.txt", True]),
        ("pullReviews/submitReview", [_PULL, {"body": "", "comments": [{"path": "a.txt", "body": "Here"}]}]),
        ("reviewGuides/get", [_PULL]),
        ("reviewGuides/write", [_PULL]),
        ("reviewGuides/settings", []),
        ("reviewGuides/changeSettings", [{"enabled": True}]),
    ],
)
async def test_the_pull_request_calls_reach_the_engine(api: httpx.AsyncClient, method: str, args: list[object]) -> None:
    """Each call goes to the engine with its arguments."""
    answer = await api.post(f"/v1/{method}", json={"args": args})
    assert answer.json() == {"result": {"path": f"/v1/{method}", "args": args}}


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("pullReviews/list", [1]),
        ("pullReviews/locate", [""]),
        ("pullReviews/get", [{**_PULL, "number": True}]),
        ("pullReviews/get", [{**_PULL, "number": 0}]),
        ("pullReviews/get", [{**_PULL, "host": None}]),
        ("pullReviews/merge", [_PULL]),
        ("pullReviews/run", ["acme/demo#7", {"action": "close"}]),
        ("pullReviews/comment", [_PULL, "  "]),
        ("pullReviews/comment", [_PULL, "a" * 65_537]),
        ("pullReviews/setViewed", [_PULL, "a.txt", "yes"]),
        ("pullReviews/submitReview", [_PULL, {"body": "", "comments": [{"path": "", "body": "Here"}]}]),
        ("reviewGuides/write", []),
        ("reviewGuides/changeSettings", ["on"]),
    ],
)
async def test_wrong_pull_request_arguments_stop_in_the_backend(
    api: httpx.AsyncClient, noted: Noted, method: str, args: list[object]
) -> None:
    """A change with a wrong address or text never reaches the engine, and so never reaches GitHub."""
    answer = await api.post(f"/v1/{method}", json={"args": args})
    assert answer.status_code == 400
    assert answer.json()["code"] == "invalid"
    assert noted("requests") == []


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("diagnostics/read", ["yes"]),
        ("diagnostics/stopProcess", [4242]),
        ("diagnostics/stopProcess", [True, "2026-12-01T09:08:07.000Z"]),
        ("diagnostics/stopProcess", [-1, "2026-12-01T09:08:07.000Z"]),
        ("diagnostics/stopProcess", [1, "2026-12-01T09:08:07.000Z"]),
        ("diagnostics/stopProcess", [4242, "now"]),
        ("diagnostics/openLogs", ["/etc"]),
        ("wrapped/read", []),
        ("wrapped/read", ["../../etc/passwd"]),
        ("wrapped/read", ["Mars/Base"]),
        ("handoff/linked", ["c1"]),
        ("handoff/options", []),
        ("handoff/start", ["c1"]),
        ("handoff/start", ["c1", ""]),
        ("handoff/start", ["c1", "env-2", None]),
        ("handoff/cancel", [{"id": "c1"}]),
        ("homeWidgets/track", [{"kind": "new", "chatId": "c1", "request": " "}]),
        ("homeWidgets/track", [{"kind": "new", "chatId": "c1", "request": "x", "widgetId": "w1"}]),
        ("homeWidgets/track", [{"kind": "changing", "chatId": "c1", "request": "x"}]),
        ("homeWidgets/refresh", ["w1", "c1", "x" * 20_001]),
        ("homeWidgets/remove", ["w" * 201]),
    ],
)
async def test_wrong_diagnostics_arguments_stop_in_the_backend(
    api: httpx.AsyncClient, noted: Noted, method: str, args: list[object]
) -> None:
    """A process id or a time zone that cannot be real never reaches the engine."""
    answer = await api.post(f"/v1/{method}", json={"args": args})
    assert answer.status_code == 400
    assert answer.json()["code"] == "invalid"
    assert f"/v1/{method}" not in [request["path"] for request in noted("requests")]


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("workflows/enabled", [True]),
        ("workflows/run", ["run-1"]),
        ("workflows/runOfChat", ["chat-1"]),
        ("workflows/answer", ["run-1", "ship", "yes"]),
        ("workflows/answer", ["run-1", "ship", "no", "Not today"]),
        ("workflows/resume", ["run-1"]),
        ("workflows/cancel", ["run-1"]),
        ("workflows/files", []),
        ("workflows/saveFile", ["review.ts", ""]),
        ("workflows/deleteFile", ["review.ts"]),
    ],
)
async def test_the_workflow_calls_reach_the_engine(
    api: httpx.AsyncClient, method: str, args: list[object]
) -> None:
    """The page can use each workflow call, and the engine gets the same arguments."""
    answer = await api.post(f"/v1/{method}", json={"args": args})
    assert answer.json() == {"result": {"path": f"/v1/{method}", "args": args}}


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("workflows/enabled", ["yes"]),
        ("workflows/run", [""]),
        ("workflows/answer", ["run-1", "ship"]),
        ("workflows/answer", ["run-1", "ship", "no", 4]),
        ("workflows/saveFile", ["../review.ts", ""]),
        ("workflows/saveFile", ["review.ts\n", ""]),
        ("workflows/saveFile", ["review.cts", ""]),
        ("workflows/saveFile", ["review.ts", "x" * 400_001]),
        ("workflows/deleteFile", ["/etc/hosts.js"]),
    ],
)
async def test_wrong_workflow_arguments_stop_in_the_backend(
    api: httpx.AsyncClient, noted: Noted, method: str, args: list[object]
) -> None:
    """A path in the place of a file name never reaches the engine."""
    answer = await api.post(f"/v1/{method}", json={"args": args})
    assert answer.status_code == 400
    assert answer.json()["code"] == "invalid"
    assert f"/v1/{method}" not in [request["path"] for request in noted("requests")]


@pytest.mark.parametrize(
    "method",
    [
        "threads/create",
        "threads/fork",
        "turns/send",
        "mcp/register",
        "mcp/unregister",
        "mcp/serverName",
        "keepAwake/set",
        "slashCommands/list",
        "providers/startUpdate",
        "providers/updateState",
        "providers/setOrder",
        "mcpScope/get",
        "import/used",
        "storage/database",
        "a/b",
        "session/x",
    ],
)
async def test_a_method_outside_the_list_never_reaches_the_engine(
    api: httpx.AsyncClient, noted: Noted, method: str
) -> None:
    """The methods that carry a tool server, the ones only for the backend, and unknown ones stop in the backend."""
    answer = await api.post(f"/v1/{method}", json={"args": []})
    assert answer.status_code == 404
    assert answer.json()["code"] == "not_found"
    assert noted("requests") == []


async def test_a_stream_flushes_each_line_and_reports_a_late_error(api: httpx.AsyncClient) -> None:
    """The first line arrives while the stream is open, and an error after it is the last line."""
    async with asyncio.timeout(5), api.stream("POST", "/v1/threads/watch", json={"args": []}) as answer:
        assert answer.headers["content-type"].startswith("application/x-ndjson")
        assert "content-encoding" not in answer.headers
        assert json.loads(await anext(answer.aiter_lines())) == {"type": "value", "value": []}
    broken = await api.post("/v1/stream/open", json={"args": ["broken"]})
    assert [json.loads(line) for line in broken.text.splitlines()] == [
        {"type": "connection"},
        {"type": "error", "error": {"code": "refused", "message": "Bad.", "reason": None}},
    ]


async def test_an_error_before_the_first_line_keeps_its_status(api: httpx.AsyncClient) -> None:
    """A stream that does not open is a normal error answer."""
    missing = await api.post("/v1/stream/open", json={"args": ["missing"]})
    assert (missing.status_code, missing.json()["reason"]) == (404, "gone")
    assert (await api.post("/v1/stream/open", json={"args": []})).status_code == 400


async def test_a_quiet_stream_gets_heartbeats(api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """A closed page shows only on a write, so a quiet stream still sends lines."""
    monkeypatch.setattr(router_mod, "_HEARTBEAT_SECONDS", 0.05)
    async with asyncio.timeout(5), api.stream("POST", "/v1/threads/watch", json={"args": []}) as answer:
        lines = answer.aiter_lines()
        await anext(lines)
        assert json.loads(await anext(lines)) == {"type": "heartbeat"}
        assert json.loads(await anext(lines)) == {"type": "heartbeat"}


async def test_a_session_takes_only_its_own_actions(api: httpx.AsyncClient, noted: Noted) -> None:
    """The id from the first line works, and an id or action cannot leave the session path."""
    async with asyncio.timeout(5), api.stream("POST", "/v1/providers/signIn", json={"args": ["work"]}) as answer:
        session = json.loads(await anext(answer.aiter_lines()))["id"]
        assert (await api.post(f"/sessions/{session}/reply", json={"args": [{"confirm": True}]})).status_code == 200
    assert noted("requests")[-1]["path"] == "/v1/session/s-1/reply"
    count = len(noted("requests"))
    assert (await api.post("/sessions/s-1/detach", json={"args": []})).status_code == 422
    assert (await api.post("/sessions/..%2Fthreads/close", json={"args": []})).status_code in {404, 422}
    assert len(noted("requests")) == count


async def test_no_header_of_the_browser_reaches_the_engine(api: httpx.AsyncClient, noted: Noted) -> None:
    """The engine sees neither the page's origin nor its token, and the page never sees the engine's token."""
    answers = [
        await api.get("/status"),
        await api.post("/v1/threads/list", json={"args": []}),
        await api.post("/v1/stream/open", json={"args": ["broken"]}),
        await api.post("/v1/stream/open", json={"args": ["missing"]}),
    ]
    token = noted("starts")[0]["settings"]["token"]
    for answer in answers:
        assert token not in answer.text + str(answer.headers)
    for request in noted("requests"):
        headers = {name.lower(): value for name, value in request["headers"].items()}
        assert "origin" not in headers
        assert headers["authorization"] == f"Bearer {token}"
        assert "browser-token" not in str(request)


async def test_a_device_call_names_one_device(api: httpx.AsyncClient, noted: Noted) -> None:
    """A device call reaches the engine, and an id that a tool could read as an option stops in the backend."""
    target = {"chatId": "c1", "deviceId": "adb-1A2._adb-tls-connect._tcp", "platform": "android"}
    for method in ("start", "stop", "picture"):
        answer = await api.post(f"/v1/devices/{method}", json={"args": [target]})
        assert answer.json() == {"result": {"path": f"/v1/devices/{method}", "args": [target]}}
    for method, args in (("watch", []), ("openScreen", [target])):
        async with asyncio.timeout(5), api.stream("POST", f"/v1/devices/{method}", json={"args": args}) as opened:
            assert opened.status_code == 200
            await anext(opened.aiter_lines())
    requests = noted("requests")
    assert [request["path"] for request in requests][-2:] == ["/v1/watch/devices", "/v1/devices/openScreen"]
    ids = ("-s", "a;b", "", 7, "a" * 300)
    wrong: list[Any] = [[], ["A"], [{**target, "platform": "web"}], *([{**target, "deviceId": value}] for value in ids)]
    for args in wrong:
        for method in ("start", "stop", "picture", "openScreen"):
            answer = await api.post(f"/v1/devices/{method}", json={"args": args})
            assert (answer.status_code, answer.json()["code"]) == (400, "invalid"), (method, args)
    assert len(noted("requests")) == len(requests)


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("setNetworkAccess", [True]),
        ("setTailscale", [{"enabled": True, "port": 8443}]),
        ("setTailscale", [{"enabled": False}]),
        ("createLink", [{"address": "http://192.0.2.7:48140"}]),
        ("createLink", [{"address": "https://mac.example.ts.net", "label": "טלפון"}]),
        ("cancelLink", ["l1"]),
        ("revokeDevice", ["d1"]),
        ("revokeAllDevices", []),
    ],
)
async def test_the_phone_access_calls_reach_the_engine(
    api: httpx.AsyncClient, method: str, args: list[object]
) -> None:
    """Each call of the phone section goes to the engine with its arguments."""
    answer = await api.post(f"/v1/phoneAccess/{method}", json={"args": args})
    assert answer.json() == {"result": {"path": f"/v1/phoneAccess/{method}", "args": args}}


async def test_the_phone_access_state_streams(api: httpx.AsyncClient, noted: Noted) -> None:
    """The phone section follows the engine's own state."""
    async with asyncio.timeout(5), api.stream("POST", "/v1/phoneAccess/watch", json={"args": []}) as opened:
        assert opened.status_code == 200
        await anext(opened.aiter_lines())
    assert noted("requests")[-1]["path"] == "/v1/watch/phoneAccess"


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("setNetworkAccess", []),
        ("setNetworkAccess", ["true"]),
        ("setNetworkAccess", [1]),
        ("setTailscale", [True]),
        ("setTailscale", [{"port": 443}]),
        ("setTailscale", [{"enabled": True, "port": 0}]),
        ("setTailscale", [{"enabled": True, "port": 65536}]),
        ("setTailscale", [{"enabled": True, "port": True}]),
        ("setTailscale", [{"enabled": True, "path": "/"}]),
        ("createLink", []),
        ("createLink", [{"address": "file:///etc/hosts"}]),
        ("createLink", [{"address": "http://"}]),
        ("createLink", [{"address": "http://[1"}]),
        ("createLink", [{"address": "http://192.0.2.7", "label": "a" * 300}]),
        ("cancelLink", [""]),
        ("revokeDevice", [7]),
        ("revokeAllDevices", ["d1"]),
    ],
)
async def test_wrong_phone_access_calls_stop_in_the_backend(
    api: httpx.AsyncClient, noted: Noted, method: str, args: list[object]
) -> None:
    """A value that does not fit never reaches the switch that opens the network."""
    answer = await api.post(f"/v1/phoneAccess/{method}", json={"args": args})
    assert (answer.status_code, answer.json()["code"]) == (400, "invalid")
    assert not [request for request in noted("requests") if "phoneAccess" in request["path"]]


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("list", [{"scope": "all", "state": "open", "sort": "updated", "query": "חיפוש"}]),
        ("get", ["i1", True]),
        ("olderComments", ["i1", "next"]),
        ("choices", ["i1"]),
        ("create", [{"repository": "p1", "title": "A title", "body": ""}]),
        ("edit", ["i1", {"title": "A title", "body": "Text"}]),
        ("comment", ["i1", "Text"]),
        ("setState", ["i1", "closed"]),
        ("setLabels", ["i1", ["bug"]]),
        ("setAssignees", ["i1", []]),
        ("states", [["i1", "i2"]]),
        ("link", ["c1", "i1"]),
        ("unlink", ["c1", "i1"]),
        ("templates", ["p1"]),
        ("react", ["i1", {"content": "heart", "on": True}]),
        ("react", ["i1", {"comment": "r1", "content": "eyes", "on": False}]),
    ],
)
async def test_the_issue_calls_reach_the_engine(api: httpx.AsyncClient, method: str, args: list[object]) -> None:
    """Each call of the issues page goes to the engine with its arguments."""
    answer = await api.post(f"/v1/issues/{method}", json={"args": args})
    assert answer.json() == {"result": {"path": f"/v1/issues/{method}", "args": args}}


async def test_wrong_reactions_stop_in_the_backend(api: httpx.AsyncClient, noted: Noted) -> None:
    """Only the eight known reactions go to the engine, with an issue and a direction."""
    wrong: list[Any] = [[], ["i1"], ["i1", {"content": "party", "on": True}], ["i1", {"content": "heart"}]]
    wrong += [["", {"content": "heart", "on": True}], ["i1", {"content": "heart", "on": True, "comment": 7}]]
    for args in wrong:
        answer = await api.post("/v1/issues/react", json={"args": args})
        assert (answer.status_code, answer.json()["code"]) == (400, "invalid"), args
    assert noted("requests") == []


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("list", []),
        ("connect", [{"tracker": "linear", "key": "a-typed-key"}]),
        ("connect", [{"tracker": "jira", "accountId": "a2", "key": "k", "fields": {"site": "acme.example"}}]),
        ("connect", [{"tracker": "linear", "add": True, "key": "k"}]),
        ("disconnect", [{"tracker": "linear"}]),
        ("bind", [{"folder": "p1", "tracker": "linear", "scopes": ["APP", "WEB"]}]),
        ("bind", [{"folder": "p1", "tracker": "linear", "accountId": "a2", "scopes": []}]),
    ],
)
async def test_the_tracker_calls_reach_the_engine(api: httpx.AsyncClient, method: str, args: list[object]) -> None:
    """Each call of the tracker settings goes to the engine with its arguments."""
    answer = await api.post(f"/v1/issueTrackers/{method}", json={"args": args})
    assert answer.json() == {"result": {"path": f"/v1/issueTrackers/{method}", "args": args}}


@pytest.mark.parametrize(
    ("method", "change"),
    [
        ("connect", {"key": "typed-secret " * 400}),
        ("connect", {"key": ["typed-secret"]}),
        ("connect", {"key": "typed-secret", "fields": {"site": 7}}),
        ("connect", {"key": "typed-secret", "url": "https://other.example"}),
        ("disconnect", {"key": "typed-secret"}),
        ("bind", {"folder": "p1", "scopes": ["typed-secret"] * 252}),
        ("bind", {"folder": "", "scopes": []}),
        ("read", {"key": "typed-secret"}),
    ],
)
async def test_a_wrong_tracker_call_stops_and_never_repeats_the_key(
    api: httpx.AsyncClient, noted: Noted, caplog: pytest.LogCaptureFixture, method: str, change: dict[str, object]
) -> None:
    """The engine gets nothing, and neither the answer nor the log holds what the user typed."""
    caplog.set_level("DEBUG")
    answer = await api.post(f"/v1/issueTrackers/{method}", json={"args": [{"tracker": "linear", **change}]})
    assert answer.status_code >= 400
    assert "typed-secret" not in answer.text + caplog.text
    assert noted("requests") == []


async def test_the_issue_links_of_a_chat_are_a_stream(api: httpx.AsyncClient, noted: Noted) -> None:
    """The links of one chat come as lines, and an unknown issues method does not reach the engine."""
    async with asyncio.timeout(5), api.stream("POST", "/v1/issues/watchLinks", json={"args": ["c1"]}) as answer:
        assert answer.status_code == 200
        await anext(answer.aiter_lines())
    assert (await api.post("/v1/issues/delete", json={"args": ["i1"]})).status_code >= 400
    assert [request["path"] for request in noted("requests")] == ["/v1/watch/issues/c1"]


async def test_a_git_call_names_one_repository_of_the_chat(api: httpx.AsyncClient, noted: Noted) -> None:
    """The repository is one escaped part of the path, and a path out of the folder stops in the backend."""

    async def first_line(method: str, args: list[Any]) -> None:
        async with asyncio.timeout(5), api.stream("POST", f"/v1/git/{method}", json={"args": args}) as answer:
            assert answer.status_code == 200
            await anext(answer.aiter_lines())

    await first_line("watchStatus", ["c1"])
    await first_line("watchStatus", ["c1", "libs/מודול"])
    await first_line("watchRepositories", ["c1"])
    await first_line("run", [{"chatId": "c1", "action": "commit", "repository": "libs/a"}])
    requests = noted("requests")
    assert [request["path"] for request in requests] == [
        "/v1/watch/git/c1",
        "/v1/watch/git/c1/libs%2F%D7%9E%D7%95%D7%93%D7%95%D7%9C",
        "/v1/watch/repositories/c1",
        "/v1/git/run",
    ]
    assert json.loads(requests[-1]["body"])[0]["repository"] == "libs/a"
    for repository in ("..", "../other", "/etc", "libs/../../x", "libs//a", "a\0b", "a" * 5000, 7, ["libs"]):
        for method, args in (("watchStatus", ["c1", repository]), ("run", [{"chatId": "c1", "repository": repository}])):
            answer = await api.post(f"/v1/git/{method}", json={"args": args})
            assert (answer.status_code, answer.json()["code"]) == (400, "invalid"), (method, repository)
    assert len(noted("requests")) == 4


async def test_a_folder_must_be_a_picked_one(api: httpx.AsyncClient, noted: Noted, tmp_path: Path) -> None:
    """The page cannot send a CLI into a folder that the user did not open in the app."""
    assert (await api.post("/v1/worktrees/listRefs", json={"args": [str(tmp_path / "project")]})).status_code == 200
    count = len(noted("requests"))
    turn = {
        "chatId": "c1", "messageId": "m1", "text": "Hi", "title": "Hi", "permissionMode": "approval-required",
        "model": {"account": "codex", "model": "default"},
    }  # fmt: skip
    outside = {"type": "existing-worktree", "path": str(tmp_path)}
    answers = [
        await api.post("/v1/worktrees/listRefs", json={"args": [str(tmp_path)]}),
        await api.post("/v1/worktrees/create", json={"args": [{"folder": str(tmp_path), "baseRef": "main"}]}),
        await api.post("/v1/worktrees/create", json={"args": []}),
        await api.post("/v1/pullRequests/resolve", json={"args": [str(tmp_path), "1"]}),
        await api.post("/v1/pullRequests/prepare", json={"args": [{"folder": str(tmp_path), "reference": "1"}]}),
        await api.post("/v1/mcpScope/setFolder", json={"args": [str(tmp_path), {"notes": False}]}),
        await api.post(
            "/mcp-servers", json={"account": "codex", "permissionMode": "approval-required", "folder": str(tmp_path)}
        ),
        await api.post("/turns", json={**turn, "folder": str(tmp_path)}),
        await api.post("/turns", json={**turn, "folder": str(tmp_path / "project"), "workspace": outside}),
    ]
    assert [(answer.status_code, answer.json()["code"]) for answer in answers] == [(403, "local.folder_not_picked")] * 9
    assert len(noted("requests")) == count


async def test_a_turn_and_a_fork_go_through_the_tools_of_skynet(
    api: httpx.AsyncClient, noted: Noted, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn becomes an ``EngineTurn``, and a fork gets the tool server of the new chat."""
    sent: list[Any] = []

    async def start_turn(user_id: str, turn: Any) -> str:
        """Record the turn.

        Args:
            user_id: The caller.
            turn: The turn.

        Returns:
            The chat id.
        """
        sent.append((user_id, turn))
        return turn.chat_id

    async def tool_server_for(chat_id: str, user_id: str) -> dict[str, str]:
        """Give a tool server that shows its chat.

        Args:
            chat_id: The chat.
            user_id: The caller.

        Returns:
            The server.
        """
        return {"url": f"http://tools/{chat_id}", "token": user_id}

    monkeypatch.setattr(router_mod, "EngineTurn", SimpleNamespace)
    monkeypatch.setattr(router_mod, "start_turn", start_turn)
    monkeypatch.setattr(router_mod, "tool_server_for", tool_server_for)
    turn = {
        "chatId": "c1", "messageId": "m1", "text": "Hi", "title": "Hi", "permissionMode": "auto",
        "model": {"account": "codex", "model": "default"}, "folder": str(tmp_path / "project"),
        "attachments": [{"name": "a.txt", "mimeType": "text/plain", "data": "aGk="}], "unattended": True,
    }  # fmt: skip
    assert (await api.post("/turns", json=turn)).json() == {"chatId": "c1"}
    ((user, got),) = sent
    assert (user, got.permission_mode, got.unattended) == (_USER, "auto", False)
    assert got.attachments == turn["attachments"]
    fork = await api.post("/fork", json={"chatId": "c1", "newChatId": "c2", "afterTurnId": "t1", "sideChat": True})
    assert fork.status_code == 200
    assert json.loads(noted("requests")[-1]["body"]) == [
        {
            "chatId": "c1",
            "newChatId": "c2",
            "afterTurnId": "t1",
            "sideChat": True,
            "toolServer": {"url": "http://tools/c2", "token": _USER},
        }
    ]


async def test_a_second_user_and_a_hosted_backend_are_refused(
    engine_data: Path, noted: Noted, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another account gets 403 on every route, and outside local mode the routes do not exist."""
    engine = T3Engine()
    await _ready(engine)
    calls = [
        ("GET", "/status", None),
        ("POST", "/v1/threads/list", {"args": []}),
        ("POST", "/v1/threads/watch", {"args": []}),
        ("POST", "/sessions/s-1/close", {"args": []}),
        ("POST", "/turns", {}),
        ("POST", "/fork", {}),
        ("POST", "/mcp-servers", {}),
    ]
    for user, local_mode, status in (("other@example.com", True, 403), (_USER, False, 404)):
        monkeypatch.setattr(settings, "local_mode", local_mode)
        async with _served(engine, monkeypatch, user) as client:
            got = [(await client.request(method, path, json=body)).status_code for method, path, body in calls]
        assert got == [status] * len(calls)
    assert noted("requests") == []
    await engine.stop()


@pytest.mark.parametrize("mode", ["local", "hosted"])
async def test_the_app_starts_and_stops_the_engine(tmp_path: Path, noted: Noted, mode: str) -> None:
    """Only the local app has an engine. A stop ends it quickly, also while a page follows a stream."""
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    server = await asyncio.create_subprocess_exec(
        sys.executable, "-c", _SERVER, str(port), mode, str(tmp_path / "engine"), cwd=Path(__file__).parents[3]
    )
    try:
        url = f"http://127.0.0.1:{port}/local/engine"
        async with asyncio.timeout(60), httpx.AsyncClient(timeout=30, trust_env=False) as client:
            state = None
            while state is None or (state.status_code == 200 and state.json()["state"] == "starting"):
                await asyncio.sleep(0.05)
                with contextlib.suppress(httpx.TransportError):
                    state = await client.get(f"{url}/status")
            if mode == "hosted":
                assert state.status_code == 404
                assert noted("starts") == []
                return
            assert state.json() == {"state": "ready", "message": None}
            async with client.stream("POST", f"{url}/v1/threads/watch", json={"args": []}) as answer:
                lines = answer.aiter_lines()
                assert json.loads(await anext(lines))["type"] == "value"
                server.send_signal(signal.SIGTERM)
                async with asyncio.timeout(8):
                    # A stopping uvicorn can cut an open answer before the engine ends the stream.
                    with contextlib.suppress(httpx.RemoteProtocolError):
                        async for _ in lines:
                            pass
                    await server.wait()
        with pytest.raises(ProcessLookupError):
            os.kill(noted("starts")[0]["pid"], 0)
    finally:
        if server.returncode is None:
            server.kill()
            await server.wait()


async def test_an_engine_that_is_off_gives_a_clear_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without the engine each call answers 503 with the state as the reason."""
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "engine_node", "")
    engine = T3Engine()
    await engine.start()
    async with _served(engine, monkeypatch) as client:
        assert (await client.get("/status")).json()["state"] == "off"
        for path in ("/v1/threads/list", "/v1/threads/watch", "/sessions/s-1/close"):
            answer = await client.post(path, json={"args": []})
            assert (answer.status_code, answer.json()["code"], answer.json()["reason"]) == (503, "disconnected", "off")


@pytest.mark.skipif(not _REAL_ENGINE, reason="SKYNET_ENGINE_TEST_ADAPTER is not set")
async def test_the_routes_know_every_method_of_the_engine() -> None:
    """A new method of the engine must be allowed or refused on purpose."""
    script = 'import { METHODS } from "./src/headless.ts"; console.log(JSON.stringify(METHODS));'
    made = await asyncio.to_thread(
        subprocess.run,
        [str(settings.engine_node), "--input-type=module", "-e", script],
        cwd=_REAL_ENGINE,
        capture_output=True,
        text=True,
        check=True,
    )
    theirs = {(group, method) for group, methods in json.loads(made.stdout).items() for method in methods}
    ours = {(group, method) for group, methods in router_mod._CALLS.items() for method in methods}
    refused = {("threads", "create"), ("threads", "fork"), ("turns", "send")}
    refused |= {("mcp", method) for method in ("register", "unregister", "serverName")}
    # The backend sends the account order itself, from the saved accounts.
    refused |= {("providers", "setOrder")}
    # The list reads a folder, so ``/local/host-cli/commands`` calls it after its check of the folder.
    refused |= {("slashCommands", "list")}
    # ``stream.loadEarlier`` has its own route in the engine.
    assert (ours | set(router_mod._STREAMS)) - {("stream", "loadEarlier")} == theirs - refused


@pytest.mark.skipif(not _REAL_ENGINE, reason="SKYNET_ENGINE_TEST_ADAPTER is not set")
async def test_a_real_turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Create a chat, send a turn, read its stream, stop a turn and stop the real engine. The CLI is a fake."""
    script = (
        'import { makeBaseDir, sidecarOptions } from "./test/harness.ts";'
        "console.log(JSON.stringify(sidecarOptions(makeBaseDir())));"
    )
    node = str(settings.engine_node or "node")
    made = await asyncio.to_thread(
        subprocess.run,
        [node, "--input-type=module", "-e", script],
        cwd=_REAL_ENGINE,
        capture_output=True,
        text=True,
        check=True,
    )
    t3 = json.loads(made.stdout)
    project = Path(t3["baseDir"]) / "project"
    project.mkdir()
    (tmp_path / PICKED_FOLDERS_FILE).write_text(json.dumps([str(project)]))
    monkeypatch.setattr(settings, "local_mode", True)
    monkeypatch.setattr(settings, "local_state_dir", str(tmp_path))
    monkeypatch.setattr(settings, "engine_node", t3["nodePath"])
    monkeypatch.setattr(settings, "engine_entry", str(Path(_REAL_ENGINE) / "src/main.ts"))
    monkeypatch.setattr(settings, "engine_t3_entry", t3["entry"])
    monkeypatch.setattr(settings, "engine_data_dir", t3["baseDir"])
    monkeypatch.setattr(engine_mod, "cli_env", lambda: t3["env"])
    monkeypatch.setattr(engine_mod.accounts, "sync", AsyncMock())
    monkeypatch.setattr(engine_mod.keep_awake, "sync", AsyncMock())
    engine = T3Engine({"wrapper": t3["wrapper"], "initialSettings": t3["initialSettings"]})

    async def start_turn(_user_id: str, turn: Any) -> str:
        """Create the chat if it is missing, then send.

        Args:
            _user_id: The caller.
            turn: The turn.

        Returns:
            The chat id.
        """
        client = engine.client()
        if turn.chat_id not in {chat["id"] for chat in await client.call("threads", "list")}:
            chat = {
                "id": turn.chat_id, "folder": turn.folder, "title": turn.title, "model": turn.model,
                "permissionMode": turn.permission_mode,
            }  # fmt: skip
            await client.call("threads", "create", chat)
        await client.call("turns", "send", turn.chat_id, {"messageId": turn.message_id, "text": turn.text})
        return turn.chat_id

    monkeypatch.setattr(router_mod, "EngineTurn", SimpleNamespace)
    monkeypatch.setattr(router_mod, "start_turn", start_turn)
    chat_id = str(uuid.uuid4())

    async def send(client: httpx.AsyncClient, text: str) -> None:
        """Send one message.

        Args:
            client: The page's client.
            text: The message.
        """
        body = {
            "chatId": chat_id, "messageId": str(uuid.uuid4()), "text": text, "title": "Real", "folder": str(project),
            "permissionMode": "approval-required", "model": {"account": "skynet_fake", "model": "default"},
        }  # fmt: skip
        answer = await client.post("/turns", json=body)
        assert answer.json() == {"chatId": chat_id}, answer.text

    try:
        await _ready(engine, 90)
        async with asyncio.timeout(90), _served(engine, monkeypatch) as client:
            await send(client, "[[say:one two]]")
            async with client.stream("POST", "/v1/stream/open", json={"args": [chat_id]}) as answer:
                assert answer.status_code == 200
                frames: list[dict[str, Any]] = []
                asked = False
                async for line in answer.aiter_lines():
                    update = json.loads(line)
                    if update["type"] == "snapshot":
                        frames = [frame for message in update["snapshot"]["messages"] for frame in message["frames"]]
                    elif update["type"] == "frame":
                        frames.append(update["frame"])
                    ends = sum(frame["event"] == "turn_end" for frame in frames)
                    if ends == 1 and not asked:
                        text = "".join(f["data"]["chunk"] for f in frames if f["event"] == "message_patch")
                        assert "one two" in text
                        asked = True
                        await send(client, "[[tool:ls]]")
                    if asked and ends == 1 and any(frame["event"] == "pending_approval" for frame in frames):
                        stopped = await client.post("/v1/turns/stop", json={"args": [chat_id]})
                        assert stopped.status_code == 200, stopped.text
                    if ends == 2:
                        break
            chats = (await client.post("/v1/threads/list", json={"args": []})).json()["result"]
            assert [chat["id"] for chat in chats] == [chat_id]
    finally:
        await engine.stop()
    assert engine.status()["state"] == "off"
