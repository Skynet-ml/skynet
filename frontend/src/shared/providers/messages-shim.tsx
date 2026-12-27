"use client";

import type { Locale } from "@/shared/lib/locale";
import { adoptDevMessages, getPublishedCatalog, serializeMessages, type UiCatalog } from "@/shared/lib/runtime-messages";

/**
 * Inline `window.__APP_MESSAGES__` shim, in development only. In production the
 * layout links a script that the browser caches (`messages-script.server.ts`).
 *
 * The inline script runs only on the first page load, so without `devCatalog`
 * an open window keeps the catalog it loaded with, and a string added later
 * shows as its raw key. With it, each server refresh (a catalog edit, Fast
 * Refresh) brings the current catalog.
 *
 * Args:
 *   locale: Locale resolved server-side for this request.
 *   devCatalog: The current browser catalog.
 */
export function MessagesShim({ locale, devCatalog }: { locale: Locale; devCatalog: UiCatalog }) {
  adoptDevMessages(devCatalog);
  const catalog =
    typeof window === "undefined" ? getPublishedCatalog(locale) : (window.__APP_MESSAGES__ ?? {});
  return (
    <script
      id="app-messages"
      suppressHydrationWarning
      dangerouslySetInnerHTML={{ __html: serializeMessages(catalog) }}
    />
  );
}
