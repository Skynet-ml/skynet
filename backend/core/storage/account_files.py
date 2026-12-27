"""The files of an account in the object store: skill archives and saved exports (SKY-1756).

A database row names each object, and a key is never written twice. A write
puts the new object first, then commits the row, then deletes the old object.
A crash between two steps can thus leave an object that no row names, but never
a row without its object. :func:`sweep_orphans` deletes such objects later.
"""

from __future__ import annotations

import functools
import hashlib
import logging
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import ColumnElement, select, update
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from ..config import settings
from .models import AccountExportModel, AccountSkillModel
from .object_store import LocalObjectStore, S3ObjectStore, pack_store

logger = logging.getLogger(__name__)

SKILL_PREFIX = "account-skills/"
EXPORT_PREFIX = "account-exports/"
# A row must name its object before this age. An upload takes seconds, and an export names its object at the start.
ORPHAN_SECONDS = 3600
# A development server without a bucket keeps the files here. Tests use a temporary folder.
DEV_ROOT = Path("~/.skynet/objects")

_client_lock = threading.Lock()


@functools.lru_cache(maxsize=1)
def _bucket_store(bucket: str) -> S3ObjectStore:
    """Make the store of a bucket once, because each new client costs time and memory.

    Args:
        bucket: The bucket.

    Returns:
        The store.
    """
    return S3ObjectStore(bucket)


def account_store() -> LocalObjectStore | S3ObjectStore:
    """Return the store of the account files for this process.

    Returns:
        The bucket, or the folder of the Mac app, or a folder for the database of a development server.

    Raises:
        RuntimeError: When a deployment has no bucket. Its disk goes away with the container.
    """
    if settings.tree_bucket:
        with _client_lock:
            return _bucket_store(settings.tree_bucket)
    if (local := pack_store()) is not None:
        return local
    if settings.app_environment:
        raise RuntimeError("SKYNET_TREE_BUCKET is not set")
    # Each database gets its own folder, so the sweep of one never deletes the files of another.
    url = make_url(settings.remote_db_url.get_secret_value()) if settings.remote_db_url else None
    place = f"{url.host}:{url.port}/{url.database}" if url is not None else ""
    return LocalObjectStore(DEV_ROOT.expanduser() / hashlib.sha256(place.encode()).hexdigest()[:16])


def new_key(prefix: str) -> str:
    """Name a new object. The name holds the time for the sweep, and nothing about the account.

    Args:
        prefix: :data:`SKILL_PREFIX` or :data:`EXPORT_PREFIX`.

    Returns:
        The key.
    """
    return f"{prefix}{time.time_ns():020d}-{uuid4()}"


def put_skill_archive(archive: bytes) -> str:
    """Store one skill archive under a new key.

    Args:
        archive: The archive.

    Returns:
        The key, for the row of the skill.
    """
    key = new_key(SKILL_PREFIX)
    account_store().put(key, archive)
    return key


def discard(keys: Iterable[str | None]) -> None:
    """Delete objects that no row names any more. The sweep deletes the ones that fail here.

    Args:
        keys: The keys; ``None`` stands for no object.
    """
    for key in keys:
        if key is not None:
            try:
                account_store().delete(key)
            except Exception:
                logger.exception("Could not delete an account file; the sweep tries again")


def read_skill_archive(engine: Any, *where: ColumnElement[bool]) -> tuple[str, bytes] | None:
    """Read the files of one skill, from the row or from the store.

    Args:
        engine: The SQLAlchemy engine.
        *where: The conditions that select one skill.

    Returns:
        The digest and the archive of the same version, or ``None`` without the skill.

    Raises:
        KeyError: When the row names an object that is gone.
    """
    missing = None
    while True:
        with Session(engine) as session:
            row = session.execute(
                select(AccountSkillModel.digest, AccountSkillModel.archive, AccountSkillModel.storage_key).where(*where)
            ).one_or_none()
        if row is None:
            return None
        if row.archive is not None:
            return row.digest, row.archive
        try:
            return row.digest, account_store().get(row.storage_key)
        except KeyError:
            # A new version deletes the old object, so the row then names another one.
            if row.storage_key == missing:
                raise
            missing = row.storage_key


def move_skill_archives(engine: Any) -> int:
    """Move each archive that is still in the database to the store, one at a time.

    The row keeps its archive until the object is written and read back, so a
    stop at any point loses nothing and the next call goes on.

    Args:
        engine: The SQLAlchemy engine.

    Returns:
        The number of moved archives.
    """
    moved = 0
    last = ""
    while True:
        with Session(engine) as session:
            row = session.execute(
                select(
                    AccountSkillModel.id,
                    AccountSkillModel.digest,
                    AccountSkillModel.archive,
                    AccountSkillModel.storage_key,
                )
                .where(AccountSkillModel.archive.is_not(None), AccountSkillModel.id > last)
                .order_by(AccountSkillModel.id)
                .limit(1)
            ).one_or_none()
        if row is None:
            return moved
        last = row.id
        try:
            key = put_skill_archive(row.archive)
            if account_store().get(key) != row.archive:
                raise OSError("The stored archive differs from the row")
            with Session(engine) as session, session.begin():
                done = session.scalar(
                    update(AccountSkillModel)
                    .where(
                        AccountSkillModel.id == row.id,
                        AccountSkillModel.digest == row.digest,
                        AccountSkillModel.archive.is_not(None),
                        AccountSkillModel.storage_key.is_not_distinct_from(row.storage_key),
                    )
                    .values(archive=None, storage_key=key)
                    .returning(AccountSkillModel.id),
                    execution_options={"synchronize_session": False},
                )
        except Exception:
            # The row still has its archive, or the commit went through. The sweep deletes an object without a row.
            logger.exception("Could not move a skill archive; the next sweep tries again")
            continue
        if done is None:
            discard([key])
        else:
            moved += 1
            discard([row.storage_key])


def sweep_orphans(engine: Any) -> int:
    """Delete the old objects that no row names.

    Args:
        engine: The SQLAlchemy engine.

    Returns:
        The number of deleted objects.
    """
    store = account_store()
    limit = time.time_ns() - ORPHAN_SECONDS * 10**9
    deleted = 0
    for prefix, column in (
        (SKILL_PREFIX, AccountSkillModel.storage_key),
        (EXPORT_PREFIX, AccountExportModel.storage_key),
    ):
        if isinstance(store, LocalObjectStore):
            store.delete_partial(prefix, ORPHAN_SECONDS)
        # The list comes before the rows: a row that a write commits in between is then seen.
        old = []
        for key in store.list(prefix):
            try:
                written_ns = int(key.removeprefix(prefix).partition("-")[0])
            except ValueError:
                logger.warning("The sweep skips %s, because its name does not start with a time", key)
                continue
            if written_ns < limit:
                old.append(key)
        if not old:
            continue
        with Session(engine) as session:
            named = set(session.scalars(select(column).where(column.is_not(None))))
        for key in old:
            if key in named:
                continue
            try:
                store.delete(key)
            except Exception:
                logger.warning("Could not delete the orphan %s; the next sweep tries again", key, exc_info=True)
                continue
            deleted += 1
    return deleted
