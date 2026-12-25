/**
 * The page catalog as a script file that the browser can cache.
 *
 * The catalog is the largest part of a page's HTML, and the browser does not
 * cache the HTML. So the layout links a script whose URL holds a hash of the
 * catalog, and `/login/messages` serves it with a long cache time.
 *
 * SERVER-ONLY BY CONTRACT, like `messages.server.ts`.
 */

import { createHash } from "node:crypto";
import type { Locale } from "@/shared/lib/locale";
import { buildActiveCatalog } from "@/shared/lib/messages.server";
import { browserCatalog, serializeMessages } from "@/shared/lib/runtime-messages";

interface MessagesScript {
  body: string;
  version: string;
  src: string;
}

// A production catalog never changes while the server runs.
const scripts = new Map<Locale, MessagesScript>();

/**
 * Return the script that sets `window.__APP_MESSAGES__` for a locale.
 *
 * Args:
 *   locale: The page's locale.
 *
 * Returns:
 *   The script text, its content hash, and the URL that serves it.
 */
export function messagesScript(locale: Locale): MessagesScript {
  let script = scripts.get(locale);
  if (script === undefined) {
    const body = serializeMessages(browserCatalog(buildActiveCatalog(locale)));
    const version = createHash("sha256").update(body).digest("hex").slice(0, 16);
    script = { body, version, src: `/login/messages/${locale}/${version}` };
    scripts.set(locale, script);
  }
  return script;
}

/**
 * Inline `<script>` body that loads the catalog script again when its first
 * request failed. Without it, one lost request shows raw keys in the whole app.
 * `document.write` keeps the second script ahead of hydration, as the first is.
 */
export function messagesRetryScript(src: string): string {
  return `window.__APP_MESSAGES__||document.write('<script src="${src}?retry"><\\/script>');`;
}
