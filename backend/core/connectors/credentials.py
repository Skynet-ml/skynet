"""Load a dataset connector credential, with a fresh OAuth token.

This module is a leaf, so the connectors router, the agent tools and the
in-process dataset MCP server (SKY-1240) can all load a credential without an
import cycle through the API routers.
"""

from __future__ import annotations

from ..api.errors import DomainError
from ..config import settings
from . import oauth as generic_oauth
from . import registry
from .transport import label
from .vault import ConnectorSecret, ConnectorVault

# The repository hosts, named here because ``repo_hosts`` imports this module's callers.
_REPO_HOSTS = frozenset({"github", "gitlab", "bitbucket"})


def refuse_mac_repo_host(provider: str) -> None:
    """Stop a repository host token on the Mac, which reads repositories only with its own git (SKY-1265).

    Args:
        provider: The provider slug.

    Raises:
        DomainError: 409 ``connectors.mac_uses_git`` in ``local_mode`` for
            GitHub, GitLab and Bitbucket.
    """
    if settings.local_mode and provider in _REPO_HOSTS:
        raise DomainError("connectors.mac_uses_git", status=409, provider=label(provider))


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
            the OAuth grant expired, and as :func:`refuse_mac_repo_host`.
    """
    module = registry.get_provider(provider)
    refuse_mac_repo_host(provider)
    secret = vault.resolve(username, provider)
    if secret is None:
        raise DomainError("connectors.not_connected", status=409, provider=label(provider))
    if secret.auth_method == "oauth":
        token = generic_oauth.current_oauth_token(module.oauth_app(), vault, username)
        secret = ConnectorSecret(
            access_token=token,
            refresh_token=secret.refresh_token,
            expires_at=secret.expires_at,
            auth_method="oauth",
            account_label=secret.account_label,
        )
    return secret
