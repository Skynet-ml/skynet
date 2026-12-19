"""List the remote MCP servers a user can connect with one click.

Each preset is a public streamable-HTTP MCP endpoint. The user's own account
at the service pays for its tools. A user can also connect any other MCP
server by its URL.

A preset can name the settings that hold a pre-registered OAuth client
(SKY-1231). When the client id setting has a value, Skynet uses that client.
Otherwise it uses its client metadata document (CIMD) or dynamic client
registration, whichever the authorization server supports.

The data sources connect here too (SKY-1321): each one is the vendor's own
remote MCP server. A server with no dynamic client registration (GitHub,
BigQuery, Google Drive) needs the deployment's own OAuth app, so its preset
stays hidden until both client settings have a value.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class McpServerPreset:
    """One remote MCP server in the picker.

    ``client_id_setting`` and ``client_secret_setting`` are attribute names
    on ``core.config.settings``, never the values themselves.
    ``requires_client`` marks a server that offers no other OAuth client.
    """

    name: str
    title: str
    url: str
    client_id_setting: str | None = None
    client_secret_setting: str | None = None
    requires_client: bool = False


def _preset(name: str, title: str, url: str, *, requires_client: bool = False) -> McpServerPreset:
    """Build a preset whose pre-registered client lives in ``mcp_<name>_client_id`` and ``_secret``.

    Args:
        name: Preset and connector name.
        title: Name shown in the picker.
        url: MCP endpoint.
        requires_client: Whether the server works only with that pre-registered client.

    Returns:
        The preset.
    """
    return McpServerPreset(
        name, title, url, f"mcp_{name}_client_id", f"mcp_{name}_client_secret", requires_client=requires_client
    )


PRESETS: dict[str, McpServerPreset] = {
    preset.name: preset
    for preset in (
        _preset("linear", "Linear", "https://mcp.linear.app/mcp"),
        _preset("notion", "Notion", "https://mcp.notion.com/mcp"),
        _preset("sentry", "Sentry", "https://mcp.sentry.dev/mcp"),
        _preset("stripe", "Stripe", "https://mcp.stripe.com"),
        _preset("vercel", "Vercel", "https://mcp.vercel.com"),
        _preset("huggingface", "Hugging Face", "https://huggingface.co/mcp"),
        # Web search. Exa and Parallel serve these URLs with no sign-in, so
        # they connect at once; Tavily and Firecrawl sign in with OAuth. The
        # Firecrawl key URL (/v2/mcp) takes an API key, so the preset uses its
        # OAuth URL.
        McpServerPreset("exa", "Exa", "https://mcp.exa.ai/mcp"),
        McpServerPreset("tavily", "Tavily", "https://mcp.tavily.com/mcp"),
        McpServerPreset("parallel", "Parallel", "https://search.parallel.ai/mcp"),
        McpServerPreset("firecrawl", "Firecrawl", "https://mcp.firecrawl.dev/v2/mcp-oauth"),
        # Data sources (SKY-1321). Each URL is the vendor's documented remote
        # MCP server. These four register their client dynamically.
        McpServerPreset("kaggle", "Kaggle", "https://www.kaggle.com/mcp"),
        McpServerPreset("gitlab", "GitLab", "https://gitlab.com/api/v4/mcp"),
        McpServerPreset("supabase", "Supabase", "https://mcp.supabase.com/mcp"),
        McpServerPreset("langsmith", "LangSmith", "https://api.smith.langchain.com/mcp"),
        # GitHub and Google offer no dynamic client registration, so these
        # need the deployment's own OAuth apps.
        _preset("github", "GitHub", "https://api.githubcopilot.com/mcp/", requires_client=True),
        _preset("bigquery", "BigQuery", "https://bigquery.googleapis.com/mcp", requires_client=True),
        _preset("google_drive", "Google Drive", "https://drivemcp.googleapis.com/mcp/v1", requires_client=True),
    )
}

# These presets share their name with a dataset connector provider. One
# connection per provider serves both the remote tools and the dataset tools
# (SKY-1240 decision D1), so a connection from one of them also gets the
# dataset tools when the user linked that provider.
DATASET_PRESETS: frozenset[str] = frozenset({"notion", "huggingface"})

# The in-process dataset tools (core.connectors.dataset_mcp). They live here,
# in a leaf module, next to the presets that share them.
DATASET_TOOL_NAMES: tuple[str, str, str] = ("dataset_browse", "dataset_preview", "dataset_read")
# The tools only read the user's own data, so a link that the user makes runs
# them without a question, as Codex does for a readOnlyHint tool. A link made
# before SKY-1240 keeps the prompt mode, so no run gains unattended access
# silently. A mode the user set in Settings always wins.
DATASET_AUTO_APPROVALS: dict[str, str] = dict.fromkeys(DATASET_TOOL_NAMES, "auto")
