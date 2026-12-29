"""Tests for the consent to outside AI providers and the check of phone requests (SKY-1740).

The consent routes run over an in-memory database. The check runs in the
production app, with the real tokens of a phone, a Mac and the web.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ...config import settings
from ...i18n_en import ENGLISH_MESSAGES
from ...provider_registry import BYOK_PROVIDER_SLUGS
from ...storage.models import (
    AgentConversationModel,
    AiConsentModel,
    Base,
    BillingCustomerModel,
    ExecutionBudgetModel,
    ExecutionOperationModel,
    JobModel,
    SetupDraftModel,
    WalletLedgerModel,
)
from .. import phone_auth, setup_draft_request
from ..auth import AuthenticatedUser, get_authenticated_user
from ..desktop_auth import desktop_sync_route_allowed
from ..errors import DomainError
from ..model_catalog import _PROVIDER_META
from ..phone_auth import AI_CONSENT_ROUTES, PHONE_ROUTES
from ..remote_mcp_routes import session_token
from ..routers import generalist_agent as agent_mod
from ..routers.ai_consent import create_ai_consent_router
from ..routers.local_runtime import require_local_mode
from .test_phone_auth import ALICE, FORMS, _headers, _mac, _url, full_app, mailbox, walk
from .test_phone_setup import _DRAFT, _Phone, phone
from .test_protected_submissions import harness
from .test_setup_draft_submit import _MANAGED, _offered_sandboxes, _state, setup

__all__ = ["_offered_sandboxes", "full_app", "harness", "mailbox", "phone", "setup", "walk"]

_USER = "person@example.com"
_OTHER = "other@example.com"
_REFUSED = (403, "ai_consent.required")
# A body that each route accepts, so only the consent can refuse the call.
_BODIES: dict[str, dict[str, Any]] = {
    "/optimizations/generalist-agent": {"user_message": "hi", "chat_history": [], "wizard_state": {}},
    "/optimizations/generalist-agent/compact": {"chat_history": [{"role": "user", "content": "hi"}]},
    "/optimizations/generalist-agent/input": {"call_id": "call", "answers": {"q": ["a"]}},
    "/optimizations/agent-steer": {"steer_key": "turn", "text": "faster"},
    "/optimizations/{optimization_id}/resume": {},
    "/optimizations/{optimization_id}/restart": {},
    "/agent/optimization/start": {"conversation_id": "chat"},
    "/wizard/setup-draft/submit": {
        "conversation_id": "chat",
        "revision": 1,
        "max_cost_cents": 20,
        "payments": _MANAGED,
    },
}
# The routes whose work the production app's test records. The run routes have their own test on real run tables.
_CHAT = {path for path in _BODIES if "agent-steer" in path or "generalist-agent" in path}
_OPEN = sorted(path for method, path in AI_CONSENT_ROUTES & PHONE_ROUTES)


@pytest.fixture
def routes() -> SimpleNamespace:
    """Mount the consent routes.

    Returns:
        ``client``, ``engine`` and ``caller``, whose ``username`` and ``channel`` a test can change.
    """
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    app = FastAPI()
    app.state.job_store = SimpleNamespace(engine=engine)
    caller = SimpleNamespace(username=_USER, channel=None)

    @app.exception_handler(DomainError)
    async def _domain_error(request: Request, exc: DomainError) -> JSONResponse:
        """Render a domain error as the app does.

        Args:
            request: The request.
            exc: The error.

        Returns:
            The error response.
        """
        return JSONResponse(status_code=exc.status_code, content={"code": exc.code})

    def user(request: Request) -> AuthenticatedUser:
        """Sign the caller in.

        Args:
            request: The request, which gets the caller's channel.

        Returns:
            The caller.
        """
        request.state.auth_channel = caller.channel
        return AuthenticatedUser(username=caller.username, role="user", groups=())

    app.include_router(create_ai_consent_router(job_store=app.state.job_store))
    app.dependency_overrides[get_authenticated_user] = user
    return SimpleNamespace(client=TestClient(app), engine=engine, caller=caller)


def _accept(client: TestClient, version: int | None = None) -> Any:
    """Accept a version of the text.

    Args:
        client: The test client.
        version: The version; the present one by default.

    Returns:
        The response.
    """
    return client.put("/ai-consent", json={"text_version": version or phone_auth.AI_CONSENT_TEXT_VERSION})


def test_a_new_account_has_no_consent(routes: SimpleNamespace) -> None:
    """The app learns which text version to show.

    Args:
        routes: The test client and its engine.
    """
    assert routes.client.get("/ai-consent").json() == {
        "text_version": phone_auth.AI_CONSENT_TEXT_VERSION,
        "accepted": False,
        "accepted_version": None,
        "accepted_at": None,
    }


def test_the_consent_keeps_the_version_the_time_and_the_account(routes: SimpleNamespace) -> None:
    """Only the caller's account consents, and a repeat keeps the first time.

    Args:
        routes: The test client and its engine.
    """
    before = datetime.now(UTC)
    first = _accept(routes.client)
    assert first.status_code == 200
    assert first.json()["accepted"] is True
    assert _accept(routes.client).json() == first.json()

    with Session(routes.engine) as session:
        [row] = session.scalars(select(AiConsentModel)).all()
    assert (row.username, row.text_version) == (_USER, phone_auth.AI_CONSENT_TEXT_VERSION)
    assert before <= row.accepted_at.replace(tzinfo=UTC) <= datetime.now(UTC)
    routes.caller.username = _OTHER
    assert routes.client.get("/ai-consent").json()["accepted"] is False


def test_a_newer_text_asks_again(routes: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """The old consent stops counting, the old text cannot be accepted, and the new one can.

    Args:
        routes: The test client and its engine.
        monkeypatch: Raises the text version.
    """
    old = phone_auth.AI_CONSENT_TEXT_VERSION
    _accept(routes.client)
    monkeypatch.setattr(phone_auth, "AI_CONSENT_TEXT_VERSION", old + 1)

    status = routes.client.get("/ai-consent").json()
    assert (status["text_version"], status["accepted"], status["accepted_version"]) == (old + 1, False, old)
    refused = _accept(routes.client, old)
    assert (refused.status_code, refused.json()["code"]) == (409, "ai_consent.text_outdated")
    assert _accept(routes.client).json()["accepted_version"] == old + 1


def test_an_api_token_cannot_consent_for_the_person(routes: SimpleNamespace) -> None:
    """A script with the person's token stores no consent.

    Args:
        routes: The test client and its engine.
    """
    routes.caller.channel = "api_token"

    assert _accept(routes.client).status_code == 403

    assert routes.client.get("/ai-consent").json()["accepted"] is False


def test_a_repeated_withdrawal_does_nothing(routes: SimpleNamespace) -> None:
    """Taking the consent back is safe to repeat.

    Args:
        routes: The test client and its engine.
    """
    _accept(routes.client)
    for _ in range(2):
        assert routes.client.delete("/ai-consent").json()["accepted"] is False


def test_a_mac_link_token_cannot_change_the_consent() -> None:
    """The Mac asks for no consent, so its token must not give one for the phone."""
    for method in ("GET", "PUT", "DELETE"):
        assert not desktop_sync_route_allowed("/ai-consent", method)


def test_the_phone_app_holds_the_present_text_and_names_every_own_key_provider() -> None:
    """The app's text version and its provider list follow the server's."""
    folder = Path(__file__).parents[4] / "ios" / "Features" / "Consent"
    names = (folder / "AIConsentProviders.swift").read_text(encoding="utf-8").split("static let ownKey")[1]
    version = re.search(
        r"static let textVersion = (\d+)", (folder / "AIConsentModel.swift").read_text(encoding="utf-8")
    )

    assert re.findall(r'"([^"]+)"', names) == [_PROVIDER_META[prefix][0] for _, prefix in BYOK_PROVIDER_SLUGS]
    assert version is not None
    assert int(version[1]) == phone_auth.AI_CONSENT_TEXT_VERSION


# --- The check, in the production app ---


@pytest.fixture
def work(walk: Any, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Serve the production app to a phone with a funded wallet, and record each start of model work.

    Args:
        walk: The app's client and the token pair of a phone.
        monkeypatch: Records the work instead of doing it.

    Returns:
        ``client``, ``pair``, ``engine`` and ``started``, the names of the work that began.
    """
    client, pair = walk
    store = client.app.state.job_store
    with Session(store.engine) as session, session.begin():
        for model in (AiConsentModel, BillingCustomerModel, ExecutionOperationModel, ExecutionBudgetModel):
            session.execute(delete(model))
        session.add(BillingCustomerModel(username=ALICE, stripe_customer_id="cus_alice", balance_cents=10_000))
    client.app.dependency_overrides[require_local_mode] = lambda: None
    started: list[str] = []
    names = ("run_generalist_agent", "_compaction_events", "enforce_llm_balance")
    for name in names:
        monkeypatch.setattr(agent_mod, name, lambda *_, _name=name, **__: started.append(_name))
    steers = SimpleNamespace(post=lambda *_: started.append("steer") or "id")
    monkeypatch.setattr(agent_mod, "get_steer_store", lambda: steers)
    answers = SimpleNamespace(resolve=lambda *_: started.append("input") or "resolved")
    monkeypatch.setattr(agent_mod, "get_user_input_registry", lambda: answers)
    store.requeue_for_resume.reset_mock()
    return SimpleNamespace(client=client, pair=pair, engine=store.engine, store=store, started=started)


def _outcome(response: Any) -> tuple[int, str | None]:
    """Read the status and the code of an answer.

    Args:
        response: The answer.

    Returns:
        Both; the code is ``None`` when the answer has none.
    """
    try:
        return response.status_code, response.json().get("code")
    except ValueError:
        return response.status_code, None


def _spent(engine: Any) -> list[int]:
    """Read what a refused call must not change.

    Args:
        engine: The app's engine.

    Returns:
        The balance, and the counts of budgets, holds, ledger rows and chats.
    """
    tables = (ExecutionBudgetModel, ExecutionOperationModel, WalletLedgerModel, AgentConversationModel)
    with Session(engine) as session:
        balance = session.scalar(
            select(BillingCustomerModel.balance_cents).where(BillingCustomerModel.username == ALICE)
        )
        return [balance or 0, *(session.scalar(select(func.count()).select_from(table)) or 0 for table in tables)]


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("path", _OPEN)
def test_a_phone_starts_model_work_only_with_the_consent(work: SimpleNamespace, path: str, form: str) -> None:
    """A refused call does no work and moves no money; a consent opens the route until it is taken back.

    Args:
        work: The production app and its phone.
        path: A route of the consent list.
        form: The token form.
    """
    headers = _headers(form, work.pair)
    before = _spent(work.engine)

    def call() -> tuple[int, str | None]:
        """Call the route.

        Returns:
            The status and the code.
        """
        return _outcome(work.client.post(_url(path), json=_BODIES[path], headers=headers))

    assert call() == _REFUSED
    assert work.started == []
    assert not work.store.requeue_for_resume.called
    assert _spent(work.engine) == before

    version = {"text_version": phone_auth.AI_CONSENT_TEXT_VERSION}
    assert work.client.put("/ai-consent", json=version, headers=headers).status_code == 200
    assert call()[1] != _REFUSED[1]
    started = list(work.started)
    assert started or path not in _CHAT

    assert work.client.delete("/ai-consent", headers=headers).status_code == 200
    assert call() == _REFUSED
    assert work.started == started


def test_a_newer_text_closes_the_routes_again(work: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """The consent to an old text does not count.

    Args:
        work: The production app and its phone.
        monkeypatch: Raises the text version.
    """
    headers = _headers("link", work.pair)
    work.client.put("/ai-consent", json={"text_version": phone_auth.AI_CONSENT_TEXT_VERSION}, headers=headers)
    monkeypatch.setattr(phone_auth, "AI_CONSENT_TEXT_VERSION", phone_auth.AI_CONSENT_TEXT_VERSION + 1)

    response = work.client.post(
        "/optimizations/agent-steer", json=_BODIES["/optimizations/agent-steer"], headers=headers
    )

    assert _outcome(response) == _REFUSED


@pytest.mark.parametrize("path", _OPEN)
def test_the_web_and_the_mac_need_no_consent(work: SimpleNamespace, path: str) -> None:
    """No other caller meets the check.

    Args:
        work: The production app and its phone.
        path: A route of the consent list.
    """
    assert settings.backend_auth_secret is not None
    secret = settings.backend_auth_secret.get_secret_value()
    mac = _mac(work.client, work.engine)
    callers = [{"Authorization": f"Bearer {session_token(ALICE, secret)}"}, *(_headers(form, mac) for form in FORMS)]
    for headers in callers:
        response = work.client.post(_url(path), json=_BODIES[path], headers=headers)
        assert _outcome(response)[1] != _REFUSED[1]
    assert len(work.started) >= len(callers) or path not in _CHAT


@pytest.mark.parametrize("form", FORMS)
def test_a_phone_declines_without_the_consent_and_approves_only_with_it(
    work: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    """A refused approval stores no decision, so the person can still decline the call.

    Args:
        work: The production app and its phone.
        monkeypatch: Records the decisions.
        form: The token form.
    """
    decisions: list[bool] = []
    registry = SimpleNamespace(resolve_or_persist=lambda _key, approved: decisions.append(approved) or True)
    monkeypatch.setattr(agent_mod, "get_approval_registry", lambda: registry)
    choices: list[Any] = []
    monkeypatch.setattr(agent_mod, "post_approval_choice", lambda *choice: choices.append(choice))
    headers = _headers(form, work.pair)

    def decide(approved: bool, bearer: dict[str, str], note: str | None = None) -> tuple[int, str | None]:
        """Answer an approval card.

        Args:
            approved: The answer.
            bearer: The caller.
            note: The text for the model.

        Returns:
            The status and the code.
        """
        body = {"call_id": "call", "approved": approved, "note": note}
        return _outcome(work.client.post("/optimizations/generalist-agent/confirm", json=body, headers=bearer))

    assert decide(True, headers) == _REFUSED
    assert decide(False, headers, "Use the other file.") == _REFUSED
    assert decisions == choices == []
    assert decide(False, headers) == (200, None)
    assert decide(False, headers, " \n ") == (200, None)
    assert decide(True, _headers("link", _mac(work.client, work.engine))) == (200, None)
    work.client.put("/ai-consent", json={"text_version": phone_auth.AI_CONSENT_TEXT_VERSION}, headers=headers)
    assert decide(True, headers) == (200, None)
    assert decide(False, headers, "Use the other file.") == (200, None)
    assert decisions == [False, False, True, True, False]


# --- The start of a run, on real run and wallet tables ---


def _run_state(phone: _Phone) -> dict[str, Any]:
    """Read all that the start of a run changes.

    Args:
        phone: The phone.

    Returns:
        The runs with their status, the counts of budgets, holds and ledger rows, the balance and the drafts.
    """
    with Session(phone.setup.engine) as session:
        counts = [
            session.scalar(select(func.count()).select_from(table))
            for table in (ExecutionBudgetModel, ExecutionOperationModel, WalletLedgerModel)
        ]
        return {
            "runs": sorted(tuple(row) for row in session.execute(select(JobModel.optimization_id, JobModel.status))),
            "counts": counts,
            "balance": session.scalar(
                select(BillingCustomerModel.balance_cents).where(BillingCustomerModel.username == ALICE)
            ),
            "drafts": sorted(
                tuple(row) for row in session.execute(select(SetupDraftModel.conversation_id, SetupDraftModel.revision))
            ),
        }


def test_a_phone_starts_a_run_only_with_the_consent(phone: _Phone) -> None:
    """Without the consent no start route makes a run, a hold or a charge, and with it each one works.

    Args:
        phone: A phone of a funded account, in each token form.
    """
    with Session(phone.setup.engine) as session, session.begin():
        session.add(
            JobModel(
                optimization_id="own",
                username=ALICE,
                status="failed",
                created_at=datetime.now(UTC),
                payload={"target": {"kind": "repo", "repo": {"repository": "a/b"}}},
                payload_overview={"username": ALICE, "optimization_type": "blackbox"},
            )
        )
        session.execute(delete(AiConsentModel))
    # Reading and writing the setup starts no work, so it needs no consent.
    assert phone.save(_state()).json()["changed"] is True
    review = phone.call("GET", f"{_DRAFT}/review", params={"conversation_id": "phone-chat"}).json()
    assert review["ready"] is True
    submit = {
        "conversation_id": "phone-chat",
        "revision": review["revision"],
        "max_cost_cents": 20,
        "payments": _MANAGED,
    }

    def call(path: str) -> Any:
        """Call one of the start routes.

        Args:
            path: The route.

        Returns:
            The answer.
        """
        body = {"/agent/optimization/start": {"conversation_id": "phone-chat"}, f"{_DRAFT}/submit": submit}.get(path)
        return phone.call("POST", path, json=body, headers={"Idempotency-Key": "k"})

    starts = (f"{_DRAFT}/submit", "/optimizations/own/restart", "/agent/optimization/start")
    before = _run_state(phone)
    for path in starts:
        assert _outcome(call(path)) == _REFUSED, path
        assert _run_state(phone) == before, path

    with Session(phone.setup.engine) as session, session.begin():
        session.add(
            AiConsentModel(
                username=ALICE, text_version=phone_auth.AI_CONSENT_TEXT_VERSION, accepted_at=datetime.now(UTC)
            )
        )
    assert [call(path).status_code for path in starts] == [201, 202, 200]
    after = _run_state(phone)
    assert len(after["runs"]) == 2
    assert ("own", "pending") in after["runs"]
    assert after["counts"][0] == before["counts"][0] + 1


def test_a_phone_cancels_a_run_of_the_web_without_the_consent(phone: _Phone) -> None:
    """After a withdrawal the person can still stop a run, wherever it began.

    Args:
        phone: A phone over the real run tables, in each token form.
    """
    with Session(phone.setup.engine) as session, session.begin():
        session.add(
            JobModel(
                optimization_id="from-web",
                username=ALICE,
                status="running",
                created_at=datetime.now(UTC),
                payload_overview={"username": ALICE, "optimization_type": "blackbox"},
            )
        )
        session.execute(delete(AiConsentModel))

    assert phone.call("POST", "/optimizations/from-web/cancel").status_code == 200

    assert _run_state(phone)["runs"] == [("from-web", "cancelled")]


@pytest.mark.parametrize("form", FORMS)
def test_a_phone_stops_a_turn_without_the_consent(
    work: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    """The stop of a turn asks for no consent.

    Args:
        work: The production app and its phone.
        monkeypatch: Records the stopped turn.
        form: The token form.
    """
    stopped: list[tuple[str, str]] = []
    monkeypatch.setattr(agent_mod, "stop_turn", lambda owner, key: stopped.append((owner, key)) or True)
    headers = _headers(form, work.pair)
    assert work.client.get("/agent/conversations?previews=false&limit=100&offset=0", headers=headers).status_code == 200

    body = {"steer_key": "turn:t"}
    response = work.client.post("/optimizations/generalist-agent/stop", json=body, headers=headers)

    assert response.status_code == 204
    assert stopped == [(ALICE, "turn:t")]


@pytest.mark.parametrize("path", ["/wizard/setup-draft/submit", "/optimizations/generalist-agent"])
def test_only_the_web_reads_to_add_funds(work: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    """The refusal of a low balance states the fact to a phone, and the web and the Mac keep the exact old text.

    Args:
        work: The production app and its phone.
        monkeypatch: Refuses each start for the balance.
        path: A route that starts paid work.
    """

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        """Refuse as an empty wallet does.

        Raises:
            DomainError: Always.
        """
        raise DomainError("billing.insufficient_funds", status=402)

    monkeypatch.setattr(setup_draft_request, "submit_setup", refuse)
    monkeypatch.setattr(agent_mod, "enforce_llm_balance", refuse)
    assert settings.backend_auth_secret is not None
    web = {"Authorization": f"Bearer {session_token(ALICE, settings.backend_auth_secret.get_secret_value())}"}
    phones = [_headers(form, work.pair) for form in FORMS]
    version = {"text_version": phone_auth.AI_CONSENT_TEXT_VERSION}
    assert work.client.put("/ai-consent", json=version, headers=phones[0]).status_code == 200

    def text(headers: dict[str, str]) -> str:
        """Read the refusal of one caller.

        Args:
            headers: The caller.

        Returns:
            The text.
        """
        response = work.client.post(_url(path), json=_BODIES[path], headers={**headers, "Idempotency-Key": "k"})
        assert _outcome(response) == (402, "billing.insufficient_funds")
        return response.json()["detail"]

    assert [text(headers) for headers in phones] == ["Your balance is empty."] * 2
    mac = _mac(work.client, work.engine)
    for headers in (web, *(_headers(form, mac) for form in FORMS)):
        assert text(headers) == ENGLISH_MESSAGES["billing.insufficient_funds"]
