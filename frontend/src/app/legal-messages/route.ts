/**
 * The legal strings for the in-app legal popup, as JSON.
 *
 * The page catalog leaves these keys out to keep every page small (SKY-639),
 * so the popup loads them only when the user opens it. This is a GET route,
 * not a server action: Next.js refuses a server action POST when Origin does
 * not match Host, and the hosted proxy and the desktop app can differ there.
 */

import { DEFAULT_LOCALE, isLocale } from "@/shared/lib/locale";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { SERVER_ONLY_KEY_PREFIXES } from "@/shared/lib/runtime-messages";

export function GET(request: Request) {
  const value = new URL(request.url).searchParams.get("locale");
  const catalog = buildActiveCatalog(isLocale(value) ? value : DEFAULT_LOCALE);
  const legal = Object.fromEntries(
    Object.entries(catalog).filter(([key]) =>
      SERVER_ONLY_KEY_PREFIXES.some((prefix) => key.startsWith(prefix)),
    ),
  );
  return Response.json(legal, { headers: { "Cache-Control": "private, max-age=300" } });
}
