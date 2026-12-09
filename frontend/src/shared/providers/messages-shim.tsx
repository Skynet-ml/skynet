"use client";

import type { Locale } from "@/shared/lib/locale";
import { adoptDevMessages, getPublishedCatalog, serializeMessages, type UiCatalog } from "@/shared/lib/runtime-messages";

/**
 * Inline `window.__APP_MESSAGES__` shim, rendered so the catalog reaches the
 * browser exactly once.
 *
 * A `<script>` emitted by the Server Component layout is serialized into the
 * RSC Flight payload as well as the HTML, so the ~300KB catalog shipped twice
 * per page. Rendering it from a client component whose only prop is the locale
 * keeps the Flight copy down to that prop: during SSR the catalog comes from
 * the per-locale registry the layout publishes, and during hydration from the
 * object the shim itself already installed, which serializes byte-identically.
 *
 * In development the layout also passes `devCatalog`. The inline script runs
 * only on the first page load, so without it an open window keeps the
 * catalog it loaded with, and a string added later shows as its raw key.
 * With it, each server refresh (a catalog edit, Fast Refresh) brings the
 * current catalog. Production leaves it out, so the Flight payload stays small.
 *
 * Args:
 *   locale: Locale resolved server-side for this request.
 *   devCatalog: The current browser catalog, in development only.
 */
export function MessagesShim({ locale, devCatalog }: { locale: Locale; devCatalog?: UiCatalog }) {
  if (devCatalog) adoptDevMessages(devCatalog);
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
