/**
 * The Skynet OAuth Client ID Metadata Document (CIMD), as JSON.
 *
 * MCP authorization servers that support CIMD fetch this URL and use it as
 * Skynet's `client_id`, so Skynet needs no dynamic client registration there
 * (SKY-1226). The document is public and holds no secret.
 *
 * `client_id` comes from the site URL, not from `request.url`: behind the
 * load balancer `request.url` names the server's internal bind address, and
 * the Host header is client input that a shared cache could store.
 */

import { getServerRuntimeEnv } from "@/shared/lib/runtime-env";
import { getSiteUrl } from "@/shared/lib/site-config";

export function GET() {
  const site = new URL(getSiteUrl());
  const api = getServerRuntimeEnv().apiUrl.replace(/\/+$/, "");
  return Response.json(
    {
      client_id: new URL("/oauth/client.json", site).href,
      client_name: "Skynet",
      client_uri: site.origin,
      // The Mac app's local MCP sign-in listens on 127.0.0.1 at a free port
      // (SKY-1237). RFC 8252 lets a loopback redirect use any port.
      redirect_uris: [`${api}/mcp/connections/callback`, "http://127.0.0.1/callback"],
      grant_types: ["authorization_code", "refresh_token"],
      response_types: ["code"],
      token_endpoint_auth_method: "none",
    },
    { headers: { "Cache-Control": "public, max-age=3600" } },
  );
}
