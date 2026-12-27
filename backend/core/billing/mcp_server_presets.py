"""List the remote MCP servers a user can connect with one click.

Each preset is a public streamable-HTTP MCP endpoint. The user's own account
at the service pays for its tools. A user can also connect any other MCP
server by its URL.

A preset can name the settings that hold a pre-registered OAuth client
(SKY-1231). When the client id setting has a value, Skynet uses that client.
Otherwise it registers a client dynamically, and uses its client metadata
document (CIMD) when the authorization server refuses the registration.

The data sources connect here too (SKY-1321): each one is the vendor's own
remote MCP server. A server that accepts only a client that its vendor knows
(``requires_client``, such as GitHub or Slack) needs the deployment's own OAuth
app, so its preset stays hidden until both client settings have a value.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class McpServerPreset:
    """One remote MCP server in the picker.

    ``client_id_setting`` and ``client_secret_setting`` are attribute names
    on ``core.config.settings``, never the values themselves.
    ``requires_client`` marks a server that offers no other OAuth client.
    ``category`` groups the directory. ``sign_in`` is false only for a server
    that serves its tools to everyone. Some servers answer ``initialize`` with
    no sign-in and refuse the tools later, so the probe alone cannot tell.
    """

    name: str
    title: str
    url: str
    category: str
    client_id_setting: str | None = None
    client_secret_setting: str | None = None
    requires_client: bool = False
    sign_in: bool = True


def _preset(name: str, title: str, url: str, category: str, *, requires_client: bool = False) -> McpServerPreset:
    """Build a preset whose pre-registered client lives in ``mcp_<name>_client_id`` and ``_secret``.

    Args:
        name: Preset and connector name.
        title: Name shown in the picker.
        url: MCP endpoint.
        category: Directory group.
        requires_client: Whether the server works only with that pre-registered client.

    Returns:
        The preset.
    """
    return McpServerPreset(
        name,
        title,
        url,
        category,
        f"mcp_{name}_client_id",
        f"mcp_{name}_client_secret",
        requires_client=requires_client,
    )


PRESETS: dict[str, McpServerPreset] = {
    preset.name: preset
    for preset in (
        _preset("linear", "Linear", "https://mcp.linear.app/mcp", "issues"),
        _preset("notion", "Notion", "https://mcp.notion.com/mcp", "docs"),
        _preset("sentry", "Sentry", "https://mcp.sentry.dev/mcp", "monitoring"),
        _preset("stripe", "Stripe", "https://mcp.stripe.com", "payments"),
        _preset("vercel", "Vercel", "https://mcp.vercel.com", "cloud"),
        _preset("huggingface", "Hugging Face", "https://huggingface.co/mcp", "ml"),
        # Web search. Exa serves this URL with no sign-in, so it connects at
        # once. Tavily and Firecrawl sign in with OAuth. The other Firecrawl URL
        # (/v2/mcp) offers no sign-in, so the preset uses the OAuth one.
        McpServerPreset("exa", "Exa", "https://mcp.exa.ai/mcp", "search", sign_in=False),
        McpServerPreset("tavily", "Tavily", "https://mcp.tavily.com/mcp", "search"),
        McpServerPreset("firecrawl", "Firecrawl", "https://mcp.firecrawl.dev/v2/mcp-oauth", "search"),
        # Data sources (SKY-1321). Each URL is the vendor's documented remote
        # MCP server. These four register their client dynamically.
        McpServerPreset("kaggle", "Kaggle", "https://www.kaggle.com/mcp", "ml"),
        McpServerPreset("gitlab", "GitLab", "https://gitlab.com/api/v4/mcp", "code"),
        McpServerPreset("supabase", "Supabase", "https://mcp.supabase.com/mcp", "data"),
        McpServerPreset("langsmith", "LangSmith", "https://api.smith.langchain.com/mcp", "ml"),
        # GitHub and Google offer no dynamic client registration, so these
        # need the deployment's own OAuth apps.
        _preset("github", "GitHub", "https://api.githubcopilot.com/mcp/", "code", requires_client=True),
        _preset("bigquery", "BigQuery", "https://bigquery.googleapis.com/mcp", "data", requires_client=True),
        _preset("google_drive", "Google Drive", "https://drivemcp.googleapis.com/mcp/v1", "docs", requires_client=True),
        # The vendors' own servers, from their public documentation and metadata.
        # Each signs in with OAuth and takes a client that Skynet brings itself.
        McpServerPreset("clickup", "ClickUp", "https://mcp.clickup.com/mcp", "issues"),
        McpServerPreset("shortcut", "Shortcut", "https://mcp.shortcut.com/mcp", "issues"),
        McpServerPreset("airtable", "Airtable", "https://mcp.airtable.com/mcp", "docs"),
        McpServerPreset("buildkite", "Buildkite", "https://mcp.buildkite.com/mcp", "code"),
        McpServerPreset("postman", "Postman", "https://mcp.postman.com/mcp", "code"),
        McpServerPreset("neon", "Neon", "https://mcp.neon.tech/mcp", "data"),
        McpServerPreset("planetscale", "PlanetScale", "https://mcp.pscale.dev/mcp/planetscale", "data"),
        McpServerPreset("prisma", "Prisma Postgres", "https://mcp.prisma.io/mcp", "data"),
        McpServerPreset("clickhouse", "ClickHouse Cloud", "https://mcp.clickhouse.cloud/mcp", "data"),
        McpServerPreset("motherduck", "MotherDuck", "https://api.motherduck.com/mcp", "data"),
        McpServerPreset("posthog", "PostHog", "https://mcp.posthog.com/mcp", "analytics"),
        McpServerPreset("amplitude", "Amplitude", "https://mcp.amplitude.com/mcp", "analytics"),
        McpServerPreset("mixpanel", "Mixpanel", "https://mcp.mixpanel.com/mcp", "analytics"),
        McpServerPreset("statsig", "Statsig", "https://api.statsig.com/v3/mcp", "analytics"),
        McpServerPreset("launchdarkly", "LaunchDarkly", "https://mcp.launchdarkly.com/mcp/launchdarkly", "analytics"),
        McpServerPreset("cloudflare", "Cloudflare", "https://mcp.cloudflare.com/mcp", "cloud"),
        McpServerPreset("netlify", "Netlify", "https://mcp.netlify.com/mcp", "cloud"),
        McpServerPreset("railway", "Railway", "https://mcp.railway.com", "cloud"),
        McpServerPreset("heroku", "Heroku", "https://mcp.heroku.com/mcp", "cloud"),
        McpServerPreset("datadog", "Datadog", "https://mcp.datadoghq.com/v1/mcp", "monitoring"),
        McpServerPreset("newrelic", "New Relic", "https://mcp.newrelic.com/mcp/", "monitoring"),
        McpServerPreset("honeycomb", "Honeycomb", "https://mcp.honeycomb.io/mcp", "monitoring"),
        McpServerPreset("grafana", "Grafana Cloud", "https://mcp.grafana.com/mcp", "monitoring"),
        McpServerPreset("axiom", "Axiom", "https://mcp.axiom.co/mcp", "monitoring"),
        McpServerPreset("betterstack", "Better Stack", "https://mcp.betterstack.com", "monitoring"),
        McpServerPreset("incident_io", "incident.io", "https://mcp.incident.io/mcp", "monitoring"),
        McpServerPreset("rootly", "Rootly", "https://mcp.rootly.com/mcp", "monitoring"),
        McpServerPreset("paddle", "Paddle", "https://mcp.paddle.com/mcp", "payments"),
        McpServerPreset("plaid", "Plaid Dashboard", "https://api.dashboard.plaid.com/mcp/", "payments"),
        McpServerPreset("apify", "Apify", "https://mcp.apify.com", "search"),
        McpServerPreset("braintrust", "Braintrust", "https://api.braintrust.dev/mcp", "ml"),
        McpServerPreset("opik", "Comet Opik", "https://www.comet.com/opik/api/v1/mcp", "ml"),
        McpServerPreset("miro", "Miro", "https://mcp.miro.com/", "design"),
        McpServerPreset("webflow", "Webflow", "https://mcp.webflow.com/mcp", "design"),
        McpServerPreset("wix", "Wix", "https://mcp.wix.com/mcp", "design"),
        McpServerPreset("attio", "Attio", "https://mcp.attio.com/mcp", "customers"),
        McpServerPreset("close", "Close", "https://mcp.close.com/mcp", "customers"),
        McpServerPreset("pylon", "Pylon", "https://mcp.usepylon.com", "customers"),
        McpServerPreset("plain", "Plain", "https://mcp.plain.com/mcp", "customers"),
        McpServerPreset("resend", "Resend", "https://mcp.resend.com/mcp", "communication"),
        McpServerPreset("granola", "Granola", "https://mcp.granola.ai/mcp", "communication"),
        McpServerPreset("fireflies", "Fireflies", "https://api.fireflies.ai/mcp", "communication"),
        # These serve public content to everyone, so they connect at once.
        McpServerPreset("parallel", "Parallel Search", "https://search.parallel.ai/mcp", "search", sign_in=False),
        McpServerPreset("jina", "Jina", "https://mcp.jina.ai/v1", "search", sign_in=False),
        McpServerPreset("context7", "Context7", "https://mcp.context7.com/mcp", "search", sign_in=False),
        McpServerPreset("deepwiki", "DeepWiki", "https://mcp.deepwiki.com/mcp", "search", sign_in=False),
        McpServerPreset(
            "microsoft_learn", "Microsoft Learn", "https://learn.microsoft.com/api/mcp", "search", sign_in=False
        ),
        McpServerPreset(
            "aws_knowledge", "AWS Knowledge", "https://knowledge-mcp.global.api.aws", "search", sign_in=False
        ),
        McpServerPreset(
            "cloudflare_docs", "Cloudflare Docs", "https://docs.mcp.cloudflare.com/mcp", "search", sign_in=False
        ),
        # These vendors accept only an OAuth app that they know or approved.
        _preset("asana", "Asana", "https://mcp.asana.com/v2/mcp", "issues", requires_client=True),
        _preset("slack", "Slack", "https://mcp.slack.com/mcp", "communication", requires_client=True),
        _preset("hubspot", "HubSpot", "https://mcp.hubspot.com", "customers", requires_client=True),
        _preset("box", "Box", "https://mcp.box.com", "docs", requires_client=True),
        _preset("dropbox", "Dropbox", "https://mcp.dropbox.com/mcp", "docs", requires_client=True),
        _preset("canva", "Canva", "https://mcp.canva.com/mcp", "design", requires_client=True),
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
