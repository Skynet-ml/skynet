import { redirect } from "next/navigation";
import type { NextRequest } from "next/server";

import { providerSignInStart } from "@/features/desktop-link";
import { signIn } from "@/shared/lib/auth";

// The server-side signIn reads Node-only auth config, as the [...nextauth] route does.
export const runtime = "nodejs";

/**
 * Start of the Mac app's "Continue with Google" or "Continue with GitHub".
 * The first answer is a redirect to the provider, with no Skynet page before
 * it. The provider returns to /desktop/link, which hands the code to the Mac
 * app. This path is outside the login gate, so a signed-out browser also goes
 * straight to the provider. A request that is not a valid provider-button
 * request goes to /desktop/link, which shows the error.
 */
export async function GET(request: NextRequest) {
  const params = request.nextUrl.searchParams;
  const start = providerSignInStart(params);
  if (!start) redirect(`/desktop/link?${params.toString()}`);
  return signIn(start.provider, { redirectTo: start.redirectTo }, start.authorizationParams);
}
