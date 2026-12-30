/**
 * The apps that can use a Skynet MCP server, and how each one takes it.
 *
 * The app list and the handoffs come from T3 Code (MIT),
 * apps/web/src/components/mcp/mcpApps.ts. Kept import-free so the Node unit
 * test can load it directly.
 */

export type McpServer = "optimization" | "cli";

export type McpAppId =
  | "claude-code"
  | "codex"
  | "claude"
  | "chatgpt"
  | "grok-bot"
  | "poke"
  | "muse"
  | "instinct"
  | "openclaw"
  | "hermes"
  | "other";

export interface McpApp {
  id: McpAppId;
  /** The app's own name; null for "Something else", which the dialog translates. */
  name: string | null;
  /** The ProviderLogo slug, or null for the neutral icon. */
  logo: string | null;
  /** Runs on its maker's servers, so it cannot reach an address on this Mac. */
  cloud: boolean;
}

export const MCP_APPS: readonly McpApp[] = [
  { id: "claude-code", name: "Claude Code", logo: "claude-code", cloud: false },
  { id: "codex", name: "Codex", logo: "codex-cli", cloud: false },
  { id: "claude", name: "Claude", logo: "anthropic", cloud: true },
  { id: "chatgpt", name: "ChatGPT", logo: "openai", cloud: true },
  { id: "grok-bot", name: "Grok Bot", logo: "xai", cloud: true },
  { id: "poke", name: "Poke", logo: null, cloud: true },
  { id: "muse", name: "Muse", logo: "muse", cloud: true },
  { id: "instinct", name: "Instinct", logo: null, cloud: true },
  { id: "openclaw", name: "OpenClaw", logo: null, cloud: false },
  { id: "hermes", name: "Hermes Agent", logo: null, cloud: false },
  { id: "other", name: null, logo: null, cloud: false },
];

/** The addresses of one server. `local` is null where there is no Mac app. */
export interface McpUrls {
  local: string | null;
  public: string | null;
}

/** The address to give an app. Null when the app cannot reach the server; a cloud app never gets a local one. */
export function mcpUrlFor(app: McpApp, urls: McpUrls): string | null {
  return app.cloud ? urls.public : (urls.local ?? urls.public);
}

export type McpHandoff =
  | { kind: "open"; link: string }
  | { kind: "copy"; text: string; link: string }
  | { kind: "commands"; commands: string[] }
  | { kind: "url"; text: string };

/** What the user does in `id` to connect it to the server at `url`. */
export function mcpHandoff(id: McpAppId, server: McpServer, url: string): McpHandoff {
  const name = server === "cli" ? "skynet-cli" : "skynet";
  const title = encodeURIComponent(server === "cli" ? "Skynet CLI" : "Skynet");
  const link = encodeURIComponent(url);
  switch (id) {
    case "claude-code":
      return {
        kind: "commands",
        commands: [`claude mcp add --transport http ${name} ${url}`, `claude mcp login ${name}`],
      };
    case "codex":
      return {
        kind: "commands",
        commands: [`codex mcp add ${name} --url ${url}`, `codex mcp login ${name}`],
      };
    case "openclaw":
      return {
        kind: "commands",
        commands: [
          "openclaw gateway stop",
          `openclaw mcp add ${name} --url ${url} --transport streamable-http --auth oauth`,
          `openclaw mcp login ${name}`,
          "openclaw gateway start",
        ],
      };
    case "hermes":
      return {
        kind: "commands",
        commands: [`hermes mcp add ${name} --url ${url} --auth oauth --connect-timeout 315`],
      };
    case "claude":
      return {
        kind: "open",
        link: `https://claude.ai/customize/connectors?modal=add-custom-connector&connectorName=${title}&connectorUrl=${link}`,
      };
    case "poke":
      return {
        kind: "open",
        link: `https://poke.com/integrations/new?name=${title}&url=${link}`,
      };
    case "chatgpt":
      return { kind: "copy", text: url, link: "https://chatgpt.com/plugins" };
    case "grok-bot":
      return {
        kind: "copy",
        text: `Add the MCP server ${url} and connect it.`,
        link: "https://x.ai/bot",
      };
    case "muse":
      return {
        kind: "copy",
        text: `Create a custom connector for the MCP server ${url}.`,
        link: "https://muse.ai",
      };
    case "instinct":
      return {
        kind: "copy",
        text: `Connect the MCP server ${url}.`,
        link: "https://app.instinct.com",
      };
    case "other":
      return { kind: "url", text: url };
  }
}
