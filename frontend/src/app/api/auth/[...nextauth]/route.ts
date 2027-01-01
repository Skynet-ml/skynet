import type { NextRequest } from "next/server";

import { handlers, pairedSession } from "@/shared/lib/auth";
import { isPairedRequest } from "@/shared/lib/proxy-route";

// next-auth's Credentials provider relies on Node-only APIs (`crypto`,
// `process.env` reads at runtime). Pin the runtime so a future Edge default
// doesn't quietly break the dev login path.
export const runtime = "nodejs";

export const { POST } = handlers;

export async function GET(request: NextRequest): Promise<Response> {
  // The proxy lets a paired browser read only the session.
  if (!isPairedRequest(request.headers)) return handlers.GET(request);
  const session = await pairedSession();
  // `null` says "signed out", so a backend that does not answer is an error.
  return Response.json(session, {
    status: session ? 200 : 503,
    headers: { "cache-control": "no-store" },
  });
}
