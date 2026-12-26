"""Encrypt-at-rest vault for bring-your-own-key (BYOK) provider secrets.

When an account runs in ``byok`` token source, the provider bills model tokens
directly to the user's key while the Skynet balance funds the managed sandbox.
Skynet charges no BYOK model fee. This module is the only place that holds those secrets: it
encrypts them with Fernet under
``settings.byok_vault_key`` before they touch the database, decrypts them only
to run a verify probe or hand them to a run, and never returns plaintext to the
API surface. The stored row keeps only the ciphertext, a masked tail (``last4``)
for display, and a verification ``status`` — so a database dump never leaks a
usable key.

The verify probe makes one lightweight authenticated request to the provider on
key entry, so a typo'd or revoked key is caught before a job ever runs rather
than failing mid-optimization. A key is stored only when the probe returns
``verified``. An auth rejection raises ``billing.byok_key_rejected`` (400) and a
probe with no verdict (network or transient error) raises
``billing.byok_key_unverifiable`` (502); neither writes a row. One exception: a
key that OpenRouter just minted for "Continue with OpenRouter" cannot be minted
again, so after one more probe it is stored as ``unverified``. Rows from before
this rule can still carry ``unverified`` or ``invalid``, and a re-test
(:meth:`ProviderKeyVault.verify_key`) can still set those states.

Reads of the masked metadata work whether or not the vault is configured;
saving a key requires ``settings.is_byok_vault_configured`` and raises
``DomainError("billing.byok_not_configured", 503)`` otherwise — never a 500.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..api.errors import DomainError
from ..config import settings
from ..provider_registry import LITELLM_TO_BYOK_PROVIDER
from ..storage.models import BillingProviderKeyModel
from .byok_upstreams import (
    UPSTREAMS,
    canonical_base,
    deepseek_base,
    is_hosted_provider_base,
    refuse_mapped_metadata,
    validate_custom_base,
)
from .mcp_broker import EndpointResolutionError, _pinned_address, _PinnedTransport

# Verification states a stored key can carry. ``unverified`` is the default and
# also the resting state after a probe that couldn't reach a verdict (network /
# transient error); ``verified`` and ``invalid`` are set only by a probe that
# got a definitive answer from the provider.
STATUS_UNVERIFIED = "unverified"
STATUS_VERIFIED = "verified"
STATUS_INVALID = "invalid"
logger = logging.getLogger(__name__)

# Stored for a local model server that has no key, such as Ollama. The column
# and the bearer header need a value, and such a server ignores it.
NO_KEY = "no-key"


def _bearer_probe(url: str) -> dict[str, str]:
    """Build a verify probe for an OpenAI-style ``Authorization: Bearer`` API.

    Most providers authenticate a bare ``GET`` of their model-list endpoint with
    a bearer token and answer ``401`` to a bad one — exactly the verdict shape
    :meth:`ProviderKeyVault._probe` needs — so their probe differs only in URL.

    Args:
        url: The provider's model-list endpoint (its key-introspection endpoint
            when it has one), reached with the user's key as a bearer token.

    Returns:
        A probe mapping with the URL and a secret-templated ``Authorization``
        header.
    """
    return {"url": url, "header_name": "Authorization", "header_value": "Bearer {secret}"}


# Providers a user may bring a key for. Mirrors the frontend ``BYOK_PROVIDERS``
# catalog (keyed by the same vault slugs the registry pins); the value is how the
# verify probe reaches each provider. Most authenticate a bare model-list GET
# with a bearer token (:func:`_bearer_probe`); OpenRouter uses its
# key-introspection endpoint, and Anthropic/Google carry their own auth-header
# shapes. ``header_value`` is templated with the secret at probe time;
# ``extra_header_value`` is a fixed header sent verbatim.
_PROVIDER_PROBES: dict[str, dict[str, str]] = {
    "openrouter": {
        "url": "https://openrouter.ai/api/v1/key",
        "header_name": "Authorization",
        "header_value": "Bearer {secret}",
    },
    "openai": _bearer_probe("https://api.openai.com/v1/models"),
    "anthropic": {
        "url": "https://api.anthropic.com/v1/models",
        "header_name": "x-api-key",
        "header_value": "{secret}",
        "extra_header_name": "anthropic-version",
        "extra_header_value": "2023-06-01",
    },
    "google": {
        "url": "https://generativelanguage.googleapis.com/v1beta/models",
        "header_name": "x-goog-api-key",
        "header_value": "{secret}",
    },
    "xai": _bearer_probe("https://api.x.ai/v1/models"),
    "groq": _bearer_probe("https://api.groq.com/openai/v1/models"),
    "deepseek": _bearer_probe("https://api.deepseek.com/models"),
    "together": _bearer_probe(f"{UPSTREAMS['together'].base_url}/models"),
    "mistral": _bearer_probe("https://api.mistral.ai/v1/models"),
    "moonshot": _bearer_probe("https://api.moonshot.ai/v1/models"),
    "cohere": _bearer_probe("https://api.cohere.ai/v1/models"),
    "fireworks": _bearer_probe("https://api.fireworks.ai/inference/v1/models"),
    "cerebras": _bearer_probe("https://api.cerebras.ai/v1/models"),
    "novita": _bearer_probe("https://api.novita.ai/v3/openai/models"),
    "deepinfra": _bearer_probe("https://api.deepinfra.com/v1/openai/models"),
    "sambanova": _bearer_probe("https://api.sambanova.ai/v1/models"),
    "nebius": _bearer_probe("https://api.studio.nebius.ai/v1/models"),
    "minimax": _bearer_probe("https://api.minimax.io/v1/models"),
    "zai": _bearer_probe("https://api.z.ai/api/paas/v4/models"),
    "meta": _bearer_probe("https://api.llama.com/compat/v1/models"),
    "gmi": _bearer_probe("https://api.gmi-serving.com/v1/models"),
    "crusoe": _bearer_probe("https://managed-inference-api-proxy.crusoecloud.com/v1/models"),
    "friendliai": _bearer_probe("https://api.friendli.ai/serverless/v1/models"),
    "morph": _bearer_probe("https://api.morphllm.com/v1/models"),
}

# How long a verify probe waits for the provider before giving up. A timeout is
# treated as "couldn't reach a verdict" (status stays ``unverified``), never as
# an invalid key.
_PROBE_TIMEOUT_SECONDS = 8.0
# Keeps every account's full id list inside the reorder request's limit (200).
MAX_KEYS_PER_ACCOUNT = 50
_RESERVED_CONNECTION_PARAMS = frozenset({"apikey", "apibase", "baseurl", "model"})
_CREDENTIAL_PARAM_SUFFIXES = (
    "apikey",
    "authorization",
    "accesstoken",
    "refreshtoken",
    "idtoken",
    "authtoken",
    "bearertoken",
    "sessiontoken",
    "securitytoken",
    "clientsecret",
    "secret",
    "password",
    "passwd",
    "passphrase",
    "privatekey",
    "secretkey",
    "sslkey",
    "clientkey",
    "signingkey",
    "accesskey",
    "accesskeyid",
    "credential",
    "credentials",
    "cookie",
    "cookies",
    "auth",
    "token",
    "bearer",
    "jwt",
)
_CREDENTIAL_PARAM_PREFIXES = (
    "authorizationheader",
    "authheader",
    "apikeyheader",
    "xapikeyheader",
)


def _normalized_connection_param_name(name: Any) -> str:
    """Normalize a connection parameter name for security matching.

    Args:
        name: Caller-supplied parameter or nested mapping key.

    Returns:
        Case-folded alphanumeric text without separator differences.
    """
    return "".join(character for character in str(name).casefold() if character.isalnum())


def _is_credential_param(name: Any) -> bool:
    """Return whether a parameter name can carry authentication material.

    Args:
        name: Caller-supplied parameter or nested mapping key.

    Returns:
        Whether the parameter must stay out of plaintext connection metadata.
    """
    normalized = _normalized_connection_param_name(name)
    return normalized.endswith(_CREDENTIAL_PARAM_SUFFIXES) or normalized.startswith(_CREDENTIAL_PARAM_PREFIXES)


def _safe_connection_value(value: Any) -> Any:
    """Recursively remove credential-shaped keys from a parameter value.

    Args:
        value: JSON-compatible connection parameter fragment.

    Returns:
        A copied fragment without nested authentication material.
    """
    if isinstance(value, dict):
        return {key: _safe_connection_value(item) for key, item in value.items() if not _is_credential_param(key)}
    if isinstance(value, (list, tuple)):
        return [_safe_connection_value(item) for item in value]
    return value


def safe_connection_params(params: dict[str, Any] | None) -> dict[str, Any]:
    """Remove connection overrides and nested plaintext credentials.

    Args:
        params: Optional extra LiteLLM keyword arguments from the caller.

    Returns:
        A copy containing only non-reserved, credential-free runtime parameters.
    """
    return {
        key: _safe_connection_value(value)
        for key, value in (params or {}).items()
        if _normalized_connection_param_name(key) not in _RESERVED_CONNECTION_PARAMS and not _is_credential_param(key)
    }


def byok_provider_for_litellm(prefix: str) -> str:
    """Return the BYOK vault slug a LiteLLM provider prefix resolves a key for.

    The run path extracts a model's leading ``provider/`` segment (a LiteLLM
    prefix such as ``gemini`` or ``together_ai``); this maps it back to the vault
    slug the user saved their key under (``google`` / ``together``). Identity for
    prefixes whose vault slug already matches.

    Args:
        prefix: The LiteLLM provider prefix from a model id.

    Returns:
        The vault provider slug to resolve a connection for.
    """
    return LITELLM_TO_BYOK_PROVIDER.get(prefix, prefix)


# A Fernet token holds a version, a time, an IV and a signature around the secret.
FERNET_OVERHEAD = 1 + 8 + 16 + 32
# Longer keys all look the same, so the full length of a long key never leaves the server.
KEY_SHOWN_MAX = 32


@dataclass(frozen=True)
class ProviderKeyView:
    """One stored BYOK connection as the API surface sees it — never the secret.

    ``id`` is the connection's stable handle, ``label`` an optional user-facing
    name, ``last4`` the recognizable tail for masked display, ``api_base`` the
    optional custom endpoint, ``status`` the verification state, and ``added_at``
    the ISO-8601 instant the connection was saved. ``disabled`` marks a key the
    run path never uses, and ``sort_order`` is its place in the account's key
    order. The routing flags are the key's mode (SKY-959): all off is
    prefer. The stored fallback flag and allowed models list are not here:
    Settings no longer shows them, so the app ignores them and every key
    serves every model. ``shown_length`` is how long the masked key looks.
    The plaintext secret never appears here.
    """

    id: str
    provider: str
    label: str | None
    last4: str
    api_base: str | None
    status: str
    added_at: str
    disabled: bool = False
    sort_order: int = 0
    is_required: bool = False
    is_byok_only: bool = False
    is_exclusive: bool = False
    shown_length: int = 0


@dataclass(frozen=True)
class ResolvedConnection:
    """A decrypted BYOK connection for the run path — secret plus its endpoint.

    Handed only to the in-process run pipeline (never the HTTP surface) so a BYOK
    job can authenticate against the user's own provider key, custom ``api_base``,
    and extra LiteLLM ``params``.
    """

    provider: str
    secret: str
    api_base: str | None
    params: dict[str, Any]
    plan: RoutePlan | None = None


@dataclass(frozen=True)
class RoutePlan:
    """The order in which a run tries one provider's routes (SKY-959).

    ``keys`` are the enabled keys, in key order. When ``managed`` is set,
    Skynet's managed route comes next. ``fallbacks`` are tried last; the vault
    leaves it empty, because it ignores the stored fallback flag.
    """

    keys: tuple[ResolvedConnection, ...]
    fallbacks: tuple[ResolvedConnection, ...]
    managed: bool


@dataclass(frozen=True)
class SyncedKey:
    """One key with its plaintext secret, for the Mac app's key sync (SKY-1363).

    Only the desktop export route and the local key sync use it; it never
    reaches a web session or the renderer. ``secret`` is ``None`` when the
    vault key cannot decrypt the key, or when the key is deleted. ``deleted``
    marks a deleted key that still names a hosted key, so its delete can reach
    hosted.
    """

    id: str
    provider: str
    label: str | None
    api_base: str | None
    params: dict[str, Any]
    secret: str | None
    status: str
    disabled: bool
    hosted_key_id: str | None = None
    hosted_sync_digest: str | None = None
    hosted_account: str | None = None
    deleted: bool = False


@dataclass(frozen=True)
class VaultSnapshot:
    """The account's stored BYOK connections as a single read for the settings surface."""

    keys: list[ProviderKeyView] = field(default_factory=list)


def key_last4(secret: str) -> str:
    """Return the recognizable tail of a secret for masked display.

    Args:
        secret: The plaintext provider key.

    Returns:
        The last four characters, a dotted placeholder when the secret is
        shorter than that, or an empty string for a server without a key.
    """
    if secret == NO_KEY:
        return ""
    tail = secret[-4:]
    return tail if len(tail) == 4 else "····"


def _dialable_base(api_base: str) -> str:
    """Return a plain HTTP ``localhost`` endpoint as its IPv4 address.

    macOS resolves ``localhost`` to ``::1`` first, but Ollama and similar
    servers listen on ``127.0.0.1`` only, and a call dials one pinned address.

    Args:
        api_base: Custom provider endpoint.

    Returns:
        The endpoint, with only a ``localhost`` host replaced.
    """
    return re.sub(r"^(http://)localhost(?=[:/]|$)", r"\g<1>127.0.0.1", api_base, flags=re.IGNORECASE)


def key_shown_length(ciphertext: bytes) -> int:
    """Return how long a masked key looks, from the size of its Fernet token.

    The list must work without the vault key, so nothing decrypts here. AES
    pads to 16-byte blocks, so the length is rounded down to a full block.

    Args:
        ciphertext: The stored Fernet token.

    Returns:
        The rounded length, at most :data:`KEY_SHOWN_MAX`.
    """
    blocks = (len(ciphertext) * 3 // 4 - FERNET_OVERHEAD) // 16
    return min(max(blocks - 1, 0) * 16, KEY_SHOWN_MAX)


def _row_view(row: BillingProviderKeyModel) -> ProviderKeyView:
    """Project a stored connection row onto its masked, secret-free view.

    Args:
        row: The persisted connection row (already flushed so ``id`` is set).

    Returns:
        The masked :class:`ProviderKeyView` the API surface returns.
    """
    return ProviderKeyView(
        id=row.id,
        provider=row.provider,
        label=row.label,
        last4=row.last4,
        api_base=row.api_base,
        status=row.status,
        added_at=row.created_at.isoformat(),
        disabled=bool(row.disabled),
        sort_order=row.sort_order or 0,
        is_required=bool(row.is_required),
        is_byok_only=bool(row.is_byok_only),
        is_exclusive=bool(row.is_exclusive),
        shown_length=key_shown_length(row.secret_ciphertext),
    )


def _row_matches(row: BillingProviderKeyModel, key: SyncedKey, cipher: Fernet) -> bool:
    """Return whether a stored key still has the synced fields of a sync snapshot.

    Args:
        row: The stored key row.
        key: The key as the sync read it.
        cipher: The vault cipher.

    Returns:
        True when the secret, endpoint, label and on or off state are the same.
    """
    try:
        secret = cipher.decrypt(row.secret_ciphertext).decode("utf-8")
    except InvalidToken:
        return False
    return (
        secret == key.secret
        and (row.api_base or None) == (key.api_base or None)
        and (row.label or None) == (key.label or None)
        and bool(row.disabled) == bool(key.disabled)
    )


def _active_rows(
    session: Session, username: str, provider: str | None = None, *, lock: bool = False
) -> list[BillingProviderKeyModel]:
    """Return the account's keys that are not deleted, in key order.

    Args:
        session: Open ORM session bound to the vault engine.
        username: Account whose keys are read.
        provider: Optional provider slug to match.
        lock: Lock the account's keys until the session commits.

    Returns:
        The rows ordered by ``sort_order``, then creation time.
    """
    if lock and session.bind.dialect.name == "postgresql":
        # FOR UPDATE does not lock rows that do not exist yet, so two adds at
        # once would both miss the other's new row. The per-account lock makes
        # them wait in turn; the read below then sees the committed row.
        session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"byok_keys:{username}"})
    query = session.query(BillingProviderKeyModel).filter(
        BillingProviderKeyModel.username == username,
        BillingProviderKeyModel.deleted_at.is_(None),
    )
    if provider is not None:
        query = query.filter(BillingProviderKeyModel.provider == provider)
    if lock:
        query = query.with_for_update()
    return query.order_by(
        BillingProviderKeyModel.sort_order, BillingProviderKeyModel.created_at, BillingProviderKeyModel.id
    ).all()


def _run_row(rows: list[BillingProviderKeyModel], *, verified_only: bool) -> BillingProviderKeyModel | None:
    """Pick the key the run path uses from one provider's ordered rows.

    The run path uses the first enabled key by ``sort_order``, so the key
    order the user sets is the order runs follow. A stored fallback flag does
    not move a key back. The later keys are in the route plan (SKY-959), not
    in this pick.

    Args:
        rows: One provider's rows that are not deleted, in key order.
        verified_only: Return the first enabled key only when it is verified.

    Returns:
        The chosen row, or ``None`` when no enabled key qualifies.
    """
    first = next((row for row in rows if not row.disabled), None)
    if first is None or (verified_only and first.status != STATUS_VERIFIED):
        return None
    return first


class ProviderKeyVault:
    """Stores, verifies, and retrieves BYOK provider secrets, encrypted at rest."""

    def __init__(self, *, engine: Any) -> None:
        """Bind the vault to the ORM engine backing the provider-key table.

        Args:
            engine: SQLAlchemy engine (``job_store.engine``) used for every
                vault session. The Fernet cipher is built lazily per mutation,
                so constructing the vault never requires the vault key.
        """
        self._engine = engine

    def _provider_row(
        self, session: Session, username: str, provider: str, *, lock: bool = False
    ) -> BillingProviderKeyModel | None:
        """Return the account's first active key for a provider, or ``None``.

        The provider-addressed helpers (the old rotate, verify and delete
        endpoints) act on this key: the first enabled key by ``sort_order``, or
        the first disabled key when every key is disabled. Deleted keys never
        match. ``id``-addressed callers bypass this.

        Args:
            session: Open ORM session bound to the vault engine.
            username: Account whose connection is sought.
            provider: Provider slug to match.
            lock: Lock the account's keys until the session commits.

        Returns:
            The matching row, or ``None`` when the account has no connection for
            the provider.
        """
        rows = _active_rows(session, username, provider, lock=lock)
        return next((row for row in rows if not row.disabled), rows[0] if rows else None)

    def _key_row(self, session: Session, username: str, key_ref: str) -> BillingProviderKeyModel | None:
        """Return the key a request addresses by id, or by provider for old clients.

        Args:
            session: Open ORM session bound to the vault engine.
            username: Account that owns the key.
            key_ref: A key id, or a provider slug (the old provider-addressed
                endpoints), which means the provider's first active key.

        Returns:
            The matching row that is not deleted, or ``None``.
        """
        row = (
            session.query(BillingProviderKeyModel)
            .filter(
                BillingProviderKeyModel.id == key_ref,
                BillingProviderKeyModel.username == username,
                BillingProviderKeyModel.deleted_at.is_(None),
            )
            .first()
        )
        return row if row is not None else self._provider_row(session, username, key_ref)

    @staticmethod
    def _owned_row(session: Session, username: str, key_id: str, *, lock: bool = False) -> BillingProviderKeyModel:
        """Return the account's key with this id that is not deleted.

        Args:
            session: Open ORM session bound to the vault engine.
            username: Account that owns the key.
            key_id: Id of the key.
            lock: Lock the row until the session commits (``SELECT ... FOR UPDATE``).

        Returns:
            The matching row.

        Raises:
            DomainError: 404 when the account has no such key.
        """
        query = session.query(BillingProviderKeyModel).filter(
            BillingProviderKeyModel.id == key_id,
            BillingProviderKeyModel.username == username,
            BillingProviderKeyModel.deleted_at.is_(None),
        )
        if lock:
            query = query.with_for_update()
        row = query.first()
        if row is None:
            raise DomainError("billing.byok_key_not_found", status=404, provider=key_id)
        return row

    @staticmethod
    def _next_sort_order(session: Session, username: str) -> int:
        """Return the ``sort_order`` that puts a new key after the account's other keys.

        Args:
            session: Open ORM session bound to the vault engine.
            username: Account that gets the new key.

        Returns:
            One more than the largest ``sort_order`` of the account's active keys.

        Raises:
            DomainError: 400 when the account already holds the most keys allowed.
        """
        # Locks the account's keys, so two adds at once cannot both pass the limit
        # or take the same place (Postgres; SQLite ignores the lock).
        rows = _active_rows(session, username, lock=True)
        if len(rows) >= MAX_KEYS_PER_ACCOUNT:
            raise DomainError("billing.byok_too_many_keys", status=400, limit=MAX_KEYS_PER_ACCOUNT)
        return max((row.sort_order for row in rows), default=-1) + 1

    def _cipher(self) -> Fernet:
        """Return a Fernet cipher built from the configured vault key.

        Returns:
            The Fernet cipher used to encrypt/decrypt stored secrets.

        Raises:
            DomainError: 503 when no BYOK vault key is configured.
        """
        if settings.byok_vault_key is None:
            raise DomainError("billing.byok_not_configured", status=503)
        return Fernet(settings.byok_vault_key.get_secret_value().encode("utf-8"))

    def list_keys(self, username: str) -> VaultSnapshot:
        """Return the account's stored keys as masked, secret-free views.

        A pure DB read — no decryption, no provider call — so it serves even when
        the vault key is unconfigured (the ciphertext is never touched). Results
        are in key order (``sort_order``); deleted keys are never listed.

        Args:
            username: Account whose keys are listed.

        Returns:
            A :class:`VaultSnapshot` of masked key views.
        """
        with Session(self._engine) as session:
            keys = [_row_view(row) for row in _active_rows(session, username)]
        return VaultSnapshot(keys=keys)

    def run_keys(
        self, username: str, *, verified_only: bool = False, model: str | None = None
    ) -> list[ProviderKeyView]:
        """Return, for each provider, the key the run path uses.

        Args:
            username: Account whose keys are read.
            verified_only: Return only verified keys.
            model: The model id the caller asks for. Every key serves every
                model, so it does not change the result.

        Returns:
            One masked view per provider that has a usable key, in key order.
        """
        with Session(self._engine) as session:
            by_provider: dict[str, list[BillingProviderKeyModel]] = {}
            for row in _active_rows(session, username):
                by_provider.setdefault(row.provider, []).append(row)
            chosen = [_run_row(rows, verified_only=verified_only) for rows in by_provider.values()]
            return [_row_view(row) for row in chosen if row is not None]

    def export_keys(self, username: str, *, include_deleted: bool = False) -> list[SyncedKey]:
        """Return the account's keys with their plaintext secrets, for the key sync.

        Args:
            username: Account whose keys are read.
            include_deleted: Also return the deleted keys that still name a
                hosted key, so the local sync can delete that hosted key.

        Returns:
            The keys in key order, then the deleted ones. A key that the vault
            key cannot decrypt has no secret.

        Raises:
            DomainError: 503 when the vault key is unconfigured.
        """
        cipher = self._cipher()
        with Session(self._engine) as session:
            rows = _active_rows(session, username)
            if include_deleted:
                rows += (
                    session.query(BillingProviderKeyModel)
                    .filter(
                        BillingProviderKeyModel.username == username,
                        BillingProviderKeyModel.deleted_at.is_not(None),
                        BillingProviderKeyModel.hosted_key_id.is_not(None),
                    )
                    .all()
                )
            keys: list[SyncedKey] = []
            for row in rows:
                secret: str | None = None
                if row.deleted_at is None:
                    try:
                        secret = cipher.decrypt(row.secret_ciphertext).decode("utf-8")
                    except InvalidToken:
                        logger.warning("Exporting an undecryptable %s key without its secret", row.provider)
                keys.append(
                    SyncedKey(
                        id=row.id,
                        provider=row.provider,
                        label=row.label,
                        api_base=row.api_base,
                        params=safe_connection_params(row.params),
                        secret=secret,
                        status=row.status,
                        disabled=bool(row.disabled),
                        hosted_key_id=row.hosted_key_id,
                        hosted_sync_digest=row.hosted_sync_digest,
                        hosted_account=row.hosted_account,
                        deleted=row.deleted_at is not None,
                    )
                )
        return keys

    def store_synced_key(
        self,
        username: str,
        key: SyncedKey,
        *,
        key_id: str | None,
        hosted_key_id: str,
        digest: str,
        hosted_account: str,
        expect: SyncedKey | None = None,
    ) -> bool:
        """Store a key that came from the linked hosted account, with no provider probe.

        Hosted verified the key when it was saved there, so the local copy
        keeps hosted's status and makes no provider call (SKY-1363).

        Args:
            username: Local account that gets the key.
            key: The hosted key, with its secret.
            key_id: The local key to overwrite, or ``None`` to add a new key.
            hosted_key_id: Id of the hosted key the local key mirrors.
            digest: The sync digest of the stored fields.
            hosted_account: Tag of the linked account that holds the hosted key.
            expect: The local key as the sync read it. When the stored key
                differs from it now, the user changed it during the sync, so
                nothing is stored and the next sync sends that change.

        Returns:
            Whether the key was stored.

        Raises:
            DomainError: 400 when the key has no secret, an unknown provider
                without an endpoint, an unsafe endpoint, or the account holds
                the most keys allowed; 404 when ``key_id`` names no active key;
                503 when the vault key is unconfigured.
        """
        secret = (key.secret or "").strip()
        api_base = (key.api_base or "").strip() or None
        if not secret:
            raise DomainError("billing.byok_empty_secret", status=400, provider=key.provider)
        if not key.provider or len(key.provider) > 32 or (key.provider not in _PROVIDER_PROBES and api_base is None):
            raise DomainError("billing.byok_unknown_provider", status=400, provider=key.provider[:32])
        if api_base is not None:
            try:
                if len(api_base) > 255:
                    raise ValueError("endpoint too long")
                validate_custom_base(api_base)
            except ValueError as error:
                raise DomainError("billing.byok_invalid_endpoint", status=400) from error
        status = key.status if key.status in (STATUS_VERIFIED, STATUS_UNVERIFIED, STATUS_INVALID) else STATUS_UNVERIFIED
        ciphertext = self._cipher().encrypt(secret.encode("utf-8"))
        now = datetime.now(UTC)
        with Session(self._engine) as session:
            if key_id is None:
                row = BillingProviderKeyModel(
                    username=username,
                    provider=key.provider,
                    sort_order=self._next_sort_order(session, username),
                    created_at=now,
                )
                session.add(row)
            else:
                # The lock makes a local delete that commits first hide the row
                # (404), so the sync cannot put a secret back into a deleted key.
                row = self._owned_row(session, username, key_id, lock=True)
                if expect is not None and not _row_matches(row, expect, self._cipher()):
                    return False
            params = safe_connection_params(key.params)
            try:
                same_secret = (
                    key_id is not None and self._cipher().decrypt(row.secret_ciphertext).decode("utf-8") == secret
                )
            except InvalidToken:
                same_secret = False
            used_by_runs_changed = (
                not same_secret or row.api_base != api_base or row.params != params or row.disabled != key.disabled
            )
            row.label = key.label[:120] if key.label else None
            row.api_base = api_base
            row.params = params
            row.secret_ciphertext = ciphertext
            row.last4 = key_last4(secret)
            row.status = status
            row.disabled = key.disabled
            row.hosted_key_id = hosted_key_id
            row.hosted_sync_digest = digest
            row.hosted_account = hosted_account
            # The preflight fingerprint reads updated_at; as in update_key, a label
            # alone does not change what a run uses, so a rename keeps preflights fresh.
            if used_by_runs_changed:
                row.updated_at = now
            session.commit()
        return True

    def mark_synced(
        self,
        username: str,
        key_id: str,
        *,
        hosted_key_id: str | None,
        digest: str | None,
        hosted_account: str | None,
    ) -> None:
        """Record which hosted key a local key mirrors, and its digest at this sync.

        Works on deleted keys too, so the sync can forget a deleted key's hosted
        key once hosted deleted it.

        Args:
            username: Account that owns the key.
            key_id: Id of the local key, deleted or not.
            hosted_key_id: Id of the hosted key, or ``None`` for no hosted key.
            digest: The sync digest, or ``None``.
            hosted_account: Tag of the linked account, or ``None``.
        """
        with Session(self._engine) as session:
            session.query(BillingProviderKeyModel).filter(
                BillingProviderKeyModel.id == key_id,
                BillingProviderKeyModel.username == username,
            ).update(
                {"hosted_key_id": hosted_key_id, "hosted_sync_digest": digest, "hosted_account": hosted_account},
                synchronize_session=False,
            )
            session.commit()

    def has_verified_connection(self, username: str, provider: str, model: str | None = None) -> bool:
        """Return whether the account has a verified connection for a provider.

        Args:
            username: Account to check.
            provider: Provider slug to look for.
            model: The model id the caller asks for. Every key serves every
                model, so it does not change the result. Positional, so
                stand-in vaults that take ``*args`` still fit.

        Returns:
            True when the provider's run key is verified.
        """
        with Session(self._engine) as session:
            return _run_row(_active_rows(session, username, provider), verified_only=True) is not None

    def save_key(
        self,
        username: str,
        provider: str,
        secret: str,
        *,
        label: str | None = None,
        api_base: str | None = None,
        params: dict[str, Any] | None = None,
        keep_unverified: bool = False,
    ) -> ProviderKeyView:
        """Encrypt and store a provider connection, then verify it on entry.

        The secret is Fernet-encrypted before it touches the database and the
        plaintext is dropped immediately; only the ciphertext, the masked tail,
        the optional endpoint metadata, and a verification status are persisted.
        Saving rotates the account's existing connection for the same provider in
        place (the old one-per-provider path): the provider's first active key,
        which is turned on again, because an old client has no other way to
        make it usable. The verify probe runs synchronously — against
        ``api_base`` when supplied, so a custom endpoint is checked too — and
        only a verified key is stored, unless ``keep_unverified`` is set.

        Args:
            username: Account the connection belongs to.
            provider: Provider slug — a known BYOK provider, or any slug when a
                custom ``api_base`` is supplied.
            secret: The plaintext provider key; never persisted in the clear.
            label: Optional user-facing name for the connection.
            api_base: Optional custom endpoint; required for an unknown provider.
            params: Optional extra LiteLLM kwargs to carry with the connection.
            keep_unverified: Store the key as ``unverified`` when the probe,
                after one retry, cannot reach a verdict. Only a key that the
                provider itself just minted sets it.

        Returns:
            The masked view of the stored connection.

        Raises:
            DomainError: 400 when the provider or secret is invalid, the custom
                endpoint is unsafe, or the provider rejects the key; 502 when
                the probe cannot reach a verdict and ``keep_unverified`` is not
                set; 503 when the vault key is unconfigured.
        """
        secret, api_base, ciphertext, status = self._prepare_secret(
            provider, secret, api_base, keep_unverified=keep_unverified
        )
        safe_params = safe_connection_params(params)
        now = datetime.now(UTC)
        with Session(self._engine) as session:
            # The lock makes a delete or a second save that commits first visible
            # here, so this save neither revives a deleted key nor adds a twin.
            row = self._provider_row(session, username, provider, lock=True)
            if row is None:
                row = BillingProviderKeyModel(
                    username=username,
                    provider=provider,
                    label=label,
                    api_base=api_base,
                    params=safe_params,
                    secret_ciphertext=ciphertext,
                    last4=key_last4(secret),
                    status=status,
                    sort_order=self._next_sort_order(session, username),
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
            else:
                row.secret_ciphertext = ciphertext
                row.last4 = key_last4(secret)
                row.status = status
                row.label = label
                row.api_base = api_base
                row.params = safe_params
                row.disabled = False
                row.updated_at = now
            session.flush()
            view = _row_view(row)
            session.commit()
        return view

    def add_key(
        self,
        username: str,
        provider: str,
        secret: str,
        *,
        label: str | None = None,
        api_base: str | None = None,
        params: dict[str, Any] | None = None,
        disabled: bool = False,
        is_required: bool = False,
        is_exclusive: bool = False,
    ) -> ProviderKeyView:
        """Encrypt, verify and store a new key, after the account's other keys.

        Unlike :meth:`save_key`, this never rotates an existing key: an account
        may keep many keys for one provider.

        Args:
            username: Account the key belongs to.
            provider: Provider slug — a known BYOK provider, or any slug when a
                custom ``api_base`` is supplied.
            secret: The plaintext provider key; never persisted in the clear.
            label: Optional user-facing name for the key.
            api_base: Optional custom endpoint; required for an unknown provider.
            params: Optional extra LiteLLM kwargs to carry with the key.
            disabled: Store the key turned off, so the run path skips it.
            is_required: Never use the managed route for this key's models.
            is_exclusive: Required, and no other provider for this key's models.

        Returns:
            The masked, verified view of the new key.

        Raises:
            DomainError: 400 when the provider or secret is invalid, the custom
                endpoint is unsafe, or the provider rejects the key; 502 when
                the probe cannot reach a verdict; 503 when the vault key is
                unconfigured.
        """
        secret, api_base, ciphertext, status = self._prepare_secret(provider, secret, api_base)
        now = datetime.now(UTC)
        with Session(self._engine) as session:
            row = BillingProviderKeyModel(
                username=username,
                provider=provider,
                label=label,
                api_base=api_base,
                params=safe_connection_params(params),
                secret_ciphertext=ciphertext,
                last4=key_last4(secret),
                status=status,
                disabled=disabled,
                is_required=is_required,
                is_exclusive=is_exclusive,
                sort_order=self._next_sort_order(session, username),
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.flush()
            view = _row_view(row)
            session.commit()
        return view

    def update_key(
        self,
        username: str,
        key_id: str,
        *,
        label: str | None = None,
        clear_label: bool = False,
        disabled: bool | None = None,
        secret: str | None = None,
        api_base: str | None = None,
        keep_api_base: bool = False,
        is_required: bool | None = None,
        is_exclusive: bool | None = None,
    ) -> ProviderKeyView:
        """Change one key's label, enabled state, routing mode or secret.

        A new secret is validated, encrypted and verified like a new key, and
        replaces the key's endpoint with ``api_base``, or keeps the stored
        endpoint when ``keep_api_base`` is set. The probe runs with no
        open session, and the write reloads the key, so a key deleted during the
        probe is not written back.

        Args:
            username: Account that owns the key.
            key_id: Id of the key to change.
            label: New user-facing name, when given.
            clear_label: Remove the label.
            disabled: Turn the key off (True) or on (False), when given.
            secret: New plaintext key, when given; never persisted in the clear.
            api_base: The endpoint that goes with the new secret.
            keep_api_base: Use the stored endpoint with the new secret, because
                the caller did not send one.
            is_required: New required flag, when given.
            is_exclusive: New exclusive flag, when given.

        Returns:
            The masked view of the changed key.

        Raises:
            DomainError: 404 when the account has no such key; 400 when
                ``api_base`` comes without a secret, the secret or endpoint is
                invalid, or the provider rejects the new secret; 502 when the
                probe cannot reach a verdict on it; 503 when a secret is given
                and the vault key is unconfigured.
        """
        modes = {
            name: value
            for name, value in (
                ("is_required", is_required),
                ("is_exclusive", is_exclusive),
            )
            if value is not None
        }
        if modes:
            # Settings no longer offers BYOK only. A key may still store the
            # flag, so any mode change clears it.
            modes["is_byok_only"] = False
        with Session(self._engine) as session:
            row = self._owned_row(session, username, key_id)
            provider = row.provider
            if keep_api_base and secret is not None:
                api_base = row.api_base
        if secret is None and api_base is not None:
            raise DomainError("billing.byok_endpoint_needs_secret", status=400, provider=provider)
        prepared = self._prepare_secret(provider, secret, api_base) if secret is not None else None
        with Session(self._engine) as session:
            # The lock makes a delete that commits first hide the row (404), so
            # this write cannot put a secret back into a deleted key.
            row = self._owned_row(session, username, key_id, lock=True)
            if clear_label:
                row.label = None
            elif label is not None:
                row.label = label
            if disabled is not None:
                row.disabled = disabled
            mode_changed = any(getattr(row, name) != value for name, value in modes.items())
            for name, value in modes.items():
                setattr(row, name, value)
            if modes:
                # The app ignores the stored fallback flag, but the table's
                # check still refuses it next to BYOK only or exclusive.
                row.is_fallback = False
            if prepared is not None:
                plain, new_base, ciphertext, status = prepared
                row.secret_ciphertext = ciphertext
                row.last4 = key_last4(plain)
                row.status = status
                row.api_base = new_base
            # The preflight fingerprint reads updated_at; a label alone does not
            # change what a run uses, so a rename keeps saved preflights fresh.
            if disabled is not None or prepared is not None or mode_changed:
                row.updated_at = datetime.now(UTC)
            view = _row_view(row)
            session.commit()
        return view

    def reorder_keys(self, username: str, key_ids: list[str]) -> VaultSnapshot:
        """Put the account's keys in the given order.

        Listed keys come first, in the given order; keys that are not listed
        follow in their current order. A repeated id counts once.

        Args:
            username: Account that owns the keys.
            key_ids: Key ids in the new order.

        Returns:
            The account's keys in the new order.

        Raises:
            DomainError: 404 when an id does not name one of the account's keys.
        """
        with Session(self._engine) as session:
            # Lock the rows so a second reorder at the same time waits and reads
            # this order; without it, each writes only the rows it moved and the
            # two orders mix (Postgres; SQLite ignores the lock).
            rows = _active_rows(session, username, lock=True)
            by_id = {row.id: row for row in rows}
            wanted = list(dict.fromkeys(key_ids))
            unknown = next((key_id for key_id in wanted if key_id not in by_id), None)
            if unknown is not None:
                raise DomainError("billing.byok_key_not_found", status=404, provider=unknown)
            listed = set(wanted)
            ordered = [by_id[key_id] for key_id in wanted] + [row for row in rows if row.id not in listed]
            now = datetime.now(UTC)
            for position, row in enumerate(ordered):
                if row.sort_order != position:
                    row.sort_order = position
                    # The preflight fingerprint reads updated_at, so a new order
                    # makes a saved preflight stale.
                    row.updated_at = now
            keys = [_row_view(row) for row in ordered]
            session.commit()
        return VaultSnapshot(keys=keys)

    def _prepare_secret(
        self, provider: str, secret: str, api_base: str | None, *, keep_unverified: bool = False
    ) -> tuple[str, str | None, bytes, str]:
        """Validate, encrypt and verify a secret before it is stored.

        Args:
            provider: Provider slug — a known BYOK provider, or any slug when a
                custom ``api_base`` is supplied.
            secret: The plaintext provider key.
            api_base: Optional custom endpoint; required for an unknown provider.
            keep_unverified: Probe once more when the first probe has no
                verdict, then accept :data:`STATUS_UNVERIFIED` and do not refuse.

        Returns:
            The stripped secret, the normalized endpoint, the ciphertext, and
            the verification status: :data:`STATUS_VERIFIED`, or
            :data:`STATUS_UNVERIFIED` only with ``keep_unverified``.

        Raises:
            DomainError: 400 when the provider or secret is invalid, the custom
                endpoint is unsafe, or the provider rejects the key; 502 when
                the probe cannot reach a verdict and ``keep_unverified`` is not
                set; 503 when the vault key is unconfigured.
        """
        secret = secret.strip()
        api_base = (api_base or "").strip() or None
        if provider not in _PROVIDER_PROBES and api_base is None:
            raise DomainError("billing.byok_unknown_provider", status=400, provider=provider)
        if settings.local_mode and api_base:
            api_base = _dialable_base(api_base)
        resolution_failed = False
        try:
            if api_base:
                validate_custom_base(api_base)
                # A known provider always needs a real key, also under a custom name.
                if settings.local_mode and provider not in _PROVIDER_PROBES and not is_hosted_provider_base(api_base):
                    secret = secret or NO_KEY
            if not secret:
                raise DomainError("billing.byok_empty_secret", status=400, provider=provider)
            if api_base and not (
                provider == "openrouter"
                and canonical_base(api_base) in {"https://openrouter.ai", "https://openrouter.ai/api/v1"}
            ):
                refuse_mapped_metadata(_pinned_address(api_base, settings.local_mode, label="custom provider endpoint"))
        except EndpointResolutionError:
            resolution_failed = True
        except ValueError as error:
            logger.warning("Custom provider endpoint validation failed: %s", error)
            raise DomainError("billing.byok_invalid_endpoint", status=400) from error
        cipher = self._cipher()
        ciphertext = cipher.encrypt(secret.encode("utf-8"))
        status = STATUS_UNVERIFIED if resolution_failed else self._probe(provider, secret, api_base)
        if status == STATUS_UNVERIFIED and keep_unverified and not resolution_failed:
            status = self._probe(provider, secret, api_base)
        # The app keeps only keys that the provider accepted; nothing is stored
        # for a rejected key or one the probe could not check.
        if status == STATUS_INVALID:
            raise DomainError("billing.byok_key_rejected", status=400, provider=provider)
        if status != STATUS_VERIFIED and not keep_unverified:
            # 502, as for an unreachable OpenRouter: the provider gave no
            # verdict, so the same key can succeed on a later try.
            raise DomainError("billing.byok_key_unverifiable", status=502, provider=provider)
        return secret, api_base, ciphertext, status

    def verify_key(self, username: str, key_ref: str) -> ProviderKeyView:
        """Re-run the verify probe against a stored key and persist the verdict.

        Decrypts the stored secret in memory only for the duration of the probe,
        updates the stored status to the probe's verdict, and returns the masked
        view. Used to re-check a key that was saved while the provider was
        unreachable (status stuck at ``unverified``), and to re-confirm a working
        key on demand. A re-test never demotes a ``verified`` key for a mere
        outage: only a definitive rejection unseats it; an inconclusive probe
        leaves the prior verdict intact.

        Args:
            username: Account the key belongs to.
            key_ref: Id of the key, or a provider slug for its first active key.

        Returns:
            The masked view carrying the fresh verification status.

        Raises:
            DomainError: 404 when no such key is stored, also when it is deleted
                during the probe; 503 when the vault key is unconfigured.
        """
        cipher = self._cipher()
        with Session(self._engine) as session:
            row = self._key_row(session, username, key_ref)
            if row is None:
                raise DomainError("billing.byok_key_not_found", status=404, provider=key_ref)
            provider = row.provider
            try:
                secret = cipher.decrypt(row.secret_ciphertext).decode("utf-8")
            except InvalidToken as exc:
                # The stored ciphertext can't be decrypted with the current vault
                # key (the key was rotated out from under the row). Mark it invalid
                # so the UI prompts a re-entry rather than wedging on a dead probe.
                row.status = STATUS_INVALID
                row.updated_at = datetime.now(UTC)
                session.commit()
                raise DomainError("billing.byok_key_undecryptable", status=409, provider=provider) from exc
            key_id, ciphertext, api_base = row.id, row.secret_ciphertext, row.api_base
        probe_status = self._probe(provider, secret, api_base)
        with Session(self._engine) as session:
            # The probe runs with no open session. The lock and the ciphertext
            # check stop this verdict from landing on a key that was deleted or
            # got a new secret during the probe.
            row = self._owned_row(session, username, key_id, lock=True)
            if row.secret_ciphertext != ciphertext:
                return _row_view(row)
            # A manual re-test must never demote a working key for a mere outage:
            # only a definitive rejection (401/403 -> invalid) unseats a verified
            # key; an inconclusive probe leaves the prior verdict intact.
            if probe_status == STATUS_UNVERIFIED and row.status == STATUS_VERIFIED:
                probe_status = STATUS_VERIFIED
            row.status = probe_status
            row.updated_at = datetime.now(UTC)
            view = _row_view(row)
            session.commit()
        return view

    def remove_key(self, username: str, key_ref: str) -> None:
        """Forget one stored key.

        The row stays with ``deleted_at`` set and its ciphertext wiped, so the
        secret is gone and the key is never listed or used again. A no-op when
        no such key is stored, so the call is idempotent. Requires no vault key
        (it never decrypts), so a key can be removed even on a deploy whose
        vault key was lost.

        Args:
            username: Account the key belongs to.
            key_ref: Id of the key, or a provider slug for its first active key.
        """
        with Session(self._engine) as session:
            row = self._key_row(session, username, key_ref)
            if row is None:
                return
            now = datetime.now(UTC)
            row.deleted_at = now
            row.secret_ciphertext = b""
            # Code from before SKY-958 has no deleted_at and prefers a verified
            # key. During a deploy it still runs, so it must not pick this row.
            row.status = STATUS_INVALID
            # The preflight fingerprint reads updated_at, so a deleted key makes
            # a saved preflight stale.
            row.updated_at = now
            session.commit()

    def resolve_connection(
        self, username: str, provider: str, model: str | None = None, *, verified_only: bool = False
    ) -> ResolvedConnection | None:
        """Decrypt the account's best connection for a provider, for the run path.

        Picks the first enabled key by ``sort_order`` and decrypts it in memory
        only. Disabled and deleted keys are never used. The result's ``plan``
        holds every key the run may try, in order, and whether the managed route
        is allowed (SKY-959). The plan's other keys are always verified ones.
        The vault ignores stored fallback flags and allowed models lists, so
        every key takes part for every model. The stored account-wide BYOK
        only flag is not read. Used by the run pipeline (BYOK bridge) to authenticate a job against the user's own key and
        endpoint; never exposed through the HTTP surface.

        Args:
            username: Account the connection belongs to.
            provider: Provider slug whose connection is resolved.
            model: The model id the run sends, when known. Every key serves
                every model, so it does not change the result. Positional, so
                stand-in vaults that take ``*args`` still fit.
            verified_only: Require verification in the same database read that selects the key.

        Returns:
            The decrypted :class:`ResolvedConnection`, or ``None`` when the
            account has no eligible connection for the provider.

        Raises:
            DomainError: 503 when the vault key is unconfigured; 409 when the
                stored ciphertext can't be decrypted with the current vault key.
        """
        cipher = self._cipher()
        with Session(self._engine) as session:
            rows = [item for item in _active_rows(session, username, provider) if not item.disabled]
            row = _run_row(rows, verified_only=verified_only)
            if row is None:
                return None
            # A stored BYOK only flag (a mode Settings no longer offers) still
            # forbids the managed route, like required.
            managed = not any(item.is_required or item.is_byok_only or item.is_exclusive for item in rows)
            # Later keys must be verified whatever ``verified_only`` says, so a
            # run tries the same keys its preflight checked. Only the run key
            # keeps the caller's rule.
            members = [item for item in rows if item is row or item.status == STATUS_VERIFIED]
            stored = [(item.secret_ciphertext, item.api_base, dict(item.params or {})) for item in members]
            chosen = members.index(row)

        keys: list[ResolvedConnection] = []
        run: ResolvedConnection | None = None
        for position, (ciphertext, api_base, params) in enumerate(stored):
            try:
                secret = cipher.decrypt(ciphertext).decode("utf-8")
            except InvalidToken as exc:
                if position == chosen:
                    raise DomainError("billing.byok_key_undecryptable", status=409, provider=provider) from exc
                # A later key that the vault key cannot open only drops out of
                # the plan; the run key still works.
                logger.warning("Skipping an undecryptable %s key in the BYOK route plan", provider)
                continue
            connection = ResolvedConnection(
                provider=provider, secret=secret, api_base=api_base, params=safe_connection_params(params)
            )
            keys.append(connection)
            if position == chosen:
                run = connection
        if run is None:
            raise DomainError("billing.byok_key_undecryptable", status=409, provider=provider)
        plan = RoutePlan(keys=tuple(keys), fallbacks=(), managed=managed)
        return ResolvedConnection(
            provider=provider, secret=run.secret, api_base=run.api_base, params=run.params, plan=plan
        )

    def _probe(self, provider: str, secret: str, api_base: str | None = None) -> str:
        """Make one authenticated request to a provider and classify the verdict.

        A ``2xx`` response means the key works (:data:`STATUS_VERIFIED`); a
        ``401``/``403`` means the provider rejected it (:data:`STATUS_INVALID`).
        Any other status, a timeout, or a network error means the probe couldn't
        reach a verdict, so the status stays :data:`STATUS_UNVERIFIED` — the key
        is not condemned for an outage on the provider's side. A custom
        ``api_base`` is probed at ``{api_base}/models`` with OpenAI-compatible
        bearer authentication and a pinned destination.

        Args:
            provider: Provider slug.
            secret: The plaintext key to authenticate the probe with.
            api_base: Optional custom endpoint to probe instead of the provider's
                default. Canonical OpenRouter bases use the ``/key`` endpoint.

        Returns:
            One of :data:`STATUS_VERIFIED`, :data:`STATUS_INVALID`, or
            :data:`STATUS_UNVERIFIED`.
        """
        # HTTP headers carry printable ASCII only, so httpx cannot even send such a key.
        if not (secret.isascii() and secret.isprintable()):
            return STATUS_INVALID
        canonical_openrouter = False
        address = None
        try:
            if api_base:
                validate_custom_base(api_base)
                canonical_openrouter = provider == "openrouter" and canonical_base(api_base) in {
                    "https://openrouter.ai",
                    "https://openrouter.ai/api/v1",
                }
                if not canonical_openrouter:
                    address = refuse_mapped_metadata(
                        _pinned_address(api_base, settings.local_mode, label="custom provider endpoint")
                    )
        except EndpointResolutionError:
            return STATUS_UNVERIFIED
        except ValueError as error:
            logger.warning("Custom provider endpoint probe validation failed: %s", error)
            return STATUS_INVALID
        probe = _PROVIDER_PROBES.get(provider)
        if probe is not None:
            normalized_base = canonical_base(api_base) if api_base else ""
            if provider == "openrouter" and normalized_base in {
                "https://openrouter.ai",
                "https://openrouter.ai/api/v1",
            }:
                root = normalized_base if normalized_base.endswith("/v1") else normalized_base + "/api/v1"
                urls = [f"{root}/key"]
            elif provider == "deepseek" and (resolved := deepseek_base(api_base)):
                urls = [f"{resolved}/models" if api_base else probe["url"]]
            else:
                urls = self._model_probe_urls(api_base) if api_base else [probe["url"]]
            canonical_provider = provider in UPSTREAMS and normalized_base == canonical_base(
                UPSTREAMS[provider].base_url
            )
            if canonical_provider and not canonical_openrouter:
                upstream = UPSTREAMS[provider]
                headers = dict(upstream.extra_headers)
                if upstream.auth == "x-api-key":
                    headers["x-api-key"] = secret
                else:
                    headers["Authorization"] = f"Bearer {secret}"
            elif api_base and not canonical_openrouter:
                headers = {"Authorization": f"Bearer {secret}"}
            else:
                headers = {probe["header_name"]: probe["header_value"].format(secret=secret)}
                extra_name = probe.get("extra_header_name")
                if extra_name:
                    headers[extra_name] = probe["extra_header_value"]
        elif api_base:
            urls = self._model_probe_urls(api_base)
            headers = {"Authorization": f"Bearer {secret}"}
        else:
            return STATUS_UNVERIFIED
        for url in urls:
            try:
                if address is None:
                    response = httpx.get(url, headers=headers, timeout=_PROBE_TIMEOUT_SECONDS)
                else:
                    with httpx.Client(
                        transport=_PinnedTransport(api_base, address),
                        follow_redirects=False,
                        trust_env=False,
                        timeout=_PROBE_TIMEOUT_SECONDS,
                    ) as client:
                        response = client.get(url, headers=headers)
            except httpx.HTTPError:
                return STATUS_UNVERIFIED
            if response.is_success:
                return STATUS_VERIFIED
            if response.status_code in (401, 403):
                return STATUS_INVALID
        return STATUS_UNVERIFIED

    @staticmethod
    def _model_probe_urls(api_base: str) -> list[str]:
        """Return model-list probe URLs for an OpenAI-compatible API base.

        Args:
            api_base: User-supplied endpoint root or versioned API base.

        Returns:
            One or two candidate ``/models`` URLs in preferred order.
        """
        base = api_base.rstrip("/")
        if base.endswith("/v1"):
            return [f"{base}/models"]
        return [f"{base}/v1/models", f"{base}/models"]
