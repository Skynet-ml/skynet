/**
 * The UI strings of one language, as a script that the browser can cache.
 *
 * The path is under `/login` because a signed-out page needs its strings too,
 * and the login gate lets `/login` through.
 */

import { isLocale } from "@/shared/lib/locale";
import { messagesScript } from "@/shared/lib/messages-script.server";

export async function GET(
  _request: Request,
  { params }: { params: Promise<{ locale: string; version: string }> },
) {
  const { locale, version } = await params;
  if (!isLocale(locale)) return new Response(null, { status: 404 });
  const script = messagesScript(locale);
  return new Response(script.body, {
    headers: {
      "Content-Type": "text/javascript; charset=utf-8",
      // During a deploy the page can come from another release. This release
      // then answers with its own strings, which must not stay in the cache.
      "Cache-Control":
        version === script.version ? "public, max-age=31536000, immutable" : "no-store",
    },
  });
}
