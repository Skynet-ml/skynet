"""Self-service account data export and irreversible account deletion. [INTERNAL]

Backs the GDPR/CCPA "download my data" and "delete my account" controls in
Settings. Both routes are bearer-authenticated and act only on the caller's own
identity (``user.username`` — the lowercased email every table keys on).
Deletion hard-removes the account's own content and secrets and anonymizes the
financial and audit records retention law requires be kept. Its only outside
call deletes the account's tree packs from the tree bucket; it makes no call to
Stripe or any other provider (see :mod:`core.api.account_data_service`).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ...local import app_terminal
from ...sandbox.image_build import ImageBuildError
from ...sandbox.image_registry import ImageRegistryError
from ...service_gateway.agents.chat_stop import stop_deleted_chat
from ...service_gateway.agents.chat_workspace import drop_snapshots
from ...storage.tree_purge import TreePurgeError, delete_unused_packs
from ..account_data_service import (
    AccountImageActiveError,
    AccountRunsActiveError,
    delete_account,
    ensure_wallet,
    export_account,
)
from ..account_export_formats import ExportFormat, render_export
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from .accounts import prove_account_owner
from .desktop_link import _client_address

logger = logging.getLogger(__name__)

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]


# The proof that a phone sends with a deletion. A web session sends no body.
class AccountDeletionProof(BaseModel):
    code: str = Field(default="", max_length=12, description="Fresh one-time code emailed to the account.")
    totp_code: str = Field(default="", max_length=12, description="Authenticator code, when the account has one.")
    recovery_code: str = Field(
        default="", max_length=64, description="Recovery code instead of the authenticator code."
    )


# Row-count outcome returned to the client after a deletion completes.
class AccountDeletionResult(BaseModel):
    deleted_rows: int = Field(description="Rows hard-deleted across the account's data.")
    anonymized_rows: int = Field(
        description="Retained rows (financial, audit, telemetry) whose identity link was severed."
    )


def create_account_data_router(*, job_store) -> APIRouter:
    """Build the account data export + deletion router.

    Args:
        job_store: Job-store instance whose ORM engine backs the routes.

    Returns:
        A FastAPI ``APIRouter`` exposing export + delete for the caller's own
        account.
    """
    router = APIRouter()

    @router.get(
        "/account/export",
        summary="Export all of the caller's account data as a file download",
    )
    def export_my_data(
        user: AuthenticatedUserDep,
        export_format: Annotated[
            ExportFormat,
            Query(
                alias="format",
                description="json or pkl for the whole bundle; csv, parquet or feather for a ZIP "
                "with one file per table; xlsx for one workbook with a sheet per table.",
            ),
        ] = "json",
    ) -> StreamingResponse:
        """Gather every record the caller owns into a downloadable file.

        Secrets (password hash, 2FA secrets, encrypted provider keys, token
        hashes) are never included — only the non-sensitive fact that each
        exists. The response is served as a file attachment, in parts: the
        account's skills can be larger than the memory of the API. An error
        after the first part breaks the connection, so the download fails.

        Args:
            user: Authenticated caller; only their own data is gathered.
            export_format: File format to render the bundle in.

        Returns:
            The rendered export as a file attachment.
        """
        with Session(job_store.engine) as session:
            bundle = export_account(session, user.username)
        rendered = render_export(bundle, export_format, datetime.now(UTC).date().isoformat())
        return StreamingResponse(
            rendered.content,
            media_type=rendered.media_type,
            headers={"Content-Disposition": f'attachment; filename="{rendered.filename}"'},
        )

    @router.post(
        "/account/delete",
        response_model=AccountDeletionResult,
        summary="Irreversibly delete the caller's account and all its data",
    )
    def delete_my_account(
        request: Request, user: AuthenticatedUserDep, proof: AccountDeletionProof | None = None
    ) -> AccountDeletionResult:
        """Permanently delete the caller's account and everything it owns.

        A browser session authorizes the deletion: sign-in uses no password,
        so there is no password to confirm. A personal access token cannot
        delete, so a leaked token cannot erase the account (SKY-1195). Computer
        link tokens never reach this route (``desktop_auth`` refuses them). A
        phone session lives for months, so a phone also sends a fresh code from
        ``/desktop/link/email/start`` and any second factor. A deletion that
        fails keeps that code usable until it expires.
        Financial and audit rows are anonymized rather than deleted, to satisfy
        record-retention obligations.

        Args:
            request: Incoming request, after ``get_authenticated_user`` ran.
            user: Authenticated caller whose account is deleted.
            proof: The email code and second factor. Only a phone needs it.

        Returns:
            Counts of hard-deleted and anonymized rows.

        Raises:
            DomainError: 403 (``accounts.session_required``) for a personal
                access token caller. Nothing is deleted.
            DomainError: 400 (``accounts.invalid_verification_code``) or 401
                (``accounts.two_factor_required``,
                ``accounts.invalid_second_factor``) for a phone without a
                valid proof. Nothing is deleted.
            DomainError: 409 (``accounts.deletion_runs_active``) when the
                deployment has a user image registry and one of the account's
                runs is not finished, or a worker still holds a live lease on
                it, because its build could push after the repository delete
                (SKY-891). Also while CodeBuild does not report one of the
                account's image builds as complete; the deletion stops each
                such build first (SKY-896). Nothing is deleted.
            DomainError: 503 (``accounts.deletion_storage_unavailable``) when
                the account has tree packs to delete and ``SKYNET_TREE_BUCKET``
                is not set or the bucket client cannot be built (for example,
                boto3 is missing or no region is set). Also when the compactor
                keeps moving the account's packs for ``PACK_LOCK_TRIES``
                tries; a retry can succeed. Also when a step log shard fails,
                or one of the account's runs records a shard that this pod's
                ``STEP_LOG_SHARDS`` does not have. Also when the user image
                registry refuses to delete the account's repository, or its
                settings are set but not usable (SKY-891). Also when Vercel
                refuses to delete the account's image copies, or does not
                answer (SKY-895). Also when a CodeBuild read or stop of the
                account's image builds fails (SKY-896). The main database rows
                stay, so the account is not deleted.
        """
        if getattr(request.state, "auth_channel", None) == "api_token":
            raise DomainError("accounts.session_required", status=403)
        ensure_wallet(job_store.engine, user.username)
        with Session(job_store.engine) as session:
            if user.phone:
                proof = proof or AccountDeletionProof()
                prove_account_owner(
                    session,
                    email=user.username,
                    code=proof.code,
                    totp_code=proof.totp_code,
                    recovery_code=proof.recovery_code,
                    source=_client_address(request),
                    now=datetime.now(UTC),
                )
            try:
                summary = delete_account(session, user.username)
            except AccountRunsActiveError as exc:
                raise DomainError("accounts.deletion_runs_active", status=409) from exc
            except AccountImageActiveError as exc:
                raise DomainError("accounts.deletion_image_active", status=409) from exc
            except TreePurgeError as exc:
                logger.exception("Account deletion stopped: the tree packs of the account were not deleted")
                raise DomainError("accounts.deletion_storage_unavailable", status=503) from exc
            except ImageRegistryError as exc:
                logger.exception("Account deletion stopped: the user images of the account were not deleted")
                raise DomainError("accounts.deletion_storage_unavailable", status=503) from exc
            except ImageBuildError as exc:
                logger.exception("Account deletion stopped: the image builds of the account were not stopped")
                raise DomainError("accounts.deletion_storage_unavailable", status=503) from exc
            session.commit()
        # A deleted account's chats must not keep a running turn, a paid sandbox, a Mac workspace with its files,
        # a CLI with its background work, or a Mac terminal shell.
        # They stop before the pack delete, so a failed pack delete cannot leave them running.
        for conversation_id in summary.conversation_ids:
            stop_deleted_chat(conversation_id)
        # A new chat's shell has no saved chat until its first message.
        app_terminal.close_drafts(user.username)
        drop_snapshots(summary.trees.snapshots)
        try:
            delete_unused_packs(job_store.engine, summary.trees)
        except TreePurgeError:
            # The account is gone, so the answer stays a success. The packs keep their rows, which no row
            # points at, and the compactor deletes them in its next pass.
            logger.exception("The account is deleted, but its unused tree packs are not; the compactor deletes them")
        return AccountDeletionResult(deleted_rows=summary.deleted_rows, anonymized_rows=summary.anonymized_rows)

    return router
