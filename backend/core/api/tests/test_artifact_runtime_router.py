"""Tests for the artifact runtime routes (SKY-1055).

The routes run on in-memory SQLite with a fake box, so no test opens a
sandbox. The tests cover the session check of the frame path, the budget
states, the built page, the frame ticket and the frame's headers.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import re
from collections.abc import Iterator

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
from ...service_gateway.artifacts.runtime import ArtifactRuntime
from ...service_gateway.artifacts.tests.test_runtime import BUNDLE, MemStore, Opener, app_content
from ...storage.artifacts import SETUP_PENDING, ArtifactHead, ArtifactStore
from ...storage.models import AgentConversationModel, ArtifactModel, BillingCustomerModel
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
    """Build a harness with a ticket secret.

    Args:
        monkeypatch: Pytest monkeypatch.

    Yields:
        The harness.
    """
    monkeypatch.setattr(settings, "backend_auth_secret", SecretStr("synthetic-test-secret"))
    return _Harness()


def test_open_builds_the_bundle_and_the_frame_path_serves_its_files(harness: _Harness) -> None:
    """Open builds the bundle; the built state carries the page and a ticketed path that needs no session."""
    artifact_id = harness.app_artifact(BUNDLE)
    opened = harness.client.post(f"/artifacts/{artifact_id}/runtime/open", json={})
    assert opened.status_code == 200, opened.text
    body = opened.json()
    assert (body["state"], body["network"], body["version"]) == ("building", False, 1)
    assert (body["frame_path"], body["entry_html"]) == (None, None)
    assert "mode" not in body
    built = harness.client.get(f"/artifacts/{artifact_id}/runtime/status").json()
    assert (built["state"], built["entry_html"]) == ("built", "<h1>built</h1>")
    assert built["frame_path"].startswith(f"/artifacts/{artifact_id}/runtime/frame/1.")
    harness.user = None
    script = harness.client.get(
        built["frame_path"] + "js/app.js", headers={"Cookie": "a=b", "Sec-Fetch-Dest": "script"}
    )
    assert (script.status_code, script.content) == (200, b"1")
    assert "set-cookie" not in script.headers
    csp = script.headers["content-security-policy"]
    assert csp.startswith("sandbox allow-scripts allow-forms; frame-ancestors ")
    assert "allow-same-origin" not in csp
    assert script.headers["access-control-allow-origin"] == "null"
    assert script.headers["referrer-policy"] == "no-referrer"
    assert harness.client.head(built["frame_path"] + "js/app.js").status_code == 405
    assert harness.client.get(built["frame_path"] + "missing.js").status_code == 404


def test_the_frame_path_takes_only_get(harness: _Harness) -> None:
    """The frame serves files only; no other method reaches the runtime."""
    artifact_id = harness.app_artifact({"mode": "bundle"}, budget=False)
    frame_path = harness.client.post(f"/artifacts/{artifact_id}/runtime/open", json={}).json()["frame_path"]
    harness.user = None
    for method in ("POST", "PUT", "DELETE", "PATCH"):
        assert harness.client.request(method, frame_path, content=b"x").status_code == 405


def test_the_frame_path_without_a_ticket_or_a_session_is_401(harness: _Harness) -> None:
    """A frame request with no valid ticket and no session gets 401."""
    artifact_id = harness.app_artifact(BUNDLE)
    harness.client.post(f"/artifacts/{artifact_id}/runtime/open", json={})
    harness.user = None
    response = harness.client.get(f"/artifacts/{artifact_id}/runtime/frame/1.9999999999.forged/")
    assert (response.status_code, response.json()["code"]) == (401, "artifacts.runtime.ticket")
    assert harness.client.get("/artifacts/missing/runtime/frame/x/").status_code == 401


def test_the_frame_path_for_another_users_artifact_is_404(harness: _Harness) -> None:
    """Bob's session gets 404 on Alice's app, also with Alice's ticket for another artifact."""
    artifact_id = harness.app_artifact(BUNDLE)
    other_id = harness.app_artifact({"mode": "bundle"}, budget=False)
    ticket = harness.client.post(f"/artifacts/{other_id}/runtime/open", json={}).json()["frame_path"].split("/")[-2]
    harness.user = _BOB
    response = harness.client.get(f"/artifacts/{artifact_id}/runtime/frame/{ticket}/")
    assert (response.status_code, response.json()["code"]) == (404, "artifacts.not_found")
    for route in ("open", "status"):
        method = harness.client.post if route == "open" else harness.client.get
        assert method(f"/artifacts/{artifact_id}/runtime/{route}").status_code == 404


def test_a_shared_app_waiting_for_its_setup_stage_does_not_open(harness: _Harness) -> None:
    """Open and status answer 404 like the bridge while the receiver's setup is pending (SKY-1057)."""
    artifact_id = harness.app_artifact(BUNDLE)
    with Session(harness.store.engine) as session:
        session.get(ArtifactModel, artifact_id).setup_state = SETUP_PENDING
        session.commit()
    opened = harness.client.post(f"/artifacts/{artifact_id}/runtime/open", json={})
    assert (opened.status_code, opened.json()["code"]) == (404, "artifacts.not_found")
    assert harness.client.get(f"/artifacts/{artifact_id}/runtime/status").status_code == 404
    assert harness.opener.specs == []


def test_the_frame_of_a_shared_app_waiting_for_its_setup_stage_is_404(harness: _Harness) -> None:
    """The owner's session gets no file of a shared app before the setup stage is confirmed (SKY-1057)."""
    artifact_id = harness.app_artifact({"mode": "bundle"}, budget=False)
    with Session(harness.store.engine) as session:
        session.get(ArtifactModel, artifact_id).setup_state = SETUP_PENDING
        session.commit()
    response = harness.client.get(f"/artifacts/{artifact_id}/runtime/frame/none/")
    assert (response.status_code, response.json()["code"]) == (404, "artifacts.not_found")


def test_the_owner_session_loads_the_frame_with_no_ticket(harness: _Harness) -> None:
    """The owner's session works in place of a ticket, for the latest version."""
    artifact_id = harness.app_artifact({"mode": "bundle"}, budget=False)
    response = harness.client.get(f"/artifacts/{artifact_id}/runtime/frame/none/")
    assert (response.status_code, response.content) == (200, b"<h1>hi</h1>")


def test_open_without_a_budget_asks_for_one(harness: _Harness) -> None:
    """No budget answers 409 with the default cap; an empty wallet answers 402."""
    artifact_id = harness.app_artifact(BUNDLE, budget=False)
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
    artifact_id = harness.app_artifact(BUNDLE)
    monkeypatch.setattr(
        "core.service_gateway.artifacts.runtime.budget_state",
        lambda _snapshot: type("S", (), {"cap_cents": 500, "spent_cents": 500})(),
    )
    response = harness.client.post(f"/artifacts/{artifact_id}/runtime/open")
    assert (response.status_code, response.json()["code"]) == (402, "artifacts.runtime.cap_reached")
    assert response.json()["params"] == {"spent_cents": 500, "cap_cents": 500}


def test_an_invalid_manifest_and_another_kind_are_422(harness: _Harness) -> None:
    """The manifest reason reaches the caller; a kind other than app is refused."""
    bad = harness.app_artifact({"mode": "server"}, budget=False)
    response = harness.client.post(f"/artifacts/{bad}/runtime/open")
    assert (response.status_code, response.json()["code"]) == (422, "artifacts.runtime.invalid_manifest")
    assert response.json()["params"] == {"reason": "an app is a static bundle; mode must be bundle"}
    no_page = harness.app_artifact({"mode": "bundle"}, budget=False)
    harness.artifacts.rewrite("alice", no_page, content=app_content({}, {"app.js": "1"}))
    response = harness.client.post(f"/artifacts/{no_page}/runtime/open")
    assert (response.status_code, response.json()["code"]) == (422, "artifacts.runtime.invalid_manifest")
    assert response.json()["params"] == {"reason": "an app with no build command needs index.html in output_dir"}
    html = harness.app_artifact(BUNDLE, budget=False, kind="html")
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
    assert (after["state"], after["entry_html"]) == ("built", "<h1>built</h1>")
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
    assert {"artifacts.runtime.budget_needed", "artifacts.runtime.build_failed"} <= codes
    keys = {member.value for member in I18nKey}
    assert sorted(code for code in codes if code not in ENGLISH_MESSAGES or code not in keys) == []


def test_the_frame_preflight_from_the_null_origin_passes_cors(harness: _Harness) -> None:
    """The sandboxed frame's JSON calls get their preflight; other paths keep the CORS list."""
    app = FastAPI()
    app.add_middleware(CORSMiddleware, allow_origins=["https://app.example"], allow_methods=["GET"])
    app.add_middleware(FramePreflightMiddleware)
    client = TestClient(app)
    preflight = {
        "Origin": "null",
        "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "content-type",
    }
    answer = client.options("/artifacts/a1/runtime/frame/t/api/items", headers=preflight)
    assert answer.status_code == 204
    assert answer.headers["access-control-allow-origin"] == "null"
    assert answer.headers["access-control-allow-methods"] == "GET"
    assert answer.headers["access-control-allow-headers"] == "content-type"
    assert "access-control-allow-credentials" not in answer.headers
    assert client.options("/artifacts/a1/versions", headers=preflight).status_code == 400


def test_a_sandboxed_page_reads_nothing_of_the_chat_engine() -> None:
    """A visual page has the origin ``null``: its requests to the engine's routes get no CORS permission."""
    app = FastAPI()
    app.add_middleware(CORSMiddleware, allow_origins=["https://app.example"], allow_methods=["GET", "POST"])
    app.add_middleware(FramePreflightMiddleware)
    app.add_api_route("/local/engine/status", lambda: {"state": "ready"})
    client = TestClient(app)
    path = "/local/engine/status"
    asked = {"Access-Control-Request-Method": "GET", "Access-Control-Request-Headers": "authorization"}
    allowed = client.options(path, headers={"Origin": "https://app.example", "Access-Control-Request-Method": "GET"})
    assert allowed.headers["access-control-allow-origin"] == "https://app.example"
    for answer in (
        client.options(path, headers={"Origin": "null", **asked}),
        client.get(path, headers={"Origin": "null"}),
    ):
        assert "access-control-allow-origin" not in answer.headers


@pytest.mark.parametrize("ticket", ["1.99999999999.%C3%A9", "1." + "9" * 5000 + ".abc", "%C2%B2.9999999999.x"])
def test_a_malformed_ticket_without_a_session_is_401(harness: _Harness, ticket: str) -> None:
    """A ticket that is not short ASCII digits and a signature gets 401, not a server error."""
    artifact_id = harness.app_artifact(BUNDLE)
    harness.user = None
    response = harness.client.get(f"/artifacts/{artifact_id}/runtime/frame/{ticket}/")
    assert response.status_code == 401


def test_a_top_level_page_load_of_the_frame_is_404(harness: _Harness) -> None:
    """The frame serves only the files the pane's page loads, never a page on the API's domain."""
    artifact_id = harness.app_artifact({"mode": "bundle"}, budget=False)
    frame_path = harness.client.post(f"/artifacts/{artifact_id}/runtime/open", json={}).json()["frame_path"]
    harness.user = None
    for dest in ("document", "iframe", "frame", "embed", "object"):
        assert harness.client.get(frame_path, headers={"Sec-Fetch-Dest": dest}).status_code == 404
    assert harness.client.get(frame_path, headers={"Sec-Fetch-Dest": "empty"}).status_code == 200


def test_the_frame_reads_the_owner_off_the_event_loop(harness: _Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """The owner lookup of an unauthenticated frame request does not block the event loop."""
    on_loop: list[bool] = []
    head = artifact_runtime.artifact_head

    def spy(engine: object, artifact_id: str) -> ArtifactHead | None:
        """Record whether the lookup runs on the event loop."""
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return head(engine, artifact_id)  # type: ignore[arg-type]

    monkeypatch.setattr(artifact_runtime, "artifact_head", spy)
    harness.user = None
    harness.client.get(f"/artifacts/{harness.app_artifact(BUNDLE)}/runtime/frame/garbage/")
    assert on_loop == [False]


def test_a_second_frame_request_does_not_read_the_content(harness: _Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only the first file request of a version reads its content; the next ones use the runtime's cache."""
    artifact_id = harness.app_artifact({"mode": "bundle"}, budget=False)
    reads: list[str] = []
    for name in ("get", "get_version", "list_versions"):
        real = getattr(ArtifactStore, name)

        def spy(self: ArtifactStore, *args: object, _name: str = name, _real: object = real) -> object:
            """Count the content reads."""
            reads.append(_name)
            return _real(self, *args)  # type: ignore[operator]

        monkeypatch.setattr(ArtifactStore, name, spy)
    for path in ("", "index.html", ""):
        response = harness.client.get(f"/artifacts/{artifact_id}/runtime/frame/garbage/{path}")
        assert response.status_code == 200, response.text
    assert reads == ["get_version"]


def test_a_status_poll_of_an_older_version_reads_the_versions_once(
    harness: _Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pane's poll of an older version scans the versions once; later polls read only that version."""
    artifact_id = harness.app_artifact({"mode": "bundle"}, budget=False)
    first = app_content({"mode": "bundle"})
    harness.artifacts.rewrite("alice", artifact_id, content=app_content({"mode": "bundle"}, {"index.html": "v2"}))
    scans: list[int] = []
    real = ArtifactStore.list_versions

    def spy(self: ArtifactStore, username: str, wanted: str) -> object:
        """Count the scans of every version."""
        scans.append(1)
        return real(self, username, wanted)

    monkeypatch.setattr(ArtifactStore, "list_versions", spy)
    sha = hashlib.sha256(first.encode("utf-8")).hexdigest()
    for _ in range(3):
        polled = harness.client.get(f"/artifacts/{artifact_id}/runtime/status", params={"sha256": sha})
        assert polled.status_code == 200, polled.text
        assert polled.json()["version"] == 1
    assert scans == [1]
