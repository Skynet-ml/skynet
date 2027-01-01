import { isPairedBrowser } from "./runtime-env";

/**
 * What belongs to the Skynet account of the owner, or sets up the owner's computer. T3's web app has none of it.
 * `test_paired_screens.py` checks that the backend refuses each of them to a paired browser.
 */
export const OWNER_ROUTES = [
  "/account",
  "/admin",
  "/agent-ide",
  "/agent/environments",
  "/agent/mods",
  "/agent/share",
  "/agent/shared-with-me",
  "/agent/skills",
  "/analytics",
  "/artifact-jobs",
  "/artifact-library",
  "/artifacts",
  "/auth/security",
  "/billing",
  "/blackbox",
  "/chat-schedules",
  "/continuous",
  "/dashboard",
  "/datasets",
  "/desktop",
  "/docs-agent",
  "/execution-budgets",
  "/feedback",
  "/format-code",
  "/hardening",
  "/local/chat-secrets",
  "/local/cli-auto-update",
  "/local/cli-mcp",
  "/local/cli-usage/",
  "/local/data-receiver",
  "/local/dictation",
  "/local/host-cli/antigravity",
  "/local/host-cli/providers/",
  "/local/hosted-link",
  "/local/mcp",
  "/local/notifications",
  "/local/pasted-secrets",
  "/local/plugins",
  "/local/skills-sync",
  "/local/skills/installed",
  "/local/upkeep",
  "/mcp",
  "/models/call-holds",
  "/notifications",
  "/oauth",
  "/optimizations/counts",
  "/optimizations/shared-with-me",
  "/optimizations/sidebar",
  "/optimizers",
  "/sandbox-providers",
  "/secrets",
  "/settings",
  "/share",
  "/shared-with-me",
  "/telemetry",
  "/transcribe",
  "/usage",
  "/users",
  "/wizard",
];

/**
 * Whether a route is one of the owner's. Of the connectors, a paired browser gets only the files of the computer, and
 * of the CLI usage only the report of the tokens, and of one CLI only its settings.
 */
export function isOwnerRoute(path: string): boolean {
  const route = path.split("?", 1)[0]!;
  if (/^\/connectors(\/|$)/.test(route)) return !route.startsWith("/connectors/local/");
  if (/^\/local\/cli-usage\/tokens(\/|$)/.test(route)) return false;
  if (/^\/local\/host-cli\/providers\/[^/]+\/settings$/.test(route)) return false;
  return OWNER_ROUTES.some((owner) => route === owner || route.startsWith(owner.endsWith("/") ? owner : `${owner}/`));
}

/**
 * The answer to a call that a paired browser does not make, or null when the call goes out.
 *
 * It is the refusal of the backend, so each caller handles it as such.
 */
export function ownerRefusal(path: string): Response | null {
  if (!isPairedBrowser() || !isOwnerRoute(path)) return null;
  const code = "local.not_available";
  return new Response(JSON.stringify({ error: code, code, params: {} }), {
    status: 403,
    headers: { "Content-Type": "application/json" },
  });
}
