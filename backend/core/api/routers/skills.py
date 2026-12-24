"""The skills of the caller's account, for the web chat (SKY-1404). [INTERNAL]"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, StrictBool
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as FormError
from starlette.types import Message

from ...config import settings
from ...service_gateway.agents.web_skills import (
    SKILL_BYTES_MAX,
    SKILL_FILES_MAX,
    read_upload,
    store_skill,
    too_large,
)
from ...storage.models import AccountSkillModel
from ..auth import AuthenticatedUser, get_authenticated_user
from ..errors import DomainError
from ..rate_limit import RateLimiter, shared_redis_client
from ._helpers import enforce_storage_quota

AuthenticatedUserDep = Annotated[AuthenticatedUser, Depends(get_authenticated_user)]

# The files, their paths and the multipart headers around them.
_BODY_BYTES_MAX = SKILL_BYTES_MAX + 1024 * 1024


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


# The archive and the text stay in the database when a list is read.
_VIEW_COLUMNS = [getattr(AccountSkillModel, name) for name in AccountSkillView.model_fields]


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

    def add(username: str, files: list[tuple[str, bytes]]) -> AccountSkillView:
        """Check and store an upload.

        Args:
            username: The caller.
            files: The paths with their bytes.

        Returns:
            The new skill.
        """
        skill = read_upload(files)
        enforce_storage_quota(job_store, username, skill.byte_size)
        skill_id = store_skill(job_store.engine, username, skill)
        with Session(job_store.engine) as session:
            return read_view(session, username, skill_id)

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
    async def add_skill(request: Request, user: AuthenticatedUserDep) -> AccountSkillView:
        """Add a skill from the files of its folder, or from one ``SKILL.md``.

        Args:
            request: The multipart upload.
            user: The authenticated caller.

        Returns:
            The new skill, which is on.
        """
        await run_in_threadpool(
            RateLimiter(shared_redis_client()).enforce,
            f"skills:{user.username}",
            limit=settings.rate_limit_attachments_per_hour,
            window_seconds=3600,
        )
        files = await _read_files(request)
        return await run_in_threadpool(add, user.username, files)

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
    def delete_skill(skill_id: str, user: AuthenticatedUserDep) -> None:
        """Delete a skill and its files.

        Args:
            skill_id: The skill's id.
            user: The authenticated caller.
        """
        with Session(job_store.engine) as session, session.begin():
            read_view(session, user.username, skill_id)
            session.execute(
                delete(AccountSkillModel).where(
                    AccountSkillModel.id == skill_id, AccountSkillModel.username == user.username
                )
            )

    return router
