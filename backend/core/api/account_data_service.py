"""Gather-and-purge logic behind self-service data export and account deletion.

Both operations key entirely on the caller's ``username`` — the lowercased
email every table owns rows by. There are no database foreign keys pointing at
the ``users`` row (OAuth accounts have no such row yet still own work), so
deletion cannot lean on a cascade from a single identity row: every owned table
is cleared explicitly here, children before parents so the Postgres foreign
keys inside each object tree stay satisfied.

Three deliberate exceptions to "hard delete everything":

* Financial records (``billing_customers``, ``wallet_ledger``) and the quota
  audit trail are *anonymized*, not deleted — their retention has an accounting
  and audit basis, so the identity link is severed to a PII-free tombstone
  token, unique to each deletion, while the rows themselves survive.
  The wallet (``billing_customers``) is also *closed*: its spendable balance
  and grant go to zero, and a ``closure`` ledger row records the
  forfeited balance.
* The records of local chat worktrees (``chat_worktrees``) lose the
  ``username`` and stay, because the storage cleanup finds the folders of
  deleted chats through them.
* Product telemetry keeps its aggregate rows but drops the ``username`` that
  tied them to a person, leaving only the already-anonymous per-browser id.

The registry call deletes the account's whole repository from the user image
registry. It runs after every main-database statement and before the step log
shard purge, because neither has a rollback and images can be rebuilt. With a registry,
the deletion refuses while a run of the account is not finished, or while a
worker still holds a live lease on it (SKY-891). The Vercel copies of the
account's images go next, with one delete of the account's Vercel registry
repository (SKY-895). Known gap: each worker keeps its in-memory copy cache
until it restarts. A cached copy names a source digest that only a rebuild of
the same bytes can make again, and its box then fails to start, so the cache
cannot leak an image. An expired lease does not prove that the run's CodeBuild
image build ended, so the deletion also stops each build that still has a
stored CodeBuild id, and refuses until CodeBuild reports each one complete
(SKY-896). Known gap: a worker killed between the build start and the id's
commit leaves a build with no id. So does a failed id commit whose best-effort
StopBuild also fails. Known gap: the active-run check covers only the runs
that exist when the deletion reads them. A run that the user submits during the
deletion is not locked out, so its image build can push after the repository
delete and make the repository again.

The tree purge here only locks, marks and plans the account's step log packs;
the router deletes the unused packs from the tree bucket after the commit
(SKY-733). Nothing here calls Stripe, OpenRouter, or any other provider;
severing the local link is the whole of the operation. Deprovisioning the
upstream Stripe customer or OpenRouter runtime key is left to a follow-up.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import Connection, Engine, case, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from ..billing.budgets import BudgetService
from ..billing.service import LOCAL_CUSTOMER_PREFIX, deletion_tombstone, local_customer_id
from ..notifications.preferences import settings_from_row
from ..sandbox.image_build import codebuild_client, stop_unfinished_builds
from ..sandbox.image_registry import ImageRegistry, image_owner, image_registry
from ..sandbox.vcr_copy import delete_copies
from ..service_gateway.agents.chat_environment import stored_config
from ..service_gateway.agents.web_skills import exported_files
from ..storage import tree_purge
from ..storage.account_files import read_skill_archive
from ..storage.artifacts import delete_artifact_rows
from ..storage.models import (
    AccountExportModel,
    AccountSkillDeletionModel,
    AccountSkillModel,
    AgentCodeCallModel,
    AgentCodeStateModel,
    AgentConversationModel,
    AgentEnginePreferenceModel,
    AgentFeedbackReportModel,
    AgentMessageModel,
    AgentScratchFileModel,
    AgentStagedDatasetModel,
    AiConsentModel,
    ApiTokenModel,
    AppThemePreferenceModel,
    ArtifactConnectorGrantModel,
    ArtifactJobModel,
    ArtifactLibraryEntryModel,
    ArtifactLibraryShareGrantModel,
    ArtifactLibraryShareLinkModel,
    ArtifactLibraryVersionModel,
    ArtifactModel,
    ArtifactShareModel,
    ArtifactVersionModel,
    BillingCustomerModel,
    BillingOpenRouterKeyModel,
    BillingProviderKeyModel,
    ChatEnvironmentModel,
    ChatMediaModel,
    ChatPullRequestModel,
    ChatShareGrantModel,
    ChatShareLinkModel,
    ChatWorktreeModel,
    ContentReportModel,
    ContinuousCycleModel,
    ContinuousPlanModel,
    ConversationEmbeddingModel,
    DatasetBlobModel,
    DatasetModel,
    DatasetShareGrantModel,
    DatasetShareLinkModel,
    DesktopLinkCodeModel,
    DesktopLinkModel,
    DesktopTokenModel,
    EmailVerificationAttemptModel,
    ImageBuildModel,
    JobEmbeddingModel,
    JobModel,
    McpAuthCodeModel,
    McpCallApprovalModel,
    McpGrantModel,
    McpTokenModel,
    MobileDeviceModel,
    ModelPrivacyPreferenceModel,
    NotificationModel,
    NotificationPreferenceModel,
    OptimizationShareGrantModel,
    OptimizationShareLinkModel,
    PushSubscriptionModel,
    RemoteAuditModel,
    RemoteComputerModel,
    RemoteControlChatModel,
    RemoteControlCommandModel,
    RemoteControlFolderModel,
    RemoteControlGitProgramsModel,
    RemoteControlLimitsModel,
    RemoteControlPhoneModel,
    RemoteControlQueueModel,
    RemotePhoneModel,
    ScheduleRunModel,
    SetupBillingPreferenceModel,
    SetupDraftModel,
    SlackConnectionModel,
    TelemetryEventModel,
    TwoFactorEmailCodeModel,
    UserConnectorModel,
    UserIdentityModel,
    UserModel,
    UserModModel,
    UserQuotaAuditModel,
    UserQuotaOverrideModel,
    UserStorageQuotaOverrideModel,
    WalletLedgerModel,
    WebAuthnChallengeModel,
    WebAuthnCredentialModel,
)
from ..worker.chat_schedules import delete_chat_schedules, lock_chats
from .account_export_formats import StreamedSkills
from .routers.constants import TERMINAL_STATUSES

EXPORT_FORMAT = "skynet-account-export/v2"
# CodeBuild ends every build within its hard limits: 36 hours of build time and
# 8 hours in the queue. An older stored build id is complete, so the deletion
# does not read it, also when CodeBuild no longer lets the API read it (SKY-896).
BUILD_ID_MAX_AGE = timedelta(hours=48)
# Takes the place of the files of a skill whose stored files are missing.
MISSING_FILES = "…[missing, the stored files of this skill were not found]"

logger = logging.getLogger(__name__)


@dataclass
class AccountDeletionSummary:
    """Row-count outcome of an account deletion.

    Attributes:
        deleted_rows: Rows hard-deleted across every table the account owned.
        anonymized_rows: Retained rows whose identity link was severed
            (financial, audit, and telemetry records).
        conversation_ids: The deleted chats, whose turns the caller stops
            after the commit.
        trees: The tree purge, whose unused packs
            :func:`tree_purge.delete_unused_packs` deletes after the commit.
        file_keys: The stored skills and the saved export, which the caller
            deletes from the object store after the commit.
    """

    deleted_rows: int
    anonymized_rows: int
    conversation_ids: list[str]
    trees: tree_purge.TreePurgeSummary
    file_keys: list[str | None]


def _iso(value: datetime | None) -> str | None:
    """Render a datetime as an ISO-8601 string, passing ``None`` through.

    Args:
        value: A timezone-aware datetime, or ``None``.

    Returns:
        The ISO-8601 rendering, or ``None`` when the input was ``None``.
    """
    return value.isoformat() if value is not None else None


def _skill_files(bind: Engine | Connection, username: str, skill_ids: list[str], index: int) -> list[dict[str, str]]:
    """Read the files of one skill for the account export.

    The connection goes back to the pool before the files are written, so a
    slow upload holds none.

    Args:
        bind: The store's engine.
        username: The caller's lowercased-email identity.
        skill_ids: The skills of the export.
        index: The skill's place in ``skill_ids``.

    Returns:
        The files that the skill has now, or an empty list when the user deleted it during the export. When the store
        lost the files, one entry without content says so.
    """
    skill_id = skill_ids[index]
    try:
        stored = read_skill_archive(bind, AccountSkillModel.username == username, AccountSkillModel.id == skill_id)
    except KeyError:
        # Only a missing object: a new try cannot help, and the user must still get all other data.
        logger.warning("The stored files of skill %s are missing; the export says so", skill_id)
        return [{"path": MISSING_FILES}]
    return [] if stored is None else exported_files(stored[1])


def _export_remote_control(session: Session, username: str) -> dict[str, Any]:
    """Collect the computers, paired phones and audit rows of phone control (SKY-1736).

    Args:
        session: An open session on the store's engine.
        username: The caller's lowercased-email identity.

    Returns:
        The rows, JSON-safe. A key of a device is public, so it is data and no secret.
    """
    computers = session.scalars(
        select(RemoteComputerModel)
        .where(RemoteComputerModel.username == username)
        .order_by(RemoteComputerModel.created_at)
    )
    phones = session.scalars(
        select(RemotePhoneModel).where(RemotePhoneModel.username == username).order_by(RemotePhoneModel.created_at)
    )
    audit = session.scalars(
        select(RemoteAuditModel).where(RemoteAuditModel.username == username).order_by(RemoteAuditModel.created_at)
    )
    return {
        "computers": [
            {
                "id": row.id,
                "link_id": row.link_id,
                "public_key": row.public_key,
                "name": row.name,
                "platform": row.platform,
                "enabled": row.enabled,
                "created_at": _iso(row.created_at),
                "last_seen_at": _iso(row.last_seen_at),
                "removed_at": _iso(row.removed_at),
            }
            for row in computers
        ],
        "phones": [
            {
                "id": row.id,
                "computer_id": row.computer_id,
                "phone_id": row.phone_id,
                "link_id": row.link_id,
                "name": row.name,
                "device_public_key": row.device_public_key,
                "command_public_key": row.command_public_key,
                "created_at": _iso(row.created_at),
                "removed_at": _iso(row.removed_at),
                "removal_confirmed_at": _iso(row.removal_confirmed_at),
            }
            for row in phones
        ],
        "audit": [
            {
                "actor": row.actor,
                "computer_id": row.computer_id,
                "command_type": row.command_type,
                "result": row.result,
                "created_at": _iso(row.created_at),
            }
            for row in audit
        ],
    }


def export_account(session: Session, username: str) -> dict[str, Any]:
    """Collect every record owned by ``username`` into a JSON-safe bundle.

    Secrets are never included — the password hash, TOTP/recovery secrets,
    encrypted provider keys, and token hashes are all withheld; only the
    non-sensitive fact that each exists (a masked tail, a boolean, a count) is
    reported. Bulk payloads that are recoverable through their own download
    surface (raw run payloads, raw dataset bytes, raw tagger source rows) are
    summarized rather than inlined to keep the bundle bounded.

    Args:
        session: An open session on the store's engine.
        username: The caller's lowercased-email identity.

    Returns:
        A JSON-serializable dict describing the account and all data it owns. Only its ``skills`` are not a
        list: they read their files from the database when the export is written.
    """
    user = session.get(UserModel, username)
    account: dict[str, Any] | None = None
    if user is not None:
        recovery_codes = json.loads(user.recovery_codes) if user.recovery_codes else []
        account = {
            "email": user.email,
            "name": user.name,
            "created_at": _iso(user.created_at),
            "last_login_at": _iso(user.last_login_at),
            "use_case": user.use_case,
            "experience_level": user.experience_level,
            "job_role": user.job_role,
            "intake_completed_at": _iso(user.intake_completed_at),
            "intake_profile": user.intake_profile,
            "agent_instructions": user.agent_instructions,
            "two_factor": {
                "totp_enabled": user.totp_secret is not None,
                "email_codes_enabled": bool(user.email_2fa_enabled),
                "recovery_codes_remaining": len(recovery_codes),
            },
        }

    privacy_row = session.get(ModelPrivacyPreferenceModel, username)
    setup_billing_row = session.get(SetupBillingPreferenceModel, username)
    engine_row = session.get(AgentEnginePreferenceModel, username)
    theme_row = session.get(AppThemePreferenceModel, username)
    mod_rows = session.scalars(
        select(UserModModel).where(UserModModel.username == username).order_by(UserModModel.name)
    )
    environment_rows = session.scalars(
        select(ChatEnvironmentModel)
        .where(ChatEnvironmentModel.username == username)
        .order_by(ChatEnvironmentModel.created_at)
    )
    worktree_rows = session.scalars(
        select(ChatWorktreeModel).where(ChatWorktreeModel.username == username).order_by(ChatWorktreeModel.created_at)
    )
    skill_rows = session.execute(
        select(
            AccountSkillModel.id,
            AccountSkillModel.name,
            AccountSkillModel.description,
            AccountSkillModel.enabled,
            AccountSkillModel.created_at,
            AccountSkillModel.updated_at,
        )
        .where(AccountSkillModel.username == username)
        .order_by(AccountSkillModel.name_key)
    ).all()
    skill_deletion_rows = session.scalars(
        select(AccountSkillDeletionModel)
        .where(AccountSkillDeletionModel.username == username)
        .order_by(AccountSkillDeletionModel.deleted_at)
    )
    consent_row = session.get(AiConsentModel, username)
    content_report_rows = session.scalars(
        select(ContentReportModel)
        .where(ContentReportModel.username == username)
        .order_by(ContentReportModel.created_at, ContentReportModel.id)
    )
    notification_row = session.get(NotificationPreferenceModel, username)
    notification_settings = settings_from_row(notification_row)
    notification_preferences = {
        "grid": notification_settings.grid,
        "hold_minutes": notification_settings.hold_minutes,
        "held_channels": list(notification_settings.held_channels),
        "stuck_fraction": notification_settings.stuck_fraction,
        "budget_alert_fraction": notification_settings.budget_alert_fraction,
    }

    jobs = session.scalars(select(JobModel).where(JobModel.username == username).order_by(JobModel.created_at)).all()
    optimizations = [
        {
            "optimization_id": job.optimization_id,
            "status": job.status,
            "optimization_type": job.optimization_type,
            "created_at": _iso(job.created_at),
            "started_at": _iso(job.started_at),
            "completed_at": _iso(job.completed_at),
            "latest_metrics": job.latest_metrics,
            "payload_overview": job.payload_overview,
            "result": job.result,
        }
        for job in jobs
    ]

    datasets = session.scalars(
        select(DatasetModel).where(DatasetModel.owner_username == username).order_by(DatasetModel.created_at)
    ).all()
    datasets_out = [
        {
            "id": dataset.id,
            "name": dataset.name,
            "source": dataset.source,
            "row_count": dataset.row_count,
            "column_count": dataset.column_count,
            "byte_size": dataset.byte_size,
            "column_schema": dataset.column_schema,
            "created_at": _iso(dataset.created_at),
        }
        for dataset in datasets
    ]

    conversations = session.scalars(
        select(AgentConversationModel)
        .where(AgentConversationModel.username == username)
        .order_by(AgentConversationModel.created_at)
    ).all()
    conversations_out = []
    for conversation in conversations:
        messages = session.scalars(
            select(AgentMessageModel)
            .where(AgentMessageModel.conversation_id == conversation.id)
            .order_by(AgentMessageModel.created_at)
        ).all()
        reports = session.scalars(
            select(AgentFeedbackReportModel)
            .where(AgentFeedbackReportModel.conversation_id == conversation.id)
            .order_by(AgentFeedbackReportModel.created_at)
        ).all()
        pulls = session.scalars(
            select(ChatPullRequestModel)
            .where(ChatPullRequestModel.conversation_id == conversation.id)
            .order_by(ChatPullRequestModel.created_at)
        ).all()
        conversations_out.append(
            {
                "id": conversation.id,
                "title": conversation.title,
                "created_at": _iso(conversation.created_at),
                "updated_at": _iso(conversation.updated_at),
                "messages": [
                    {
                        "role": message.role,
                        "content": message.content,
                        "model": message.model,
                        "created_at": _iso(message.created_at),
                    }
                    for message in messages
                ],
                "feedback_reports": [
                    {
                        "tool_name": report.tool_name,
                        "user_quote": report.user_quote,
                        "summary": report.summary,
                        "created_at": _iso(report.created_at),
                    }
                    for report in reports
                ],
                "pull_requests": [
                    {
                        "repository": pull.repository,
                        "number": pull.number,
                        "url": pull.url,
                        "branch": pull.branch,
                        "follow_up": pull.follow_up,
                        "created_at": _iso(pull.created_at),
                    }
                    for pull in pulls
                ],
            }
        )

    artifacts = session.scalars(
        select(ArtifactModel)
        .where(ArtifactModel.username == username)
        .order_by(ArtifactModel.created_at, ArtifactModel.id)
    ).all()
    artifacts_out = []
    for artifact in artifacts:
        versions = session.scalars(
            select(ArtifactVersionModel)
            .where(ArtifactVersionModel.artifact_id == artifact.id)
            .order_by(ArtifactVersionModel.number)
        ).all()
        grants = session.scalars(
            select(ArtifactConnectorGrantModel)
            .where(
                ArtifactConnectorGrantModel.artifact_id == artifact.id,
                ArtifactConnectorGrantModel.username == username,
            )
            .order_by(ArtifactConnectorGrantModel.connector)
        ).all()
        artifacts_out.append(
            {
                "id": artifact.id,
                "conversation_id": artifact.conversation_id,
                "kind": artifact.kind,
                "title": artifact.title,
                "latest_version": artifact.latest_version,
                "dataset_id": artifact.dataset_id,
                "budget_cap_cents": artifact.budget_cap_cents,
                "created_at": _iso(artifact.created_at),
                "updated_at": _iso(artifact.updated_at),
                "versions": [
                    {
                        "number": version.number,
                        "content": version.content,
                        "message_id": version.message_id,
                        "created_at": _iso(version.created_at),
                    }
                    for version in versions
                ],
                "connector_grants": [
                    {"connector": grant.connector, "allowed": grant.allowed, "created_at": _iso(grant.created_at)}
                    for grant in grants
                ],
            }
        )

    library_entries = session.scalars(
        select(ArtifactLibraryEntryModel)
        .where(ArtifactLibraryEntryModel.username == username)
        .order_by(ArtifactLibraryEntryModel.created_at, ArtifactLibraryEntryModel.id)
    ).all()
    library_out = []
    for entry in library_entries:
        library_versions = session.scalars(
            select(ArtifactLibraryVersionModel)
            .where(ArtifactLibraryVersionModel.entry_id == entry.id)
            .order_by(ArtifactLibraryVersionModel.number)
        ).all()
        library_out.append(
            {
                "id": entry.id,
                "kind": entry.kind,
                "title": entry.title,
                "shared_by": entry.shared_by,
                "latest_version": entry.latest_version,
                "created_at": _iso(entry.created_at),
                "updated_at": _iso(entry.updated_at),
                "versions": [
                    {
                        "number": version.number,
                        "content": version.content,
                        "manifest": version.manifest,
                        "created_at": _iso(version.created_at),
                    }
                    for version in library_versions
                ],
            }
        )

    # The sender sees a decline as a share that waits, as in the app, so the
    # export does not tell that the receiver's account exists (SKY-1057).
    sent_shares = session.scalars(
        select(ArtifactShareModel)
        .where(ArtifactShareModel.created_by == username)
        .order_by(ArtifactShareModel.created_at, ArtifactShareModel.id)
    ).all()
    # Match the in-app inbox: only shares that reached this account, and no
    # stopped share. A share to the email before the account existed, or one
    # that the owner stopped, never reached the receiver (SKY-1057).
    received_shares = session.scalars(
        select(ArtifactShareModel)
        .where(ArtifactShareModel.recipient_username == username, ArtifactShareModel.status != "stopped")
        .order_by(ArtifactShareModel.created_at, ArtifactShareModel.id)
    ).all()
    shares_out = {
        "sent": [
            {
                "id": share.id,
                "artifact_id": share.artifact_id,
                "version_number": share.version_number,
                "recipient_email": share.recipient_email,
                "kind": share.kind,
                "title": share.title,
                "content": share.content,
                "manifest": share.manifest,
                "status": "pending" if share.status == "declined" else share.status,
                "created_at": _iso(share.created_at),
                "responded_at": None if share.status == "declined" else _iso(share.responded_at),
            }
            for share in sent_shares
        ],
        "received": [
            {
                "id": share.id,
                "shared_by": share.created_by,
                "version_number": share.version_number,
                "kind": share.kind,
                "title": share.title,
                # A declined share keeps no code for the receiver, as in the app.
                "content": share.content if share.status != "declined" else None,
                "manifest": share.manifest if share.status != "declined" else None,
                "status": share.status,
                "created_at": _iso(share.created_at),
                "responded_at": _iso(share.responded_at),
            }
            for share in received_shares
        ],
    }

    customer = session.get(BillingCustomerModel, username)
    ledger = session.scalars(
        select(WalletLedgerModel).where(WalletLedgerModel.username == username).order_by(WalletLedgerModel.created_at)
    ).all()
    billing = {
        "balance_cents": int(customer.balance_cents) if customer is not None else 0,
        "grant_remaining": (
            int(customer.grant_remaining) if customer is not None and customer.grant_remaining is not None else None
        ),
        "ledger": [
            {
                "delta_cents": int(entry.delta_cents),
                "kind": entry.kind,
                "description": entry.description,
                "model": entry.model,
                "created_at": _iso(entry.created_at),
            }
            for entry in ledger
        ],
    }

    token = session.get(ApiTokenModel, username)
    api_token = (
        {
            "last4": token.last4,
            "created_at": _iso(token.created_at),
            "last_used_at": _iso(token.last_used_at),
        }
        if token is not None
        else None
    )

    desktop_link_rows = session.scalars(
        select(DesktopLinkModel).where(DesktopLinkModel.username == username).order_by(DesktopLinkModel.created_at)
    ).all()
    desktop_links = [
        {
            "id": link.id,
            "device_name": link.device_name,
            "client_kind": link.client_kind,
            "scopes": link.scopes.split(),
            "created_at": _iso(link.created_at),
            "last_used_at": _iso(link.last_used_at),
            "revoked_at": _iso(link.revoked_at),
            "absolute_expires_at": _iso(link.absolute_expires_at),
        }
        for link in desktop_link_rows
    ]
    remote_control = _export_remote_control(session, username)

    provider_keys = session.scalars(
        select(BillingProviderKeyModel).where(BillingProviderKeyModel.username == username)
    ).all()
    provider_keys_out = [
        {
            "provider": key.provider,
            "label": key.label,
            "last4": key.last4,
            "status": key.status,
            "created_at": _iso(key.created_at),
            # A removed key keeps its label and tail (SKY-958), so the export
            # lists it as held data and says it is removed.
            "disabled": key.disabled,
            "deleted_at": _iso(key.deleted_at),
        }
        for key in provider_keys
    ]

    passkeys = session.scalars(
        select(WebAuthnCredentialModel).where(WebAuthnCredentialModel.user_email == username)
    ).all()
    passkeys_out = [
        {
            "nickname": passkey.nickname,
            "created_at": _iso(passkey.created_at),
            "last_used_at": _iso(passkey.last_used_at),
        }
        for passkey in passkeys
    ]

    identities = session.scalars(
        select(UserIdentityModel).where(UserIdentityModel.username == username).order_by(UserIdentityModel.created_at)
    ).all()
    sign_in_methods = [
        {
            "provider": identity.provider,
            "provider_email": identity.provider_email,
            "created_at": _iso(identity.created_at),
        }
        for identity in identities
    ]

    notifications = session.scalars(
        select(NotificationModel).where(NotificationModel.username == username).order_by(NotificationModel.created_at)
    ).all()
    notifications_out = [
        {
            "event_type": item.event_type,
            "optimization_id": item.optimization_id,
            "title": item.title,
            "facts": item.facts,
            "link": item.link,
            "in_inbox": item.in_inbox,
            "created_at": _iso(item.created_at),
            "read_at": _iso(item.read_at),
            "deliveries": item.deliveries,
        }
        for item in notifications
    ]

    # The endpoint URL is a bearer capability for pushing to the browser, so only its host is reported.
    push_rows = session.scalars(
        select(PushSubscriptionModel)
        .where(PushSubscriptionModel.username == username)
        .order_by(PushSubscriptionModel.created_at)
    ).all()
    push_subscriptions = [
        {
            "push_service": urlsplit(sub.endpoint).hostname,
            "user_agent": sub.user_agent,
            "created_at": _iso(sub.created_at),
            "last_used_at": _iso(sub.last_used_at),
        }
        for sub in push_rows
    ]

    # The token addresses the phone at Apple, so the export leaves it out.
    mobile_devices = [
        {
            "environment": device.environment,
            "locale": device.locale,
            "app_version": device.app_version,
            "link_id": device.link_id,
            "created_at": _iso(device.created_at),
            "last_used_at": _iso(device.last_used_at),
        }
        for device in session.scalars(
            select(MobileDeviceModel)
            .where(MobileDeviceModel.username == username)
            .order_by(MobileDeviceModel.created_at)
        )
    ]

    slack_row = session.get(SlackConnectionModel, username)
    slack = (
        {
            "team_name": slack_row.team_name,
            "channel_name": slack_row.channel_name,
            "status": slack_row.status,
            "created_at": _iso(slack_row.created_at),
            "updated_at": _iso(slack_row.updated_at),
        }
        if slack_row is not None
        else None
    )

    connector_rows = session.scalars(
        select(UserConnectorModel)
        .where(UserConnectorModel.username == username)
        .order_by(UserConnectorModel.created_at)
    ).all()
    connectors = [
        {
            "provider": connector.provider,
            "auth_method": connector.auth_method,
            "account_label": connector.account_label,
            "scopes": connector.scopes,
            "status": connector.status,
            "created_at": _iso(connector.created_at),
            "updated_at": _iso(connector.updated_at),
        }
        for connector in connector_rows
    ]

    # One draft per chat (SKY-1148); a deleted row is only a mark and holds no setup.
    draft_rows = session.scalars(
        select(SetupDraftModel)
        .where(SetupDraftModel.username == username, SetupDraftModel.deleted.is_(False))
        .order_by(SetupDraftModel.updated_at, SetupDraftModel.conversation_id)
    ).all()
    setup_drafts = [
        {
            "conversation_id": draft_row.conversation_id,
            "left_at": draft_row.left_at,
            "values": draft_row.draft_values,
            "chat": draft_row.chat,
            "staged_dataset_id": draft_row.staged_dataset_id,
            "revision": draft_row.revision,
            "updated_at": _iso(draft_row.updated_at),
        }
        for draft_row in draft_rows
    ]

    # Metadata only: the export is JSON-shaped, and the user can fetch each
    # file's bytes through the media route while the account exists.
    media_rows = session.scalars(
        select(ChatMediaModel).where(ChatMediaModel.username == username).order_by(ChatMediaModel.created_at)
    ).all()
    chat_media = [
        {
            "id": media.id,
            "filename": media.filename,
            "kind": media.kind,
            "mime_type": media.mime_type,
            "byte_size": media.byte_size,
            "created_at": _iso(media.created_at),
        }
        for media in media_rows
    ]

    # No code writes these tables now, but an older version can leave rows of the person here.
    remote_limits = session.get(RemoteControlLimitsModel, username)
    remote_folders = session.scalars(
        select(RemoteControlFolderModel)
        .where(RemoteControlFolderModel.username == username)
        .order_by(RemoteControlFolderModel.path)
    )
    remote_chats = session.scalars(
        select(RemoteControlChatModel)
        .where(RemoteControlChatModel.username == username)
        .order_by(RemoteControlChatModel.conversation_id)
    )
    remote_phones = session.scalars(
        select(RemoteControlPhoneModel)
        .where(RemoteControlPhoneModel.username == username)
        .order_by(RemoteControlPhoneModel.paired_at)
    )
    remote_commands = session.scalars(
        select(RemoteControlCommandModel)
        .where(RemoteControlCommandModel.username == username)
        .order_by(RemoteControlCommandModel.received_at)
    )
    remote_queues = session.scalars(
        select(RemoteControlQueueModel)
        .where(RemoteControlQueueModel.username == username)
        .order_by(RemoteControlQueueModel.conversation_id)
    )
    # The keys of a phone stay out, as every other key does.
    phone_control = {
        "limits": {
            "enabled": remote_limits.enabled,
            "all_chats": remote_limits.all_chats,
            "max_mode": remote_limits.max_mode,
            "full_access": remote_limits.full_access,
            "terminal": remote_limits.terminal,
            "files": remote_limits.files,
            "git": remote_limits.git,
            "route": remote_limits.route,
            "session_approval": remote_limits.session_approval,
        }
        if remote_limits is not None
        else None,
        "folders": [{"path": folder.path, "kind": folder.kind} for folder in remote_folders],
        "chats": [{"conversation_id": chat.conversation_id, "allowed": chat.allowed} for chat in remote_chats],
        "phones": [
            {"phone_id": phone.phone_id, "name": phone.name, "paired_at": _iso(phone.paired_at)}
            for phone in remote_phones
        ],
        "commands": [
            {
                "phone_id": row.phone_id,
                "phone_name": row.phone_name,
                "command": row.command,
                "conversation_id": row.conversation_id,
                "received_at": _iso(row.received_at),
                "result": row.result,
                "detail": row.detail,
            }
            for row in remote_commands
        ],
        "queues": [{"conversation_id": row.conversation_id, "messages": row.messages} for row in remote_queues],
    }

    return {
        "export_format": EXPORT_FORMAT,
        "exported_at": _iso(datetime.now(UTC)),
        "username": username,
        "account": account,
        "optimizations": optimizations,
        "datasets": datasets_out,
        "agent_conversations": conversations_out,
        "artifacts": artifacts_out,
        "artifact_library": library_out,
        "artifact_shares": shares_out,
        "setup_drafts": setup_drafts,
        "chat_media": chat_media,
        "billing": billing,
        "api_token": api_token,
        "desktop_links": desktop_links,
        "remote_control": remote_control,
        "provider_keys": provider_keys_out,
        "passkeys": passkeys_out,
        "sign_in_methods": sign_in_methods,
        "connectors": connectors,
        "phone_control": phone_control,
        "notifications": notifications_out,
        "push_subscriptions": push_subscriptions,
        "mobile_devices": mobile_devices,
        "slack": slack,
        "notification_preferences": notification_preferences,
        "model_privacy": {"data_policy": privacy_row.data_policy if privacy_row is not None else "deny"},
        "setup_billing": {"from_wallet": setup_billing_row.from_wallet if setup_billing_row is not None else True},
        "agent_engine": {"engine": engine_row.engine if engine_row is not None else None},
        "app_theme": {"theme": theme_row.theme, "mod": theme_row.mod_name, "updated_at": _iso(theme_row.updated_at)}
        if theme_row is not None
        else None,
        "mods": [
            {
                "name": mod.name,
                "version": mod.version,
                "description": mod.description,
                "look": mod.manifest.get("look"),
                "created_at": _iso(mod.created_at),
                "updated_at": _iso(mod.updated_at),
            }
            for mod in mod_rows
        ],
        # The variables can hold a secret, so the export says only that there are some.
        "chat_environments": [
            {
                "name": row.name,
                "setup_script": row.setup_script,
                "has_variables": row.variables is not None,
                "allowed_hosts": row.allowed_hosts,
                "image": row.image,
                "dockerfile": row.dockerfile,
                "repository_config": asdict(stored_config(row.repository_config)),
                "created_at": _iso(row.created_at),
                "archived_at": _iso(row.archived_at),
            }
            for row in environment_rows
        ],
        "chat_worktrees": [
            {
                "conversation_id": row.conversation_id,
                "project_path": row.project_path,
                "worktree_path": row.worktree_path,
                "branch": row.branch,
                "base": row.base,
                "created_at": _iso(row.created_at),
            }
            for row in worktree_rows
        ],
        "skills": StreamedSkills(
            rows=[
                {
                    "name": row.name,
                    "description": row.description,
                    "enabled": row.enabled,
                    "files": [],
                    "created_at": _iso(row.created_at),
                    "updated_at": _iso(row.updated_at),
                }
                for row in skill_rows
            ],
            files=partial(_skill_files, session.get_bind(), username, [row.id for row in skill_rows]),
        ),
        "skill_deletions": [
            {"skill_id": row.skill_id, "deleted_at": _iso(row.deleted_at)} for row in skill_deletion_rows
        ],
        "ai_consent": {"text_version": consent_row.text_version, "accepted_at": _iso(consent_row.accepted_at)}
        if consent_row is not None
        else None,
        "content_reports": [
            {
                "conversation_id": row.conversation_id,
                "message_id": row.message_id,
                "reason": row.reason,
                "note": row.note,
                "created_at": _iso(row.created_at),
            }
            for row in content_report_rows
        ],
    }


class AccountRunsActiveError(Exception):
    """Refuse an account deletion while one of the account's runs is not finished (SKY-891).

    A run in progress can still push to the user image registry after the
    repository delete. The registry then makes the repository again, and the
    pushed layers outlive the account with no row that names them. A cancelled
    run counts as in progress while its worker holds a live lease, because the
    worker stops its image build only later. A CodeBuild image build that is not
    complete also counts, because its worker can be dead (SKY-896).
    """


class AccountImageActiveError(Exception):
    """Refuse an account deletion while an image of one of the account's chat sandboxes is built or copied (SKY-1406).

    The late image would outlive the account in a registry, with no row that names it.
    """


def ensure_wallet(engine: Engine, username: str) -> None:
    """Commit an empty wallet for an account that has none, before its deletion starts.

    ``delete_account`` must lock the wallet before the user row. It cannot lock a
    wallet that another transaction makes later, and a payment that locks that
    wallet first then deadlocks with the deletion (SKY-1455).

    Args:
        engine: The store's engine; the insert needs its own short transaction.
        username: The caller's lowercased-email identity.
    """
    with Session(engine) as session:
        if session.get(BillingCustomerModel, username) is not None:
            return
        # A deletion that is already open holds this row. After it, the account is gone and gets no wallet.
        if session.get(UserModel, username, with_for_update={"read": True, "key_share": True}) is None:
            return
        insert = postgresql_insert if engine.dialect.name == "postgresql" else sqlite_insert
        session.execute(
            insert(BillingCustomerModel)
            .values(username=username, stripe_customer_id=local_customer_id(username), balance_cents=0)
            .on_conflict_do_nothing()
        )
        session.commit()


def delete_account(
    session: Session, username: str, *, registry_for: Callable[[], ImageRegistry | None] | None = None
) -> AccountDeletionSummary:
    """Purge everything owned by ``username`` within the given session.

    Runs entirely inside the caller's transaction (the caller commits), so a
    failure part-way rolls the whole deletion back. Owned content and secrets
    are hard-deleted; financial, audit, and telemetry rows are anonymized in
    place. See the module docstring for why those three survive.

    Two deletions of one account run one after the other. An advisory lock comes
    before every row lock, and only this function takes it. A second deletion
    that waits for the wallet row instead keeps a lock on the closed wallet, and
    can deadlock with a payment that locks a new wallet first (SKY-1455).

    Lock order after it: the jobs in key order, their run rows, the wallet and the
    budgets, the tree packs, then the user row. A run delete and a resume lock
    the job before the wallet, so the jobs come first. The chats, their
    schedules and the continuous plans come after the wallet, so no other path
    may wait for a wallet while it holds one of them, also not on a second
    connection: PostgreSQL does not see that deadlock. The wallet comes at
    this place also when the account has no run budget, because the payment
    webhook locks the wallet and then the user row (SKY-1455). Call
    ``ensure_wallet`` first, so that there is a wallet to lock. No writer locks
    the user row and then an open wallet or a budget; a writer that does would
    deadlock with this delete (SKY-733).

    Args:
        session: An open session on the store's engine; the caller commits.
        username: The caller's lowercased-email identity.
        registry_for: Return the user image registry, or ``None`` when this
            deployment has none. ``None`` reads the deployment's settings, which
            need only the repository prefix, since deletes use no pull role.
            It is called once, before any row is deleted.

    Returns:
        Counts of hard-deleted and anonymized rows. The summary also holds the
        tree purge, whose unused packs the caller deletes after the commit.

    Raises:
        AccountRunsActiveError: The deployment has a user image registry and
            one of the account's runs is not in a terminal status, or a worker
            still holds a live lease on it, or CodeBuild does not report one of
            the account's image builds as complete; nothing is deleted.
        AccountImageActiveError: An image of a chat sandbox is built, copied or
            not stored yet; nothing is deleted.
        ImageBuildError: A CodeBuild read or stop failed; nothing is deleted.
        ImageRegistryError: The user image registry or Vercel's registry
            refused to delete the account's repository, or the registry
            settings are set but not usable; nothing in the main database or
            the step log shards is deleted.
        TreePurgeError: When the account has tree packs to delete and
            ``SKYNET_TREE_BUCKET`` is not set or the bucket client cannot be
            built (for example, boto3 is missing or no region is set). Also
            when the compactor keeps moving the account's packs for
            ``PACK_LOCK_TRIES`` tries; a retry can succeed. Also when a step
            log shard fails, or a run records a shard that the map does not
            have; the message names the shard, and a retry can succeed.
    """
    deleted = 0
    anonymized = 0

    def _run_delete(statement: Any) -> None:
        """Delete owned rows and accumulate their count.

        Args:
            statement: Account-scoped SQL deletion.
        """
        nonlocal deleted
        result = session.execute(statement, execution_options={"synchronize_session": False})
        deleted += result.rowcount or 0

    def _run_anonymize(statement: Any) -> None:
        """Anonymize retained rows and accumulate their count.

        Args:
            statement: Account-scoped SQL update.
        """
        nonlocal anonymized
        result = session.execute(statement, execution_options={"synchronize_session": False})
        anonymized += result.rowcount or 0

    registry = (registry_for or (lambda: image_registry(pull=False)))()
    if session.get_bind().dialect.name == "postgresql":
        session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(f"account-deletion:{username}", 0))))
    job_ids = list(session.scalars(select(JobModel.optimization_id).where(JobModel.username == username)))
    # The job locks, then the run rows and budgets, in the same order as a run delete and a resume;
    # another order deadlocks with a concurrent delete or resume of one of these runs (SKY-733).
    deleted += tree_purge.delete_run_rows(session, job_ids, JobEmbeddingModel.user_id == username)
    # The call above locks the wallet only when a run has a budget. The payment webhook locks the wallet
    # and then the user row, so without this lock the two deadlock (SKY-1455).
    session.execute(
        select(BillingCustomerModel.username).where(BillingCustomerModel.username == username).with_for_update()
    )
    # Read after the job locks, so a worker that changes a status commits first. Nothing
    # cancels the runs here: a running build could push again after the repository delete.
    # A cancel marks the run first and its worker stops the build later, so a run whose worker
    # still holds a live lease also blocks. An expired lease only means that the worker stopped
    # renewing it: a hard-killed worker can leave its CodeBuild build running (SKY-896).
    if registry is not None and job_ids:
        active = session.scalar(
            select(JobModel.optimization_id)
            .where(JobModel.optimization_id.in_(job_ids))
            .where(
                JobModel.status.not_in([status.value for status in TERMINAL_STATUSES])
                | (JobModel.claimed_by.is_not(None) & (JobModel.lease_expires_at > datetime.now(UTC)))
            )
            .limit(1)
        )
        if active is not None:
            raise AccountRunsActiveError
    if registry is not None:
        build_ids = list(
            session.scalars(
                select(ImageBuildModel.codebuild_id).where(
                    ImageBuildModel.username == username,
                    ImageBuildModel.codebuild_id.is_not(None),
                    ImageBuildModel.created_at > datetime.now(UTC) - BUILD_ID_MAX_AGE,
                )
            )
        )
        # The stops are not rolled back with a refused deletion; a stopped build is what the user wants.
        if build_ids:
            # The ImageRegistry protocol has no Region; the ECR registry has one, the same as the builds'.
            codebuild = codebuild_client(getattr(registry, "region", None))
            if not stop_unfinished_builds(codebuild, build_ids):
                raise AccountRunsActiveError
    if job_ids:
        _run_delete(delete(OptimizationShareGrantModel).where(OptimizationShareGrantModel.optimization_id.in_(job_ids)))
        _run_delete(delete(OptimizationShareLinkModel).where(OptimizationShareLinkModel.optimization_id.in_(job_ids)))
    # Before the jobs go: their cascade would delete the steps without their pack keys.
    # The pack objects go after the commit (delete_unused_packs): a rollback must keep the packs its rows point at.
    trees = tree_purge.purge_user(session, username, job_ids)
    deleted += trees.deleted_rows
    if job_ids:
        _run_delete(delete(JobModel).where(JobModel.optimization_id.in_(job_ids)))
    _run_delete(delete(OptimizationShareLinkModel).where(OptimizationShareLinkModel.created_by == username))
    _run_delete(delete(OptimizationShareGrantModel).where(OptimizationShareGrantModel.grantee_username == username))
    _run_delete(delete(OptimizationShareGrantModel).where(OptimizationShareGrantModel.created_by == username))

    dataset_ids = list(session.scalars(select(DatasetModel.id).where(DatasetModel.owner_username == username)))
    if dataset_ids:
        _run_delete(delete(DatasetBlobModel).where(DatasetBlobModel.dataset_id.in_(dataset_ids)))
        _run_delete(delete(DatasetShareLinkModel).where(DatasetShareLinkModel.dataset_id.in_(dataset_ids)))
        _run_delete(delete(DatasetShareGrantModel).where(DatasetShareGrantModel.dataset_id.in_(dataset_ids)))
        _run_delete(delete(DatasetModel).where(DatasetModel.id.in_(dataset_ids)))
    _run_delete(delete(DatasetShareLinkModel).where(DatasetShareLinkModel.created_by == username))
    _run_delete(delete(DatasetShareGrantModel).where(DatasetShareGrantModel.grantee_username == username))
    _run_delete(delete(DatasetShareGrantModel).where(DatasetShareGrantModel.created_by == username))

    # Artifacts and their jobs go before the chats. The account's rows on
    # artifacts of other accounts (library entries, shares, jobs, grants) go too.
    artifact_ids = list(session.scalars(select(ArtifactModel.id).where(ArtifactModel.username == username)))
    deleted += delete_artifact_rows(session, artifact_ids)
    # Versions cascade from their entry in Postgres; SQLite runs with foreign keys off.
    entry_ids = select(ArtifactLibraryEntryModel.id).where(ArtifactLibraryEntryModel.username == username)
    _run_delete(delete(ArtifactLibraryVersionModel).where(ArtifactLibraryVersionModel.entry_id.in_(entry_ids)))
    _run_delete(delete(ArtifactLibraryShareLinkModel).where(ArtifactLibraryShareLinkModel.entry_id.in_(entry_ids)))
    _run_delete(delete(ArtifactLibraryShareGrantModel).where(ArtifactLibraryShareGrantModel.entry_id.in_(entry_ids)))
    _run_delete(delete(ArtifactLibraryEntryModel).where(ArtifactLibraryEntryModel.username == username))
    _run_delete(delete(ArtifactLibraryShareLinkModel).where(ArtifactLibraryShareLinkModel.created_by == username))
    _run_delete(
        delete(ArtifactLibraryShareGrantModel).where(ArtifactLibraryShareGrantModel.grantee_username == username)
    )
    _run_delete(delete(ArtifactLibraryShareGrantModel).where(ArtifactLibraryShareGrantModel.created_by == username))
    _run_delete(delete(ArtifactShareModel).where(ArtifactShareModel.created_by == username))
    # A share to this address holds the address even when no account matched it.
    _run_delete(
        delete(ArtifactShareModel).where(
            or_(ArtifactShareModel.recipient_username == username, ArtifactShareModel.recipient_email == username)
        )
    )
    # Receivers keep the UIs this account shared, but not its address. An empty
    # sender still opens the setup stage, which keys on a non-null sender, and the
    # library shows no sender line for it (SKY-1057).
    _run_anonymize(
        update(ArtifactLibraryEntryModel).where(ArtifactLibraryEntryModel.shared_by == username).values(shared_by="")
    )
    _run_delete(delete(ArtifactJobModel).where(ArtifactJobModel.username == username))
    _run_delete(delete(ArtifactConnectorGrantModel).where(ArtifactConnectorGrantModel.username == username))

    # No code writes these tables now. An older version can leave rows here, and they are the person's data.
    _run_delete(delete(RemoteControlLimitsModel).where(RemoteControlLimitsModel.username == username))
    _run_delete(delete(RemoteControlPhoneModel).where(RemoteControlPhoneModel.username == username))
    _run_delete(delete(RemoteControlFolderModel).where(RemoteControlFolderModel.username == username))
    _run_delete(delete(RemoteControlGitProgramsModel).where(RemoteControlGitProgramsModel.username == username))
    _run_delete(delete(RemoteControlChatModel).where(RemoteControlChatModel.username == username))
    _run_delete(delete(RemoteControlQueueModel).where(RemoteControlQueueModel.username == username))
    _run_delete(delete(RemoteControlCommandModel).where(RemoteControlCommandModel.username == username))

    # Only the account's own chats: these locks last until the commit, so also while the registry deletes
    # the images, and the new owner of a chat that this account gave away must not wait for that.
    conversation_ids = list(lock_chats(session, AgentConversationModel.username == username))
    # A schedule of this account can live in a chat that now belongs to another owner.
    deleted += delete_chat_schedules(session, conversation_ids, username)
    # The scheduled optimizations: first the plans, by id, then their checks, as every other path locks them.
    plans = select(ContinuousPlanModel.id).where(ContinuousPlanModel.username == username)
    plan_ids = list(session.scalars(plans.order_by(ContinuousPlanModel.id).with_for_update()))
    if plan_ids:
        _run_delete(delete(ContinuousCycleModel).where(ContinuousCycleModel.plan_id.in_(plan_ids)))
        _run_delete(delete(ContinuousPlanModel).where(ContinuousPlanModel.id.in_(plan_ids)))
    if conversation_ids:
        _run_delete(
            delete(AgentFeedbackReportModel).where(AgentFeedbackReportModel.conversation_id.in_(conversation_ids))
        )
        _run_delete(delete(ContentReportModel).where(ContentReportModel.conversation_id.in_(conversation_ids)))
        _run_delete(delete(AgentMessageModel).where(AgentMessageModel.conversation_id.in_(conversation_ids)))
        _run_delete(delete(AgentScratchFileModel).where(AgentScratchFileModel.conversation_id.in_(conversation_ids)))
        _run_delete(delete(AgentCodeCallModel).where(AgentCodeCallModel.conversation_id.in_(conversation_ids)))
        _run_delete(delete(AgentCodeStateModel).where(AgentCodeStateModel.conversation_id.in_(conversation_ids)))
        _run_delete(delete(ChatShareLinkModel).where(ChatShareLinkModel.conversation_id.in_(conversation_ids)))
        _run_delete(delete(ChatShareGrantModel).where(ChatShareGrantModel.conversation_id.in_(conversation_ids)))
    _run_delete(delete(ChatShareLinkModel).where(ChatShareLinkModel.created_by == username))
    _run_delete(delete(ChatShareGrantModel).where(ChatShareGrantModel.grantee_username == username))
    _run_delete(delete(ChatShareGrantModel).where(ChatShareGrantModel.created_by == username))
    # A person can also report an answer in a chat that another account shared.
    _run_delete(delete(ContentReportModel).where(ContentReportModel.username == username))
    _run_delete(delete(ConversationEmbeddingModel).where(ConversationEmbeddingModel.username == username))
    deleted_chats = list(
        session.scalars(
            delete(AgentConversationModel)
            .where(AgentConversationModel.username == username)
            .returning(AgentConversationModel.id),
            execution_options={"synchronize_session": False},
        )
    )
    deleted += len(deleted_chats)

    # Passkey sign-in writes its passkey row, then the user row, so passkey
    # rows go before the user lock. Email-code sign-in writes the user row,
    # then deletes its code, so codes go after it. Either other order
    # deadlocks with a concurrent sign-in (R782F-1, R782H-1).
    _run_delete(delete(WebAuthnCredentialModel).where(WebAuthnCredentialModel.user_email == username))
    _run_delete(delete(WebAuthnChallengeModel).where(WebAuthnChallengeModel.user_email == username))
    # Authorize and the code exchange lock this row before they write, so
    # they wait for the deletion and then find no account (R782E-1). An
    # API-token create takes a share lock on it, so it either commits before
    # the token sweep below or finds no account and adds no token (SKY-150).
    session.execute(select(UserModel.email).where(UserModel.email == username).with_for_update())
    # A chat image commits its budget, then takes a share lock on this row before the provider call. It either
    # shows here, or it waits for the deletion and finds no account (SKY-1406).
    if BudgetService(engine=session.get_bind()).chat_image_active(username, session=session):
        raise AccountImageActiveError
    # A worker writes the start of a run under this lock, so no start comes after this delete.
    _run_delete(delete(ScheduleRunModel).where(ScheduleRunModel.username == username))
    # A first provider sign-in adds its identity row and writes the user row
    # in one transaction, so identities go after the user lock. Before it, a
    # sign-in could add an identity after this delete and outlive the
    # account (R782I-1).
    _run_delete(delete(UserIdentityModel).where(UserIdentityModel.username == username))
    _run_delete(delete(ApiTokenModel).where(ApiTokenModel.username == username))
    _run_delete(delete(TwoFactorEmailCodeModel).where(TwoFactorEmailCodeModel.email == username))
    # No sign-in path holds one of these rows while it waits for the user
    # lock, and this delete never locks a code row, so it cannot deadlock
    # with a sign-in (SKY-1195).
    _run_delete(delete(EmailVerificationAttemptModel).where(EmailVerificationAttemptModel.email == username))
    # Codes, then links, then tokens. An exchange that got the user lock
    # first commits before this runs, so the link delete sees its link
    # (R782D-1). Links before tokens: a desktop refresh locks the link, then
    # the token, and the opposite order deadlocks (R782C-1).
    _run_delete(delete(DesktopLinkCodeModel).where(DesktopLinkCodeModel.username == username))
    desktop_link_ids = list(
        session.scalars(
            delete(DesktopLinkModel).where(DesktopLinkModel.username == username).returning(DesktopLinkModel.id),
            execution_options={"synchronize_session": False},
        )
    )
    deleted += len(desktop_link_ids)
    if desktop_link_ids:
        _run_delete(delete(DesktopTokenModel).where(DesktopTokenModel.link_id.in_(desktop_link_ids)))
    # Computers before phones: a removal that the computer confirms locks the computer, then the phone.
    # The audit goes last, because a change that already holds one of these rows still writes one.
    _run_delete(delete(RemoteComputerModel).where(RemoteComputerModel.username == username))
    _run_delete(delete(RemotePhoneModel).where(RemotePhoneModel.username == username))
    _run_delete(delete(RemoteAuditModel).where(RemoteAuditModel.username == username))
    # Same order as the desktop rows: an MCP refresh locks the grant, then the token.
    _run_delete(delete(McpAuthCodeModel).where(McpAuthCodeModel.username == username))
    mcp_grant_ids = list(
        session.scalars(
            delete(McpGrantModel).where(McpGrantModel.username == username).returning(McpGrantModel.id),
            execution_options={"synchronize_session": False},
        )
    )
    deleted += len(mcp_grant_ids)
    if mcp_grant_ids:
        _run_delete(delete(McpTokenModel).where(McpTokenModel.grant_id.in_(mcp_grant_ids)))
    _run_delete(delete(McpCallApprovalModel).where(McpCallApprovalModel.username == username))
    _run_delete(delete(BillingProviderKeyModel).where(BillingProviderKeyModel.username == username))
    _run_delete(delete(BillingOpenRouterKeyModel).where(BillingOpenRouterKeyModel.username == username))
    _run_delete(delete(UserQuotaOverrideModel).where(UserQuotaOverrideModel.username == username))
    _run_delete(delete(UserStorageQuotaOverrideModel).where(UserStorageQuotaOverrideModel.username == username))
    _run_delete(delete(AgentStagedDatasetModel).where(AgentStagedDatasetModel.username == username))
    _run_delete(delete(ChatMediaModel).where(ChatMediaModel.username == username))
    _run_delete(delete(ImageBuildModel).where(ImageBuildModel.username == username))
    _run_delete(delete(SetupDraftModel).where(SetupDraftModel.username == username))
    _run_delete(delete(NotificationPreferenceModel).where(NotificationPreferenceModel.username == username))
    _run_delete(delete(NotificationModel).where(NotificationModel.username == username))
    _run_delete(delete(PushSubscriptionModel).where(PushSubscriptionModel.username == username))
    # After the links: a registration holds the link lock, so no device comes after this delete.
    _run_delete(delete(MobileDeviceModel).where(MobileDeviceModel.username == username))
    _run_delete(delete(SlackConnectionModel).where(SlackConnectionModel.username == username))
    _run_delete(delete(UserConnectorModel).where(UserConnectorModel.username == username))
    _run_delete(delete(ModelPrivacyPreferenceModel).where(ModelPrivacyPreferenceModel.username == username))
    _run_delete(delete(SetupBillingPreferenceModel).where(SetupBillingPreferenceModel.username == username))
    _run_delete(delete(AgentEnginePreferenceModel).where(AgentEnginePreferenceModel.username == username))
    _run_delete(delete(AppThemePreferenceModel).where(AppThemePreferenceModel.username == username))
    _run_delete(delete(UserModModel).where(UserModModel.username == username))
    file_keys: list[str | None] = []
    for model in (AccountSkillModel, AccountExportModel):
        file_keys += session.scalars(
            delete(model).where(model.username == username).returning(model.storage_key),
            execution_options={"synchronize_session": False},
        )
    deleted += len(file_keys)
    _run_delete(delete(AiConsentModel).where(AiConsentModel.username == username))
    _run_delete(delete(AccountSkillDeletionModel).where(AccountSkillDeletionModel.username == username))
    # The saved sandbox files go after the commit, with the snapshots of the chats.
    trees.snapshots.extend(
        copy
        for copy in session.scalars(
            select(ChatEnvironmentModel.saved_copy).where(ChatEnvironmentModel.username == username)
        )
        if copy
    )
    _run_delete(delete(ChatEnvironmentModel).where(ChatEnvironmentModel.username == username))
    # Without the row, the storage cleanup would never find the worktree's folder on the disk.
    _run_anonymize(update(ChatWorktreeModel).where(ChatWorktreeModel.username == username).values(username=""))

    tombstone = deletion_tombstone(username)
    _run_anonymize(update(TelemetryEventModel).where(TelemetryEventModel.username == username).values(username=None))
    # SKY-567: close the wallet instead of deleting it. The row keeps its
    # Stripe customer id so a later refund or dispute webhook still finds it.
    # A zero balance and grant keep it out of the outstanding liability, and
    # the closure ledger row records the forfeited balance for audit.
    forfeited = session.scalar(
        select(BillingCustomerModel.balance_cents).where(BillingCustomerModel.username == username).with_for_update()
    )
    # The closed wallet can never settle a hold, so a hold left open stays in
    # the reconciliation sweep for ever.
    BudgetService(engine=session.get_bind()).close_for_deleted_account(username, session=session)
    if forfeited:
        session.add(
            WalletLedgerModel(
                username=tombstone,
                delta_cents=-int(forfeited),
                kind="closure",
                description="Account deleted",
                created_at=datetime.now(UTC),
            )
        )
    _run_anonymize(
        update(BillingCustomerModel)
        .where(BillingCustomerModel.username == username)
        .values(
            username=tombstone,
            # A new account of the same email gets the same local placeholder,
            # and the column is unique, so the closed wallet gives it up (SKY-602).
            stripe_customer_id=case(
                (
                    BillingCustomerModel.stripe_customer_id.startswith(LOCAL_CUSTOMER_PREFIX),
                    local_customer_id(tombstone),
                ),
                else_=BillingCustomerModel.stripe_customer_id,
            ),
            balance_cents=0,
            grant_remaining=0,
            updated_at=datetime.now(UTC),
        )
    )
    _run_anonymize(update(WalletLedgerModel).where(WalletLedgerModel.username == username).values(username=tombstone))
    _run_anonymize(update(UserQuotaAuditModel).where(UserQuotaAuditModel.actor == username).values(actor=tombstone))
    _run_anonymize(
        update(UserQuotaAuditModel)
        .where(UserQuotaAuditModel.target_username == username)
        .values(target_username=tombstone)
    )

    _run_delete(delete(UserModel).where(UserModel.email == username))

    # The registry has no rollback, so its delete runs after every main-database statement. It runs
    # before the shard purge: a refused delete then rolls the main database back and leaves every
    # shard row, so the account loses nothing that a rebuild cannot restore. The whole repository goes
    # with every image and tag, the build cache included, because its layers hold the user's source; a
    # build can push and then stop before it records a row. A deployment with no registry makes no
    # call (SKY-891).
    # The Vercel copies come only from this registry, so a deployment with no registry has none (SKY-895).
    if registry is not None:
        registry.delete_repository(image_owner(username))
        delete_copies(image_owner(username))

    # The other step log shards commit here, as the last step before the caller's main commit, so every
    # main-database statement above already ran when they commit. The databases have no two-phase commit:
    # a main commit that still fails leaves the shard rows deleted and the account in place, and a retry
    # deletes it. purge_user and the registry delete ran every other check that can fail the deletion.
    deleted += tree_purge.purge_user_shards(trees)

    return AccountDeletionSummary(
        deleted_rows=deleted,
        anonymized_rows=anonymized,
        conversation_ids=deleted_chats,
        trees=trees,
        file_keys=file_keys,
    )
