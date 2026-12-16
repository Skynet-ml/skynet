/**
 * The Mac app's per-server OAuth Client ID Metadata Document (CIMD), as JSON.
 *
 * The Mac app signs in to a local MCP server through a loopback listener
 * (SKY-1237). When the authorization server does not send the RFC 9207 `iss`
 * parameter, the callback path names the server, so one sign-in cannot take
 * another server's answer. Codex uses the same per-callback document. The
 * callback id is a hash of the server URL, so the document holds no secret.
 */

import { getSiteUrl } from "@/shared/lib/site-config";

const CALLBACK_ID = /^[A-Za-z0-9_-]{12}$/;

export async function GET(_request: Request, { params }: { params: Promise<{ callbackId: string }> }) {
  const { callbackId } = await params;
  if (!CALLBACK_ID.test(callbackId)) {
    return new Response("Not found\n", { status: 404, headers: { "Content-Type": "text/plain; charset=utf-8" } });
  }
  const site = new URL(getSiteUrl());
  return Response.json(
    {
      client_id: new URL(`/oauth/${callbackId}/client.json`, site).href,
      client_name: "Skynet",
      client_uri: site.origin,
      redirect_uris: [`http://127.0.0.1/callback/${callbackId}`],
      grant_types: ["authorization_code", "refresh_token"],
      response_types: ["code"],
      token_endpoint_auth_method: "none",
    },
    { headers: { "Cache-Control": "public, max-age=3600" } },
  );
}
