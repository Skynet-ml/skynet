"""Build the data export of an account in the background, and give its owner a download link (SKY-1756).

An account has one row in ``account_exports``. A start turns it into a new
attempt, and a thread of this server writes the file to the object store. The
thread renews a beat, so a build whose server stopped shows as failed and can
start again. Every write names the attempt, so a late thread changes nothing.

A bucket signs its own links. The Mac app and a development server send the
file themselves, for a random token in the link. Both continue a download from
a given byte.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import settings
from ..storage.account_files import EXPORT_PREFIX, account_store, discard, new_key
from ..storage.models import AccountExportModel, UserModel
from ..storage.object_store import LocalObjectStore
from .account_data_service import export_account
from .account_export_formats import ExportFormat, render_export
from .desktop_auth import as_utc
from .errors import DomainError

logger = logging.getLogger(__name__)

EXPORT_KEPT = timedelta(hours=24)
LINK_KEPT = timedelta(hours=1)
BEAT_SECONDS = 15.0
# A build without a beat for this long is lost, because its server stopped.
BEAT_LOST = timedelta(seconds=90)
# Each build holds a skill and some parts of the upload in memory. The other builds wait.
BUILDS_AT_ONCE = 2

ExportState = Literal["none", "building", "ready", "failed"]

_slots = threading.Semaphore(BUILDS_AT_ONCE)
_running: dict[str, _Build] = {}
_running_lock = threading.Lock()


class _BuildStoppedError(Exception):
    """The server stops, or the row names another attempt."""


@dataclass(frozen=True)
class ExportStatus:
    """What the owner sees of the export.

    Attributes:
        state: The state now.
        format: The format, unless the state is ``none``.
        expires_at: The time at which a ready file is deleted.
    """

    state: ExportState
    format: str | None = None
    expires_at: datetime | None = None


@dataclass(frozen=True)
class ExportFile:
    """A saved export that this server sends itself.

    Attributes:
        path: The file.
        filename: The name for the browser.
        media_type: The type of the file.
    """

    path: Path
    filename: str
    media_type: str


class _Build:
    """One attempt to build an export."""

    def __init__(self, engine: Any, username: str, export_format: ExportFormat) -> None:
        """Name the attempt and its object.

        Args:
            engine: The SQLAlchemy engine.
            username: The account.
            export_format: The format of the file.
        """
        self.id = str(uuid4())
        self.key = new_key(EXPORT_PREFIX)
        self.format = export_format
        self._engine = engine
        self._username = username
        self._stop = threading.Event()
        self._done = threading.Event()

    def start(self) -> None:
        """Build in the background.

        Raises:
            RuntimeError: When the server cannot start a thread. The attempt then has no beat, so it becomes lost.
        """
        with _running_lock:
            _running[self.id] = self
        try:
            threading.Thread(target=self._beat, name="account-export-beat", daemon=True).start()
            threading.Thread(target=self._run, name="account-export", daemon=True).start()
        except RuntimeError:
            self._end()
            raise

    def _end(self) -> None:
        """Stop the beat, and forget the attempt."""
        self._done.set()
        with _running_lock:
            _running.pop(self.id, None)

    def stop(self) -> None:
        """Mark the attempt as failed, so its owner can start again at once, and end its thread."""
        self._stop.set()
        self._fail()

    def _change(self, **values: Any) -> bool:
        """Change the row, only while it is this attempt and still builds.

        Args:
            **values: The new values.

        Returns:
            Whether the row changed.
        """
        return _change_building(self._engine, self._username, self.id, **values)

    def _fail(self) -> None:
        """Mark the attempt as failed, and delete its object."""
        _fail_building(self._engine, self._username, self.id, self.key)

    def _beat(self) -> None:
        """Renew the beat until the attempt ends, also while it waits for its turn."""
        while not self._done.wait(BEAT_SECONDS):
            try:
                if not self._change(beat_at=datetime.now(UTC)):
                    self._stop.set()
                    return
            except Exception:
                logger.warning("Could not renew the beat of an account export", exc_info=True)

    def _parts(self, content: Iterator[bytes]) -> Iterator[bytes]:
        """Pass the file on until the attempt must stop.

        Args:
            content: The parts of the file.

        Yields:
            The same parts.

        Raises:
            _BuildStoppedError: When the attempt must stop.
        """
        for part in content:
            if self._stop.is_set():
                raise _BuildStoppedError
            yield part

    def _write(self) -> None:
        """Write the file to the store, then mark the row as ready.

        Raises:
            _BuildStoppedError: When the attempt must stop.
        """
        with Session(self._engine) as session:
            bundle = export_account(session, self._username)
        rendered = render_export(bundle, self.format, datetime.now(UTC).date().isoformat())
        byte_size = account_store().put_stream(self.key, self._parts(rendered.content))
        if not self._change(
            state="ready",
            filename=rendered.filename,
            media_type=rendered.media_type,
            byte_size=byte_size,
            expires_at=datetime.now(UTC) + EXPORT_KEPT,
        ):
            raise _BuildStoppedError

    def _run(self) -> None:
        """Wait for a turn, build, and record a failure."""
        try:
            while not _slots.acquire(timeout=0.5):
                if self._stop.is_set():
                    return
            try:
                self._write()
            finally:
                _slots.release()
        except _BuildStoppedError:
            # The row names another attempt or no object, so nothing needs this one.
            discard([self.key])
        except Exception:
            logger.exception("The build of an account export failed")
            try:
                self._fail()
            except Exception:
                logger.exception("Could not record a failed account export; it shows as failed when its beat is old")
        finally:
            self._end()


def _change_building(engine: Any, username: str, export_id: str, **values: Any) -> bool:
    """Change the row of one attempt, only while it still builds.

    Args:
        engine: The SQLAlchemy engine.
        username: The account.
        export_id: The attempt.
        **values: The new values.

    Returns:
        Whether the row changed.
    """
    with Session(engine) as session, session.begin():
        changed = session.scalar(
            update(AccountExportModel)
            .where(
                AccountExportModel.username == username,
                AccountExportModel.id == export_id,
                AccountExportModel.state == "building",
            )
            .values(**values)
            .returning(AccountExportModel.id),
            execution_options={"synchronize_session": False},
        )
    return changed is not None


def _lost(row: AccountExportModel) -> bool:
    """Tell whether the server of a build stopped.

    Args:
        row: The export.

    Returns:
        Whether the row still builds and its beat is too old. A build of this process is never lost: its beat is also
        old after a sleep of the Mac, or after the database did not answer for a time.
    """
    if row.state != "building" or as_utc(row.beat_at) >= datetime.now(UTC) - BEAT_LOST:
        return False
    with _running_lock:
        return row.id not in _running


def _fail_building(engine: Any, username: str, export_id: str, key: str | None) -> None:
    """Mark an attempt as failed, and delete its object.

    Args:
        engine: The SQLAlchemy engine.
        username: The account.
        export_id: The attempt.
        key: The object of the attempt.
    """
    # A finish whose answer was lost can be stored. The row is then ready, and its object must stay.
    if _change_building(
        engine, username, export_id, state="failed", storage_key=None, expires_at=datetime.now(UTC) + EXPORT_KEPT
    ):
        discard([key])


def export_status(engine: Any, username: str) -> ExportStatus:
    """Read the state of an account's export.

    Args:
        engine: The SQLAlchemy engine.
        username: The account.

    Returns:
        The state. A build whose server stopped is ``failed``, and a file past its time is ``none``.
    """
    with Session(engine) as session:
        row = session.get(AccountExportModel, username)
    if row is not None and _lost(row):
        _fail_building(engine, row.username, row.id, row.storage_key)
        # The build can end between the read and the change, and its file is then ready.
        with Session(engine) as session:
            row = session.get(AccountExportModel, username)
    if row is None:
        return ExportStatus("none")
    if row.state == "building":
        return ExportStatus("building", row.format)
    if row.state == "ready" and row.expires_at is not None:
        expires_at = as_utc(row.expires_at)
        return ExportStatus("ready", row.format, expires_at) if expires_at > datetime.now(UTC) else ExportStatus("none")
    return ExportStatus("failed", row.format)


def start_export(engine: Any, username: str, export_format: ExportFormat) -> ExportStatus:
    """Start a build, unless one runs already.

    Args:
        engine: The SQLAlchemy engine.
        username: The account.
        export_format: The format of the file.

    Returns:
        The state of the build that runs now. It can be an earlier one with another format.

    Raises:
        DomainError: When the account was deleted after the caller signed in.
    """
    build = _Build(engine, username, export_format)
    now = datetime.now(UTC)
    values = {
        "id": build.id,
        "format": export_format,
        "state": "building",
        "storage_key": build.key,
        "filename": None,
        "media_type": None,
        "byte_size": None,
        "beat_at": now,
        "created_at": now,
        "expires_at": None,
        "link_hash": None,
        "link_expires_at": None,
    }
    old_key = None
    try:
        with Session(engine) as session, session.begin():
            # Account deletion locks this row, so no export starts after the deletion read them. The Mac app can
            # have no row for its user.
            account = session.get(UserModel, username, with_for_update={"read": True})
            if account is None and not settings.local_mode:
                raise DomainError("auth.account_not_found", status=401)
            old = session.get(AccountExportModel, username)
            if old is None:
                session.execute(insert(AccountExportModel).values(username=username, **values))
                started = True
            elif old.state == "building" and not _lost(old):
                started = False
            else:
                old_key = old.storage_key
                started = (
                    session.scalar(
                        update(AccountExportModel)
                        .where(
                            AccountExportModel.username == username,
                            AccountExportModel.id == old.id,
                            AccountExportModel.state == old.state,
                        )
                        .values(**values)
                        .returning(AccountExportModel.id),
                        execution_options={"synchronize_session": False},
                    )
                    is not None
                )
    except IntegrityError:
        # Another request added the first row at the same time.
        started = False
    if not started:
        return export_status(engine, username)
    build.start()
    discard([old_key])
    return ExportStatus("building", export_format)


def export_link(engine: Any, username: str) -> str:
    """Make a new download link for the owner of a ready export.

    Args:
        engine: The SQLAlchemy engine.
        username: The account.

    Returns:
        A signed link of the bucket, or a path on this server.

    Raises:
        DomainError: When the account has no ready export.
    """
    now = datetime.now(UTC)
    store = account_store()
    with Session(engine) as session, session.begin():
        row = session.get(AccountExportModel, username)
        if (
            row is None
            or row.state != "ready"
            or row.storage_key is None
            or row.filename is None
            or row.media_type is None
            or row.expires_at is None
            or as_utc(row.expires_at) <= now
        ):
            raise DomainError("accounts.export_not_ready", status=409)
        link_end = min(now + LINK_KEPT, as_utc(row.expires_at))
        if not isinstance(store, LocalObjectStore):
            seconds = max(1, int((link_end - now).total_seconds()))
            return store.link(row.storage_key, seconds, filename=row.filename, media_type=row.media_type)
        token = secrets.token_urlsafe(32)
        row.link_hash = hashlib.sha256(token.encode()).hexdigest()
        row.link_expires_at = link_end
    return f"/account/export/file?token={token}"


def linked_file(engine: Any, token: str) -> ExportFile:
    """Find the file of a link that this server made.

    Args:
        engine: The SQLAlchemy engine.
        token: The token of the link.

    Returns:
        The file.

    Raises:
        DomainError: When the link is wrong or too old, or its file is gone.
    """
    store = account_store()
    with Session(engine) as session:
        row = session.scalar(
            select(AccountExportModel).where(
                AccountExportModel.link_hash == hashlib.sha256(token.encode()).hexdigest(),
                AccountExportModel.state == "ready",
                AccountExportModel.link_expires_at > datetime.now(UTC),
            )
        )
    if row is not None and row.storage_key and row.filename and row.media_type and isinstance(store, LocalObjectStore):
        path = store.path(row.storage_key)
        if path.is_file():
            return ExportFile(path, row.filename, row.media_type)
    raise DomainError("accounts.export_not_ready", status=404)


def sweep_exports(engine: Any) -> None:
    """Delete the exports past their time, and fail the builds whose server stopped.

    Args:
        engine: The SQLAlchemy engine.
    """
    with Session(engine) as session:
        rows = session.scalars(select(AccountExportModel)).all()
    for row in rows:
        if _lost(row):
            _fail_building(engine, row.username, row.id, row.storage_key)
        elif row.expires_at is not None and as_utc(row.expires_at) <= datetime.now(UTC):
            with Session(engine) as session, session.begin():
                gone = session.scalar(
                    delete(AccountExportModel)
                    .where(AccountExportModel.username == row.username, AccountExportModel.id == row.id)
                    .returning(AccountExportModel.id),
                    execution_options={"synchronize_session": False},
                )
            if gone is not None:
                discard([row.storage_key])


def stop_exports() -> None:
    """Stop the builds of this server, so a deploy shows them as failed at once."""
    with _running_lock:
        builds = list(_running.values())
    for build in builds:
        try:
            build.stop()
        except Exception:
            logger.exception("Could not stop an account export; it shows as failed when its beat is old")
