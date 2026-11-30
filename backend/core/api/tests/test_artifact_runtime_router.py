"""Tests for the artifact runtime routes (SKY-1055).

The routes run on in-memory SQLite with a fake box, so no test opens a
sandbox. The tests cover the session check of the frame path, the budget
states, the server limit, the frame ticket and the frame's headers.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import re
import threading
import time
from collections.abc import AsyncIterator, Iterator

import anyio
import httpx
import pytest
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.orm import Session

from ...billing.artifact_budget import set_cap
from ...billing.budgets import BudgetService
from ...config import settings
from ...i18n_en import ENGLISH_MESSAGES
from ...i18n_keys import I18nKey
from ...service_gateway.artifacts.runtime import ArtifactRuntime, FrameResponse
from ...service_gateway.artifacts.tests.test_runtime import BUNDLE, SERVER, MemStore, Opener, app_content
from ...storage.artifacts import ArtifactStore
from ...storage.models import AgentConversationModel, BillingCustomerModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import artifact_runtime
from ..routers.artifact_runtime import FramePreflightMiddleware, create_artifact_runtime_router, frame_user

_ALICE = AuthenticatedUser(username="alice", role="user", groups=())
_BOB = AuthenticatedUser(username="bob", role="user", groups=())
_ERROR_CODE = re.compile(r'"(artifacts\.[a-z_]+(?:\.[a-z_]+)*)"')


class _Harness:
    """One app with the runtime router on a fake box."""

    def __init__(self) -> None:
        """Mount the router and seed Alice's funded chat."""
        self.store = MemStore()
        self.artifacts = ArtifactStore(self.store.engine)
        self.opener = Opener()
        self.runtime = ArtifactRuntime(self.store, settings, open_box=self.opener, spawn=lambda work: work())
        self.runtime.start_sweeper = lambda: None  # type: ignore[method-assign]
        self.user: AuthenticatedUser | None = _ALICE
        self.app = FastAPI()
        self.app.include_router(create_artifact_runtime_router(job_store=self.store, runtime=self.runtime))
        self.app.dependency_overrides[get_authenticated_user] = lambda: self.user
        self.app.dependency_overrides[frame_user] = lambda: self.user

        @self.app.exception_handler(DomainError)
        async def _domain_error_handler(_request, exc: DomainError) -> JSONResponse:
            """Mirror the app-level envelope so tests can assert on ``code``."""
            return JSONResponse(
                status_code=exc.status_code,
                content={"detail": exc.detail, "code": exc.code, "params": exc.params},
            )

        self.client = TestClient(self.app)
        with Session(self.store.engine) as session:
            session.add(AgentConversationModel(id="chat-a", username="alice", title="a"))
            session.add(
                BillingCustomerModel(
                    username="alice", stripe_customer_id="fixture", balance_cents=10_000, grant_remaining=0
                )
            )
            session.commit()

    def app_artifact(self, manifest: dict, *, budget: bool = True, kind: str = "app") -> str:
        """Create Alice's artifact.

        Args:
            manifest: The app manifest.
            budget: Set a 500-cent cap.
            kind: The artifact kind.

        Returns:
            The artifact id.
        """
        record = self.artifacts.create(
            "alice", conversation_id="chat-a", kind=kind, title="App", content=app_content(manifest)
        )
        if budget:
            set_cap(BudgetService(engine=self.store.engine), self.artifacts, "alice", record.id, 500)
        return record.id


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Harness]:
    """Build a harness with the switch on and a ticket secret.

    Args:
        monkeypatch: Pytest monkeypatch.

    Yields:
        The harness.
    """
    monkeypatch.setattr(settings, "artifacts_enabled", True)
    monkeypatch.setattr(settings, "backend_auth_secret", SecretStr("synthetic-test-secret"))
    return _Harness()


def test_the_routes_are_absent_when_the_switch_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """With ``artifacts_enabled`` off the router has no routes."""
    monkeypatch.setattr(settings, "artifacts_enabled", False)
    assert create_artifact_runtime_router(job_store=MemStore()).routes == []


def test_open_starts_the_server_and_the_frame_path_proxies_it(harness: _Harness) -> None:
    """Open returns a live state with a ticketed path; the frame loads it with no session."""
    artifact_id = harness.app_artifact(SERVER)
    opened = harness.client.post(f"/artifacts/{artifact_id}/runtime/open", json={})
    assert opened.status_code == 200, opened.text
    body = opened.json()
    assert (body["state"], body["mode"], body["network"], body["version"]) == ("live", "server", False, 1)
    assert body["frame_path"].startswith(f"/artifacts/{artifact_id}/runtime/frame/1.")
    assert "sandbox" not in body["frame_path"]
    harness.user = None
    page = harness.client.get(
        body["frame_path"] + "page",
        headers={"Cookie": "a=b", "Authorization": "Bearer user-token"},
        follow_redirects=False,
    )
    assert (page.status_code, page.content) == (302, b"proxied")
    assert page.headers["location"] == body["frame_path"] + "next"
    assert "set-cookie" not in page.headers
    csp = page.headers["content-security-policy"]
    assert csp.startswith("sandbox allow-scripts allow-forms; frame-ancestors ")
    assert "default-src *" not in csp
    assert page.headers["referrer-policy"] == "no-referrer"
    assert harness.opener.boxes[0].requests[0]["headers"] == {"accept": "*/*"}


def test_the_frame_path_without_a_ticket_or_a_session_is_401(harness: _Harness) -> None:
    """A frame request with no valid ticket and no session gets 401."""
    artifact_id = harness.app_artifact(SERVER)
    harness.client.post(f"/artifacts/{artifact_id}/runtime/open", json={})
    harness.user = None
    response = harness.client.get(f"/artifacts/{artifact_id}/runtime/frame/1.9999999999.forged/")
    assert (response.status_code, response.json()["code"]) == (401, "artifacts.runtime.ticket")
    assert harness.client.get("/artifacts/missing/runtime/frame/x/").status_code == 401


def test_the_frame_path_for_another_users_artifact_is_404(harness: _Harness) -> None:
    """Bob's session gets 404 on Alice's app, also with Alice's ticket for another artifact."""
    artifact_id = harness.app_artifact(SERVER)
    other_id = harness.app_artifact(SERVER)
    ticket = harness.client.post(f"/artifacts/{other_id}/runtime/open", json={}).json()["frame_path"].split("/")[-2]
    harness.user = _BOB
    response = harness.client.get(f"/artifacts/{artifact_id}/runtime/frame/{ticket}/")
    assert (response.status_code, response.json()["code"]) == (404, "artifacts.not_found")
    for route in ("open", "status"):
        method = harness.client.post if route == "open" else harness.client.get
        assert method(f"/artifacts/{artifact_id}/runtime/{route}").status_code == 404


def test_the_owner_session_loads_the_frame_with_no_ticket(harness: _Harness) -> None:
    """The owner's session works in place of a ticket, for the latest version."""
    artifact_id = harness.app_artifact({"mode": "bundle"}, budget=False)
    response = harness.client.get(f"/artifacts/{artifact_id}/runtime/frame/none/")
    assert (response.status_code, response.content) == (200, b"<h1>hi</h1>")


def test_open_without_a_budget_asks_for_one(harness: _Harness) -> None:
    """No budget answers 409 with the default cap; an empty wallet answers 402."""
    artifact_id = harness.app_artifact(SERVER, budget=False)
    response = harness.client.post(f"/artifacts/{artifact_id}/runtime/open")
    assert (response.status_code, response.json()["code"]) == (409, "artifacts.runtime.budget_needed")
    assert response.json()["params"] == {"default_cap_cents": 500}
    with Session(harness.store.engine) as session:
        session.get(BillingCustomerModel, "alice").balance_cents = 0  # type: ignore[union-attr]
        session.commit()
    response = harness.client.post(f"/artifacts/{artifact_id}/runtime/open")
    assert (response.status_code, response.json()["code"]) == (402, "billing.insufficient_funds")
    assert harness.opener.boxes == []


def test_open_at_the_cap_is_402_with_the_spend(harness: _Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A spent budget refuses the start with the spend and the cap."""
    artifact_id = harness.app_artifact(SERVER)
    monkeypatch.setattr(
        "core.service_gateway.artifacts.runtime.budget_state",
        lambda _snapshot: type("S", (), {"cap_cents": 500, "spent_cents": 500})(),
    )
    response = harness.client.post(f"/artifacts/{artifact_id}/runtime/open")
    assert (response.status_code, response.json()["code"]) == (402, "artifacts.runtime.cap_reached")
    assert response.json()["params"] == {"spent_cents": 500, "cap_cents": 500}


def test_the_fourth_server_is_429(harness: _Harness) -> None:
    """A user runs at most three servers."""
    ids = [harness.app_artifact(SERVER) for _ in range(4)]
    for artifact_id in ids[:3]:
        assert harness.client.post(f"/artifacts/{artifact_id}/runtime/open").json()["state"] == "live"
    response = harness.client.post(f"/artifacts/{ids[3]}/runtime/open")
    assert (response.status_code, response.json()["code"]) == (429, "artifacts.runtime.limit_reached")
    assert response.json()["params"] == {"limit": 3}


def test_an_invalid_manifest_and_another_kind_are_422(harness: _Harness) -> None:
    """The manifest reason reaches the caller; a kind other than app is refused."""
    bad = harness.app_artifact({"mode": "server"}, budget=False)
    response = harness.client.post(f"/artifacts/{bad}/runtime/open")
    assert (response.status_code, response.json()["code"]) == (422, "artifacts.runtime.invalid_manifest")
    assert response.json()["params"] == {"reason": "a server needs a start command"}
    html = harness.app_artifact(SERVER, budget=False, kind="html")
    response = harness.client.get(f"/artifacts/{html}/runtime/status")
    assert (response.status_code, response.json()["code"]) == (422, "artifacts.runtime.not_app")


def test_status_and_open_pick_the_version_by_its_hash(harness: _Harness) -> None:
    """The pane's content hash picks an older version; an unknown hash is 404."""
    artifact_id = harness.app_artifact(BUNDLE)
    first = harness.artifacts.get("alice", artifact_id).content
    harness.artifacts.rewrite("alice", artifact_id, content=app_content({"mode": "bundle"}))
    digest = hashlib.sha256(first.encode()).hexdigest()
    before = harness.client.get(f"/artifacts/{artifact_id}/runtime/status", params={"sha256": digest}).json()
    assert (before["version"], before["state"], before["frame_path"]) == (1, "stopped", None)
    built = harness.client.post(f"/artifacts/{artifact_id}/runtime/open", json={"sha256": digest}).json()
    assert (built["version"], built["state"]) == (1, "building")
    after = harness.client.get(f"/artifacts/{artifact_id}/runtime/status", params={"sha256": digest}).json()
    assert after["state"] == "built"
    assert after["frame_path"].startswith(f"/artifacts/{artifact_id}/runtime/frame/1.")
    harness.user = None
    page = harness.client.get(after["frame_path"])
    assert (page.status_code, page.content, page.headers["content-type"]) == (
        200,
        b"<h1>built</h1>",
        "text/html; charset=utf-8",
    )
    harness.user = _ALICE
    latest = harness.client.get(f"/artifacts/{artifact_id}/runtime/status").json()
    assert (latest["version"], latest["state"]) == (2, "built")
    missing = harness.client.get(f"/artifacts/{artifact_id}/runtime/status", params={"sha256": "0" * 64})
    assert missing.status_code == 404


def test_every_runtime_error_code_has_english_text() -> None:
    """Each code the router raises, and each code a state can carry, renders English detail."""
    source = inspect.getsource(artifact_runtime) + inspect.getsource(
        inspect.getmodule(ArtifactRuntime)  # type: ignore[arg-type]
    )
    codes = set(_ERROR_CODE.findall(source))
    assert {"artifacts.runtime.budget_needed", "artifacts.runtime.start_failed"} <= codes
    keys = {member.value for member in I18nKey}
    assert sorted(code for code in codes if code not in ENGLISH_MESSAGES or code not in keys) == []


def test_the_proxy_keeps_the_escapes_of_the_path(harness: _Harness) -> None:
    """An encoded space, ``?`` or ``/`` reaches the app as it was sent."""
    artifact_id = harness.app_artifact(SERVER)
    frame_path = harness.client.post(f"/artifacts/{artifact_id}/runtime/open", json={}).json()["frame_path"]
    harness.client.get(frame_path + "files/a%20b%3Fc%2Fd.txt?x=1", follow_redirects=False)
    assert harness.opener.boxes[0].requests[0]["path"] == "/files/a%20b%3Fc%2Fd.txt?x=1"


def test_the_frame_preflight_from_the_null_origin_passes_cors(harness: _Harness) -> None:
    """The sandboxed frame's JSON calls get their preflight; other paths keep the CORS list."""
    app = FastAPI()
    app.add_middleware(CORSMiddleware, allow_origins=["https://app.example"], allow_methods=["GET"])
    app.add_middleware(FramePreflightMiddleware)
    client = TestClient(app)
    preflight = {
        "Origin": "null",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type",
    }
    answer = client.options("/artifacts/a1/runtime/frame/t/api/items", headers=preflight)
    assert answer.status_code == 204
    assert answer.headers["access-control-allow-origin"] == "null"
    assert "POST" in answer.headers["access-control-allow-methods"]
    assert answer.headers["access-control-allow-headers"] == "content-type"
    assert "access-control-allow-credentials" not in answer.headers
    assert client.options("/artifacts/a1/versions", headers=preflight).status_code == 400


def test_the_router_starts_the_sweep_without_an_open(monkeypatch: pytest.MonkeyPatch) -> None:
    """A new process sweeps the servers a restart left, even when no app opens."""
    monkeypatch.setattr(settings, "artifacts_enabled", True)
    started: list[bool] = []
    monkeypatch.setattr(ArtifactRuntime, "start_sweeper", lambda _self: started.append(True))
    create_artifact_runtime_router(job_store=MemStore())
    assert started == [True]


@pytest.mark.parametrize("ticket", ["1.99999999999.%C3%A9", "1." + "9" * 5000 + ".abc", "%C2%B2.9999999999.x"])
def test_a_malformed_ticket_without_a_session_is_401(harness: _Harness, ticket: str) -> None:
    """A ticket that is not short ASCII digits and a signature gets 401, not a server error."""
    artifact_id = harness.app_artifact(BUNDLE)
    harness.user = None
    response = harness.client.get(f"/artifacts/{artifact_id}/runtime/frame/{ticket}/")
    assert response.status_code == 401


def test_a_top_level_page_load_of_the_frame_is_404(harness: _Harness) -> None:
    """The frame serves inside the pane's iframe only, never as a page on the API's domain."""
    artifact_id = harness.app_artifact({"mode": "bundle"}, budget=False)
    frame_path = harness.client.post(f"/artifacts/{artifact_id}/runtime/open", json={}).json()["frame_path"]
    harness.user = None
    page = harness.client.get(frame_path, headers={"Sec-Fetch-Dest": "document"})
    assert page.status_code == 404
    assert harness.client.get(frame_path, headers={"Sec-Fetch-Dest": "iframe"}).status_code == 200


def test_one_user_holds_a_few_frame_threads_at_most(harness: _Harness) -> None:
    """Slow proxied calls of one user wait for each other and leave the shared threadpool free."""
    artifact_id = harness.app_artifact({"mode": "bundle"}, budget=False)
    frame_path = harness.client.post(f"/artifacts/{artifact_id}/runtime/open", json={}).json()["frame_path"]
    lock = threading.Lock()
    running: list[int] = [0, 0]

    def slow_serve(*_values: object) -> object:
        """Count the calls that run at the same time."""
        with lock:
            running[0] += 1
            running[1] = max(running)
        time.sleep(0.05)
        with lock:
            running[0] -= 1
        return FrameResponse(200, b"ok", {})

    harness.runtime.serve = slow_serve  # type: ignore[method-assign]

    async def burst() -> list[int]:
        """Send many frame requests at once."""
        transport = httpx.ASGITransport(app=harness.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            codes: list[int] = []

            async def one() -> None:
                """Send one request."""
                codes.append((await client.get(frame_path)).status_code)

            async with anyio.create_task_group() as group:
                for _ in range(artifact_runtime.FRAME_CALLS_PER_USER * 3):
                    group.start_soon(one)
            return codes

    codes = anyio.run(burst)
    assert codes == [200] * artifact_runtime.FRAME_CALLS_PER_USER * 3
    assert running[1] == artifact_runtime.FRAME_CALLS_PER_USER


def test_the_frame_reads_the_owner_off_the_event_loop(harness: _Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The owner lookup of an unauthenticated frame request does not block the event loop."""
    on_loop: list[bool] = []
    owner = artifact_runtime.artifact_owner

    def spy(engine: object, artifact_id: str) -> str | None:
        """Record whether the lookup runs on the event loop."""
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return owner(engine, artifact_id)  # type: ignore[arg-type]

    monkeypatch.setattr(artifact_runtime, "artifact_owner", spy)
    harness.user = None
    harness.client.get(f"/artifacts/{harness.app_artifact(BUNDLE)}/runtime/frame/garbage/")
    assert on_loop == [False]


@pytest.mark.parametrize("length", [str(artifact_runtime.MAX_REQUEST_BYTES + 1), "\u00b2", "9" * 5000])
def test_a_large_content_length_is_413_before_the_body_is_read(harness: _Harness, length: str) -> None:
    """A declared length above the limit, or not ASCII digits, fails before the route reads the body."""
    artifact_id = harness.app_artifact({"mode": "bundle"}, budget=False)
    frame_path = harness.client.post(f"/artifacts/{artifact_id}/runtime/open", json={}).json()["frame_path"]
    reads: list[bool] = []
    sent: list[dict] = []

    async def receive() -> dict:
        """Record a body read."""
        reads.append(True)
        return {"type": "http.request", "body": b"x", "more_body": len(reads) < 3}

    async def send(message: dict) -> None:
        """Keep the answer."""
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "server": ("test", 80),
        "path": frame_path,
        "raw_path": frame_path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"test"), (b"content-length", length.encode("latin-1"))],
    }
    anyio.run(harness.app, scope, receive, send)
    assert sent[0]["status"] == 413
    assert b"artifacts.runtime.too_large" in sent[1]["body"]
    assert reads == []


def test_a_chunked_body_over_the_limit_stops_at_the_limit(harness: _Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A body with no length gets 413 once the count passes the limit, and the rest stays unread."""
    monkeypatch.setattr(artifact_runtime, "MAX_REQUEST_BYTES", 10)
    artifact_id = harness.app_artifact({"mode": "bundle"}, budget=False)
    frame_path = harness.client.post(f"/artifacts/{artifact_id}/runtime/open", json={}).json()["frame_path"]
    yielded: list[int] = []

    async def chunks() -> AsyncIterator[bytes]:
        """Yield many small chunks and count them."""
        for _ in range(100):
            yielded.append(1)
            yield b"12345"

    async def post() -> httpx.Response:
        """Send the chunked body."""
        transport = httpx.ASGITransport(app=harness.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.post(frame_path, content=chunks())

    response = anyio.run(post)
    assert (response.status_code, response.json()["code"]) == (413, "artifacts.runtime.too_large")
    assert len(yielded) < 100


def test_a_body_at_the_limit_reaches_the_app_intact(harness: _Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """A body of exactly the limit passes whole; one more byte is 413."""
    monkeypatch.setattr(artifact_runtime, "MAX_REQUEST_BYTES", 10)
    artifact_id = harness.app_artifact({"mode": "bundle"}, budget=False)
    frame_path = harness.client.post(f"/artifacts/{artifact_id}/runtime/open", json={}).json()["frame_path"]
    bodies: list[bytes] = []

    def record_serve(*values: object) -> FrameResponse:
        """Keep the body the route sends on."""
        bodies.append(values[6])  # type: ignore[arg-type]
        return FrameResponse(200, b"ok", {})

    harness.runtime.serve = record_serve  # type: ignore[method-assign]
    assert harness.client.post(frame_path, content=b"0123456789").status_code == 200
    assert bodies == [b"0123456789"]
    assert harness.client.post(frame_path, content=b"01234567890").status_code == 413
    assert bodies == [b"0123456789"]
