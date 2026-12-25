/**
 * The hosted app's OAuth Client ID Metadata Document (CIMD), as JSON.
 *
 * It lists only the hosted callback. Firecrawl refuses `/oauth/client.json`,
 * which also lists the Mac app's loopback redirect. That document stays for
 * the sign-ins and the installed Mac apps that already use it.
 */

import { getServerRuntimeEnv } from "@/shared/lib/runtime-env";
import { getSiteUrl } from "@/shared/lib/site-config";

export function GET() {
  // The site URL, not `request.url`, for the reason in `oauth/client.json/route.ts`.
  const site = new URL(getSiteUrl());
  const api = getServerRuntimeEnv().apiUrl.replace(/\/+$/, "");
  return Response.json(
    {
      client_id: new URL("/oauth/web/client.json", site).href,
      client_name: "Skynet",
      client_uri: site.origin,
      redirect_uris: [`${api}/mcp/connections/callback`],
      grant_types: ["authorization_code", "refresh_token"],
      response_types: ["code"],
      token_endpoint_auth_method: "none",
    },
    { headers: { "Cache-Control": "public, max-age=3600" } },
  );
}
