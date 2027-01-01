"""Tests for self-service account data export and deletion.

Runs the accounts + account-data routers against a shared in-memory SQLite
engine holding the full ORM schema, so the deletion sweep exercises real
DELETE/UPDATE statements across every owned table. The bearer dependency is
overridden to a fixed identity, and a second account is seeded alongside to
prove deletion never reaches another user's rows.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import pickle
import runpy
import threading
import time
import zipfile
from collections.abc import AsyncIterator, Callable, Iterator
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import pyarrow.feather as feather
import pyarrow.parquet as pq
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from botocore.exceptions import BotoCoreError
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, event, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from ...billing.budgets import CHAT_IMAGE_KEY_PREFIX, BudgetService
from ...billing.service import LOCAL_CUSTOMER_PREFIX, StripeBillingService, anonymized_username, local_customer_id
from ...config import app_env, settings
from ...sandbox import image_registry as image_registry_module
from ...sandbox.image_registry import ImageRegistryError, image_owner
from ...service_gateway.agents import chat_stop, chat_workspace
from ...service_gateway.agents.web_skills import delete_skill, read_upload, store_skill
from ...service_gateway.tests.chat_shell_box import no_thread
from ...storage import tree_purge
from ...storage.account_files import EXPORT_PREFIX, SKILL_PREFIX, account_store
from ...storage.models import (
    AccountExportModel,
    AccountSkillDeletionModel,
    AccountSkillModel,
    AgentCodeStateModel,
    AgentConversationModel,
    AgentFeedbackReportModel,
    AgentMessageModel,
    AgentStepModel,
    AiConsentModel,
    ApiTokenModel,
    AppThemePreferenceModel,
    Base,
    BillingCustomerModel,
    BillingProviderKeyModel,
    ChatEnvironmentModel,
    ChatMediaModel,
    ChatPullRequestModel,
    ChatScheduleModel,
    ChatWorkspaceModel,
    ChatWorktreeModel,
    ContentReportModel,
    ContinuousCycleModel,
    ContinuousPlanModel,
    DatasetModel,
    EmailVerificationAttemptModel,
    ExecutionBudgetModel,
    ExecutionOperationModel,
    GepaCheckpointModel,
    ImageBuildModel,
    JobEmbeddingModel,
    JobModel,
    LogEntryModel,
    McpCallApprovalModel,
    MobileDeviceModel,
    NotificationModel,
    NotificationPreferenceModel,
    ProgressEventModel,
    PushSubscriptionModel,
    RemoteControlChatModel,
    RemoteControlCommandModel,
    RemoteControlFolderModel,
    RemoteControlGitProgramsModel,
    RemoteControlLimitsModel,
    RemoteControlPhoneModel,
    RemoteControlQueueModel,
    RunCallModel,
    RunCandidateModel,
    ScheduleRunModel,
    SetupDraftModel,
    SlackConnectionModel,
    StoragePackModel,
    TelemetryEventModel,
    TreeObjectModel,
    UserConnectorModel,
    UserModel,
    UserModModel,
    WalletLedgerModel,
    WorkspaceModel,
)
from ...storage.remote import RemoteDBJobStore
from ...storage.run_call_store import PostgresRunCallStore
from ...storage.shard_map import ShardMap
from ...storage.tree_purge import TreePurgeError, delete_unused_packs, mark_run_packs
from ...worker.chat_schedule_runner import ChatScheduleRunner
from ...worker.continuous import CYCLE_OPTIMIZING, ContinuousSweeper, _claim_due
from .. import account_data_service
from ..account_data_service import delete_account
from ..account_export_formats import EXPORT_FORMATS
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..routers import account_data as account_data_mod
from ..routers.account_data import create_account_data_router
from ..routers.accounts import create_accounts_router
from .export_rig import download_export

_SECRET = "test-internal-secret"
_AUTH_HEADER = {"X-Internal-Auth": _SECRET}
_EMAIL = "owner@example.com"
_OTHER = "bystander@example.com"
_PG_URL = app_env("APP_BUDGET_TEST_DB_URL")


def _seed_user_data(engine: Any, username: str, stripe_id: str) -> None:
    """Insert one owned row into a representative spread of tables.

    Args:
        engine: The SQLite engine holding the full schema.
        username: The identity every seeded row is owned by.
        stripe_id: A unique Stripe customer id for the billing row.
    """
    now = datetime.now(UTC)
    with Session(engine) as session:
        session.add_all(
            [
                JobModel(optimization_id=f"job-{username}", username=username, status="success"),
                DatasetModel(
                    id=f"ds-{username}",
                    owner_username=username,
                    name="my dataset",
                    source="upload",
                    row_count=3,
                    column_count=2,
                    byte_size=100,
                    stored_bytes=80,
                    content_hash="deadbeef",
                ),
                WalletLedgerModel(username=username, delta_cents=500, kind="grant", description="welcome"),
                ApiTokenModel(username=username, token_hash=f"hash-{username}", last4="abcd"),
                McpCallApprovalModel(
                    token_hash=f"hash-{username}",
                    username=username,
                    call_hash="0" * 64,
                    expires_at=now,
                ),
                TelemetryEventModel(event_name=f"view-{username}", username=username, received_at=now),
                BillingCustomerModel(username=username, stripe_customer_id=stripe_id),
                NotificationPreferenceModel(
                    username=username,
                    channel_grid={"finished": {"email": False}},
                    hold_minutes=5,
                ),
                NotificationModel(
                    username=username,
                    event_type="finished",
                    title="Run finished",
                    facts={"score": 0.9},
                ),
                PushSubscriptionModel(
                    username=username,
                    endpoint=f"https://fcm.googleapis.com/fcm/send/secret-{username}",
                    p256dh="p256dh-key",
                    auth="auth-secret",
                ),
                MobileDeviceModel(
                    username=username,
                    token=f"feed{username.encode().hex()}",
                    environment="production",
                    locale="de",
                    app_version="1.0.0",
                    link_id=f"dl_{username[:30]}",
                ),
                SlackConnectionModel(
                    username=username,
                    team_id="T1",
                    team_name="NOVA",
                    bot_user_id="B1",
                    slack_user_id="U1",
                    bot_token_encrypted="encrypted-bot-token",
                    channel_name="alerts",
                ),
                UserConnectorModel(
                    username=username,
                    provider="github",
                    auth_method="oauth",
                    account_label="octocat",
                    secret_ciphertext=b"encrypted-token",
                ),
            ]
        )
        session.commit()


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Build a client serving the accounts + account-data routers over SQLite.

    Registers the primary local account and seeds owned data for it and for a
    second bystander account. The bearer dependency resolves to the primary
    account so the data routes act on a known identity without minting JWTs.

    Args:
        monkeypatch: Pytest fixture used to set the shared internal secret.

    Returns:
        A namespace exposing ``client``, ``app``, and ``engine``.
    """
    monkeypatch.setattr(settings, "backend_auth_secret", SecretStr(_SECRET))
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    store = SimpleNamespace(engine=engine)
    app = FastAPI()
    app.state.job_store = store

    @app.exception_handler(DomainError)
    async def _domain_error(request: Request, exc: DomainError) -> JSONResponse:
        """Render a domain error as the app does.

        Args:
            request: The request.
            exc: The error.

        Returns:
            The error response.
        """
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "code": exc.code, "params": exc.params},
        )

    app.include_router(create_accounts_router(job_store=store))
    app.include_router(create_account_data_router(job_store=store))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=_EMAIL, role="user", groups=()
    )
    client = TestClient(app)
    resp = client.post("/auth/oauth/provision", json={"email": _EMAIL}, headers=_AUTH_HEADER)
    assert resp.status_code == 200
    _seed_user_data(engine, _EMAIL, "cus_owner")
    _seed_user_data(engine, _OTHER, "cus_other")
    return SimpleNamespace(client=client, app=app, engine=engine)


def test_export_returns_owned_data_without_secrets(harness: SimpleNamespace) -> None:
    """Export carries the account's own rows but never any secret material.

    Args:
        harness: The test client and its engine.
    """
    resp = download_export(harness.client)
    assert resp.status_code == 200
    assert "attachment" in resp.headers["content-disposition"]
    body = resp.json()

    assert body["account"]["email"] == _EMAIL
    assert "password_hash" not in body["account"]
    assert "totp_secret" not in body["account"]
    assert body["account"]["two_factor"]["totp_enabled"] is False

    assert [job["optimization_id"] for job in body["optimizations"]] == [f"job-{_EMAIL}"]
    assert [ds["name"] for ds in body["datasets"]] == ["my dataset"]
    assert body["billing"]["ledger"][0]["kind"] == "grant"
    assert body["api_token"]["last4"] == "abcd"
    assert "token_hash" not in body["api_token"]
    notification_preferences = body["notification_preferences"]
    assert notification_preferences["grid"]["finished"]["email"] is False
    assert notification_preferences["grid"]["failed"]["email"] is True
    assert notification_preferences["hold_minutes"] == 5
    assert notification_preferences["held_channels"] == ["email"]
    assert notification_preferences["stuck_fraction"] == 0.25
    assert body["account"]["intake_completed_at"] is None
    assert body["account"]["intake_profile"] is None
    # No other account's rows leak into this export.
    assert all(job["optimization_id"] != f"job-{_OTHER}" for job in body["optimizations"])


def test_export_carries_the_custom_theme_and_the_look_mods(harness: SimpleNamespace) -> None:
    """Export holds the account's own colors and mods, and no other account's.

    Args:
        harness: The test client and its engine.
    """
    body = download_export(harness.client).json()
    assert body["app_theme"] is None
    assert body["mods"] == []

    look = {"dark": {"surface_0": "#0f1720", "text_primary": "#f2efe8"}}
    with Session(harness.engine) as session:
        for username in (_EMAIL, _OTHER):
            session.add(AppThemePreferenceModel(username=username, theme={"label": username}, mod_name="ocean"))
            session.add(
                UserModModel(
                    username=username,
                    name="ocean",
                    version="1.0.0",
                    description=f"Look of {username}",
                    manifest={"look": look},
                    derived_look={"label": username},
                )
            )
        session.commit()
    body = download_export(harness.client).json()
    assert body["app_theme"]["theme"] == {"label": _EMAIL}
    assert body["app_theme"]["mod"] == "ocean"
    [mod] = body["mods"]
    assert mod["name"] == "ocean"
    assert mod["description"] == f"Look of {_EMAIL}"
    assert mod["look"] == look
    for export_format in EXPORT_FORMATS:
        assert download_export(harness.client, export_format).status_code == 200


def test_delete_removes_only_the_account_theme_and_mods(harness: SimpleNamespace) -> None:
    """Deletion removes the account's colors and mods and keeps another account's.

    Args:
        harness: The test client and its engine.
    """
    with Session(harness.engine) as session:
        for username in (_EMAIL, _OTHER):
            session.add(AppThemePreferenceModel(username=username, theme={"label": username}, mod_name="ocean"))
            session.add(UserModModel(username=username, name="ocean", version="1.0.0", manifest={}, derived_look={}))
        session.commit()

    resp = harness.client.post("/account/delete")

    assert resp.status_code == 200
    with Session(harness.engine) as session:
        assert session.scalars(select(AppThemePreferenceModel.username)).all() == [_OTHER]
        assert session.scalars(select(UserModModel.username)).all() == [_OTHER]


def _seed_phone_control(engine: Engine, username: str) -> None:
    """Store one row in each table of phone control, as an older version left them.

    Args:
        engine: The test database.
        username: The account.
    """
    now = datetime.now(UTC)
    with Session(engine) as session, session.begin():
        session.add(AgentConversationModel(id=f"phone-chat-{username}"[:36], username=username, title="t"))
        session.flush()
        session.add_all(
            [
                RemoteControlLimitsModel(username=username, enabled=True, full_access=True),
                RemoteControlFolderModel(username=username, path=f"/code/{username}"),
                RemoteControlGitProgramsModel(
                    username=username, place="p", path="/code", digest="d", approved_at=datetime.now(UTC)
                ),
                RemoteControlChatModel(conversation_id=f"phone-chat-{username}"[:36], username=username, allowed=False),
                RemoteControlQueueModel(
                    conversation_id=f"phone-chat-{username}"[:36],
                    username=username,
                    held=True,
                    messages=[{"text": "t"}],
                ),
                RemoteControlPhoneModel(
                    username=username,
                    phone_id="phone-1",
                    name=f"Phone of {username}",
                    device_public_key=b"device-key-bytes",
                    command_public_key=b"command-key-bytes",
                    paired_at=now,
                ),
                RemoteControlCommandModel(
                    username=username,
                    phone_id="phone-1",
                    command_id="command-1",
                    content_hash="content-hash",
                    phone_name=f"Phone of {username}",
                    command="files.read",
                    run_id="run",
                    received_at=now,
                    expires_at=now,
                    finished_at=now,
                    result="ok",
                    detail={"path": "src/a.py"},
                ),
            ]
        )


def test_export_carries_phone_control_without_keys(harness: SimpleNamespace) -> None:
    """The export holds the account's own limits, phones and log, but no key (SKY-1739).

    Args:
        harness: The test client and its engine.
    """
    empty = {"limits": None, "folders": [], "chats": [], "phones": [], "commands": [], "queues": []}
    assert download_export(harness.client).json()["phone_control"] == empty
    for username in (_EMAIL, _OTHER):
        _seed_phone_control(harness.engine, username)
    body = download_export(harness.client)
    control = body.json()["phone_control"]
    assert (control["limits"]["enabled"], control["limits"]["max_mode"]) == (True, "supervised")
    assert control["folders"] == [{"path": f"/code/{_EMAIL}", "kind": "folder"}]
    assert control["chats"] == [{"conversation_id": f"phone-chat-{_EMAIL}"[:36], "allowed": False}]
    assert control["queues"] == [{"conversation_id": f"phone-chat-{_EMAIL}"[:36], "messages": [{"text": "t"}]}]
    [phone] = control["phones"]
    assert phone.keys() == {"phone_id", "name", "paired_at"}
    [command] = control["commands"]
    assert (command["command"], command["result"], command["detail"]) == ("files.read", "ok", {"path": "src/a.py"})
    for hidden in ("public_key", "key-bytes", "content-hash", f"Phone of {_OTHER}"):
        assert hidden not in body.text
    for export_format in EXPORT_FORMATS:
        assert download_export(harness.client, export_format).status_code == 200


def test_delete_removes_the_rows_of_phone_control(harness: SimpleNamespace) -> None:
    """No row of the removed phone control stays, and another account keeps its own (SKY-1739).

    Args:
        harness: The test client and its engine.
    """
    for username in (_EMAIL, _OTHER):
        _seed_phone_control(harness.engine, username)

    assert harness.client.post("/account/delete").status_code == 200

    with Session(harness.engine) as session:
        for model in (
            RemoteControlLimitsModel,
            RemoteControlFolderModel,
            RemoteControlGitProgramsModel,
            RemoteControlChatModel,
            RemoteControlQueueModel,
            RemoteControlPhoneModel,
            RemoteControlCommandModel,
        ):
            assert session.scalars(select(model.username)).all() == [_OTHER], model.__tablename__


def test_export_marks_a_removed_provider_key(harness: SimpleNamespace) -> None:
    """A removed key keeps its label and tail, so the export lists it and marks it removed.

    Args:
        harness: The test client and its engine.
    """
    removed_at = datetime.now(UTC)
    with Session(harness.engine) as session:
        session.add_all(
            [
                BillingProviderKeyModel(
                    username=_EMAIL, provider="openai", last4="1111", secret_ciphertext=b"x", sort_order=0
                ),
                BillingProviderKeyModel(
                    username=_EMAIL,
                    provider="openai",
                    last4="2222",
                    secret_ciphertext=b"",
                    sort_order=1,
                    deleted_at=removed_at,
                ),
            ]
        )
        session.commit()
    keys = sorted(download_export(harness.client).json()["provider_keys"], key=lambda key: key["last4"])
    assert [(key["last4"], key["deleted_at"] is None) for key in keys] == [("1111", True), ("2222", False)]
    assert all("secret_ciphertext" not in key for key in keys)


def _seed_setup_drafts(engine: Engine, username: str, *chats: str) -> None:
    """Store one chat with one saved setup draft for each id in ``chats``.

    Args:
        engine: The test engine.
        username: The owner.
        *chats: The chat ids.
    """
    with Session(engine) as session:
        for index, chat_id in enumerate(chats):
            session.add(AgentConversationModel(id=chat_id, username=username, title="t"))
            session.add(
                SetupDraftModel(
                    username=username,
                    conversation_id=chat_id,
                    left_at=1700000000000 + index,
                    draft_values={"goal": f"goal of {chat_id}"},
                    chat={"messages": [{"role": "user", "content": f"set up {chat_id}"}]},
                    revision=3 + index,
                    updated_at=datetime(2026, 1, 1 + index, tzinfo=UTC),
                )
            )
        session.commit()


def test_export_carries_each_chat_saved_setup_draft_until_it_is_deleted(harness: SimpleNamespace) -> None:
    """Export lists the setup and chat of each chat's draft, and leaves a deleted draft out.

    Args:
        harness: The test client and its engine.
    """
    assert download_export(harness.client).json()["setup_drafts"] == []
    _seed_setup_drafts(harness.engine, _EMAIL, "chat-1", "chat-2")
    _seed_setup_drafts(harness.engine, _OTHER, "chat-other")

    drafts = download_export(harness.client).json()["setup_drafts"]
    assert [draft["conversation_id"] for draft in drafts] == ["chat-1", "chat-2"]
    assert drafts[0]["values"] == {"goal": "goal of chat-1"}
    assert drafts[0]["chat"]["messages"][0]["content"] == "set up chat-1"
    assert (drafts[1]["left_at"], drafts[1]["revision"]) == (1700000000001, 4)

    with Session(harness.engine) as session:
        row = session.get(SetupDraftModel, (_EMAIL, "chat-1"))
        assert row is not None
        row.deleted = True
        session.commit()
    drafts = download_export(harness.client).json()["setup_drafts"]
    assert [draft["conversation_id"] for draft in drafts] == ["chat-2"]


def test_delete_removes_every_setup_draft_of_the_account(harness: SimpleNamespace) -> None:
    """Deletion removes the draft of each of the account's chats and keeps another account's.

    Args:
        harness: The test client and its engine.
    """
    _seed_setup_drafts(harness.engine, _EMAIL, "chat-1", "chat-2")
    _seed_setup_drafts(harness.engine, _OTHER, "chat-other")

    resp = harness.client.post("/account/delete")

    assert resp.status_code == 200
    with Session(harness.engine) as session:
        assert session.scalars(select(SetupDraftModel.conversation_id)).all() == ["chat-other"]


def test_delete_removes_the_script_state_of_the_account(harness: SimpleNamespace) -> None:
    """Deletion removes what the scripts of the account's chats left, and keeps another account's.

    Args:
        harness: The test client and its engine.
    """
    with Session(harness.engine) as session:
        for username, chat in ((_EMAIL, "chat-1"), (_OTHER, "chat-other")):
            session.add(AgentConversationModel(id=chat, username=username, title="t"))
            session.add(AgentCodeStateModel(conversation_id=chat, name="", key="k", data=b"x"))
        session.commit()

    assert harness.client.post("/account/delete").status_code == 200

    with Session(harness.engine) as session:
        assert session.scalars(select(AgentCodeStateModel.conversation_id)).all() == ["chat-other"]


def _plan(username: str, now: datetime) -> ContinuousPlanModel:
    """Return a scheduled optimization that is due.

    Args:
        username: Its owner.
        now: The current time.

    Returns:
        The plan, with an id made from the owner's name.
    """
    return ContinuousPlanModel(
        id=f"plan-{username}",
        username=username,
        source_optimization_id=f"job-{username}",
        incumbent_optimization_id=f"job-{username}",
        status="active",
        schedule="daily",
        cycle_budget_cents=100,
        next_check_at=now,
        created_at=now,
        updated_at=now,
    )


def test_delete_removes_only_the_account_scheduled_optimizations(harness: SimpleNamespace) -> None:
    """Without it, the worker checks the plan forever, and a new account with the same email could use it.

    Args:
        harness: The test client and its engine.
    """
    now = datetime.now(UTC)
    with Session(harness.engine) as session:
        for username in (_EMAIL, _OTHER):
            session.add(_plan(username, now))
            session.flush()
            session.add(
                ContinuousCycleModel(
                    plan_id=f"plan-{username}", slot=now.isoformat(), month=now.strftime("%Y-%m"), status="checking"
                )
            )
        session.commit()

    assert harness.client.post("/account/delete").status_code == 200

    with Session(harness.engine) as session:
        assert session.scalars(select(ContinuousPlanModel.username)).all() == [_OTHER]
        assert session.scalars(select(ContinuousCycleModel.plan_id)).all() == [f"plan-{_OTHER}"]


def test_delete_removes_a_schedule_whose_chat_belongs_to_another_user(harness: SimpleNamespace) -> None:
    """A schedule keeps its owner when its chat changes hands; only the schedule goes, not the new owner's chat.

    Args:
        harness: The test client and its engine.
    """
    now = datetime.now(UTC)
    with Session(harness.engine) as session:
        session.add(AgentConversationModel(id="chat-given", username=_OTHER, title="Chat"))
        session.flush()
        session.add(AgentMessageModel(conversation_id="chat-given", role="user", content="The new owner's words."))
        for username in (_EMAIL, _OTHER):
            session.add(
                ChatScheduleModel(
                    id=f"schedule-{username}",
                    username=username,
                    conversation_id="chat-given",
                    title="Build",
                    prompt="Check.",
                    kind="self_paced",
                    target="chat",
                    timezone="UTC",
                    trust_mode="auto",
                    status="paused",
                    anchor_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            session.add(
                ScheduleRunModel(
                    username=username, schedule_id=f"schedule-{username}", trigger="schedule", created_at=now
                )
            )
        session.commit()

    assert harness.client.post("/account/delete").status_code == 200

    with Session(harness.engine) as session:
        assert session.scalars(select(ChatScheduleModel.username)).all() == [_OTHER]
        assert session.scalars(select(ScheduleRunModel.username)).all() == [_OTHER]
        assert session.scalars(select(AgentMessageModel.content)).all() == ["The new owner's words."]


def test_delete_stops_only_the_chats_that_it_deleted(harness: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    """A chat that changes hands while the deletion begins keeps its new owner's turn.

    Args:
        harness: The test client and its engine.
        monkeypatch: Moves the chat and records the stops.
    """
    with Session(harness.engine) as session:
        session.add_all(
            [AgentConversationModel(id=name, username=_EMAIL, title="Chat") for name in ("chat-given", "chat-kept")]
        )
        session.commit()

    def give_then_delete(session: Session, username: str) -> account_data_service.AccountDeletionSummary:
        """Give one chat away, then delete the account.

        Args:
            session: The route's session.
            username: The account.

        Returns:
            The real result.
        """
        session.execute(
            update(AgentConversationModel).where(AgentConversationModel.id == "chat-given").values(username=_OTHER)
        )
        return delete_account(session, username)

    stopped: list[str] = []
    monkeypatch.setattr(account_data_mod, "delete_account", give_then_delete)
    monkeypatch.setattr(account_data_mod, "stop_deleted_chat", stopped.append)

    assert harness.client.post("/account/delete").status_code == 200

    assert stopped == ["chat-kept"]


def _seed_feedback_report(engine: Engine, username: str) -> None:
    """Store one chat with one agent feedback report for ``username`` (SKY-580).

    Args:
        engine: The SQLite engine holding the full schema.
        username: The chat owner.
    """
    with Session(engine) as session:
        session.add(AgentConversationModel(id=f"chat-{username}", username=username, title="t"))
        session.add(
            AgentFeedbackReportModel(
                conversation_id=f"chat-{username}",
                user_message_id=1,
                username=username,
                agent="generalist",
                tool_name="validate_code",
                user_quote="the score is wrong",
                summary="Expected 1, got 0.",
            )
        )
        session.commit()


def test_export_carries_each_chat_feedback_reports(harness: SimpleNamespace) -> None:
    """Each exported chat lists the agent's feedback reports about it, without internal keys.

    Args:
        harness: The test client and its engine.
    """
    _seed_feedback_report(harness.engine, _EMAIL)
    _seed_feedback_report(harness.engine, _OTHER)

    [chat] = download_export(harness.client).json()["agent_conversations"]

    [report] = chat["feedback_reports"]
    assert set(report) == {"tool_name", "user_quote", "summary", "created_at"}
    assert (report["tool_name"], report["user_quote"], report["summary"]) == (
        "validate_code",
        "the score is wrong",
        "Expected 1, got 0.",
    )


def test_export_carries_the_pull_requests_of_each_chat(harness: SimpleNamespace) -> None:
    """The user sees which pull requests may get pushes without a question, and nobody else's.

    Args:
        harness: The test client and its engine.
    """
    for username in (_EMAIL, _OTHER):
        _seed_feedback_report(harness.engine, username)
        with Session(harness.engine) as session:
            session.add(
                ChatPullRequestModel(
                    id=f"pull-{username}",
                    conversation_id=f"chat-{username}",
                    repository="acme/shop",
                    ref="dev",
                    commit="a" * 40,
                    number=7,
                    url="https://github.com/acme/shop/pull/7",
                    branch="skynet/fix",
                    base="dev",
                    head_sha="b" * 40,
                    follow_up=True,
                )
            )
            session.commit()

    [chat] = download_export(harness.client).json()["agent_conversations"]

    [pull] = chat["pull_requests"]
    assert pull.pop("created_at")
    assert pull == {
        "repository": "acme/shop",
        "number": 7,
        "url": "https://github.com/acme/shop/pull/7",
        "branch": "skynet/fix",
        "follow_up": True,
    }
    assert harness.client.post("/account/delete").status_code == 200
    with Session(harness.engine) as session:
        assert session.scalars(select(ChatPullRequestModel.id)).all() == [f"pull-{_OTHER}"]


def test_delete_removes_and_counts_the_feedback_reports(harness: SimpleNamespace) -> None:
    """Deletion removes the account's feedback reports, counts them, and keeps another account's.

    Args:
        harness: The test client and its engine.
    """
    _seed_feedback_report(harness.engine, _OTHER)
    with Session(harness.engine) as session:
        baseline = delete_account(session, _EMAIL)
        session.rollback()
    _seed_feedback_report(harness.engine, _EMAIL)

    resp = harness.client.post("/account/delete")

    assert resp.status_code == 200
    assert resp.json()["deleted_rows"] == baseline.deleted_rows + 2
    with Session(harness.engine) as session:
        owners = session.scalars(select(AgentFeedbackReportModel.username)).all()
    assert owners == [_OTHER]


def test_export_and_delete_include_the_ai_consent_and_the_content_reports(harness: SimpleNamespace) -> None:
    """The person gets and loses their own consent and reports; other people keep theirs (SKY-1740).

    A report also goes with its chat, whoever wrote it.

    Args:
        harness: The test client and its engine.
    """
    now = datetime.now(UTC)
    with Session(harness.engine) as session:
        for owner in (_EMAIL, _OTHER):
            session.add(AiConsentModel(username=owner, text_version=1, accepted_at=now))
            session.add(AgentConversationModel(id=f"chat-{owner}", username=owner, title="t"))
        session.flush()
        for message_id, (chat, person) in enumerate(
            [(_EMAIL, _EMAIL), (_OTHER, _EMAIL), (_EMAIL, _OTHER), (_OTHER, _OTHER)], 1
        ):
            session.add(
                ContentReportModel(
                    username=person,
                    conversation_id=f"chat-{chat}",
                    message_id=message_id,
                    reason="harmful",
                    note=f"by {person}",
                    created_at=now + timedelta(seconds=message_id),
                )
            )
        session.commit()

    exported = download_export(harness.client).json()
    assert exported["ai_consent"]["text_version"] == 1
    assert exported["ai_consent"]["accepted_at"]
    assert [(r["conversation_id"], r["message_id"], r["reason"], r["note"]) for r in exported["content_reports"]] == [
        (f"chat-{_EMAIL}", 1, "harmful", f"by {_EMAIL}"),
        (f"chat-{_OTHER}", 2, "harmful", f"by {_EMAIL}"),
    ]

    assert harness.client.post("/account/delete").status_code == 200

    with Session(harness.engine) as session:
        assert session.scalars(select(AiConsentModel.username)).all() == [_OTHER]
        assert session.scalars(select(ContentReportModel.message_id)).all() == [4]


@pytest.mark.parametrize(
    ("filename", "kind", "mime"),
    [("shot.png", "image", "image/png"), ("brief.pdf", "document", "application/pdf")],
)
def test_export_lists_and_delete_removes_the_chat_media(
    harness: SimpleNamespace, filename: str, kind: str, mime: str
) -> None:
    """Export lists only the account's chat media, documents too, without bytes; deletion removes only that media.

    Args:
        harness: The test client and its engine.
        filename: The file name of the seeded media.
        kind: The media kind that the export lists.
        mime: The MIME type of the seeded media.
    """
    with Session(harness.engine) as session:
        for owner in (_EMAIL, _OTHER):
            session.add(
                ChatMediaModel(
                    id=str(uuid4()),
                    username=owner,
                    filename=filename,
                    kind=kind,
                    mime_type=mime,
                    byte_size=4,
                    data=b"\x89PNG",
                )
            )
        session.commit()

    exported = download_export(harness.client).json()["chat_media"]
    assert [(m["filename"], m["kind"], m["byte_size"]) for m in exported] == [(filename, kind, 4)]
    assert "data" not in exported[0]

    resp = harness.client.post("/account/delete")

    assert resp.status_code == 200
    with Session(harness.engine) as session:
        owners = session.scalars(select(ChatMediaModel.username)).all()
    assert owners == [_OTHER]


def test_delete_stops_only_the_account_chat_sandboxes(
    harness: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deleting an account stops each of its chats' file sandboxes, CLIs and Mac terminals, and no other account's.

    Args:
        harness: The test client and its engine.
        monkeypatch: Pytest's monkeypatch fixture.
    """
    stopped: list[str] = []
    monkeypatch.setattr(chat_stop, "stop_chat_runner", stopped.append)
    ended: list[tuple[str, bool]] = []
    # The stop deletes the session file that names the CLI, so the CLI must end first.
    monkeypatch.setattr(chat_stop, "end_chat_cli", lambda chat: ended.append((chat, chat in stopped)))
    closed: list[str] = []
    monkeypatch.setattr(chat_stop.app_terminal, "close", closed.append)
    drafts_of: list[str] = []
    monkeypatch.setattr(account_data_mod.app_terminal, "close_drafts", drafts_of.append)
    with Session(harness.engine) as session:
        for owner in (_EMAIL, _EMAIL, _OTHER):
            session.add(AgentConversationModel(id=str(uuid4()), username=owner, title="t"))
        session.commit()
        owned = sorted(
            session.scalars(select(AgentConversationModel.id).where(AgentConversationModel.username == _EMAIL))
        )
    assert len(owned) == 2

    resp = harness.client.post("/account/delete")

    assert resp.status_code == 200
    assert sorted(stopped) == owned
    assert sorted(ended) == [(chat, False) for chat in owned]
    assert sorted(closed) == owned
    assert drafts_of == [_EMAIL]


def test_delete_drops_only_the_account_sandbox_images(
    harness: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deleting an account deletes the sandbox images of its chats after the commit, and no other account's.

    Args:
        harness: The test client and its engine.
        monkeypatch: Pytest's monkeypatch fixture.
    """
    dropped: list[dict[str, Any]] = []
    rows_left: list[str] = []

    def drop(snapshots: list[dict[str, Any]]) -> None:
        """Record the images and the workspaces that are left by then.

        Args:
            snapshots: The images.
        """
        dropped.extend(snapshots)
        with Session(harness.engine) as session:
            rows_left.extend(session.scalars(select(ChatWorkspaceModel.id)))

    monkeypatch.setattr(account_data_mod, "drop_snapshots", drop)
    with Session(harness.engine) as session:
        for owner, name in ((_EMAIL, "mine"), (_OTHER, "theirs")):
            session.add(AgentConversationModel(id=name, username=owner, title="t"))
            session.flush()
            session.add(
                ChatWorkspaceModel(
                    id=f"ws-{name}",
                    conversation_id=name,
                    repository="acme/shop",
                    ref="main",
                    commit="c" * 40,
                    snapshot={"id": f"snap-{name}"},
                )
            )
            session.add(
                ChatEnvironmentModel(
                    id=f"env-{name}",
                    username=owner,
                    name="Web",
                    setup_script="make",
                    variables="sealed",
                    allowed_hosts=[],
                    saved_copy={"id": f"copy-{name}"},
                    repository_config={"instructions": True, "skills": False, "hooks": True, "mcp_servers": False},
                )
            )
        session.commit()
    exported = download_export(harness.client).json()

    assert harness.client.post("/account/delete").status_code == 200

    assert dropped == [{"id": "snap-mine"}, {"id": "copy-mine"}]
    assert rows_left == ["ws-theirs"]
    with Session(harness.engine) as session:
        assert session.scalars(select(ChatEnvironmentModel.id)).all() == ["env-theirs"]
    (environment,) = exported["chat_environments"]
    assert (environment["setup_script"], environment["has_variables"]) == ("make", True)
    assert environment["repository_config"] == {
        "instructions": True,
        "skills": False,
        "hooks": True,
        "mcp_servers": False,
    }
    assert "sealed" not in str(environment)


def test_export_and_delete_include_the_chat_worktrees(harness: SimpleNamespace) -> None:
    """The deletion takes the account out of its worktree records, and keeps them for the cleanup of their folders.

    Args:
        harness: The test client and its engine.
    """
    with Session(harness.engine) as session:
        for owner, name in ((_EMAIL, "mine"), (_OTHER, "theirs")):
            session.add(
                ChatWorktreeModel(
                    conversation_id=name,
                    username=owner,
                    project_path="/code/shop",
                    worktree_path=f"/trees/{name}",
                    branch=name,
                )
            )
        session.commit()

    (tree,) = download_export(harness.client).json()["chat_worktrees"]
    assert (tree["conversation_id"], tree["project_path"], tree["worktree_path"], tree["branch"]) == (
        "mine",
        "/code/shop",
        "/trees/mine",
        "mine",
    )
    assert harness.client.post("/account/delete").status_code == 200
    with Session(harness.engine) as session:
        rows = session.execute(select(ChatWorktreeModel.conversation_id, ChatWorktreeModel.username)).all()
    assert sorted(map(tuple, rows)) == [("mine", ""), ("theirs", _OTHER)]


def test_export_and_delete_include_the_account_skills(harness: SimpleNamespace) -> None:
    """The export holds each file of the caller's skills, and the deletion leaves other accounts alone (SKY-1404).

    Args:
        harness: The test client and its engine.
    """
    upload = read_upload([("ברכה/SKILL.md", "Say שלום.".encode()), ("ברכה/logo.bin", b"\xff\x00")])
    store_skill(harness.engine, _EMAIL, upload, written_by="web")
    store_skill(harness.engine, _OTHER, upload, written_by="web")

    (skill,) = download_export(harness.client).json()["skills"]
    link = harness.client.post("/account/export/link").json()["url"]
    assert [len(account_store().list(prefix)) for prefix in (SKILL_PREFIX, EXPORT_PREFIX)] == [2, 1]
    assert harness.client.post("/account/delete").status_code == 200

    # The stored files of the account go with it, and an open link stops.
    with Session(harness.engine) as session:
        assert account_store().list("") == [session.scalar(select(AccountSkillModel.storage_key))]
        assert session.scalars(select(AccountExportModel)).all() == []
    assert harness.client.get(link).status_code == 404
    assert (skill["name"], skill["enabled"]) == ("ברכה", True)
    assert skill["files"] == [{"path": "SKILL.md", "text": "Say שלום."}, {"path": "logo.bin", "base64": "/wA="}]
    with Session(harness.engine) as session:
        assert session.scalars(select(AccountSkillModel.username)).all() == [_OTHER]


def test_export_and_delete_include_the_deleted_skills(harness: SimpleNamespace) -> None:
    """The records of deleted skills, which the Mac sync reads, belong to the account (SKY-1407).

    Args:
        harness: The test client and its engine.
    """
    upload = read_upload([("greet/SKILL.md", b"Hi.")])
    for owner in (_EMAIL, _OTHER):
        delete_skill(harness.engine, owner, store_skill(harness.engine, owner, upload, written_by="web"))

    (deletion,) = download_export(harness.client).json()["skill_deletions"]
    assert harness.client.post("/account/delete").status_code == 200

    assert set(deletion) == {"skill_id", "deleted_at"}
    with Session(harness.engine) as session:
        assert session.scalars(select(AccountSkillDeletionModel.username)).all() == [_OTHER]


def test_delete_drops_the_sandbox_images_when_no_thread_starts(
    harness: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without the delete thread, the request calls the provider itself: no job knows these images (SKY-1403).

    Args:
        harness: The test client and its engine.
        monkeypatch: Pytest's monkeypatch fixture.
    """
    dropped: list[str] = []
    provider = SimpleNamespace(drop=lambda image: dropped.append(image["id"]) or True)
    monkeypatch.setattr(chat_workspace, "VercelSnapshots", lambda: provider)
    with Session(harness.engine) as session:
        session.add(AgentConversationModel(id="mine", username=_EMAIL, title="t"))
        session.flush()
        session.add(
            ChatWorkspaceModel(
                id="ws-mine",
                conversation_id="mine",
                repository="acme/shop",
                ref="main",
                commit="c" * 40,
                snapshot={"id": "snap-mine", "builder": "box"},
            )
        )
        session.commit()
    failed = no_thread(monkeypatch, "chat-snapshot-delete")

    assert harness.client.post("/account/delete").status_code == 200

    assert failed
    assert dropped == ["snap-mine"]


def test_delete_answers_503_and_keeps_the_account_when_the_tree_purge_fails(harness: SimpleNamespace) -> None:
    """A failed tree purge is a 503 with its own code, and the account and its rows stay (SKY-733).

    Args:
        harness: The client and seeded data of the account-data routers.
    """
    with patch("core.api.account_data_service.tree_purge.purge_user", side_effect=TreePurgeError("packs/w1/p1 failed")):
        resp = harness.client.post("/account/delete")

    assert resp.status_code == 503
    assert resp.json()["code"] == "accounts.deletion_storage_unavailable"
    with Session(harness.engine) as session:
        assert session.get(UserModel, _EMAIL) is not None
        assert session.get(JobModel, f"job-{_EMAIL}") is not None


def test_delete_refuses_a_personal_access_token_and_keeps_the_account(harness: SimpleNamespace) -> None:
    """A personal access token cannot delete the account; nothing is removed (SKY-1195).

    Args:
        harness: The test client and its engine.
    """

    def token_user(request: Request) -> AuthenticatedUser:
        """Act as a caller that signed in with a personal access token."""
        request.state.auth_channel = "api_token"
        return AuthenticatedUser(username=_EMAIL, role="user", groups=())

    harness.app.dependency_overrides[get_authenticated_user] = token_user
    resp = harness.client.post("/account/delete")
    assert resp.status_code == 403
    assert resp.json()["code"] == "accounts.session_required"
    assert resp.json()["detail"] != "accounts.session_required"
    with Session(harness.engine) as session:
        assert session.get(UserModel, _EMAIL) is not None
        assert session.get(JobModel, f"job-{_EMAIL}") is not None


def test_delete_purges_owned_data_and_anonymizes_records(harness: SimpleNamespace) -> None:
    """Deletion removes owned rows, anonymizes financial/telemetry rows, spares others.

    Args:
        harness: The test client and its engine.
    """
    resp = harness.client.post("/account/delete")
    assert resp.status_code == 200
    assert resp.json()["deleted_rows"] > 0

    with Session(harness.engine) as session:
        assert session.get(UserModel, _EMAIL) is None
        assert session.get(JobModel, f"job-{_EMAIL}") is None
        assert session.get(DatasetModel, f"ds-{_EMAIL}") is None
        assert session.get(ApiTokenModel, _EMAIL) is None
        assert session.get(McpCallApprovalModel, f"hash-{_EMAIL}") is None
        assert session.get(McpCallApprovalModel, f"hash-{_OTHER}") is not None
        assert session.get(NotificationPreferenceModel, _EMAIL) is None

        tombstone = _wallet_tombstone(session)
        ledger = session.scalars(select(WalletLedgerModel).where(WalletLedgerModel.username == tombstone)).all()
        assert len(ledger) == 1
        assert not session.scalars(select(WalletLedgerModel).where(WalletLedgerModel.username == _EMAIL)).all()

        telemetry = session.scalars(
            select(TelemetryEventModel).where(TelemetryEventModel.event_name == f"view-{_EMAIL}")
        ).one()
        assert telemetry.username is None

        # The bystander account is entirely untouched.
        assert session.get(JobModel, f"job-{_OTHER}") is not None
        assert session.get(NotificationPreferenceModel, _OTHER) is not None
        assert session.scalars(select(WalletLedgerModel).where(WalletLedgerModel.username == _OTHER)).all()


def test_delete_removes_only_the_account_sign_in_guess_counts(harness: SimpleNamespace) -> None:
    """Deletion removes the account's failed-guess rows, which hold client addresses (SKY-1195).

    Args:
        harness: The test client and its engine.
    """
    with Session(harness.engine) as session:
        for email in (_EMAIL, _OTHER):
            session.add(
                EmailVerificationAttemptModel(
                    email=email, source="203.0.113.7", attempts=2, expires_at=datetime.now(UTC) + timedelta(minutes=5)
                )
            )
        session.commit()

    assert harness.client.post("/account/delete").status_code == 200

    with Session(harness.engine) as session:
        assert session.get(EmailVerificationAttemptModel, (_EMAIL, "203.0.113.7")) is None
        assert session.get(EmailVerificationAttemptModel, (_OTHER, "203.0.113.7")) is not None


def test_delete_removes_only_the_account_image_builds(harness: SimpleNamespace) -> None:
    """Deletion removes the user's box image builds and their logs, and keeps another user's (SKY-737).

    Args:
        harness: The test client and its engine.
    """
    with Session(harness.engine) as session:
        for username in (_EMAIL, _OTHER):
            session.add(ImageBuildModel(username=username, input_hash="sha256:abc", builder="local", log="step 1/2"))
        session.commit()

    resp = harness.client.post("/account/delete")
    assert resp.status_code == 200

    with Session(harness.engine) as session:
        owners = session.scalars(select(ImageBuildModel.username)).all()
    assert owners == [_OTHER]


class _FakeImageRegistry:
    """Record each repository delete, like the user image registry (SKY-891)."""

    def __init__(self, *, refuse: bool = False) -> None:
        """Start with no deletes.

        Args:
            refuse: Whether each delete fails.
        """
        self.refuse = refuse
        self.repositories: list[str] = []

    def delete_repository(self, owner: str) -> None:
        """Record one repository delete, or refuse it.

        Args:
            owner: The registry repository's owner.

        Raises:
            ImageRegistryError: When the fake refuses deletes.
        """
        if self.refuse:
            raise ImageRegistryError("refused")
        self.repositories.append(owner)


@pytest.fixture(autouse=True)
def vercel_copy_deletes(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record each Vercel copy delete instead of calling Vercel (SKY-895).

    Args:
        monkeypatch: Pytest monkeypatch.

    Returns:
        The owners whose copies the deletion deleted.
    """
    owners: list[str] = []
    monkeypatch.setattr(account_data_service, "delete_copies", owners.append)
    return owners


def _seed_image_builds(engine: Engine) -> None:
    """Give each account a pushed build, and the owner a failed build and a local build.

    Args:
        engine: The test database.
    """
    with Session(engine) as session:
        for username, digest in ((_EMAIL, "a"), (_OTHER, "b")):
            image = f"registry.example/users/{image_owner(username)}@sha256:" + digest * 64
            session.add(ImageBuildModel(username=username, input_hash="h1", builder="codebuild", image=image))
        session.add(ImageBuildModel(username=_EMAIL, input_hash="h2", builder="codebuild", image=None))
        session.add(ImageBuildModel(username=_EMAIL, input_hash="h3", builder="local", image="sha256:" + "c" * 64))
        session.commit()


@pytest.mark.parametrize("seed", [True, False], ids=["with-builds", "no-builds"])
def test_delete_removes_the_account_repository_from_the_registry(
    harness: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, seed: bool, vercel_copy_deletes: list[str]
) -> None:
    """Deletion deletes only the account's own repository and its Vercel copies, with or without build rows (SKY-891, SKY-895).

    A build can push an image or its cache and stop before it records a row,
    so the delete never depends on the rows.

    Args:
        harness: The test client and its engine.
        monkeypatch: Pytest monkeypatch.
        seed: Whether the account has build rows.
        vercel_copy_deletes: The owners whose Vercel copies the deletion deleted.
    """
    if seed:
        _seed_image_builds(harness.engine)
    registry = _FakeImageRegistry()
    monkeypatch.setattr(account_data_service, "image_registry", lambda **_: registry)

    resp = harness.client.post("/account/delete")

    assert resp.status_code == 200
    assert registry.repositories == [image_owner(_EMAIL)]
    assert vercel_copy_deletes == [image_owner(_EMAIL)]


def _bad_prefix_registry(**_: Any) -> None:
    """Fail as ``image_registry`` does when its prefix setting is not an ECR prefix URI.

    Args:
        **_: The factory's options.

    Raises:
        ImageRegistryError: Always.
    """
    raise ImageRegistryError("not an ECR repository prefix URI")


@pytest.mark.parametrize(
    "image_registry",
    [
        pytest.param(lambda **_: _FakeImageRegistry(refuse=True), id="refused-delete"),
        pytest.param(_bad_prefix_registry, id="bad-prefix"),
    ],
)
def test_an_image_registry_failure_answers_503_and_keeps_the_account(
    harness: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, image_registry: Callable[..., Any]
) -> None:
    """A refused delete or a bad prefix is a 503, and the account stays (SKY-891).

    Args:
        harness: The test client and its engine.
        monkeypatch: Pytest monkeypatch.
        image_registry: The registry factory under test.
    """
    _seed_image_builds(harness.engine)
    monkeypatch.setattr(account_data_service, "image_registry", image_registry)

    resp = harness.client.post("/account/delete")

    assert resp.status_code == 503
    assert resp.json()["code"] == "accounts.deletion_storage_unavailable"
    with Session(harness.engine) as session:
        assert session.get(UserModel, _EMAIL) is not None
        assert session.scalars(select(ImageBuildModel).where(ImageBuildModel.username == _EMAIL)).all()


def test_no_registry_skips_the_registry_delete(
    harness: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, vercel_copy_deletes: list[str]
) -> None:
    """A deployment with no registry prefix deletes the account with no registry or Vercel call (SKY-891, SKY-895).

    Args:
        harness: The test client and its engine.
        monkeypatch: Pytest monkeypatch.
        vercel_copy_deletes: The owners whose Vercel copies the deletion deleted.
    """
    _seed_image_builds(harness.engine)
    monkeypatch.setattr(image_registry_module.settings, "user_images_repository_prefix_uri", "")
    monkeypatch.setattr(image_registry_module, "boto3", None)

    resp = harness.client.post("/account/delete")

    assert resp.status_code == 200
    with Session(harness.engine) as session:
        assert session.get(UserModel, _EMAIL) is None
    assert vercel_copy_deletes == []


def test_a_refused_registry_delete_keeps_the_account(harness: SimpleNamespace) -> None:
    """A registry that refuses a delete rolls the deletion back, so a retry deletes the rest (SKY-891).

    Args:
        harness: The test client and its engine.
    """
    _seed_image_builds(harness.engine)
    with Session(harness.engine) as session, pytest.raises(ImageRegistryError):
        delete_account(session, _EMAIL, registry_for=lambda: _FakeImageRegistry(refuse=True))

    with Session(harness.engine) as session:
        assert session.scalars(select(ImageBuildModel).where(ImageBuildModel.username == _EMAIL)).all()
        assert session.scalars(select(UserModel).where(UserModel.email == _EMAIL)).all()


def test_a_refused_vercel_copy_delete_answers_503_and_keeps_the_account(
    harness: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refused delete of the Vercel copies is a 503, and the account stays for a retry (SKY-895).

    Args:
        harness: The test client and its engine.
        monkeypatch: Pytest monkeypatch.
    """

    def refuse(owner: str) -> None:
        """Refuse the delete, as Vercel does.

        Args:
            owner: The owner of the copies.

        Raises:
            ImageRegistryError: Always.
        """
        raise ImageRegistryError("refused")

    _seed_image_builds(harness.engine)
    monkeypatch.setattr(account_data_service, "image_registry", lambda **_: _FakeImageRegistry())
    monkeypatch.setattr(account_data_service, "delete_copies", refuse)

    resp = harness.client.post("/account/delete")

    assert resp.status_code == 503
    assert resp.json()["code"] == "accounts.deletion_storage_unavailable"
    with Session(harness.engine) as session:
        assert session.get(UserModel, _EMAIL) is not None


@pytest.mark.parametrize("status", ["pending", "validating", "running"])
def test_a_run_in_progress_refuses_the_deletion_with_a_registry(
    harness: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    """A run that is not finished answers 409 and deletes nothing, not even the repository (SKY-891).

    Its build could push again after the repository delete, and the registry
    would make the repository again with the user's layers in it.

    Args:
        harness: The test client and its engine.
        monkeypatch: Pytest monkeypatch.
        status: The status of the account's unfinished run.
    """
    with Session(harness.engine) as session:
        session.add(JobModel(optimization_id="job-active", username=_EMAIL, status=status))
        session.commit()
    registry = _FakeImageRegistry()
    monkeypatch.setattr(account_data_service, "image_registry", lambda **_: registry)

    resp = harness.client.post("/account/delete")

    assert resp.status_code == 409
    assert resp.json()["code"] == "accounts.deletion_runs_active"
    assert registry.repositories == []
    with Session(harness.engine) as session:
        assert session.get(UserModel, _EMAIL) is not None
        assert session.get(JobModel, "job-active") is not None
        assert session.get(JobModel, f"job-{_EMAIL}") is not None


@pytest.mark.parametrize("status", ["success", "failed", "cancelled", "stopped", "paused"])
def test_finished_runs_allow_the_deletion_with_a_registry(
    harness: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    """Runs in a terminal status do not block the deletion (SKY-891).

    Args:
        harness: The test client and its engine.
        monkeypatch: Pytest monkeypatch.
        status: The terminal status of the account's run.
    """
    with Session(harness.engine) as session:
        session.add(JobModel(optimization_id="job-done", username=_EMAIL, status=status))
        session.commit()
    registry = _FakeImageRegistry()
    monkeypatch.setattr(account_data_service, "image_registry", lambda **_: registry)

    resp = harness.client.post("/account/delete")

    assert resp.status_code == 200
    assert registry.repositories == [image_owner(_EMAIL)]


def test_a_cancelled_run_whose_worker_holds_its_lease_refuses_the_deletion(
    harness: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancelled run with a live worker lease answers 409, because its image build may still push (SKY-891).

    Args:
        harness: The test client and its engine.
        monkeypatch: Pytest monkeypatch.
    """
    with Session(harness.engine) as session:
        session.add(
            JobModel(
                optimization_id="job-stopping",
                username=_EMAIL,
                status="cancelled",
                claimed_by="worker-pod",
                lease_expires_at=datetime.now(UTC) + timedelta(minutes=1),
            )
        )
        session.commit()
    registry = _FakeImageRegistry()
    monkeypatch.setattr(account_data_service, "image_registry", lambda **_: registry)

    resp = harness.client.post("/account/delete")

    assert resp.status_code == 409
    assert resp.json()["code"] == "accounts.deletion_runs_active"
    assert registry.repositories == []
    with Session(harness.engine) as session:
        assert session.get(UserModel, _EMAIL) is not None


def test_a_cancelled_run_with_an_expired_worker_lease_allows_the_deletion(
    harness: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancelled run whose worker lease ran out has no live build, so it does not block the deletion (SKY-891).

    Args:
        harness: The test client and its engine.
        monkeypatch: Pytest monkeypatch.
    """
    with Session(harness.engine) as session:
        session.add(
            JobModel(
                optimization_id="job-orphan",
                username=_EMAIL,
                status="cancelled",
                claimed_by="dead-pod",
                lease_expires_at=datetime.now(UTC) - timedelta(minutes=1),
            )
        )
        session.commit()
    registry = _FakeImageRegistry()
    monkeypatch.setattr(account_data_service, "image_registry", lambda **_: registry)

    resp = harness.client.post("/account/delete")

    assert resp.status_code == 200
    assert registry.repositories == [image_owner(_EMAIL)]


class _FakeCodeBuild:
    """Answer CodeBuild's build reads and record each stop (SKY-896)."""

    def __init__(self, *, complete: bool = False, fail: bool = False) -> None:
        """Start with no reads and no stops.

        Args:
            complete: Whether each build reads as complete.
            fail: Whether each read fails.
        """
        self.complete = complete
        self.fail = fail
        self.reads: list[list[str]] = []
        self.stopped: list[str] = []

    def batch_get_builds(self, *, ids: list[str]) -> dict[str, Any]:
        """Record one read and answer each build's state.

        Args:
            ids: The build ids.

        Returns:
            The builds, as CodeBuild returns them.

        Raises:
            BotoCoreError: When the fake fails.
        """
        if self.fail:
            raise BotoCoreError()
        self.reads.append(ids)
        return {"builds": [{"id": build_id, "buildComplete": self.complete} for build_id in ids]}

    def stop_build(self, *, id: str) -> dict[str, Any]:
        """Record one stop.

        Args:
            id: The build id.

        Returns:
            An empty CodeBuild answer.
        """
        self.stopped.append(id)
        return {}


def _seed_orphan_build(engine: Engine) -> None:
    """Seed the trace of a hard-killed worker: a cancelled run with an expired lease and a started build.

    Another account also has a started build, which the deletion must not read,
    and the account has a build id older than CodeBuild's longest build.

    Args:
        engine: The test database.
    """
    with Session(engine) as session:
        session.add(
            JobModel(
                optimization_id="job-orphan",
                username=_EMAIL,
                status="cancelled",
                claimed_by="dead-pod",
                lease_expires_at=datetime.now(UTC) - timedelta(minutes=1),
            )
        )
        session.add(ImageBuildModel(username=_EMAIL, input_hash="h1", builder="codebuild", codebuild_id="images:1"))
        session.add(ImageBuildModel(username=_OTHER, input_hash="h1", builder="codebuild", codebuild_id="images:2"))
        session.add(
            ImageBuildModel(
                username=_EMAIL,
                input_hash="h0",
                builder="codebuild",
                codebuild_id="images:old",
                created_at=datetime.now(UTC) - account_data_service.BUILD_ID_MAX_AGE - timedelta(minutes=1),
            )
        )
        session.commit()


def test_a_hard_killed_worker_build_is_stopped_and_refuses_the_deletion_until_it_ends(
    harness: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deletion stops the build a hard-killed worker left, answers 409 while it runs, and goes on once it ends (SKY-896).

    A build id older than CodeBuild's longest build is not read.

    Args:
        harness: The test client and its engine.
        monkeypatch: Pytest monkeypatch.
    """
    _seed_orphan_build(harness.engine)
    registry = _FakeImageRegistry()
    codebuild = _FakeCodeBuild()
    monkeypatch.setattr(account_data_service, "image_registry", lambda **_: registry)
    monkeypatch.setattr(account_data_service, "codebuild_client", lambda region: codebuild)

    resp = harness.client.post("/account/delete")

    assert resp.status_code == 409
    assert resp.json()["code"] == "accounts.deletion_runs_active"
    assert codebuild.reads == [["images:1"]]
    assert codebuild.stopped == ["images:1"]
    assert registry.repositories == []
    with Session(harness.engine) as session:
        assert session.get(UserModel, _EMAIL) is not None

    codebuild.complete = True
    resp = harness.client.post("/account/delete")

    assert resp.status_code == 200
    assert codebuild.stopped == ["images:1"]
    assert registry.repositories == [image_owner(_EMAIL)]
    with Session(harness.engine) as session:
        assert session.scalars(select(ImageBuildModel.codebuild_id)).all() == ["images:2"]


def test_a_codebuild_failure_answers_503_and_keeps_the_account(
    harness: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When CodeBuild cannot report or stop the builds, deletion answers 503 and keeps the account (SKY-896).

    Args:
        harness: The test client and its engine.
        monkeypatch: Pytest monkeypatch.
    """
    _seed_orphan_build(harness.engine)
    registry = _FakeImageRegistry()
    monkeypatch.setattr(account_data_service, "image_registry", lambda **_: registry)
    monkeypatch.setattr(account_data_service, "codebuild_client", lambda region: _FakeCodeBuild(fail=True))

    resp = harness.client.post("/account/delete")

    assert resp.status_code == 503
    assert resp.json()["code"] == "accounts.deletion_storage_unavailable"
    assert registry.repositories == []
    with Session(harness.engine) as session:
        assert session.get(UserModel, _EMAIL) is not None


def test_another_account_run_in_progress_does_not_block_the_deletion(
    harness: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the account's own runs block its deletion (SKY-891).

    Args:
        harness: The test client and its engine.
        monkeypatch: Pytest monkeypatch.
    """
    with Session(harness.engine) as session:
        session.add(JobModel(optimization_id="job-bystander", username=_OTHER, status="running"))
        session.commit()
    registry = _FakeImageRegistry()
    monkeypatch.setattr(account_data_service, "image_registry", lambda **_: registry)

    resp = harness.client.post("/account/delete")

    assert resp.status_code == 200
    with Session(harness.engine) as session:
        assert session.get(JobModel, "job-bystander") is not None


def test_a_run_in_progress_does_not_block_the_deletion_without_a_registry(
    harness: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no user image registry, no build can push after the delete, so a running run does not block it.

    Args:
        harness: The test client and its engine.
        monkeypatch: Pytest monkeypatch.
    """
    with Session(harness.engine) as session:
        session.add(JobModel(optimization_id="job-active", username=_EMAIL, status="running"))
        session.commit()
    monkeypatch.setattr(image_registry_module.settings, "user_images_repository_prefix_uri", "")

    resp = harness.client.post("/account/delete")

    assert resp.status_code == 200
    with Session(harness.engine) as session:
        assert session.get(UserModel, _EMAIL) is None


def test_the_registry_delete_runs_after_the_main_rows_and_before_the_shard_purge(
    harness: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The repository delete runs after the wallet closure and the user row delete, before the shard purge (SKY-891).

    The registry has no rollback, so every main-database step runs first. The shard purge commits
    on its own and cannot roll back, so it runs after the registry delete.

    Args:
        harness: The test client and its engine.
        monkeypatch: Pytest monkeypatch.
    """
    steps: list[str] = []
    close = BudgetService.close_for_deleted_account
    purge_shards = tree_purge.purge_user_shards

    def _close(self: BudgetService, username: str, **kwargs: Any) -> int:
        """Record the wallet closure, then run it.

        Args:
            self: The budget service.
            username: The deleted account.
            **kwargs: The closure's options.

        Returns:
            The closure's result.
        """
        steps.append("close-wallet")
        return close(self, username, **kwargs)

    def _purge_shards(trees: tree_purge.TreePurgeSummary) -> int:
        """Record the shard purge, then run it.

        Args:
            trees: The tree purge of the account.

        Returns:
            The count of deleted shard rows.
        """
        steps.append("purge-shards")
        return purge_shards(trees)

    class _OrderRegistry(_FakeImageRegistry):
        """Record the repository delete and check that the user row is already gone."""

        def __init__(self, session: Session) -> None:
            """Keep the deletion session.

            Args:
                session: The session that runs the deletion.
            """
            super().__init__()
            self.session = session

        def delete_repository(self, owner: str) -> None:
            """Record the delete after the user row delete.

            Args:
                owner: The registry repository's owner.
            """
            assert self.session.get(UserModel, _EMAIL, populate_existing=True) is None
            steps.append("delete-repository")
            super().delete_repository(owner)

    monkeypatch.setattr(BudgetService, "close_for_deleted_account", _close)
    monkeypatch.setattr(tree_purge, "purge_user_shards", _purge_shards)
    with Session(harness.engine) as session:
        registry = _OrderRegistry(session)
        delete_account(session, _EMAIL, registry_for=lambda: registry)
        session.commit()

    assert steps == ["close-wallet", "delete-repository", "purge-shards"]
    assert registry.repositories == [image_owner(_EMAIL)]


def test_delete_oauth_account_needs_no_password(harness: SimpleNamespace) -> None:
    """An OAuth account (no users row, no password) deletes on bearer auth alone.

    Args:
        harness: The test client and its engine.
    """
    oauth_email = "sso@example.com"
    _seed_user_data(harness.engine, oauth_email, "cus_sso")
    harness.app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=oauth_email, role="user", groups=()
    )

    resp = harness.client.post("/account/delete")
    assert resp.status_code == 200

    with Session(harness.engine) as session:
        assert session.get(JobModel, f"job-{oauth_email}") is None
        assert session.get(BillingCustomerModel, oauth_email) is None


def test_delete_provisioned_oauth_account_needs_no_password(harness: SimpleNamespace) -> None:
    """An OAuth identity mirrored into ``users`` still deletes on bearer auth alone.

    Args:
        harness: The test client and its engine.
    """
    oauth_email = "mirrored@example.com"
    provisioned = harness.client.post(
        "/auth/oauth/provision",
        json={"email": oauth_email, "name": "Mirrored"},
        headers=_AUTH_HEADER,
    )
    assert provisioned.status_code == 200
    _seed_user_data(harness.engine, oauth_email, "cus_mirrored")
    harness.app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=oauth_email, role="user", groups=()
    )

    resp = harness.client.post("/account/delete")
    assert resp.status_code == 200

    with Session(harness.engine) as session:
        assert session.get(UserModel, oauth_email) is None
        assert session.get(JobModel, f"job-{oauth_email}") is None


def test_export_includes_channels_and_connectors_without_secrets(harness: SimpleNamespace) -> None:
    """Inbox, Chrome alerts, Slack and connectors are exported, their tokens are not.

    Args:
        harness: The test client and its engine.
    """
    body = download_export(harness.client).json()
    raw = json.dumps(body)

    assert body["export_format"] == "skynet-account-export/v2"
    assert [item["title"] for item in body["notifications"]] == ["Run finished"]
    assert body["push_subscriptions"][0]["push_service"] == "fcm.googleapis.com"
    device = body["mobile_devices"][0]
    assert (len(body["mobile_devices"]), device["locale"], device["environment"]) == (1, "de", "production")
    assert "token" not in device
    assert body["slack"]["team_name"] == "NOVA"
    assert body["connectors"][0]["account_label"] == "octocat"
    for secret in (
        "secret-",
        "auth-secret",
        "p256dh-key",
        f"feed{_EMAIL.encode().hex()}",
        "encrypted-bot-token",
        "encrypted-token",
    ):
        assert secret not in raw


@pytest.mark.parametrize("export_format", EXPORT_FORMATS)
def test_export_renders_every_format(harness: SimpleNamespace, export_format: str) -> None:
    """Each format downloads as a readable file holding the account's runs.

    Args:
        harness: The test client and its engine.
        export_format: The export format to download.
    """
    resp = download_export(harness.client, export_format)
    assert resp.status_code == 200
    disposition = resp.headers["content-disposition"]
    assert "attachment" in disposition
    job_id = f"job-{_EMAIL}"

    if export_format == "json":
        assert resp.json()["optimizations"][0]["optimization_id"] == job_id
    elif export_format == "pkl":
        assert disposition.endswith('.pkl"')
        assert pickle.loads(resp.content)["optimizations"][0]["optimization_id"] == job_id
    elif export_format == "xlsx":
        with zipfile.ZipFile(io.BytesIO(resp.content)) as book:
            assert "xl/workbook.xml" in book.namelist()
            assert 'name="optimizations"' in book.read("xl/workbook.xml").decode()
            sheets = "".join(book.read(n).decode() for n in book.namelist() if n.startswith("xl/worksheets/"))
            assert job_id in sheets
    else:
        with zipfile.ZipFile(io.BytesIO(resp.content)) as archive:
            names = archive.namelist()
            runs = next(n for n in names if n.endswith(f"/optimizations.{export_format}"))
            assert any(n.endswith(f"/billing_ledger.{export_format}") for n in names)
            data = archive.read(runs)
        if export_format == "csv":
            rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
            assert rows[0]["optimization_id"] == job_id
        else:
            reader = pq.read_table if export_format == "parquet" else feather.read_table
            assert reader(io.BytesIO(data)).column("optimization_id").to_pylist() == [job_id]


def test_export_rejects_unknown_format(harness: SimpleNamespace) -> None:
    """An unsupported format is a validation error, not a silent JSON fallback.

    Args:
        harness: The test client and its engine.
    """
    assert harness.client.post("/account/export/start", params={"format": "docx"}).status_code == 422


def test_delete_removes_channels_and_connectors(harness: SimpleNamespace) -> None:
    """Deletion clears the inbox, Chrome alerts, Slack link and connectors, sparing others.

    Args:
        harness: The test client and its engine.
    """
    assert harness.client.post("/account/delete").status_code == 200
    with Session(harness.engine) as session:
        for model in (
            NotificationModel,
            PushSubscriptionModel,
            MobileDeviceModel,
            SlackConnectionModel,
            UserConnectorModel,
        ):
            owners = set(session.scalars(select(model.username)))
            assert _EMAIL not in owners
            assert _OTHER in owners


def _wallet_tombstone(session: Session) -> str:
    """Return the tombstone name of the primary account's one closed wallet.

    Args:
        session: Open session on the harness engine.

    Returns:
        The closed wallet's ``deleted-user-<hash>-<random>`` username.
    """
    return session.scalars(
        select(BillingCustomerModel.username).where(
            BillingCustomerModel.username.startswith(f"{anonymized_username(_EMAIL)}-")
        )
    ).one()


def _open_wallets(engine: Any) -> None:
    """Give both seeded wallets a spendable balance and an unspent grant.

    Args:
        engine: The SQLite engine holding the seeded wallets.
    """
    with Session(engine) as session:
        for customer in session.scalars(select(BillingCustomerModel)):
            customer.balance_cents = 200
            customer.grant_remaining = 300
        session.commit()


def test_delete_closes_the_wallet_and_records_the_forfeited_balance(harness: SimpleNamespace) -> None:
    """Deletion leaves no open wallet: balance and grant go to zero, and a closure row explains it.

    Args:
        harness: The test client and its engine.
    """
    _open_wallets(harness.engine)
    assert harness.client.post("/account/delete").status_code == 200

    with Session(harness.engine) as session:
        assert session.get(BillingCustomerModel, _EMAIL) is None
        tombstone = _wallet_tombstone(session)
        wallet = session.get(BillingCustomerModel, tombstone)
        assert (wallet.balance_cents, wallet.grant_remaining) == (0, 0)
        assert wallet.stripe_customer_id == "cus_owner"
        closure = session.scalars(
            select(WalletLedgerModel).where(
                WalletLedgerModel.username == tombstone, WalletLedgerModel.kind == "closure"
            )
        ).one()
        assert closure.delta_cents == -200

        other = session.get(BillingCustomerModel, _OTHER)
        assert (other.balance_cents, other.grant_remaining) == (200, 300)


def test_migration_closes_wallets_deleted_before_the_fix(harness: SimpleNamespace) -> None:
    """The one-time migration closes old tombstone wallets and spares live ones.

    Args:
        harness: The test client and its engine.
    """
    _open_wallets(harness.engine)
    tombstone = anonymized_username(_EMAIL)
    with Session(harness.engine) as session:
        session.get(BillingCustomerModel, _EMAIL).username = tombstone
        session.add(
            BillingCustomerModel(
                username="deleted-user-look@example.com", stripe_customer_id="cus_look", balance_cents=50
            )
        )
        session.commit()
    migration = runpy.run_path(
        str(Path(__file__).resolve().parents[3] / "alembic/versions/1b5b259642df_close_deleted_account_wallets.py")
    )
    for _ in range(2):
        with harness.engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
            migration["upgrade"]()

    with Session(harness.engine) as session:
        wallet = session.get(BillingCustomerModel, tombstone)
        assert (wallet.balance_cents, wallet.grant_remaining) == (0, 0)
        closures = session.scalars(
            select(WalletLedgerModel.delta_cents).where(WalletLedgerModel.kind == "closure")
        ).all()
        assert closures == [-200]
        other = session.get(BillingCustomerModel, _OTHER)
        assert (other.balance_cents, other.grant_remaining) == (200, 300)
        assert session.get(BillingCustomerModel, "deleted-user-look@example.com").balance_cents == 50


@pytest.fixture(
    params=[
        "sqlite",
        pytest.param(
            "postgresql",
            marks=pytest.mark.skipif(
                not _PG_URL or not _PG_URL.startswith("postgresql"),
                reason="Set APP_BUDGET_TEST_DB_URL to an explicitly disposable PostgreSQL database.",
            ),
        ),
    ]
)
def full_schema_engine(request: pytest.FixtureRequest) -> Iterator[Engine]:
    """Yield SQLite, and PostgreSQL when supplied, with the full ORM schema.

    The PostgreSQL engine works in its own schema, which it drops at the end.

    Args:
        request: Selects the database dialect.

    Yields:
        Engine holding every table that account deletion touches.
    """
    if request.param == "sqlite":
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        yield engine
        engine.dispose()
        return
    schema = f"account_delete_test_{uuid4().hex}"
    admin = create_engine(_PG_URL)
    with admin.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    options = f"-csearch_path={schema},public -capplication_name={schema}"
    engine = create_engine(_PG_URL, connect_args={"options": options})
    try:
        Base.metadata.create_all(engine)
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()


def _sign_up_with_local_wallet(engine: Engine, balance_cents: int) -> None:
    """Create the user row, and the wallet and grant row that a first local credit writes.

    Args:
        engine: Engine holding the full schema.
        balance_cents: Spendable balance of the new wallet.
    """
    with Session(engine) as session:
        session.add(UserModel(email=_EMAIL, name="Owner", password_hash="x"))
        session.add(
            BillingCustomerModel(
                username=_EMAIL, stripe_customer_id=local_customer_id(_EMAIL), balance_cents=balance_cents
            )
        )
        session.add(WalletLedgerModel(username=_EMAIL, delta_cents=balance_cents, kind="grant", description="g"))
        session.commit()


def _delete(engine: Engine) -> None:
    """Delete the account in one committed transaction.

    Args:
        engine: Engine holding the full schema.
    """
    with Session(engine) as session:
        delete_account(session, _EMAIL)
        session.commit()


def test_repeat_deletion_of_one_email_keeps_each_closed_wallet(full_schema_engine: Engine) -> None:
    """Delete, sign up again and delete again: each deletion keeps its own closed wallet (SKY-602).

    Args:
        full_schema_engine: Engine holding the full schema.
    """
    _sign_up_with_local_wallet(full_schema_engine, 200)
    _delete(full_schema_engine)
    _sign_up_with_local_wallet(full_schema_engine, 70)
    _delete(full_schema_engine)

    with Session(full_schema_engine) as session:
        assert session.get(BillingCustomerModel, _EMAIL) is None
        wallets = session.scalars(select(BillingCustomerModel)).all()
        assert len(wallets) == 2
        for wallet in wallets:
            assert wallet.username.startswith(anonymized_username(_EMAIL))
            assert "@" not in wallet.username
            assert (wallet.balance_cents, wallet.grant_remaining) == (0, 0)
            assert wallet.stripe_customer_id.startswith(LOCAL_CUSTOMER_PREFIX)
            assert wallet.stripe_customer_id != local_customer_id(_EMAIL)
            # Each closed wallet keeps its own audit trail: its grant and its closure.
            ledger = session.scalars(
                select(WalletLedgerModel.delta_cents).where(WalletLedgerModel.username == wallet.username)
            ).all()
            assert sorted(ledger) in ([-200, 200], [-70, 70])
        assert len({wallet.username for wallet in wallets}) == 2


def test_migration_frees_the_local_ids_of_wallets_closed_before_the_fix(full_schema_engine: Engine) -> None:
    """A wallet closed before SKY-602 gives up the email's local id, so the account can sign up again.

    Args:
        full_schema_engine: Engine holding the full schema.
    """
    old_tombstone = anonymized_username(_EMAIL)
    with Session(full_schema_engine) as session:
        session.add_all(
            [
                BillingCustomerModel(username=old_tombstone, stripe_customer_id=local_customer_id(_EMAIL)),
                BillingCustomerModel(username=f"{old_tombstone}-real", stripe_customer_id="cus_kept"),
                BillingCustomerModel(username=_OTHER, stripe_customer_id=local_customer_id(_OTHER)),
            ]
        )
        session.commit()
    migration = runpy.run_path(
        str(Path(__file__).resolve().parents[3] / "alembic/versions/71fa5f622536_free_local_ids_of_closed_wallets.py")
    )
    for _ in range(2):
        with full_schema_engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
            migration["upgrade"]()

    _sign_up_with_local_wallet(full_schema_engine, 70)
    with Session(full_schema_engine) as session:
        assert session.get(BillingCustomerModel, old_tombstone).stripe_customer_id == local_customer_id(old_tombstone)
        assert session.get(BillingCustomerModel, f"{old_tombstone}-real").stripe_customer_id == "cus_kept"
        assert session.get(BillingCustomerModel, _OTHER).stripe_customer_id == local_customer_id(_OTHER)
        assert session.get(BillingCustomerModel, _EMAIL).stripe_customer_id == local_customer_id(_EMAIL)


def test_deletion_keeps_a_real_stripe_customer_id(full_schema_engine: Engine) -> None:
    """A closed wallet keeps its real Stripe customer id, so a later webhook still finds it.

    Args:
        full_schema_engine: Engine holding the full schema.
    """
    with Session(full_schema_engine) as session:
        session.add(BillingCustomerModel(username=_EMAIL, stripe_customer_id="cus_real"))
        session.commit()
    _delete(full_schema_engine)
    with Session(full_schema_engine) as session:
        wallet = session.scalars(select(BillingCustomerModel)).one()
        assert wallet.stripe_customer_id == "cus_real"
        assert wallet.username.startswith(anonymized_username(_EMAIL))


def _seed_budget_with_holds(engine: Engine, username: str, job_id: str | None = None) -> None:
    """Give an account a funded wallet and a budget with one operation in each ledger state.

    The reserved hold is unstarted work, the dispatched hold is a Vercel
    sandbox, the pending hold is a partly settled model call, and the settled
    operation is finished work.

    Args:
        engine: Engine holding the full schema.
        username: Owner of the wallet and the budget.
        job_id: The run the budget is attached to, or ``None`` for no run.
    """
    now = datetime.now(UTC)
    budget_id = f"budget-{username}"
    holds = {
        "reserved": ("model", "openrouter", 0),
        "dispatched": ("sandbox", "vercel", 0),
        "pending": ("model", "openrouter", 30),
        "settled": ("model", "openrouter", 100),
    }
    with Session(engine) as session:
        session.add(BillingCustomerModel(username=username, stripe_customer_id=f"cus-{username}", balance_cents=500))
        session.add(
            ExecutionBudgetModel(
                id=budget_id,
                username=username,
                creation_key=budget_id,
                creation_fingerprint="f",
                total_cents=100,
                state="attached",
                job_id=job_id,
                settled_units=130,
                wallet_settled_units=130,
                reserved_units=270,
                wallet_reserved_units=270,
                created_at=now,
                updated_at=now,
            )
        )
        session.flush()
        for state, (cost_kind, provider, actual) in holds.items():
            session.add(
                ExecutionOperationModel(
                    id=f"{state}-{username}",
                    budget_id=budget_id,
                    operation_key=state,
                    attempt=0,
                    generation=0,
                    phase="run",
                    cost_kind=cost_kind,
                    request_fingerprint="r",
                    admission_fingerprint="a",
                    price_snapshot={"provider": provider},
                    state=state,
                    max_units=100,
                    max_wallet_units=100,
                    actual_units=actual,
                    actual_wallet_units=actual,
                    created_at=now,
                    dispatched_at=None if state == "reserved" else now,
                    updated_at=now,
                )
            )
        session.commit()


def _swept(engine: Engine) -> set[str]:
    """Return the operations that the model and Vercel reconciliation sweeps select.

    Args:
        engine: Engine holding the full schema.

    Returns:
        Operation ids the two sweeps would read on their next pass.
    """
    service = BudgetService(engine=engine)
    return {
        operation_id
        for provider, cost_kind in (("openrouter", "model"), ("vercel", "sandbox"))
        for operation_id, _ in service.unsettled_operations(provider=provider, cost_kind=cost_kind)
    }


def test_deletion_releases_the_open_holds_so_the_sweep_skips_them(full_schema_engine: Engine) -> None:
    """A deleted account leaves no hold for the reconciliation sweep, and a live account keeps its holds.

    Args:
        full_schema_engine: Engine holding the full schema.
    """
    _seed_budget_with_holds(full_schema_engine, _EMAIL)
    _seed_budget_with_holds(full_schema_engine, _OTHER)
    assert _swept(full_schema_engine) == {
        f"{state}-{username}" for state in ("dispatched", "pending") for username in (_EMAIL, _OTHER)
    }

    _delete(full_schema_engine)

    assert _swept(full_schema_engine) == {f"dispatched-{_OTHER}", f"pending-{_OTHER}"}
    with Session(full_schema_engine) as session:
        states = {
            operation.id: operation.state
            for operation in session.scalars(select(ExecutionOperationModel).order_by(ExecutionOperationModel.id))
        }
        assert {key: value for key, value in states.items() if key.endswith(_EMAIL)} == {
            f"reserved-{_EMAIL}": "released",
            f"dispatched-{_EMAIL}": "released",
            f"pending-{_EMAIL}": "released",
            f"settled-{_EMAIL}": "settled",
        }
        assert {key: value for key, value in states.items() if key.endswith(_OTHER)} == {
            f"reserved-{_OTHER}": "reserved",
            f"dispatched-{_OTHER}": "dispatched",
            f"pending-{_OTHER}": "pending",
            f"settled-{_OTHER}": "settled",
        }
        closed = session.get(ExecutionBudgetModel, f"budget-{_EMAIL}")
        assert (closed.state, closed.blocked_reason) == ("closed", "account_deleted")
        assert (closed.reserved_units, closed.wallet_reserved_units) == (0, 0)
        assert (closed.settled_units, closed.wallet_settled_units) == (130, 130)
        live = session.get(ExecutionBudgetModel, f"budget-{_OTHER}")
        assert (live.state, live.blocked_reason, live.reserved_units) == ("attached", None, 270)


def test_deletion_closes_the_budget_of_a_run_as_account_deleted_and_releases_each_hold_once(
    full_schema_engine: Engine,
) -> None:
    """A run's budget goes through the run close and then the account close, and ends as one account close (SKY-733).

    The run close releases the reserved hold and detaches the budget. The account close then releases the
    started holds and sets the reason, so each hold is released one time and the reserved units reach zero.

    Args:
        full_schema_engine: Engine holding the full schema.
    """
    run_id = "run-of-owner"
    with Session(full_schema_engine) as session:
        session.add(JobModel(optimization_id=run_id, username=_EMAIL, status="running"))
        session.commit()
    _seed_budget_with_holds(full_schema_engine, _EMAIL, job_id=run_id)

    _delete(full_schema_engine)

    with Session(full_schema_engine) as session:
        assert session.get(JobModel, run_id) is None
        closed = session.get(ExecutionBudgetModel, f"budget-{_EMAIL}")
        assert (closed.state, closed.job_id, closed.blocked_reason) == ("closed", None, "account_deleted")
        assert (closed.reserved_units, closed.wallet_reserved_units) == (0, 0)
        assert (closed.settled_units, closed.wallet_settled_units) == (130, 130)
        assert {
            operation.id: operation.state
            for operation in session.scalars(select(ExecutionOperationModel).order_by(ExecutionOperationModel.id))
        } == {
            f"reserved-{_EMAIL}": "released",
            f"dispatched-{_EMAIL}": "released",
            f"pending-{_EMAIL}": "released",
            f"settled-{_EMAIL}": "settled",
        }


def test_refund_that_resolved_the_email_before_deletion_reverses_the_closure(full_schema_engine: Engine) -> None:
    """A refund webhook that resolved the email before the deletion finds the closed wallet (SKY-601).

    Args:
        full_schema_engine: Engine holding the full schema.
    """
    with Session(full_schema_engine) as session:
        session.add(BillingCustomerModel(username=_EMAIL, stripe_customer_id="cus_real", balance_cents=300))
        session.add(
            WalletLedgerModel(
                username=_EMAIL,
                delta_cents=500,
                kind="topup",
                description="Top-up",
                stripe_payment_intent_id="pi_race",
            )
        )
        session.commit()
    service = StripeBillingService(engine=full_schema_engine)
    resolve = service._pi_clawback_context
    deleted: list[bool] = []

    def _resolve_then_delete(session: Session, payment_intent: str) -> tuple[str | None, int, int]:
        """Resolve the owner, then let the deletion commit once before the webhook locks the wallet.

        Args:
            session: The webhook's open session.
            payment_intent: The refunded PaymentIntent id.

        Returns:
            The owner, granted and clawed cents that the ledger holds at the call.
        """
        context = resolve(session, payment_intent)
        if not deleted:
            deleted.append(True)
            _delete(full_schema_engine)
        return context

    with (
        patch.object(service, "_pi_clawback_context", _resolve_then_delete),
        patch("core.billing.service.send_alert"),
        Session(full_schema_engine) as session,
    ):
        service._on_charge_refunded(session, "evt_race", {"payment_intent": "pi_race", "amount_refunded": 500})
        session.commit()

    with Session(full_schema_engine) as session:
        assert session.get(BillingCustomerModel, _EMAIL) is None
        wallet = session.scalars(select(BillingCustomerModel)).one()
        assert wallet.username.startswith(anonymized_username(_EMAIL))
        # The refund returns the 300 forfeited cents; only the 200 spent cents stay owed.
        assert (wallet.balance_cents, wallet.debt_cents) == (0, 200)
        ledger = session.scalars(
            select(WalletLedgerModel)
            .where(WalletLedgerModel.kind.in_(("closure", "refund")))
            .order_by(WalletLedgerModel.id)
        ).all()
        assert {row.username for row in ledger} == {wallet.username}
        assert [(row.kind, row.delta_cents, row.uncollected_cents) for row in ledger] == [
            ("closure", -300, None),
            ("closure", 300, None),
            ("refund", -300, 200),
        ]


def _seed_tree_pack(engine: Engine) -> None:
    """Add the user, a workspace, and a tree object in a pack older than the grace time.

    Args:
        engine: Engine holding the full schema.
    """
    with Session(engine) as session:
        session.add(UserModel(email=_EMAIL, name="Owner", password_hash="x"))
        session.add(WorkspaceModel(id="ws-1", username=_EMAIL))
        # Older than the grace time, so the purge lists the pack for deletion after the commit.
        session.add(
            StoragePackModel(
                pack_key="packs/w1/p1",
                worker_id="w1",
                byte_size=10,
                created_at=datetime.now(UTC) - timedelta(hours=1),
            )
        )
        session.add(
            TreeObjectModel(
                username=_EMAIL, object_id="o1", byte_size=10, pack_key="packs/w1/p1", pack_offset=0, pack_length=10
            )
        )
        session.commit()


def _fail(keys: list[str]) -> None:
    """Fail like an S3 outage.

    Args:
        keys: The object keys.

    Raises:
        OSError: Always.
    """
    raise OSError("S3 is down")


def test_deletion_purges_the_tree_rows_and_deletes_the_packs_after_the_commit(full_schema_engine: Engine) -> None:
    """Account deletion purges the trees and workspaces, and deletes the own packs after the commit (SKY-733).

    A failed pack delete after the commit keeps the pack row, which no row points at, and a retry deletes it.

    Args:
        full_schema_engine: Engine holding the full schema.
    """
    _seed_tree_pack(full_schema_engine)

    with patch("core.storage.tree_purge.bucket_deleter", return_value=_fail):
        with Session(full_schema_engine) as session:
            summary = delete_account(session, _EMAIL)
            session.commit()
        with pytest.raises(TreePurgeError):
            delete_unused_packs(full_schema_engine, summary.trees)
    with Session(full_schema_engine) as session:
        assert session.get(UserModel, _EMAIL) is None
        assert session.scalars(select(TreeObjectModel)).all() == []
        assert session.scalars(select(WorkspaceModel)).all() == []
        assert session.scalars(select(StoragePackModel.pack_key)).all() == ["packs/w1/p1"]

    deleted: list[str] = []
    summary.trees.delete_objects = deleted.extend
    assert delete_unused_packs(full_schema_engine, summary.trees) == 1

    assert deleted == ["packs/w1/p1"]
    with Session(full_schema_engine) as session:
        assert session.scalars(select(StoragePackModel)).all() == []


def test_a_failure_after_the_purge_and_before_the_commit_keeps_the_pack_objects(full_schema_engine: Engine) -> None:
    """A deletion step after the tree purge fails; no pack object is deleted, and every row stays (SKY-733).

    Args:
        full_schema_engine: Engine holding the full schema.
    """
    _seed_tree_pack(full_schema_engine)
    deleted: list[str] = []

    with (
        patch("core.storage.tree_purge.bucket_deleter", return_value=deleted.extend),
        patch.object(BudgetService, "close_for_deleted_account", side_effect=RuntimeError("database is gone")),
        Session(full_schema_engine) as session,
        pytest.raises(RuntimeError, match="database is gone"),
    ):
        delete_account(session, _EMAIL)

    assert deleted == []
    with Session(full_schema_engine) as session:
        assert session.get(UserModel, _EMAIL) is not None
        assert session.scalars(select(TreeObjectModel.pack_key)).all() == ["packs/w1/p1"]
        assert session.scalars(select(StoragePackModel.pack_key)).all() == ["packs/w1/p1"]


def test_deletion_purges_the_tree_rows_on_the_step_log_shards_that_the_settings_name(
    full_schema_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Account deletion deletes the account's tree object on a ``STEP_LOG_SHARDS`` shard, and its pack after the commit.

    Args:
        full_schema_engine: Engine holding the full schema.
        tmp_path: Pytest's temporary folder.
        monkeypatch: Pytest's monkeypatch.
    """
    shard_url = f"sqlite:///{tmp_path / 's2.sqlite'}"
    shard = create_engine(shard_url)
    Base.metadata.create_all(
        shard, tables=[AgentStepModel.__table__, TreeObjectModel.__table__, StoragePackModel.__table__]
    )
    with Session(shard) as session:
        session.add(
            StoragePackModel(
                pack_key="packs/w1/p1", worker_id="w1", byte_size=10, created_at=datetime.now(UTC) - timedelta(hours=1)
            )
        )
        session.add(
            TreeObjectModel(
                username=_EMAIL, object_id="o1", byte_size=10, pack_key="packs/w1/p1", pack_offset=0, pack_length=10
            )
        )
        session.commit()
    with Session(full_schema_engine) as session:
        session.add(UserModel(email=_EMAIL, name="Owner", password_hash="x"))
        session.commit()
    monkeypatch.setattr(settings, "step_log_shards", {"s2": SecretStr(shard_url)})
    deleted: list[str] = []

    with patch("core.storage.tree_purge.bucket_deleter", return_value=deleted.extend):
        with Session(full_schema_engine) as session:
            summary = delete_account(session, _EMAIL)
            session.commit()
        assert delete_unused_packs(full_schema_engine, summary.trees) == 1

    assert deleted == ["packs/w1/p1"]
    with Session(shard) as session:
        assert session.scalars(select(TreeObjectModel)).all() == []
        assert session.scalars(select(StoragePackModel)).all() == []


def test_deletion_purges_the_step_log_shards_after_every_main_statement(
    full_schema_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other shards commit their purge after the last main statement, right before the main commit.

    Args:
        full_schema_engine: Engine holding the full schema.
        tmp_path: Pytest's temporary folder.
        monkeypatch: Pytest's monkeypatch.
    """
    shard_url = f"sqlite:///{tmp_path / 's2.sqlite'}"
    Base.metadata.create_all(
        create_engine(shard_url),
        tables=[AgentStepModel.__table__, TreeObjectModel.__table__, StoragePackModel.__table__],
    )
    _seed_tree_pack(full_schema_engine)
    monkeypatch.setattr(settings, "step_log_shards", {"s2": SecretStr(shard_url)})
    events: list[str] = []
    real_purge = tree_purge.purge_user_shards

    def _record_statement(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        """Record one main statement.

        Args:
            conn: The connection.
            cursor: The cursor.
            statement: The SQL text.
            *args: The other event arguments.
        """
        events.append(statement.split("(")[0].strip())

    def _purge_shards(summary: Any) -> int:
        """Record the shard purge, then run it.

        Args:
            summary: The purge summary.

        Returns:
            The count of rows deleted on the shards.
        """
        events.append("shard purge")
        return real_purge(summary)

    event.listen(full_schema_engine, "before_cursor_execute", _record_statement)
    try:
        with (
            patch("core.storage.tree_purge.bucket_deleter", return_value=[].extend),
            patch("core.api.account_data_service.tree_purge.purge_user_shards", _purge_shards),
            Session(full_schema_engine) as session,
        ):
            delete_account(session, _EMAIL)
            assert events[-1] == "shard purge"
            session.commit()
    finally:
        event.remove(full_schema_engine, "before_cursor_execute", _record_statement)

    assert any(statement.startswith("DELETE FROM users") for statement in events[:-1])


def test_a_main_failure_after_the_tree_row_deletes_keeps_the_shard_rows(
    full_schema_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A main step after the tree row deletes fails; the shard purge has not run, so the shard rows stay (SKY-733).

    Args:
        full_schema_engine: Engine holding the full schema.
        tmp_path: Pytest's temporary folder.
        monkeypatch: Pytest's monkeypatch.
    """
    shard_url = f"sqlite:///{tmp_path / 's2.sqlite'}"
    shard = create_engine(shard_url)
    Base.metadata.create_all(
        shard, tables=[AgentStepModel.__table__, TreeObjectModel.__table__, StoragePackModel.__table__]
    )
    with Session(shard) as session:
        session.add(
            StoragePackModel(
                pack_key="packs/w1/s2", worker_id="w1", byte_size=10, created_at=datetime.now(UTC) - timedelta(hours=1)
            )
        )
        session.add(
            TreeObjectModel(
                username=_EMAIL, object_id="o2", byte_size=10, pack_key="packs/w1/s2", pack_offset=0, pack_length=10
            )
        )
        session.commit()
    _seed_tree_pack(full_schema_engine)
    monkeypatch.setattr(settings, "step_log_shards", {"s2": SecretStr(shard_url)})

    with (
        patch("core.storage.tree_purge.bucket_deleter", return_value=[].extend),
        patch.object(BudgetService, "close_for_deleted_account", side_effect=RuntimeError("database is gone")),
        Session(full_schema_engine) as session,
        pytest.raises(RuntimeError, match="database is gone"),
    ):
        delete_account(session, _EMAIL)

    with Session(shard) as session:
        assert session.scalars(select(TreeObjectModel.object_id)).all() == ["o2"]
        assert session.scalars(select(StoragePackModel.pack_key)).all() == ["packs/w1/s2"]


def test_delete_answers_503_and_keeps_the_account_when_a_run_records_an_unknown_shard(
    harness: SimpleNamespace,
) -> None:
    """A run on a step log shard that the map does not have stops the deletion with a 503 (SKY-733).

    Args:
        harness: The client and seeded data of the account-data routers.
    """
    with Session(harness.engine) as session:
        session.execute(update(JobModel).where(JobModel.optimization_id == f"job-{_EMAIL}").values(step_log_shard="s9"))
        session.commit()

    resp = harness.client.post("/account/delete")

    assert resp.status_code == 503
    assert resp.json()["code"] == "accounts.deletion_storage_unavailable"
    with Session(harness.engine) as session:
        assert session.get(UserModel, _EMAIL) is not None
        assert session.get(JobModel, f"job-{_EMAIL}") is not None


def test_deletion_fails_and_keeps_the_account_when_a_step_log_shard_fails(
    full_schema_engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A step log shard that cannot connect fails the deletion with its name; the account and its rows stay.

    Args:
        full_schema_engine: Engine holding the full schema.
        tmp_path: Pytest's temporary folder.
        monkeypatch: Pytest's monkeypatch.
    """
    _seed_tree_pack(full_schema_engine)
    monkeypatch.setattr(
        settings, "step_log_shards", {"s2": SecretStr(f"sqlite:///{tmp_path / 'missing' / 's2.sqlite'}")}
    )

    with (
        patch("core.storage.tree_purge.bucket_deleter", return_value=[].extend),
        Session(full_schema_engine) as session,
        pytest.raises(TreePurgeError, match="step log shard 's2'"),
    ):
        delete_account(session, _EMAIL)

    with Session(full_schema_engine) as session:
        assert session.get(UserModel, _EMAIL) is not None
        assert session.scalars(select(TreeObjectModel.pack_key)).all() == ["packs/w1/p1"]


def test_delete_answers_200_when_the_pack_delete_after_the_commit_fails(harness: SimpleNamespace) -> None:
    """The account is gone after the commit, so a failed pack delete is logged and the pack row stays (SKY-733).

    Args:
        harness: The test client and its engine.
    """
    with Session(harness.engine) as session:
        session.add(
            StoragePackModel(
                pack_key="packs/w1/p1", worker_id="w1", byte_size=10, created_at=datetime.now(UTC) - timedelta(hours=1)
            )
        )
        session.add(
            TreeObjectModel(
                username=_EMAIL, object_id="o1", byte_size=10, pack_key="packs/w1/p1", pack_offset=0, pack_length=10
            )
        )
        session.commit()

    with patch("core.storage.tree_purge.bucket_deleter", return_value=_fail):
        resp = harness.client.post("/account/delete")

    assert resp.status_code == 200
    with Session(harness.engine) as session:
        assert session.get(UserModel, _EMAIL) is None
        assert session.scalars(select(TreeObjectModel)).all() == []
        assert session.scalars(select(StoragePackModel.pack_key)).all() == ["packs/w1/p1"]


def _seed_chat_and_pack(engine: Engine) -> str:
    """Seed a chat of the account and one old pack that only the account's tree points at.

    Args:
        engine: The harness engine.

    Returns:
        The id of the seeded chat.
    """
    conversation_id = str(uuid4())
    with Session(engine) as session:
        session.add(AgentConversationModel(id=conversation_id, username=_EMAIL, title="t"))
        session.add(
            StoragePackModel(
                pack_key="packs/w1/p1", worker_id="w1", byte_size=10, created_at=datetime.now(UTC) - timedelta(hours=1)
            )
        )
        session.add(
            TreeObjectModel(
                username=_EMAIL, object_id="o1", byte_size=10, pack_key="packs/w1/p1", pack_offset=0, pack_length=10
            )
        )
        session.commit()
    return conversation_id


def _session_that_fails(step: str) -> type[Session]:
    """Build a session class whose pack re-read or pack row delete raises a database error.

    Args:
        step: ``"read"`` fails ``scalars``; ``"delete"`` fails ``execute``.

    Returns:
        The session class.
    """

    class _FailingSession(Session):
        """A session that fails one database step of the pack delete."""

        def scalars(self, *args: Any, **kwargs: Any) -> Any:
            """Fail the pack re-read, or run it.

            Args:
                *args: The statement and its parameters.
                **kwargs: The execution options.

            Returns:
                The scalar result.

            Raises:
                OperationalError: When ``step`` is ``"read"``.
            """
            if step == "read":
                raise OperationalError("SELECT pack_key", {}, Exception("database is gone"))
            return super().scalars(*args, **kwargs)

        def execute(self, *args: Any, **kwargs: Any) -> Any:
            """Fail the pack row delete, or run it.

            Args:
                *args: The statement and its parameters.
                **kwargs: The execution options.

            Returns:
                The result.

            Raises:
                OperationalError: When ``step`` is ``"delete"``.
            """
            if step == "delete":
                raise OperationalError("DELETE FROM storage_packs", {}, Exception("database is gone"))
            return super().execute(*args, **kwargs)

    return _FailingSession


@pytest.mark.parametrize("step", ["read", "delete"])
def test_delete_answers_200_and_stops_the_chats_when_the_pack_rows_fail_after_the_commit(
    harness: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, step: str
) -> None:
    """A database error in the pack re-read or row delete after the commit is logged, not a 500 (SKY-733).

    Args:
        harness: The test client and its engine.
        monkeypatch: Pytest fixture that records the stopped chats.
        caplog: Pytest fixture that captures the log.
        step: The database step of the pack delete that fails.
    """
    conversation_id = _seed_chat_and_pack(harness.engine)
    stopped: list[str] = []
    monkeypatch.setattr(chat_stop, "stop_chat_runner", stopped.append)
    deleted: list[str] = []

    with (
        patch("core.storage.tree_purge.bucket_deleter", return_value=deleted.extend),
        patch("core.storage.tree_purge.Session", _session_that_fails(step)),
    ):
        resp = harness.client.post("/account/delete")

    assert resp.status_code == 200
    assert stopped == [conversation_id]
    assert "its unused tree packs are not" in caplog.text
    assert deleted == ([] if step == "read" else ["packs/w1/p1"])
    with Session(harness.engine) as session:
        assert session.get(UserModel, _EMAIL) is None
        assert session.scalars(select(StoragePackModel.pack_key)).all() == ["packs/w1/p1"]


def test_delete_stops_the_chats_before_the_pack_delete(
    harness: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unexpected error in the pack delete after the commit cannot leave the chats running (SKY-733).

    Args:
        harness: The test client and its engine.
        monkeypatch: Pytest fixture that records the stopped chats.
    """
    conversation_id = _seed_chat_and_pack(harness.engine)
    stopped: list[str] = []
    monkeypatch.setattr(chat_stop, "stop_chat_runner", stopped.append)

    with (
        patch("core.storage.tree_purge.bucket_deleter", return_value=_fail),
        patch.object(account_data_mod, "delete_unused_packs", side_effect=RuntimeError("unexpected")),
        pytest.raises(RuntimeError, match="unexpected"),
    ):
        harness.client.post("/account/delete")

    assert stopped == [conversation_id]


def _waits_for_a_lock(engine: Engine) -> bool:
    """Report whether a session of this engine waits for a lock.

    Other tests can use the same database at the same time, so their sessions do not count.

    Args:
        engine: Engine on the test database.

    Returns:
        True when a session waits for a lock.
    """
    with engine.connect() as connection:
        return bool(
            connection.scalar(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND wait_event_type = 'Lock' "
                    "AND application_name = current_setting('application_name')"
                )
            )
        )


@pytest.mark.parametrize(
    "seeded",
    [("log",), ("embedding",), ("run_call",), ("budget",), ("log", "embedding", "run_call", "budget")],
    ids=["log", "embedding", "run_call", "budget", "all"],
)
def test_an_account_delete_and_a_run_delete_at_once_do_not_deadlock(
    full_schema_engine: Engine, seeded: tuple[str, ...]
) -> None:
    """An account delete and a run delete of one of its runs finish together (SKY-733).

    The run delete locks the job, deletes the run rows and closes the budget,
    then waits until the account delete waits for a lock. If the account delete
    took a row or wallet lock before the job lock, each would wait for the
    other and PostgreSQL would abort one.

    Args:
        full_schema_engine: Engine holding the full schema.
        seeded: The run rows that the two deletes contend for.
    """
    if full_schema_engine.dialect.name != "postgresql":
        pytest.skip("Row locks need PostgreSQL.")
    run_id = "job-race"
    budget_id = "budget-race"
    now = datetime.now(UTC)
    with Session(full_schema_engine) as session:
        session.add(UserModel(email=_EMAIL, name="Owner", password_hash="x"))
        session.add(JobModel(optimization_id=run_id, username=_EMAIL, status="queued"))
        session.flush()
        if "log" in seeded:
            session.add(LogEntryModel(optimization_id=run_id, level="INFO", logger="x", message="m"))
            session.add(ProgressEventModel(optimization_id=run_id, event="e", metrics={}))
        if "embedding" in seeded:
            session.add(JobEmbeddingModel(optimization_id=run_id, user_id=_EMAIL))
        if "run_call" in seeded:
            session.add(
                RunCallModel(optimization_id=run_id, candidate_id="c", seq=1, kind="model", started_at=now, status="ok")
            )
        if "budget" in seeded:
            session.add(BillingCustomerModel(username=_EMAIL, stripe_customer_id="cus-race", balance_cents=500))
            session.add(
                ExecutionBudgetModel(
                    id=budget_id,
                    username=_EMAIL,
                    job_id=run_id,
                    creation_key=budget_id,
                    creation_fingerprint="f",
                    total_cents=100,
                    state="attached",
                    created_at=now,
                    updated_at=now,
                )
            )
        session.commit()
    # The full constructor opens its own engine from a URL; delete_job needs only the session factory and engine.
    store = object.__new__(RemoteDBJobStore)
    store._engine = full_schema_engine
    store._session_factory = sessionmaker(bind=full_schema_engine)

    run_rows_deleted = threading.Event()
    errors: list[BaseException] = []
    real_mark = mark_run_packs

    def _mark_after_the_account_delete_waits(session: Session, run_ids: list[str], shards: ShardMap) -> None:
        """Hold the run delete after its run rows until the account delete waits for one of its locks.

        Args:
            session: The run delete's open session.
            run_ids: The runs being deleted.
            shards: The store's step log shard map.

        Raises:
            AssertionError: When the account delete never waits for a lock.
        """
        run_rows_deleted.set()
        deadline = time.monotonic() + 30
        while not _waits_for_a_lock(full_schema_engine):
            if time.monotonic() > deadline:
                raise AssertionError("the account delete never waited for a lock of the run delete")
            time.sleep(0.05)
        real_mark(session, run_ids, shards)

    def _delete_run() -> None:
        """Delete the run and keep any error."""
        try:
            store.delete_job(run_id)
        except BaseException as exc:
            errors.append(exc)

    def _delete_owner() -> None:
        """Delete the account and keep any error."""
        try:
            _delete(full_schema_engine)
        except BaseException as exc:
            errors.append(exc)

    with (
        patch.object(settings, "embeddings_enabled", True),
        patch("core.storage.remote.mark_run_packs", _mark_after_the_account_delete_waits),
    ):
        run = threading.Thread(target=_delete_run)
        run.start()
        assert run_rows_deleted.wait(timeout=30)
        owner = threading.Thread(target=_delete_owner)
        owner.start()
        run.join(timeout=60)
        owner.join(timeout=60)

    assert not run.is_alive()
    assert not owner.is_alive()
    assert errors == []
    with Session(full_schema_engine) as session:
        assert session.get(UserModel, _EMAIL) is None
        assert session.get(JobModel, run_id) is None
        assert session.scalars(select(LogEntryModel)).all() == []
        assert session.scalars(select(ProgressEventModel)).all() == []
        assert session.scalars(select(JobEmbeddingModel)).all() == []
        assert session.scalars(select(RunCallModel)).all() == []
        if "budget" in seeded:
            budget = session.get(ExecutionBudgetModel, budget_id)
            assert (budget.state, budget.job_id) == ("closed", None)


@pytest.mark.parametrize("deleted", ["account", "run"])
@pytest.mark.parametrize("writer", ["resume", "checkpoint"])
def test_a_job_lock_holder_and_a_delete_of_its_run_at_once_do_not_deadlock(
    full_schema_engine: Engine, writer: str, deleted: str
) -> None:
    """A writer that holds the job lock and a delete of its run finish together (SKY-733).

    A resume locks the job, then fences the budget, which locks the wallet and
    the budget (``RemoteDBJobStore.requeue_for_resume``). A checkpoint write
    locks the job, then updates its checkpoint row (``CheckpointStore.save``).
    Here the writer locks the job, waits until the delete waits for a lock, then
    takes its second lock. If the delete took the wallet or the checkpoint row
    before the job, each would wait for the other and PostgreSQL would abort one.

    Args:
        full_schema_engine: Engine holding the full schema.
        writer: Whether a resume or a checkpoint write holds the job lock.
        deleted: Whether the account delete or the run delete races the writer.
    """
    if full_schema_engine.dialect.name != "postgresql":
        pytest.skip("Row locks need PostgreSQL.")
    run_id = "job-race"
    budget_id = "budget-race"
    now = datetime.now(UTC)
    with Session(full_schema_engine) as session:
        session.add(UserModel(email=_EMAIL, name="Owner", password_hash="x"))
        session.add(JobModel(optimization_id=run_id, username=_EMAIL, status="running"))
        session.add(BillingCustomerModel(username=_EMAIL, stripe_customer_id="cus-race", balance_cents=500))
        session.flush()
        session.add(
            ExecutionBudgetModel(
                id=budget_id,
                username=_EMAIL,
                job_id=run_id,
                creation_key=budget_id,
                creation_fingerprint="f",
                total_cents=100,
                state="attached",
                created_at=now,
                updated_at=now,
            )
        )
        session.add(GepaCheckpointModel(optimization_id=run_id, iteration=1, data=b"old", updated_at=now))
        session.commit()
    # The full constructor opens its own engine from a URL; delete_job needs only the session factory and engine.
    store = object.__new__(RemoteDBJobStore)
    store._engine = full_schema_engine
    store._session_factory = sessionmaker(bind=full_schema_engine)
    job_locked = threading.Event()
    errors: list[BaseException] = []

    def _write() -> None:
        """Lock the job, wait for the delete to wait, then take the writer's second lock, and keep any error.

        Raises:
            AssertionError: When the delete never waits for a lock.
        """
        try:
            with Session(full_schema_engine) as session:
                session.execute(select(JobModel).where(JobModel.optimization_id == run_id).with_for_update()).all()
                job_locked.set()
                deadline = time.monotonic() + 30
                while not _waits_for_a_lock(full_schema_engine):
                    if time.monotonic() > deadline:
                        raise AssertionError("the delete never waited for a lock of the writer")
                    time.sleep(0.05)
                if writer == "resume":
                    BudgetService(engine=full_schema_engine).fence_generation(
                        budget_id, _EMAIL, expected_generation=0, session=session
                    )
                else:
                    checkpoint = session.get(GepaCheckpointModel, (run_id, -1), with_for_update=True)
                    assert checkpoint is not None
                    checkpoint.data = b"new"
                session.commit()
        except BaseException as exc:
            errors.append(exc)

    def _delete_run_or_owner() -> None:
        """Delete the run or the account, and keep any error."""
        try:
            if deleted == "run":
                store.delete_job(run_id)
            else:
                _delete(full_schema_engine)
        except BaseException as exc:
            errors.append(exc)

    write = threading.Thread(target=_write)
    write.start()
    assert job_locked.wait(timeout=30)
    delete_thread = threading.Thread(target=_delete_run_or_owner)
    delete_thread.start()
    write.join(timeout=60)
    delete_thread.join(timeout=60)

    assert not write.is_alive()
    assert not delete_thread.is_alive()
    assert errors == []
    with Session(full_schema_engine) as session:
        assert session.get(JobModel, run_id) is None
        assert session.scalars(select(GepaCheckpointModel)).all() == []
        budget = session.get(ExecutionBudgetModel, budget_id)
        assert (budget.generation, budget.job_id) == (1 if writer == "resume" else 0, None)


@pytest.mark.parametrize("deleted", ["account", "run"])
def test_a_relay_call_write_and_a_delete_of_its_run_at_once_do_not_deadlock(
    full_schema_engine: Engine, deleted: str
) -> None:
    """A relay call write that holds its candidate lock and a delete of its run finish together (SKY-733).

    The call write locks its candidate row, waits until the delete waits for a
    lock, then inserts the call row, which needs a key share lock on the job.
    The delete locks the job, then deletes the candidate row. If the call write
    took the candidate lock before the job lock, each would wait for the other
    and PostgreSQL would abort one.

    Args:
        full_schema_engine: Engine holding the full schema.
        deleted: Whether the account delete or the run delete races the call write.
    """
    if full_schema_engine.dialect.name != "postgresql":
        pytest.skip("Row locks need PostgreSQL.")
    run_id = "job-race"
    with Session(full_schema_engine) as session:
        session.add(UserModel(email=_EMAIL, name="Owner", password_hash="x"))
        session.add(JobModel(optimization_id=run_id, username=_EMAIL, status="running"))
        session.flush()
        # The candidate exists, so its insert does nothing and takes no key share lock on the job.
        session.add(RunCandidateModel(optimization_id=run_id, candidate_id="c", role="candidate", state="running"))
        session.commit()
    # The full constructor opens its own engine from a URL; delete_job needs only the session factory and engine.
    store = object.__new__(RemoteDBJobStore)
    store._engine = full_schema_engine
    store._session_factory = sessionmaker(bind=full_schema_engine)
    calls = PostgresRunCallStore(full_schema_engine)
    real_lock = PostgresRunCallStore._lock_candidate
    candidate_locked = threading.Event()
    errors: list[BaseException] = []
    seqs: list[int] = []

    def _lock_then_wait(self: PostgresRunCallStore, session: Session, *args: Any) -> RunCandidateModel:
        """Lock the candidate, then hold the call write until the delete waits for a lock.

        Args:
            self: The call store.
            session: The call write's open session.
            *args: The other arguments of ``_lock_candidate``.

        Returns:
            The locked candidate row.

        Raises:
            AssertionError: When the delete never waits for a lock.
        """
        candidate = real_lock(self, session, *args)
        candidate_locked.set()
        deadline = time.monotonic() + 30
        while not _waits_for_a_lock(full_schema_engine):
            if time.monotonic() > deadline:
                raise AssertionError("the delete never waited for a lock of the call write")
            time.sleep(0.05)
        return candidate

    def _write() -> None:
        """Record one relay call and keep its seq or any error."""
        try:
            seqs.append(
                calls.record_call(
                    run_id,
                    {"candidate_id": "c", "kind": "model", "status": "ok", "started_at": datetime.now(UTC).isoformat()},
                    [],
                )
            )
        except BaseException as exc:
            errors.append(exc)

    def _delete_run_or_owner() -> None:
        """Delete the run or the account, and keep any error."""
        try:
            if deleted == "run":
                store.delete_job(run_id)
            else:
                _delete(full_schema_engine)
        except BaseException as exc:
            errors.append(exc)

    with patch.object(PostgresRunCallStore, "_lock_candidate", _lock_then_wait):
        write = threading.Thread(target=_write)
        write.start()
        assert candidate_locked.wait(timeout=30)
        delete_thread = threading.Thread(target=_delete_run_or_owner)
        delete_thread.start()
        write.join(timeout=60)
        delete_thread.join(timeout=60)

    assert not write.is_alive()
    assert not delete_thread.is_alive()
    assert errors == []
    assert seqs == [1]
    with Session(full_schema_engine) as session:
        assert session.get(JobModel, run_id) is None
        assert session.scalars(select(RunCallModel)).all() == []
        assert session.scalars(select(RunCandidateModel)).all() == []


def test_a_progress_publish_locks_its_two_jobs_in_key_order(full_schema_engine: Engine) -> None:
    """A child's progress publish locks the target and source jobs in key order, as a delete does (SKY-733).

    Another session holds the target job, whose key sorts first. The publish
    waits for it before it locks the source job, so the source job stays free.
    The source row goes in first, so a lock in heap order would take it first.

    Args:
        full_schema_engine: Engine holding the full schema.
    """
    if full_schema_engine.dialect.name != "postgresql":
        pytest.skip("Row locks need PostgreSQL.")
    target_id, source_id = "job-a", "job-b"
    with Session(full_schema_engine) as session:
        session.add(UserModel(email=_EMAIL, name="Owner", password_hash="x"))
        for run_id in (source_id, target_id):
            session.add(JobModel(optimization_id=run_id, username=_EMAIL, status="running", execution_generation=1))
            session.flush()
        session.commit()
    store = object.__new__(RemoteDBJobStore)
    store._engine = full_schema_engine
    store._session_factory = sessionmaker(bind=full_schema_engine)
    published: list[bool] = []
    errors: list[BaseException] = []

    def _publish() -> None:
        """Publish one progress event of the source job to the target job, and keep the outcome or any error."""
        try:
            published.append(
                store.record_progress_for_generation(
                    target_id, "progress", {"score": 1}, source_optimization_id=source_id, generation=1
                )
            )
        except BaseException as exc:
            errors.append(exc)

    with full_schema_engine.connect() as holder, full_schema_engine.connect() as probe:
        holder.execute(select(JobModel.optimization_id).where(JobModel.optimization_id == target_id).with_for_update())
        publish = threading.Thread(target=_publish)
        publish.start()
        deadline = time.monotonic() + 30
        while not _waits_for_a_lock(full_schema_engine):
            assert time.monotonic() < deadline, "the publish never waited for the target job"
            time.sleep(0.05)
        assert probe.execute(
            select(JobModel.optimization_id).where(JobModel.optimization_id == source_id).with_for_update(nowait=True)
        ).all() == [(source_id,)]
        probe.rollback()
        holder.rollback()
        publish.join(timeout=60)

    assert not publish.is_alive()
    assert errors == []
    assert published == [True]
    with Session(full_schema_engine) as session:
        assert session.get(JobModel, target_id).latest_metrics == {"score": 1}


@pytest.mark.parametrize("table", ["continuous_cycles", "schedule_runs"])
def test_a_check_that_starts_during_a_delete_leaves_no_row(full_schema_engine: Engine, table: str) -> None:
    """A worker claims the plan right after the delete emptied a table; nothing of the account stays.

    Args:
        full_schema_engine: Engine holding the full schema.
        table: The table whose rows the delete just removed.
    """
    if full_schema_engine.dialect.name != "postgresql":
        pytest.skip("Row locks need PostgreSQL.")
    now = datetime.now(UTC)
    with Session(full_schema_engine) as session:
        session.add(UserModel(email=_EMAIL, name="Owner", password_hash="x"))
        session.add(_plan(_EMAIL, now))
        session.commit()
    claims: list[threading.Thread] = []

    def after(_connection: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        """Start the worker after the delete of the table, and give it time to end if nothing holds it.

        Args:
            _connection: Not used.
            _cursor: Not used.
            statement: The SQL.
            *_rest: Not used.
        """
        if claims or f"DELETE FROM {table}" not in statement:
            return
        claims.append(threading.Thread(target=_claim_due, args=(full_schema_engine, now + timedelta(seconds=1))))
        claims[0].start()
        claims[0].join(1)

    event.listen(full_schema_engine, "after_cursor_execute", after)
    try:
        _delete(full_schema_engine)
    finally:
        event.remove(full_schema_engine, "after_cursor_execute", after)
    claims[0].join(30)
    with Session(full_schema_engine) as session:
        for model in (ScheduleRunModel, ContinuousPlanModel, ContinuousCycleModel):
            assert session.scalars(select(model)).all() == []


def _seed_due_work(session: Session, work: str, now: datetime) -> None:
    """Add an account with a wallet and one thing that a sweep does now.

    Args:
        session: Open session; the caller commits.
        work: ``review`` for a finished run of a check, ``check`` for a due check, ``chat`` for a due chat run.
        now: The current time.
    """
    # A check writes a wallet with no first grant, so only then it waits for the wallet's lock.
    grant = None if work == "check" else 0
    session.add_all(
        [
            UserModel(email=_EMAIL, name="Owner", password_hash="x"),
            BillingCustomerModel(
                username=_EMAIL, stripe_customer_id="cus-race", balance_cents=500, grant_remaining=grant
            ),
            JobModel(optimization_id=f"job-{_EMAIL}", username=_EMAIL, status="success", payload={}),
        ]
    )
    session.flush()
    # The delete locks the wallet early only for a run with a budget.
    session.add(
        ExecutionBudgetModel(
            id="budget-race",
            username=_EMAIL,
            job_id=f"job-{_EMAIL}",
            creation_key="budget-race",
            creation_fingerprint="f",
            total_cents=100,
            state="attached",
            created_at=now,
            updated_at=now,
        )
    )
    if work == "chat":
        session.add(AgentConversationModel(id="chat-race", username=_EMAIL, title="Chat"))
        session.flush()
        session.add(
            ChatScheduleModel(
                id="schedule-race",
                username=_EMAIL,
                conversation_id="chat-race",
                title="Build",
                prompt="Check.",
                kind="interval",
                interval_seconds=3600,
                target="chat",
                timezone="UTC",
                trust_mode="auto",
                status="active",
                anchor_at=now,
                next_at=now - timedelta(seconds=1),
                created_at=now,
                updated_at=now,
            )
        )
        return
    plan = _plan(_EMAIL, now - timedelta(seconds=1))
    session.add(plan)
    if work == "review":
        plan.next_check_at = now + timedelta(days=1)
        session.add(
            ContinuousCycleModel(
                id="cycle-race",
                plan_id=plan.id,
                slot="slot",
                month="2026-12",
                status=CYCLE_OPTIMIZING,
                optimization_id=f"job-{_EMAIL}",
                execution_budget_id="budget-race",
            )
        )


@pytest.mark.parametrize("work", ["review", "check", "chat"])
def test_a_sweep_and_an_account_delete_do_not_wait_for_each_other(
    full_schema_engine: Engine, monkeypatch: pytest.MonkeyPatch, work: str
) -> None:
    """A sweep that works on an account while the delete holds its wallet ends, and so does the delete.

    The chat's turn goes on until the delete is over, so its result comes after its schedule is gone.

    PostgreSQL does not see a wait that goes through two connections of one thread. Without
    a time limit such a wait never ends, and it stops the checks of all accounts.

    Args:
        full_schema_engine: Engine holding the full schema.
        monkeypatch: Pytest fixture that keeps the delete away from an image registry.
        work: What the sweep finds.
    """
    if full_schema_engine.dialect.name != "postgresql":
        pytest.skip("Row locks need PostgreSQL.")
    monkeypatch.setattr(account_data_service, "image_registry", lambda pull: None)
    with Session(full_schema_engine) as session:
        _seed_due_work(session, work, datetime.now(UTC))
        session.commit()
    store = object.__new__(RemoteDBJobStore)
    store._engine = full_schema_engine
    store._session_factory = sessionmaker(bind=full_schema_engine)
    app = FastAPI()
    app.include_router(create_account_data_router(job_store=store))
    app.dependency_overrides[get_authenticated_user] = lambda: AuthenticatedUser(
        username=_EMAIL, role="user", groups=()
    )

    def sweep() -> None:
        """Do one pass of the real sweep of this kind, with a turn that calls no model."""
        in_sweep.set(True)
        if work == "chat":
            asyncio.run(sweep_chats())
        else:
            ContinuousSweeper(store).sweep_once()

    async def sweep_chats() -> None:
        """Start the due chat runs and wait for their end."""
        runner = ChatScheduleRunner(store)
        runner.start_turn = start_turn
        await asyncio.gather(*await runner.sweep())

    async def start_turn(_run: Any, _on_event: Any) -> Any:
        """Answer with a turn that goes on until the delete is over.

        Args:
            _run: Not used.
            _on_event: Not used.

        Returns:
            The response of the turn.
        """

        async def body() -> AsyncIterator[str]:
            """Give nothing until the delete is over.

            Yields:
                One last event.
            """
            turns.append("begins")
            await asyncio.to_thread(deleted.wait, 30)
            turns.append("ends")
            yield ""

        async def close() -> None:
            """Free nothing."""

        return SimpleNamespace(body_iterator=body(), conversation_id=None, turn_end=chat_stop.TurnEnd(), close=close)

    # The threads that the sweep's own loop uses get a copy of it.
    in_sweep: ContextVar[bool] = ContextVar("in_sweep", default=False)
    deleted = threading.Event()
    turns: list[str] = []
    sweeps: list[threading.Thread] = []
    errors: list[BaseException] = []
    touched: list[str] = []

    def limit(connection: Any) -> None:
        """End a wait for a lock after some seconds, so a deadlock fails the test.

        Args:
            connection: The connection that begins a transaction.
        """
        connection.exec_driver_sql("SET LOCAL lock_timeout = '4s'")

    def after(_connection: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
        """Start the sweep once the delete holds the wallet, and wait until it waits for a lock or runs its turn.

        Args:
            _connection: Not used.
            _cursor: Not used.
            statement: The SQL.
            *_rest: Not used.
        """
        if in_sweep.get():
            touched.append(statement)
        if sweeps or "FROM billing_customers" not in statement or "FOR UPDATE" not in statement:
            return
        sweeps.append(threading.Thread(target=sweep))
        sweeps[0].start()
        deadline = time.monotonic() + 3
        while (
            sweeps[0].is_alive()
            and not turns
            and not _waits_for_a_lock(full_schema_engine)
            and time.monotonic() < deadline
        ):
            time.sleep(0.05)

    def failed(context: Any) -> None:
        """Keep a database error, also one that the sweep only logs.

        Args:
            context: SQLAlchemy's description of the error.
        """
        errors.append(context.original_exception)

    listeners = (("begin", limit), ("after_cursor_execute", after), ("handle_error", failed))
    for name, listener in listeners:
        event.listen(full_schema_engine, name, listener)
    try:
        response = TestClient(app).post("/account/delete")
        deleted.set()
        sweeps[0].join(30)
    finally:
        deleted.set()
        for name, listener in listeners:
            event.remove(full_schema_engine, name, listener)

    assert not sweeps[0].is_alive()
    assert turns == (["begins", "ends"] if work == "chat" else [])
    assert errors == []
    assert response.status_code == 200
    table = "chat_schedules" if work == "chat" else "continuous_cycles"
    assert any(table in statement for statement in touched)
    with Session(full_schema_engine) as session:
        for model in (ScheduleRunModel, ChatScheduleModel, ContinuousPlanModel, ContinuousCycleModel):
            assert session.scalars(select(model)).all() == []


def test_deletion_waits_for_an_image_of_a_chat_sandbox(harness: SimpleNamespace) -> None:
    """The answer names the image, because no optimization runs (SKY-1406).

    Args:
        harness: The test client and its engine.
    """
    with Session(harness.engine) as session:
        session.merge(BillingCustomerModel(username=_EMAIL, stripe_customer_id="local", balance_cents=1000))
        session.commit()
    service = BudgetService(engine=harness.engine)
    budget = service.create(_EMAIL, 1, idempotency_key=f"{CHAT_IMAGE_KEY_PREFIX}one", uncapped=True)

    resp = harness.client.post("/account/delete")

    assert (resp.status_code, resp.json()["code"]) == (409, "accounts.deletion_image_active")
    service.stop_admission(budget.id, _EMAIL, reason="image_done")
    assert harness.client.post("/account/delete").status_code == 200
