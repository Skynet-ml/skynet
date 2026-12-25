"""Encrypted secrets a user saves on their account for reuse across runs.

Repository runs read them as environment variables inside the sandbox. Values
are Fernet-encrypted under the shared vault key before they reach the
database; listing returns names and hosts only, and decryption happens solely in the
trusted parent when a run needs the value. Each secret also keeps the hosts
the user approved for it, and a run may send it to those hosts only (SKY-641).

A secret with a header is a network secret (SKY-1408). The network layer of a
chat's sandbox adds it to requests to its hosts, so nothing else gets its value.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast

from cryptography.fernet import InvalidToken
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from ..api.errors import DomainError
from ..models.blackbox import REPO_SECRET_NAME_PATTERN, clean_secret_host
from ..storage.models import UserSecretModel
from .vault import vault_cipher

logger = logging.getLogger(__name__)

MAX_SECRETS_PER_USER = 200
MAX_SECRET_BYTES = 16_384
_NAME = re.compile(REPO_SECRET_NAME_PATTERN)


@dataclass(frozen=True)
class SavedSecretView:
    """Value-free description of one saved secret, safe to return to clients."""

    id: str
    name: str
    allowed_hosts: tuple[str, ...]
    created_at: datetime
    updated_at: datetime
    header: str | None = None


def _view(row: UserSecretModel) -> SavedSecretView:
    """Project a stored row onto its value-free view.

    Args:
        row: The persisted secret.

    Returns:
        The masked view.
    """
    return SavedSecretView(
        id=row.id,
        name=row.name,
        allowed_hosts=tuple(row.allowed_hosts or ()),
        created_at=row.created_at,
        updated_at=row.updated_at,
        header=row.header,
    )


def clean_allowed_hosts(hosts: Sequence[str]) -> list[str]:
    """Normalize the hosts a saved secret may go to, as a run's ``allowed_hosts`` does.

    Args:
        hosts: Exact hosts, ``*.suffix`` patterns or ``re:`` regexes, as given.

    Returns:
        The cleaned entries, in order, without repeats.

    Raises:
        ValueError: When :func:`clean_secret_host` refuses an entry.
    """
    return list(dict.fromkeys(clean_secret_host(host) for host in hosts))


class SavedSecretStore:
    """Owner-scoped CRUD over encrypted saved secrets."""

    def __init__(self, engine: Engine) -> None:
        """Bind the store to the engine holding ``user_secrets``.

        Args:
            engine: SQLAlchemy engine for the application database.
        """
        self._engine = engine

    def list(self, username: str) -> list[SavedSecretView]:
        """Return the user's saved secrets, without values, sorted by name.

        Args:
            username: Owner of the secrets.

        Returns:
            The masked views.
        """
        with Session(self._engine) as session:
            rows = (
                session.query(UserSecretModel)
                .filter(UserSecretModel.username == username)
                .order_by(UserSecretModel.name)
                .all()
            )
            return [_view(row) for row in rows]

    def save(
        self, username: str, name: str, value: str, allowed_hosts: Sequence[str] = (), header: str | None = None
    ) -> SavedSecretView:
        """Create the named secret, or replace its value and hosts when it exists.

        Args:
            username: Owner of the secret.
            name: Environment variable name.
            value: Plaintext value; encrypted before it is stored.
            allowed_hosts: The hosts the user approved for the secret,
                already cleaned by :func:`clean_allowed_hosts`.
            header: The header that carries a network secret, or None for
                a value that a run reads.

        Returns:
            The masked view of the saved secret.

        Raises:
            DomainError: 422 for a bad name, an empty or oversized value, or
                once the per-user cap is reached; 503 without a vault key.
        """
        return cast(SavedSecretView, self._write(username, name, value, allowed_hosts, None, header))

    def save_if_hosts(
        self, username: str, name: str, value: str, allowed_hosts: Sequence[str], current_hosts: Collection[str]
    ) -> SavedSecretView | None:
        """Save the named secret as :meth:`save` does, only while its hosts are still ``current_hosts``.

        The check and the write share one transaction, so a host change
        between the caller's read and this save stops the save.

        Args:
            username: Owner of the secret.
            name: Environment variable name.
            value: Plaintext value; encrypted before it is stored.
            allowed_hosts: The new hosts, already cleaned by :func:`clean_allowed_hosts`.
            current_hosts: The hosts that the caller read; none for a secret that did not exist.

        Returns:
            The masked view, or None when the secret's hosts are no longer ``current_hosts``.

        Raises:
            DomainError: As :meth:`save` does; 409 for a network secret.
        """
        return self._write(username, name, value, allowed_hosts, current_hosts, None)

    def _write(
        self,
        username: str,
        name: str,
        value: str,
        allowed_hosts: Sequence[str],
        current_hosts: Collection[str] | None,
        header: str | None,
    ) -> SavedSecretView | None:
        """Create or replace the named secret, optionally only while its hosts match.

        Args:
            username: Owner of the secret.
            name: Environment variable name.
            value: Plaintext value.
            allowed_hosts: The new hosts.
            current_hosts: The hosts the secret must still have, or ``None`` for no check.
            header: The header of a network secret.

        Returns:
            The masked view, or None when the check failed.

        Raises:
            DomainError: 422 for a bad name, an empty or oversized value, or
                once the per-user cap is reached; 503 without a vault key.
        """
        if not _NAME.match(name):
            raise DomainError("secrets.invalid_name", status=422, name=name)
        if not value or len(value.encode("utf-8")) > MAX_SECRET_BYTES:
            raise DomainError("secrets.invalid_value", status=422, limit=MAX_SECRET_BYTES)
        ciphertext = vault_cipher().encrypt(value.encode("utf-8"))
        now = datetime.now(UTC)
        with Session(self._engine) as session:
            row = (
                session.query(UserSecretModel)
                .filter(UserSecretModel.username == username, UserSecretModel.name == name)
                .with_for_update()
                .first()
            )
            stored = set(row.allowed_hosts or ()) if row is not None else set()
            if current_hosts is not None and stored != set(current_hosts):
                return None
            # An agent asked for this write. It must not turn a network secret into one that commands read.
            if row is not None and row.header and current_hosts is not None:
                raise DomainError("secrets.network_only", status=409)
            if row is None:
                count = session.query(UserSecretModel).filter(UserSecretModel.username == username).count()
                if count >= MAX_SECRETS_PER_USER:
                    raise DomainError("secrets.limit_reached", status=422, limit=MAX_SECRETS_PER_USER)
                row = UserSecretModel(username=username, name=name, secret_ciphertext=ciphertext, created_at=now)
                session.add(row)
            else:
                row.secret_ciphertext = ciphertext
            row.allowed_hosts = list(allowed_hosts)
            row.header = header
            row.updated_at = now
            session.commit()
            session.refresh(row)
            return _view(row)

    def set_allowed_hosts(
        self, username: str, name: str, allowed_hosts: Sequence[str], current_hosts: Collection[str]
    ) -> SavedSecretView | None:
        """Replace the hosts of one saved secret and keep its value, only while its hosts are still ``current_hosts``.

        The check and the write share one transaction, so a host change
        between the caller's read and this write stops the write.

        Args:
            username: Owner of the secret.
            name: Environment variable name of the secret.
            allowed_hosts: The new hosts, already cleaned by
                :func:`clean_allowed_hosts`.
            current_hosts: The hosts that the caller read.

        Returns:
            The masked view, or None when the secret's hosts are no longer ``current_hosts``.

        Raises:
            DomainError: 404 when the user has no secret of that name; 409 for a network secret.
        """
        with Session(self._engine) as session:
            row = (
                session.query(UserSecretModel)
                .filter(UserSecretModel.username == username, UserSecretModel.name == name)
                .with_for_update()
                .first()
            )
            if row is None:
                raise DomainError("secrets.not_found", status=404)
            if row.header:
                raise DomainError("secrets.network_only", status=409)
            if set(row.allowed_hosts or ()) != set(current_hosts):
                return None
            row.allowed_hosts = list(allowed_hosts)
            row.updated_at = datetime.now(UTC)
            session.commit()
            session.refresh(row)
            return _view(row)

    def remove(self, username: str, secret_id: str) -> bool:
        """Delete one of the user's saved secrets.

        Args:
            username: Owner of the secret.
            secret_id: Identifier of the secret.

        Returns:
            True when a row was deleted.
        """
        with Session(self._engine) as session:
            deleted = (
                session.query(UserSecretModel)
                .filter(UserSecretModel.username == username, UserSecretModel.id == secret_id)
                .delete()
            )
            session.commit()
            return bool(deleted)

    def resolve(self, username: str, secret_id: str, hosts: Collection[str] = ()) -> str:
        """Decrypt one saved secret for use inside a run.

        Args:
            username: Owner the secret must belong to.
            secret_id: Identifier of the secret.
            hosts: The hosts the run asks to send the secret to.

        Returns:
            The plaintext value.

        Raises:
            DomainError: 404 when the user has no such secret; 409 when the
                stored value no longer decrypts under the current vault key,
                and for a network secret.
            ValueError: When the run asks for a host the user did not approve
                for the secret.
        """
        with Session(self._engine) as session:
            row = (
                session.query(UserSecretModel)
                .filter(UserSecretModel.username == username, UserSecretModel.id == secret_id)
                .first()
            )
            if row is None:
                raise DomainError("secrets.not_found", status=404)
            if row.header:
                raise DomainError("secrets.network_only", status=409)
            # The run payload names these hosts, and an agent can write the
            # ascent.toml they came from; only the user's stored list counts.
            refused = sorted(set(hosts) - set(row.allowed_hosts or ()))
            if refused:
                raise ValueError(
                    f"The saved secret '{row.name}' may not go to {', '.join(refused)}. "
                    "Save it again in Settings with that host."
                )
            ciphertext = row.secret_ciphertext
        try:
            return vault_cipher().decrypt(ciphertext).decode("utf-8")
        except InvalidToken as exc:
            raise DomainError("secrets.undecryptable", status=409) from exc

    def network_values(self, username: str) -> Sequence[tuple[SavedSecretView, str]]:
        """Decrypt the user's network secrets for the network layer of a chat's sandbox.

        Args:
            username: Owner of the secrets.

        Returns:
            Each secret with its value, sorted by name. One that no longer decrypts is left out.
        """
        with Session(self._engine) as session:
            rows = (
                session.query(UserSecretModel)
                .filter(UserSecretModel.username == username, UserSecretModel.header.is_not(None))
                .order_by(UserSecretModel.name)
                .all()
            )
            stored = [(_view(row), row.secret_ciphertext) for row in rows]
        found: list[tuple[SavedSecretView, str]] = []
        for view, ciphertext in stored:
            try:
                found.append((view, vault_cipher().decrypt(ciphertext).decode("utf-8")))
            except InvalidToken:
                # One bad secret must not take the network from the chat.
                logger.warning("The network secret %s cannot be read.", view.id)
        return found
