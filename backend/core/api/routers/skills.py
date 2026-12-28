"""The skills of the caller's account, for the web chat (SKY-1404). [INTERNAL]"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from functools import partial
from hashlib import sha256
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, StrictBool
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as FormError
from starlette.types import Message

from ...config import settings
from ...service_gateway.agents.web_skills import (
    SKILL_BYTES_MAX,
    SKILL_FILES_MAX,
    exported_files,
    read_upload,
    replace_skill,
    store_skill,
    too_large,
)
from ...service_gateway.agents.web_skills import delete_skill as delete_account_skill
from ...storage.account_files import read_skill_archive
from ...storage.models import AccountSkillDeletionModel, AccountSkillModel, UserModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..rate_limit import RateLimiter, shared_redis_client
from ._helpers import enforce_storage_quota

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]

# The files, their paths and the multipart headers around them.
_BODY_BYTES_MAX = SKILL_BYTES_MAX + 1024 * 1024

logger = logging.getLogger(__name__)


# A skill without its files. ``listed`` is false when only the user can start it, with ``$name``.
class AccountSkillView(BaseModel):
    id: str
    name: str
    description: str
    enabled: bool
    listed: bool
    byte_size: int
    file_count: int
    created_at: datetime
    updated_at: datetime


class AccountSkillList(BaseModel):
    skills: list[AccountSkillView]


class AccountSkillSwitch(BaseModel):
    enabled: StrictBool


SkillWriter = Literal["web", "this_mac", "mac", "api_token", "unknown"]


# One skill as the Mac sync compares it. ``digest`` names the paths and the contents of the files.
# ``enabled`` is the switch of the web chat. ``written_by`` is relative to the caller:
# ``mac`` is the link of another Mac, or an older link of this one.
class SyncedSkill(BaseModel):
    id: str
    name: str
    digest: str
    enabled: bool
    written_by: SkillWriter
    updated_at: datetime


# A skill that left the account.
class DeletedSkill(BaseModel):
    skill_id: str
    deleted_at: datetime


# The state of the account for the Mac sync. ``account`` tells one account from
# another. ``now`` is the server's time, because a Mac's clock can be wrong.
class SkillSyncState(BaseModel):
    account: str
    now: datetime
    skills: list[SyncedSkill]
    deletions: list[DeletedSkill]


# The files of one skill. Each file has its ``path`` with ``text``, or ``base64`` when it is not text.
class SkillFiles(BaseModel):
    digest: str
    files: list[dict[str, str]]


# A list reads neither the text nor the files.
_VIEW_COLUMNS = [getattr(AccountSkillModel, name) for name in AccountSkillView.model_fields]


_SYNC_COLUMNS = [getattr(AccountSkillModel, name) for name in SyncedSkill.model_fields]


def _utc(moment: datetime) -> datetime:
    """Return a stored time with its zone, which SQLite drops.

    Args:
        moment: The stored time.

    Returns:
        The time in UTC.
    """
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def _writer(request: Request, user: AuthenticatedUser) -> str:
    """Name the token that sends files. Nothing in the request itself can set it.

    Args:
        request: The upload, with the channel that the sign-in check recorded.
        user: The authenticated caller.

    Returns:
        The link of a Mac token, the channel of any other token, or ``web`` for the web session.
    """
    # Only a session token has no channel. A kind of token that comes later must not count as the web.
    return user.link_id or getattr(request.state, "auth_channel", None) or "web"


def _writer_for(stored: str | None, link_id: str | None) -> SkillWriter:
    """Describe a stored writer to a Mac.

    Args:
        stored: The answer of :func:`_writer` at the upload, or ``None`` when no server recorded it.
        link_id: The link of the Mac that asks.

    Returns:
        The writer. Each value that this server does not know is ``unknown``.
    """
    if stored == "web":
        return "web"
    if stored == "api_token":
        return "api_token"
    if stored and stored == link_id:
        return "this_mac"
    return "mac" if stored and stored.startswith("dl_") else "unknown"


def _account_id(session: Session, username: str) -> str:
    """Name an account for the Mac sync, without its email.

    Args:
        session: The open session.
        username: The caller.

    Returns:
        A digest of the username and the creation time, so an account made again with the same email is another one.
    """
    user = session.get(UserModel, username)
    made = "" if user is None else _utc(user.created_at).isoformat()
    return sha256(f"{username}|{made}".encode()).hexdigest()


async def _read_files(request: Request) -> list[tuple[str, bytes]]:
    """Read the uploaded files, and stop as soon as the body passes the limit.

    Args:
        request: The multipart request: one ``files`` part for each file, and a
            ``paths`` field with a JSON list of their relative paths. A browser
            keeps only the last part of a multipart filename.

    Returns:
        The paths with their bytes, not checked yet.

    Raises:
        DomainError: Above a size or count limit.
        HTTPException: 422 for a body of another form.
    """
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > _BODY_BYTES_MAX:
        raise too_large()
    received = 0

    async def capped() -> Message:
        """Count the body while it arrives.

        Returns:
            The next message.
        """
        nonlocal received
        message = await request.receive()
        received += len(message.get("body", b""))
        if received > _BODY_BYTES_MAX:
            raise too_large()
        return message

    unreadable = HTTPException(status_code=422, detail="Send the files of one skill with their paths.")
    try:
        form = await Request(request.scope, capped).form(max_files=SKILL_FILES_MAX, max_fields=1)
    except DomainError:
        raise
    except FormError as error:
        if "Too many files" in str(error.detail):
            raise DomainError("agent.skill.too_many_files", status=422, limit=SKILL_FILES_MAX) from error
        raise unreadable from error
    try:
        uploads = [part for part in form.getlist("files") if isinstance(part, UploadFile)]
        try:
            paths = json.loads(str(form.get("paths", "")))
        except (ValueError, RecursionError) as error:
            raise unreadable from error
        if (
            not isinstance(paths, list)
            or not uploads
            or len(paths) != len(uploads)
            or not all(isinstance(path, str) for path in paths)
        ):
            raise unreadable
        return [(path, await upload.read()) for path, upload in zip(paths, uploads, strict=True)]
    finally:
        await form.close()


def create_skills_router(*, job_store) -> APIRouter:
    """Build the router for the caller's skills.

    Args:
        job_store: The job store; its engine holds the skills.

    Returns:
        The router.
    """
    router = APIRouter()

    def read_view(session: Session, username: str, skill_id: str) -> AccountSkillView:
        """Read one skill of the caller.

        Args:
            session: The open session.
            username: The caller.
            skill_id: The skill's id.

        Returns:
            The skill without its files.

        Raises:
            DomainError: 404 for an id that is not the caller's.
        """
        row = session.execute(
            select(*_VIEW_COLUMNS).where(AccountSkillModel.id == skill_id, AccountSkillModel.username == username)
        ).one_or_none()
        if row is None:
            raise DomainError("agent.skill.not_found", status=404)
        return AccountSkillView.model_validate(dict(row._mapping))

    def add(username: str, writer: str, files: list[tuple[str, bytes]]) -> AccountSkillView:
        """Check and store an upload.

        Args:
            username: The caller.
            writer: The answer of :func:`_writer`.
            files: The paths with their bytes.

        Returns:
            The new skill.
        """
        skill = read_upload(files)
        room = partial(enforce_storage_quota, job_store, username)
        skill_id = store_skill(job_store.engine, username, skill, written_by=writer, check_room=room)
        with Session(job_store.engine) as session:
            return read_view(session, username, skill_id)

    def replace(
        username: str, writer: str, skill_id: str, digest: str, files: list[tuple[str, bytes]]
    ) -> AccountSkillView:
        """Check an upload and put it in the place of a skill's files.

        Args:
            username: The caller.
            writer: The answer of :func:`_writer`.
            skill_id: The skill's id.
            digest: The files that the skill must still have.
            files: The paths with their bytes.

        Returns:
            The changed skill.
        """
        skill = read_upload(files)
        room = partial(enforce_storage_quota, job_store, username)
        replace_skill(job_store.engine, username, skill_id, digest, skill, written_by=writer, check_room=room)
        with Session(job_store.engine) as session:
            return read_view(session, username, skill_id)

    def check_account(username: str, account: str) -> None:
        """Refuse an upload that a Mac meant for another account.

        Args:
            username: The caller.
            account: The account id that the Mac read before.

        Raises:
            DomainError: 409 for another account.
        """
        with Session(job_store.engine) as session:
            if _account_id(session, username) != account:
                raise DomainError("agent.skill.changed", status=409)

    async def limited_files(request: Request, username: str) -> list[tuple[str, bytes]]:
        """Count an upload against the caller's hourly limit, then read it.

        Args:
            request: The multipart upload.
            username: The caller.

        Returns:
            The paths with their bytes.
        """
        await run_in_threadpool(
            RateLimiter(shared_redis_client()).enforce,
            f"skills:{username}",
            limit=settings.rate_limit_attachments_per_hour,
            window_seconds=3600,
        )
        return await _read_files(request)

    @router.get("/agent/skills", response_model=AccountSkillList, summary="List the caller's skills")
    def list_skills(user: AuthenticatedUserDep) -> AccountSkillList:
        """List the skills of the caller's account by name.

        Args:
            user: The authenticated caller.

        Returns:
            The skills without their files.
        """
        with Session(job_store.engine) as session:
            rows = session.execute(
                select(*_VIEW_COLUMNS)
                .where(AccountSkillModel.username == user.username)
                .order_by(AccountSkillModel.name_key)
            ).all()
        return AccountSkillList(skills=[AccountSkillView.model_validate(dict(row._mapping)) for row in rows])

    @router.post("/agent/skills", response_model=AccountSkillView, status_code=201, summary="Add a skill")
    async def add_skill(request: Request, user: AuthenticatedUserDep, account: str | None = None) -> AccountSkillView:
        """Add a skill from the files of its folder, or from one ``SKILL.md``.

        Args:
            request: The multipart upload.
            user: The authenticated caller.
            account: The account that the desktop app's sync means. A computer can change its account while a sync runs.

        Returns:
            The new skill, which is on.
        """
        if account is not None:
            await run_in_threadpool(check_account, user.username, account)
        files = await limited_files(request, user.username)
        return await run_in_threadpool(add, user.username, _writer(request, user), files)

    @router.get(
        "/agent/skills/sync", response_model=SkillSyncState, summary="State of the skills for the desktop app's sync"
    )
    def sync_state(user: AuthenticatedUserDep, response: Response) -> SkillSyncState:
        """List what the desktop app needs to compare its skills with the account's.

        Args:
            user: The authenticated caller.
            response: The answer, marked as not cacheable.

        Returns:
            The skills without their files, the deletions and the server's time.
        """
        response.headers["Cache-Control"] = "no-store"
        with Session(job_store.engine) as session:
            rows = session.execute(select(*_SYNC_COLUMNS).where(AccountSkillModel.username == user.username))
            deleted = session.scalars(
                select(AccountSkillDeletionModel).where(AccountSkillDeletionModel.username == user.username)
            )
            return SkillSyncState(
                account=_account_id(session, user.username),
                skills=[
                    SyncedSkill(
                        id=row.id,
                        name=row.name,
                        digest=row.digest,
                        enabled=row.enabled,
                        written_by=_writer_for(row.written_by, user.link_id),
                        updated_at=_utc(row.updated_at),
                    )
                    for row in rows
                ],
                deletions=[DeletedSkill(skill_id=row.skill_id, deleted_at=_utc(row.deleted_at)) for row in deleted],
                now=datetime.now(UTC),
            )

    @router.get("/agent/skills/{skill_id}/files", response_model=SkillFiles, summary="Files of a skill")
    def read_skill_files(skill_id: str, user: AuthenticatedUserDep, response: Response) -> dict[str, Any]:
        """Return the files of one skill.

        Args:
            skill_id: The skill's id.
            user: The authenticated caller.
            response: The answer, marked as not cacheable.

        Returns:
            The files with their digest.

        Raises:
            DomainError: 404 for an id that is not the caller's, and with another code when the stored files are gone.
        """
        response.headers["Cache-Control"] = "no-store"
        try:
            stored = read_skill_archive(
                job_store.engine, AccountSkillModel.id == skill_id, AccountSkillModel.username == user.username
            )
        except KeyError as exc:
            # The sync of the Mac must not take this for a deleted skill, so the code is not ``not_found``.
            logger.warning("The stored files of skill %s are missing", skill_id)
            raise DomainError("agent.skill.files_missing", status=404) from exc
        if stored is None:
            raise DomainError("agent.skill.not_found", status=404)
        digest, archive = stored
        return {"digest": digest, "files": exported_files(archive)}

    @router.put("/agent/skills/{skill_id}", response_model=AccountSkillView, summary="Replace the files of a skill")
    async def replace_files(
        request: Request, skill_id: str, digest: str, user: AuthenticatedUserDep
    ) -> AccountSkillView:
        """Replace the files of a skill. Its id, its name and its on or off state stay.

        Args:
            request: The multipart upload.
            skill_id: The skill's id.
            digest: The files that the skill must still have, so an older copy never hides a newer change.
            user: The authenticated caller.

        Returns:
            The changed skill.
        """
        files = await limited_files(request, user.username)
        return await run_in_threadpool(replace, user.username, _writer(request, user), skill_id, digest, files)

    @router.patch("/agent/skills/{skill_id}", response_model=AccountSkillView, summary="Turn a skill on or off")
    def switch_skill(skill_id: str, body: AccountSkillSwitch, user: AuthenticatedUserDep) -> AccountSkillView:
        """Turn a skill on or off. ``updated_at`` stays: it is the time of the last change to the files.

        Args:
            skill_id: The skill's id.
            body: The new state.
            user: The authenticated caller.

        Returns:
            The skill.
        """
        with Session(job_store.engine) as session, session.begin():
            session.execute(
                update(AccountSkillModel)
                .where(AccountSkillModel.id == skill_id, AccountSkillModel.username == user.username)
                .values(enabled=body.enabled)
            )
            return read_view(session, user.username, skill_id)

    @router.delete("/agent/skills/{skill_id}", status_code=204, summary="Delete a skill")
    def delete_skill(skill_id: str, user: AuthenticatedUserDep, digest: str | None = None) -> None:
        """Delete a skill and its files.

        Args:
            skill_id: The skill's id.
            user: The authenticated caller.
            digest: The files that the skill must still have. The desktop app's sync sends it, so it never
                deletes a newer one.
        """
        delete_account_skill(job_store.engine, user.username, skill_id, digest)

    return router
