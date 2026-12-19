"""Lookup table from provider name to connector module.

Every module here exposes ``PROVIDER``, ``verify_credentials``, ``browse``,
``preview`` and ``import_ref``; the OAuth-capable ones (GitHub, GitLab,
Bitbucket, Notion) additionally expose ``oauth_app``, ``oauth_available`` and
``fetch_account_label``. Hugging Face keeps its own module and routes.

Kaggle, Supabase, LangSmith, BigQuery and Google Drive connect as remote MCP
presets now (SKY-1321), so they have no module here. A stored credential or a
dataset row of a removed provider stays in the database unused.
"""

from __future__ import annotations

from types import ModuleType

from ..api.errors import DomainError
from ..config import settings
from . import (
    bitbucket,
    github,
    gitlab,
    langfuse,
    notion,
)

PROVIDERS: dict[str, ModuleType] = {
    github.PROVIDER: github,
    gitlab.PROVIDER: gitlab,
    bitbucket.PROVIDER: bitbucket,
    langfuse.PROVIDER: langfuse,
    notion.PROVIDER: notion,
}
OAUTH_PROVIDERS = frozenset(
    {
        github.PROVIDER,
        gitlab.PROVIDER,
        bitbucket.PROVIDER,
        notion.PROVIDER,
    }
)


def get_provider(name: str) -> ModuleType:
    """Resolve a provider module by name.

    Args:
        name: The provider slug from the URL.

    Returns:
        The module.

    Raises:
        DomainError: 404 for an unknown slug.
    """
    try:
        return PROVIDERS[name]
    except KeyError as exc:
        raise DomainError("connectors.unknown_provider", status=404, provider=name) from exc


def oauth_available(name: str) -> bool:
    """Report whether a provider offers an OAuth flow right now.

    Args:
        name: Provider slug.

    Returns:
        ``True`` only for configured OAuth providers.
    """
    return name in OAUTH_PROVIDERS and PROVIDERS[name].oauth_available()


def oauth_config_problems() -> list[str]:
    """List OAuth providers whose settings are only half filled in.

    A client id without its secret still shows the sign-in button, then fails at
    the token exchange, so the operator needs to hear about it at startup.

    Returns:
        One human-readable line per problem; empty when every provider is either
        fully configured or fully unset.
    """
    problems: list[str] = []
    for name in sorted(OAUTH_PROVIDERS):
        app = PROVIDERS[name].oauth_app()
        if app.client_id and not app.client_secret:
            problems.append(f"{name}: client id is set but the client secret is missing")
        elif app.client_secret and not app.client_id:
            problems.append(f"{name}: client secret is set but the client id is missing")
        elif app.client_id and settings.byok_vault_key is None:
            problems.append(f"{name}: client is set but BYOK_VAULT_KEY is not, so sign-in stays hidden")
    return problems
