"""Sync the Mac app's provider keys with the linked hosted account (SKY-1363).

The Mac app and its linked account share one provider key store. A key that
the user adds, changes or deletes on one side reaches the other side. The
local backend drives the sync, and only while the Mac is linked:

- It reads the account's keys, with their secrets, from hosted
  ``/desktop/v1/byok-keys``, and writes through the normal hosted key routes.
- Each local key records the hosted key it mirrors (``hosted_key_id``) and a
  digest of the synced fields at the last sync (``hosted_sync_digest``). The
  side whose digest moved since then changed. When both changed, the Mac wins.
- Each pair also records a tag of the hosted account (``hosted_account``). A
  pair counts only while the Mac is linked to that account, so an unlink, a
  relink or a link to another account never reads a missing pair as a delete.
- A local delete keeps its row (a tombstone) with ``hosted_key_id`` until
  hosted deleted the key too. A paired key that is gone on hosted is deleted
  here. So a delete never comes back from the other side.
- A local key with no pair matches a hosted key with the same provider,
  endpoint and secret before the sync adds a copy, so a first link makes no
  duplicates.
- A key that comes from hosted keeps hosted's status; the Mac makes no
  provider call for it.
- A custom key that only the Mac can use (see :func:`_local_only`) never
  leaves the Mac, and hosted never overwrites or deletes it. A hosted copy
  from before stays paired but gets no change, so a delete on the Mac also
  removes the copy, and the copy never comes back. When the secret or endpoint
  of the two differs, the pair ends. The sync then deletes the hosted copy
  only if it did not change on hosted since the last sync. A changed copy
  stays and comes to the Mac as a key of its own.
- When hosted refuses a local version, the sync does not send it again. A
  later hosted change then wins.

The synced fields are the secret, the endpoint, the label and the on or off
state. The key order and the routing mode stay on each side. Nothing here
logs a secret: errors log only a code or a type name.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import socket
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import Engine

from ..api.errors import DomainError
from ..billing.byok_upstreams import NO_KEY
from ..billing.byok_vault import ProviderKeyVault, SyncedKey
from ..billing.mcp_broker import EndpointResolutionError, _pinned_address, is_public_address
from ..config import settings
from . import hosted_link

logger = logging.getLogger(__name__)

EXPORT_PATH = "/desktop/v1/byok-keys"
KEYS_PATH = "/billing/byok/keys"
# A stored digest with this mark means hosted refused this local version of
# the key. The sync does not send it again until the key changes on a side.
_REFUSED = "!"
# Names that only a private network or the machine itself answers.
_LOCAL_NAMES = (".localhost", ".local", ".localdomain", ".internal", ".lan", ".home", ".home.arpa")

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


def _saved_as_local(key: SyncedKey) -> bool:
    """Return whether the saved data alone shows that only the Mac can use a key.

    Args:
        key: A key with its secret.

    Returns:
        True for a key with no real secret, and for an endpoint with plain
        HTTP, a private address, a local host name or a bad URL.
    """
    if key.secret == NO_KEY:
        return True
    if not key.api_base:
        return False
    try:
        parsed = urlsplit(key.api_base)
        host = (parsed.hostname or "").rstrip(".")
    except ValueError:
        return True
    if parsed.scheme != "https":
        return True
    try:
        return not is_public_address(ipaddress.ip_address(host))
    except ValueError:
        pass
    try:
        # The resolver also accepts short and numeric forms, such as 127.1.
        return not is_public_address(ipaddress.ip_address(socket.inet_aton(host)))
    except (OSError, ValueError):
        return "." not in host or host.endswith(_LOCAL_NAMES)


def _local_only(key: SyncedKey) -> bool:
    """Return whether only the Mac can use a key, so it must not leave the Mac.

    A public-looking host name can still resolve to a private address, so the
    name is looked up when the saved data does not decide.

    Args:
        key: A key with its secret.

    Returns:
        True for a key that must stay on the Mac.

    Raises:
        DomainError: 400 when the host name does not resolve now. The sync
            then skips the key, because the name can be a private one.
    """
    if _saved_as_local(key):
        return True
    if not key.api_base:
        return False
    try:
        _pinned_address(key.api_base, False, label="custom provider endpoint")
    except EndpointResolutionError as error:
        raise DomainError("billing.byok_invalid_endpoint", status=400) from error
    except ValueError:
        return True
    return False


def _account_tag(account: str) -> str:
    """Return the tag that names one hosted account in the local pairs.

    Args:
        account: The hosted account id from the key export.

    Returns:
        The hex HMAC-SHA256 of the account id.
    """
    return hmac.new(_hmac_key(), json.dumps(["account", account]).encode("utf-8"), hashlib.sha256).hexdigest()


def _refused(local: str, remote: str | None) -> str:
    """Return the stored mark for a local key version that hosted refused.

    The mark keeps a part of both digests, so the sync can tell a later local
    change from a later hosted change.

    Args:
        local: The local key's digest.
        remote: The hosted key's digest, or ``None`` when hosted has no copy.

    Returns:
        A 64-character mark: the refusal sign, 31 characters of the local
        digest and 32 of the hosted digest.
    """
    return _REFUSED + local[:31] + (remote or "")[:32].ljust(32, "-")


def _refused_local(stored: str | None, local: str) -> bool:
    """Return whether a stored mark says hosted refused this local version.

    Args:
        stored: The stored digest or mark.
        local: The local key's digest now.

    Returns:
        True when the mark names this local version.
    """
    return stored is not None and stored.startswith(_REFUSED) and stored[1:32] == local[:31]


def _hosted_unchanged(stored: str | None, remote: str) -> bool:
    """Return whether hosted still holds the version that the last sync recorded.

    Args:
        stored: The stored digest or mark.
        remote: The hosted key's digest now.

    Returns:
        True when the digest, or the hosted part of a refusal mark, is the same.
    """
    if stored is not None and stored.startswith(_REFUSED):
        return stored[32:] == remote[:32]
    return stored == remote


def _hosted_keys(engine: Engine, username: str) -> tuple[str, list[SyncedKey]]:
    """Read the linked account's id and keys, with their secrets.

    Args:
        engine: Local database that holds the link.
        username: The local user.

    Returns:
        The account tag and the hosted keys. A row with a bad shape is skipped.

    Raises:
        DomainError: 502 ``hosted_link.failed`` when the answer has no account
            or no key list, so a bad answer never reads as "every key deleted";
            the errors of :func:`hosted_link.hosted_request`.
    """
    body = hosted_link.hosted_request(engine, username, "GET", EXPORT_PATH)
    rows = body.get("keys") if isinstance(body, dict) else None
    account = body.get("account") if isinstance(body, dict) else None
    if not isinstance(rows, list) or not isinstance(account, str) or not account:
        raise DomainError("hosted_link.failed", status=502)
    keys: list[SyncedKey] = []
    for row in rows:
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
    return _account_tag(account), keys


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


def _stops_sync(exc: DomainError) -> bool:
    """Return whether an error on one key must stop the whole sync.

    Args:
        exc: The error of one key's sync step.

    Returns:
        True for a link error (revoked, not linked, unreachable) and a local
        5xx. A hosted error on one key (``hosted_link.failed``, for example a
        502 when hosted cannot reach that key's provider) and a local 4xx
        skip only that key, so one bad key does not block the others.
    """
    if exc.code.startswith("hosted_link."):
        return exc.code != "hosted_link.failed"
    return exc.status_code >= 500


def _push_change(
    engine: Engine, username: str, vault: ProviderKeyVault, mine: SyncedKey, theirs: SyncedKey, account: str
) -> None:
    """Send a local change of a paired key to hosted.

    Args:
        engine: Local database that holds the link.
        username: The local user.
        vault: The local key vault.
        mine: The local key.
        theirs: The hosted key it mirrors.
        account: The linked account tag.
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
        digest = _refused(digest, _digest(theirs))
    vault.mark_synced(username, mine.id, hosted_key_id=theirs.id, digest=digest, hosted_account=account)


def _sync_pair(
    engine: Engine,
    username: str,
    vault: ProviderKeyVault,
    mine: SyncedKey,
    theirs: SyncedKey,
    stored: str | None,
    account: str,
) -> bool:
    """Bring one paired key to the same state on both sides.

    Args:
        engine: Local database that holds the link.
        username: The local user.
        vault: The local key vault.
        mine: The local key.
        theirs: The hosted key it mirrors.
        stored: The digest at the last sync, or ``None`` for a new pair.
        account: The linked account tag.

    Returns:
        Whether the local key changed.
    """
    if mine.secret is None or theirs.secret is None:
        # A key that one side cannot decrypt has nothing to compare.
        return False
    local, remote = _digest(mine), _digest(theirs)
    if local == remote:
        if stored != local:
            vault.mark_synced(username, mine.id, hosted_key_id=theirs.id, digest=local, hosted_account=account)
        return False
    refused = _refused_local(stored, local)
    if refused and stored == _refused(local, remote):
        return False
    # Hosted changed since the last sync, or since it refused this local
    # version; a refused version cannot win, so hosted's version wins.
    if stored == local or refused:
        return vault.store_synced_key(
            username,
            theirs,
            key_id=mine.id,
            hosted_key_id=theirs.id,
            digest=remote,
            hosted_account=account,
            expect=mine,
        )
    _push_change(engine, username, vault, mine, theirs, account)
    return False


def _guarded(step: Callable[[], bool]) -> bool:
    """Run one key's sync step and skip that key on a per-key error.

    A 404 means the user deleted the local key during the sync; the next sync
    deletes it on hosted. Another 4xx means the local vault refused the hosted
    version, for example an endpoint the Mac does not allow.

    Args:
        step: The step; it returns whether a local key changed.

    Returns:
        Whether a local key changed.

    Raises:
        DomainError: The errors that :func:`_stops_sync` names.
    """
    try:
        return step()
    except DomainError as exc:
        if _stops_sync(exc):
            raise
        logger.info("Skipped a provider key in the sync (%s, status %s)", exc.code, exc.status_code)
        return False


def _add_to_hosted(engine: Engine, username: str, vault: ProviderKeyVault, mine: SyncedKey, account: str) -> bool:
    """Add a local key to hosted and pair the two.

    Args:
        engine: Local database that holds the link.
        username: The local user.
        vault: The local key vault.
        mine: The local key with no pair.
        account: The linked account tag.

    Returns:
        False: the local key does not change.
    """
    if _local_only(mine):
        return False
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
        vault.mark_synced(username, mine.id, hosted_key_id=None, digest=_refused(digest, None), hosted_account=None)
        return False
    hosted_id = answer.get("id") if isinstance(answer, dict) else None
    if isinstance(hosted_id, str) and hosted_id:
        vault.mark_synced(username, mine.id, hosted_key_id=hosted_id, digest=digest, hosted_account=account)
    return False


def _delete_on_hosted(
    engine: Engine, username: str, vault: ProviderKeyVault, mine: SyncedKey, theirs: SyncedKey | None
) -> bool:
    """Send a local delete to hosted, then forget the pair.

    Args:
        engine: Local database that holds the link.
        username: The local user.
        vault: The local key vault.
        mine: The deleted local key.
        theirs: The hosted key it mirrors, or ``None`` when hosted deleted it too.

    Returns:
        False: the local key does not change.
    """
    if theirs is not None:
        try:
            _write(engine, username, "DELETE", f"{KEYS_PATH}/{theirs.id}")
        except DomainError as exc:
            if not _refusal(exc):
                raise
            # Keep the tombstone paired, so the hosted key is not imported back.
            logger.info("Hosted refused a provider key delete (status %s)", exc.status_code)
            return False
    vault.mark_synced(username, mine.id, hosted_key_id=None, digest=None, hosted_account=None)
    return False


def _deleted_on_hosted(username: str, vault: ProviderKeyVault, mine: SyncedKey) -> bool:
    """Delete a local key whose hosted key is gone, then forget the pair.

    Args:
        username: The local user.
        vault: The local key vault.
        mine: The local key.

    Returns:
        True: the local key changed.
    """
    vault.remove_key(username, mine.id)
    vault.mark_synced(username, mine.id, hosted_key_id=None, digest=None, hosted_account=None)
    return True


def _sync_paired(
    engine: Engine,
    username: str,
    vault: ProviderKeyVault,
    mine: SyncedKey,
    theirs: SyncedKey | None,
    account: str,
    claimed: set[str],
) -> bool:
    """Sync an active local key that has a pair, and send nothing about a key that must stay here.

    A key that must stay here keeps its pair while hosted has the same
    endpoint and secret. A later local delete then removes the hosted copy,
    and the sync does not import it. When the two are different keys, the pair
    ends: an unchanged hosted copy is the old version of the local key, so it
    is deleted; a copy that changed on hosted becomes a key of its own.

    Args:
        engine: Local database that holds the link.
        username: The local user.
        vault: The local key vault.
        mine: The local key.
        theirs: The hosted key it mirrors, or ``None`` when hosted deleted it.
        account: The linked account tag.
        claimed: Ids of the hosted keys that have a pair; a hosted key that
            becomes a key of its own leaves it.

    Returns:
        Whether the local key changed.
    """
    if theirs is None:
        if not _local_only(mine):
            return _deleted_on_hosted(username, vault, mine)
    elif mine.secret is None or theirs.secret is None or _digest(mine) == _digest(theirs) or not _local_only(mine):
        return _sync_pair(engine, username, vault, mine, theirs, mine.hosted_sync_digest, account)
    elif _identity(mine) == _identity(theirs):
        return False
    elif _hosted_unchanged(mine.hosted_sync_digest, _digest(theirs)):
        return _delete_on_hosted(engine, username, vault, mine, theirs)
    else:
        claimed.discard(theirs.id)
    vault.mark_synced(username, mine.id, hosted_key_id=None, digest=None, hosted_account=None)
    return False


def _pair_match(
    engine: Engine, username: str, vault: ProviderKeyVault, mine: SyncedKey, theirs: SyncedKey, account: str
) -> bool:
    """Pair a local key with the hosted key that has the same identity, then sync the two.

    The pair comes first, because a key that must stay here, or whose name does
    not resolve now, also needs it: without it, a deleted key would come back.

    Args:
        engine: Local database that holds the link.
        username: The local user.
        vault: The local key vault.
        mine: The local key with no pair.
        theirs: The hosted key that matches it.
        account: The linked account tag.

    Returns:
        Whether the local key changed.
    """
    # Hosted's digest marks the Mac version as the changed one, so the Mac wins.
    stored = _digest(theirs)
    vault.mark_synced(username, mine.id, hosted_key_id=theirs.id, digest=stored, hosted_account=account)
    if stored == _digest(mine) or _local_only(mine):
        return False
    return _sync_pair(engine, username, vault, mine, theirs, stored, account)


def _sync_once(engine: Engine, username: str) -> bool:
    """Run one full key sync.

    A pair counts only for the account that made it. A key paired with
    another account is a free key here, and a tombstone paired with another
    account waits for a link to that account again. So an unlink, a relink or
    a link to another account never reads a missing pair as a delete.

    Args:
        engine: Local database that holds the link and the keys.
        username: The local user.

    Returns:
        Whether a local key changed.

    Raises:
        DomainError: When hosted cannot be read or the link fails; the next
            sync runs the rest.
    """
    vault = ProviderKeyVault(engine=engine)
    account, hosted = _hosted_keys(engine, username)
    by_id = {key.id: key for key in hosted}
    local = vault.export_keys(username, include_deleted=True)
    claimed: set[str] = set()
    changed = False

    for mine in local:
        if mine.hosted_key_id is None or mine.hosted_account != account:
            continue
        theirs = by_id.get(mine.hosted_key_id)
        claimed.add(mine.hosted_key_id)
        if mine.deleted:
            changed |= _guarded(
                lambda mine=mine, theirs=theirs: _delete_on_hosted(engine, username, vault, mine, theirs)
            )
        else:
            changed |= _guarded(
                lambda mine=mine, theirs=theirs: _sync_paired(engine, username, vault, mine, theirs, account, claimed)
            )

    free = {
        key.id: key for key in hosted if key.id not in claimed and key.secret is not None and not _saved_as_local(key)
    }
    by_identity = {_identity(key): key for key in free.values()}
    for mine in local:
        paired_here = mine.hosted_key_id is not None and mine.hosted_account == account
        if paired_here or mine.deleted or mine.secret is None:
            continue
        match = by_identity.pop(_identity(mine), None)
        if match is not None:
            free.pop(match.id, None)
            changed |= _guarded(
                lambda mine=mine, match=match: _pair_match(engine, username, vault, mine, match, account)
            )
            continue
        if mine.hosted_key_id is None and _refused_local(mine.hosted_sync_digest, _digest(mine)):
            continue
        changed |= _guarded(lambda mine=mine: _add_to_hosted(engine, username, vault, mine, account))

    for theirs in free.values():
        changed |= _guarded(
            lambda theirs=theirs: vault.store_synced_key(
                username, theirs, key_id=None, hosted_key_id=theirs.id, digest=_digest(theirs), hosted_account=account
            )
        )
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
