"""Sync the Mac app's provider keys with the linked hosted account (SKY-1363).

The Mac app and its linked account share one provider key store. A key that
the user adds, changes or deletes on one side reaches the other side. The
local backend drives the sync, and only while the Mac is linked:

- It reads the account's keys, with their secrets, from hosted
  ``/desktop/v1/byok-keys``, and writes through the normal hosted key routes.
- Each local key records the hosted key it mirrors (``hosted_key_id``) and a
  digest of the synced fields at the last sync (``hosted_sync_digest``). The
  side whose digest moved since then changed. When both changed, the Mac wins.
- A local delete keeps its row (a tombstone) with ``hosted_key_id`` until
  hosted deleted the key too. A paired key that is gone on hosted is deleted
  here. So a delete never comes back from the other side.
- A local key with no pair matches a hosted key with the same provider,
  endpoint and secret before the sync adds a copy, so a first link makes no
  duplicates.
- A key that comes from hosted keeps hosted's status; the Mac makes no
  provider call for it.

The synced fields are the secret, the endpoint, the label and the on or off
state. The key order and the routing mode stay on each side. Nothing here
logs a secret: errors log only a code or a type name.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
import time
from typing import Any

from sqlalchemy import Engine

from ..api.errors import DomainError
from ..billing.byok_vault import ProviderKeyVault, SyncedKey
from ..config import settings
from . import hosted_link

logger = logging.getLogger(__name__)

EXPORT_PATH = "/desktop/v1/byok-keys"
KEYS_PATH = "/billing/byok/keys"
# A stored digest with this mark means hosted refused this local version of
# the key. The sync does not send it again until the key changes here.
_REFUSED = "!"

_state_lock = threading.Lock()
_running = False
_again = False
_last_run = 0.0


def _hmac_key() -> bytes:
    """Return the key for the sync digests: the local vault key.

    A keyed digest stops a copy of the database from testing guesses against
    a stored digest.

    Returns:
        The key bytes.

    Raises:
        DomainError: 503 when no vault key is configured.
    """
    if settings.byok_vault_key is None:
        raise DomainError("billing.byok_not_configured", status=503)
    return settings.byok_vault_key.get_secret_value().encode("utf-8")


def _digest(key: SyncedKey) -> str:
    """Return the digest of a key's synced fields.

    Args:
        key: A key with its secret.

    Returns:
        The hex HMAC-SHA256 of the secret, endpoint, label and on or off state.
    """
    fields = [key.secret or "", key.api_base or None, key.label or None, bool(key.disabled)]
    return hmac.new(_hmac_key(), json.dumps(fields).encode("utf-8"), hashlib.sha256).hexdigest()


def _identity(key: SyncedKey) -> str:
    """Return the digest that names one key on both sides.

    Args:
        key: A key with its secret.

    Returns:
        The hex HMAC-SHA256 of the provider, endpoint and secret.
    """
    fields = [key.provider, key.api_base or None, key.secret or ""]
    return hmac.new(_hmac_key(), json.dumps(fields).encode("utf-8"), hashlib.sha256).hexdigest()


def _refused(digest: str) -> str:
    """Return the stored mark for a key version that hosted refused.

    Args:
        digest: The key's digest.

    Returns:
        The digest with its first character replaced by the refusal mark, so
        it keeps the column's width.
    """
    return _REFUSED + digest[1:]


def _hosted_keys(engine: Engine, username: str) -> list[SyncedKey]:
    """Read the linked account's keys, with their secrets.

    Args:
        engine: Local database that holds the link.
        username: The local user.

    Returns:
        The hosted keys. A row with a bad shape is skipped.

    Raises:
        DomainError: The errors of :func:`hosted_link.hosted_request`.
    """
    body = hosted_link.hosted_request(engine, username, "GET", EXPORT_PATH)
    rows = body.get("keys") if isinstance(body, dict) else None
    keys: list[SyncedKey] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not isinstance(row.get("provider"), str):
            continue
        secret = row.get("secret")
        params = row.get("params")
        keys.append(
            SyncedKey(
                id=row["id"],
                provider=row["provider"],
                label=row.get("label") if isinstance(row.get("label"), str) else None,
                api_base=row.get("api_base") if isinstance(row.get("api_base"), str) else None,
                params=params if isinstance(params, dict) else {},
                secret=secret if isinstance(secret, str) and secret else None,
                status=str(row.get("status") or ""),
                disabled=bool(row.get("disabled")),
            )
        )
    return keys


def _write(engine: Engine, username: str, method: str, path: str, body: Any = None) -> Any:
    """Send one key write to hosted.

    Args:
        engine: Local database that holds the link.
        username: The local user.
        method: The HTTP verb.
        path: The hosted key route.
        body: The JSON body, or ``None``.

    Returns:
        The hosted JSON answer, or ``None`` for an empty one.

    Raises:
        DomainError: With hosted's own 4xx status when hosted refuses the
            write; the other errors of :func:`hosted_link.hosted_request`.
    """
    return hosted_link.hosted_request(engine, username, method, path, body, keep_client_status=True)


def _refusal(exc: DomainError) -> bool:
    """Return whether hosted refused a write for good, not for an outage.

    Args:
        exc: The error of a hosted write.

    Returns:
        True for hosted's own 4xx answer. The link errors (401 revoked, 409
        not linked) have other codes, so they stop the sync instead.
    """
    return exc.code == "hosted_link.failed" and 400 <= exc.status_code < 500


def _push_change(engine: Engine, username: str, vault: ProviderKeyVault, mine: SyncedKey, theirs: SyncedKey) -> None:
    """Send a local change of a paired key to hosted.

    Args:
        engine: Local database that holds the link.
        username: The local user.
        vault: The local key vault.
        mine: The local key.
        theirs: The hosted key it mirrors.
    """
    body: dict[str, Any] = {}
    if (mine.label or None) != (theirs.label or None):
        body["label"] = mine.label or ""
    if mine.disabled != theirs.disabled:
        body["disabled"] = mine.disabled
    if mine.secret != theirs.secret or (mine.api_base or None) != (theirs.api_base or None):
        body["secret"] = mine.secret
        body["api_base"] = mine.api_base
    digest = _digest(mine)
    try:
        _write(engine, username, "PATCH", f"{KEYS_PATH}/{theirs.id}", body)
    except DomainError as exc:
        if not _refusal(exc):
            raise
        logger.info("Hosted refused a provider key change (status %s)", exc.status_code)
        digest = _refused(digest)
    vault.mark_synced(username, mine.id, hosted_key_id=theirs.id, digest=digest)


def _sync_pair(
    engine: Engine, username: str, vault: ProviderKeyVault, mine: SyncedKey, theirs: SyncedKey, stored: str | None
) -> bool:
    """Bring one paired key to the same state on both sides.

    Args:
        engine: Local database that holds the link.
        username: The local user.
        vault: The local key vault.
        mine: The local key.
        theirs: The hosted key it mirrors.
        stored: The digest at the last sync, or ``None`` for a new pair.

    Returns:
        Whether the local key changed.
    """
    if mine.secret is None or theirs.secret is None:
        # A key that one side cannot decrypt has nothing to compare.
        return False
    local, remote = _digest(mine), _digest(theirs)
    if local == remote:
        if stored != local:
            vault.mark_synced(username, mine.id, hosted_key_id=theirs.id, digest=local)
        return False
    if stored == _refused(local):
        return False
    if stored == local:
        vault.store_synced_key(username, theirs, key_id=mine.id, hosted_key_id=theirs.id, digest=remote)
        return True
    _push_change(engine, username, vault, mine, theirs)
    return False


def _guarded_pair(
    engine: Engine, username: str, vault: ProviderKeyVault, mine: SyncedKey, theirs: SyncedKey, stored: str | None
) -> bool:
    """Run :func:`_sync_pair` and skip a key the Mac cannot store.

    A 404 means the user deleted the local key during the sync; the next sync
    deletes it on hosted. Another 4xx means the local vault refused the hosted
    version, for example an endpoint the Mac does not allow.

    Args:
        engine: Local database that holds the link.
        username: The local user.
        vault: The local key vault.
        mine: The local key.
        theirs: The hosted key it mirrors.
        stored: The digest at the last sync, or ``None`` for a new pair.

    Returns:
        Whether the local key changed.

    Raises:
        DomainError: Link and 5xx errors, which stop the sync.
    """
    try:
        return _sync_pair(engine, username, vault, mine, theirs, stored)
    except DomainError as exc:
        if exc.status_code >= 500 or exc.code.startswith("hosted_link."):
            raise
        logger.info("Skipped a provider key in the sync (%s, status %s)", exc.code, exc.status_code)
        return False


def _add_to_hosted(engine: Engine, username: str, vault: ProviderKeyVault, mine: SyncedKey) -> None:
    """Add a local key to hosted and pair the two.

    Args:
        engine: Local database that holds the link.
        username: The local user.
        vault: The local key vault.
        mine: The local key with no pair.
    """
    digest = _digest(mine)
    body = {
        "provider": mine.provider,
        "secret": mine.secret,
        "label": mine.label,
        "api_base": mine.api_base,
        "params": mine.params,
        "disabled": mine.disabled,
    }
    try:
        answer = _write(engine, username, "POST", KEYS_PATH, body)
    except DomainError as exc:
        if not _refusal(exc):
            raise
        logger.info("Hosted refused a provider key (status %s)", exc.status_code)
        vault.mark_synced(username, mine.id, hosted_key_id=None, digest=_refused(digest))
        return
    hosted_id = answer.get("id") if isinstance(answer, dict) else None
    if isinstance(hosted_id, str) and hosted_id:
        vault.mark_synced(username, mine.id, hosted_key_id=hosted_id, digest=digest)


def _sync_once(engine: Engine, username: str) -> bool:
    """Run one full key sync.

    Args:
        engine: Local database that holds the link and the keys.
        username: The local user.

    Returns:
        Whether a local key changed.

    Raises:
        DomainError: When hosted cannot be read or a write hits an outage;
            the next sync runs the rest.
    """
    vault = ProviderKeyVault(engine=engine)
    hosted = _hosted_keys(engine, username)
    by_id = {key.id: key for key in hosted}
    local = vault.export_keys(username, include_deleted=True)
    claimed: set[str] = set()
    changed = False

    for mine in local:
        if mine.hosted_key_id is None:
            continue
        theirs = by_id.get(mine.hosted_key_id)
        claimed.add(mine.hosted_key_id)
        if mine.deleted:
            if theirs is not None:
                try:
                    _write(engine, username, "DELETE", f"{KEYS_PATH}/{theirs.id}")
                except DomainError as exc:
                    if not _refusal(exc):
                        raise
                    # Keep the tombstone paired, so the hosted key is not imported back.
                    logger.info("Hosted refused a provider key delete (status %s)", exc.status_code)
                    continue
            vault.mark_synced(username, mine.id, hosted_key_id=None, digest=None)
        elif theirs is None:
            vault.remove_key(username, mine.id)
            vault.mark_synced(username, mine.id, hosted_key_id=None, digest=None)
            changed = True
        else:
            changed |= _guarded_pair(engine, username, vault, mine, theirs, mine.hosted_sync_digest)

    free = {key.id: key for key in hosted if key.id not in claimed and key.secret is not None}
    by_identity = {_identity(key): key for key in free.values()}
    for mine in local:
        if mine.hosted_key_id is not None or mine.deleted or mine.secret is None:
            continue
        match = by_identity.pop(_identity(mine), None)
        if match is not None:
            free.pop(match.id, None)
            changed |= _guarded_pair(engine, username, vault, mine, match, None)
            continue
        if mine.hosted_sync_digest == _refused(_digest(mine)):
            continue
        _add_to_hosted(engine, username, vault, mine)

    for theirs in free.values():
        try:
            vault.store_synced_key(username, theirs, key_id=None, hosted_key_id=theirs.id, digest=_digest(theirs))
        except DomainError as exc:
            if exc.status_code >= 500 or exc.code.startswith("hosted_link."):
                raise
            logger.info("Skipped a hosted provider key the Mac cannot store (%s)", exc.code)
            continue
        changed = True
    return changed


def sync_keys(engine: Engine, username: str, *, min_interval: float = 0.0) -> bool:
    """Sync the provider keys with the linked account; a no-op when not linked.

    One sync runs at a time. A call during a sync asks the running sync to
    run once more, so a change made during it still reaches the other side.
    Errors never reach the caller; they are logged without secrets.

    Args:
        engine: Local database that holds the link and the keys.
        username: The local user.
        min_interval: Skip the sync when the last one ended less than this
            many seconds ago. Reads use it, so a page load does not call
            hosted each time.

    Returns:
        Whether a local key changed.
    """
    global _running, _again, _last_run
    if not settings.local_mode or hosted_link.link_status(engine, username) is None:
        return False
    with _state_lock:
        if _running:
            _again = True
            return False
        if min_interval and time.monotonic() - _last_run < min_interval:
            return False
        _running = True
    changed = False
    try:
        while True:
            with _state_lock:
                _again = False
            try:
                changed |= _sync_once(engine, username)
            except DomainError as exc:
                logger.info("Provider key sync stopped (%s, status %s)", exc.code, exc.status_code)
            except Exception as exc:
                logger.warning("Provider key sync failed (%s)", type(exc).__name__)
            with _state_lock:
                if not _again:
                    break
    finally:
        with _state_lock:
            _running = False
            _last_run = time.monotonic()
    return changed
