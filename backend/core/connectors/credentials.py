"""Load a dataset connector credential, with a fresh OAuth token.

This module is a leaf, so the connectors router, the agent tools and the
in-process dataset MCP server (SKY-1240) can all load a credential without an
import cycle through the API routers.
"""

from __future__ import annotations

from ..api.errors import DomainError
from ..local import connector_relay
from . import oauth as generic_oauth
from . import registry
from .transport import label
from .vault import ConnectorSecret, ConnectorVault


def connector_secret(vault: ConnectorVault, username: str, provider: str) -> ConnectorSecret:
    """Load an account's credential for a generic provider, refreshing OAuth tokens.

    Args:
        vault: Encrypted connector credential store.
        username: The account owner.
        provider: Provider slug.

    Returns:
        The decrypted credential.

    Raises:
        DomainError: 404 for an unknown provider; 409 when unlinked or
            the OAuth grant expired.
    """
    module = registry.get_provider(provider)
    secret = vault.resolve(username, provider)
    if secret is None:
        raise DomainError("connectors.not_connected", status=409, provider=label(provider))
    if secret.auth_method == "oauth" or connector_relay.is_relay(secret):
        token = generic_oauth.current_oauth_token(module.oauth_app(), vault, username)
        # Provider code branches on "oauth"; a relayed token is the same kind of grant.
        secret = ConnectorSecret(
            access_token=token,
            refresh_token=secret.refresh_token,
            expires_at=secret.expires_at,
            auth_method="oauth",
            account_label=secret.account_label,
        )
    return secret
