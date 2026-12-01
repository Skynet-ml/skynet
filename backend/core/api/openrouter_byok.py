"""Look up a caller's verified OpenRouter BYOK key for routes that call OpenRouter directly.

Dictation and the agentic IDE completions both run on the caller's own
OpenRouter key when the vault holds a verified one, and on the platform key
otherwise. This module holds the one lookup that both routes use. With the
account's BYOK only switch on, a call that no own key may carry is refused
instead (SKY-960).
"""

from __future__ import annotations

import logging
from typing import Any

from ..billing.byok_vault import ProviderKeyVault, account_byok_only
from ..billing.protected_credentials import _openrouter_endpoint
from ..config import settings
from .errors import DomainError

logger = logging.getLogger(__name__)

_PROVIDER = "openrouter"


def own_openrouter_key(engine: Any, username: str, model: str) -> str | None:
    """Return the caller's verified OpenRouter BYOK secret for a model, or None.

    Args:
        engine: SQLAlchemy engine backing the vault, or ``None``.
        username: The caller.
        model: The model id the call sends, as ``openrouter/<slug>``. Only a
            key whose allowed models include it may carry the call (SKY-960).

    Returns:
        The decrypted key when the caller has a verified OpenRouter connection
        that serves the model, that the vault can decrypt and that targets
        openrouter.ai itself; otherwise None, which routes the call to the
        platform key.

    Raises:
        DomainError: 400 ``billing.byok_only_managed_model`` when the account
            turned on BYOK only and no own key may carry the call, because the
            platform key would then pay for it.
    """
    secret = _verified_secret(engine, username, model)
    if secret is None and engine is not None and account_byok_only(engine, username):
        raise DomainError("billing.byok_only_managed_model", status=400, model=model)
    return secret


def _verified_secret(engine: Any, username: str, model: str) -> str | None:
    """Return the verified OpenRouter secret that serves a model, or None.

    Args:
        engine: SQLAlchemy engine backing the vault, or ``None``.
        username: The caller.
        model: The model id the call sends.

    Returns:
        The decrypted key, or None when no usable key serves the model.
    """
    # Without a vault key no stored secret can be decrypted, so skip the read.
    if engine is None or settings.byok_vault_key is None:
        return None
    try:
        # One read: ``verified_only`` filters in the same query that picks the key.
        connection = ProviderKeyVault(engine=engine).resolve_connection(username, _PROVIDER, model, verified_only=True)
    except DomainError as err:
        logger.warning("openrouter byok key unusable for %s: %s", username, err.code)
        return None
    # A connection with a custom base holds a credential for another host;
    # sending it to openrouter.ai would leak it.
    if connection is None or not _openrouter_endpoint(connection.api_base):
        return None
    return connection.secret
