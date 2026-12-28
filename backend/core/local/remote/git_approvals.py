"""Keep which Git hooks and programs the person approved for phones (SKY-1715).

The yes to the Git switch covers the repositories of the approved folders at that moment. The yes to a folder while Git
is on covers the repositories in it. Only the digest is here, and only code that follows a yes at this computer may
call :func:`approve`.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from ...storage.models import RemoteControlGitProgramsModel
from ..git_programs import Approved


def approve(engine: Engine, username: str, path: str, digest: str) -> None:
    """Keep the digest of the programs that the person allows.

    Args:
        engine: The local database.
        username: The local user.
        path: The real path of the top folder of the repository, or an empty text for the settings of the user.
        digest: The digest.
    """
    with Session(engine) as session, session.begin():
        session.merge(
            RemoteControlGitProgramsModel(
                username=username,
                place=hashlib.sha256(path.encode("utf-8", "surrogatepass")).hexdigest() if path else digest,
                path=path.encode("utf-8", "replace").decode(),
                digest=digest,
                approved_at=datetime.now(UTC),
            )
        )


def forget(engine: Engine, username: str) -> None:
    """Take back each yes.

    Args:
        engine: The local database.
        username: The local user.
    """
    with Session(engine) as session, session.begin():
        session.execute(delete(RemoteControlGitProgramsModel).where(RemoteControlGitProgramsModel.username == username))


def read(engine: Engine, username: str, path: str) -> Approved:
    """Read what the person approved for a repository.

    Args:
        engine: The local database.
        username: The local user.
        path: The real path of the top folder of the repository.

    Returns:
        The digests. Without a yes, they allow only a repository with no program.
    """
    query = select(RemoteControlGitProgramsModel).where(RemoteControlGitProgramsModel.username == username)
    with Session(engine) as session:
        rows = session.scalars(query).all()
    users = frozenset(row.digest for row in rows if not row.path)
    place = hashlib.sha256(path.encode("utf-8", "surrogatepass")).hexdigest()
    own = next((row.digest for row in rows if row.path and row.place == place), None)
    if own is None:
        own = next((row.digest for row in rows if row.path and _is_same(row.path, path)), None)
    return Approved(users, own)


def _is_same(first: str, second: str) -> bool:
    """Tell whether two paths are one folder. On a Mac, they can differ in letter case.

    Args:
        first: A path.
        second: The other path.

    Returns:
        False also when a folder is gone.
    """
    try:
        return Path(first).samefile(second)
    except (OSError, ValueError):
        return False
