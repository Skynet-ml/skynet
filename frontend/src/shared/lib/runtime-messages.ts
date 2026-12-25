/**
 * Sync active-catalog resolution for `msg()`, across the RSC server/client
 * boundary — the message-catalog counterpart to `runtime-locale.ts`.
 *
 * `msg("some.key")` resolves a string from the *active* locale's catalog with no
 * argument, so the catalog has to be ambient. To ship only the active fallback
 * chain (not all locales), the catalog is delivered out of band rather than
 * statically imported into the client bundle. There are three reader contexts,
 * each fed from a single per-request catalog the root layout builds:
 *
 * - **Browser**: the `window.__APP_MESSAGES__` shim the layout injects before
 *   hydration, so module-scope `msg()` calls (resolved while the bundle evaluates,
 *   ahead of any React render) can find their strings. Mirrored in a module global
 *   and refreshed whenever navigation or Fast Refresh injects a newer catalog; a
 *   call made before the shim runs degrades transiently rather than freezing `{}`.
 * - **Server Components** (RSC graph): a per-request slot held by React's
 *   `cache()`, pinned once at the top of the root layout — race-free across
 *   concurrent requests.
 * - **SSR of client components** (the *client* module graph, where `window` is
 *   undefined and the `cache()` slot lives in the other graph and reads empty):
 *   a request-scoped `globalThis` value the layout publishes. Being process-wide
 *   it carries the same concurrency caveat as `clientLocale` — a mixed-locale
 *   render could briefly read another request's catalog — but the per-request
 *   window shim corrects the browser on hydration. This replaces threading the
 *   whole catalog through a `LocaleProvider` prop, which duplicated it in the
 *   serialized Flight payload.
 *
 * In production the shim is a separate script that the browser caches (see
 * `messages-script.server.ts`). In development `MessagesShim` renders it inline,
 * so an edited catalog reaches the page at once. The shim is a client component
 * that takes the locale as a prop, because a `<script>` in Server Component
 * output is serialized into the Flight payload as well as the HTML.
 *
 * The merge across the fallback chain happens once, server-side (see
 * `messages.server.ts`); the value here is already a flat, complete map.
 *
 * The window shim leaves out the server-only keys (`SERVER_ONLY_KEY_PREFIXES`):
 * the Terms and Privacy text renders only in Server Components, and it added
 * about 9 to 13 KB gzip to every HTML page (SKY-639).
 */

import { cache } from "react";

export type UiCatalog = Record<string, string>;

declare global {
  interface Window {
    __APP_MESSAGES__?: UiCatalog;
  }
  // Request-scoped catalog for SSR of client components (see module docstring).
  var __APP_REQUEST_MESSAGES__: UiCatalog | undefined;
  // Every catalog the layout has pinned, keyed by locale, for `MessagesShim`.
  var __APP_PUBLISHED_CATALOGS__: Record<string, UiCatalog> | undefined;
}

// Key prefixes left out of the page catalog: the legal page text (`LegalDocument`
// and the legal pages' metadata). Server Components resolve them; the in-app
// legal popup loads them on demand from `/legal-messages`.
export const SERVER_ONLY_KEY_PREFIXES = ["legal.terms.", "legal.privacy.", "legal.chrome."];

// Marks a backend i18n code (`tI18n`) in the catalog: some codes have the same
// name as a UI key but another text.
export const CODE_MESSAGE_PREFIX = "code:";

let clientMessages: UiCatalog | null = null;

// Keys `mergeClientMessages` added, so a newer dev catalog does not drop them.
let mergedMessages: UiCatalog = {};

// One browser copy for each pinned catalog object: the root layout and
// `generateMetadata` pin the same per-request catalog more than once.
const browserCatalogs = new WeakMap<UiCatalog, UiCatalog>();

/**
 * Return the part of a catalog that the browser needs.
 *
 * Args:
 *   catalog: The full active catalog.
 *
 * Returns:
 *   A copy of the catalog without the server-only keys.
 */
export function browserCatalog(catalog: UiCatalog): UiCatalog {
  let filtered = browserCatalogs.get(catalog);
  if (filtered === undefined) {
    filtered = Object.fromEntries(
      Object.entries(catalog).filter(([key]) => !SERVER_ONLY_KEY_PREFIXES.some((p) => key.startsWith(p))),
    );
    browserCatalogs.set(catalog, filtered);
  }
  return filtered;
}

// Lazily created so cache() is only ever invoked during a server render, never
// when this module loads in the client bundle. Mirrors runtime-locale.ts. The
// slot defaults to null (not {}) so the *client* graph's empty slot is
// distinguishable from a populated one and falls through to the request global.
let serverSlot: (() => { current: UiCatalog | null }) | null = null;

function getServerSlot(): { current: UiCatalog | null } {
  serverSlot ??= cache((): { current: UiCatalog | null } => ({ current: null }));
  return serverSlot();
}

/**
 * Pin the active catalog for the current server request. Call once at the top of
 * the root layout (and `generateMetadata`) before any descendant resolves a
 * message. Sets both the RSC-graph `cache()` slot (read by Server Components,
 * race-free) and the `globalThis` value SSR of client components reads, and
 * publishes the browser part of the catalog under its locale for `MessagesShim`,
 * which only development renders.
 */
export function setServerMessages(catalog: UiCatalog, locale: string): void {
  getServerSlot().current = catalog;
  globalThis.__APP_REQUEST_MESSAGES__ = catalog;
  if (process.env.NODE_ENV === "production") return;
  (globalThis.__APP_PUBLISHED_CATALOGS__ ??= {})[locale] = browserCatalog(catalog);
}

/**
 * Catalog the layout pinned for `locale`, for SSR of the window shim. Empty
 * until the root layout of a request in that locale has run.
 */
export function getPublishedCatalog(locale: string): UiCatalog {
  return globalThis.__APP_PUBLISHED_CATALOGS__?.[locale] ?? {};
}

/**
 * Resolve the catalog every `msg()` call should read from.
 *
 * Branches by bundle, exactly like `getActiveLocale()`: when `window` is
 * undefined, use the per-request server slot (populated in the RSC graph) or
 * the request `globalThis` SSR fallback. In the browser, adopt the current
 * injected `window.__APP_MESSAGES__` object whenever it changes.
 */
export function getActiveMessages(): UiCatalog {
  if (typeof window === "undefined") {
    const slot = getServerSlot().current;
    if (slot !== null) return slot;
    return globalThis.__APP_REQUEST_MESSAGES__ ?? {};
  }
  // The beforeInteractive shim can execute *after* a module chunk has already
  // run a module-scope msg() — the webpack prod build orders some chunk <script>s
  // ahead of the inline shim, so window.__APP_MESSAGES__ is still undefined at
  // that first call. Caching {} here would then freeze every later lookup to its
  // raw key across the whole app. Only cache once the shim has populated the
  // global; until then degrade transiently so the first post-hydration read
  // recovers the real catalog.
  const injected = window.__APP_MESSAGES__;
  if (injected !== undefined && injected !== clientMessages) clientMessages = injected;
  return clientMessages ?? {};
}

/**
 * Install a newer browser catalog in development, where the inline shim ran
 * only on the first page load. `getActiveMessages()` adopts it on the next read.
 * The keys that `mergeClientMessages` added stay.
 *
 * Args:
 *   catalog: The current browser catalog from the server.
 */
export function adoptDevMessages(catalog: UiCatalog): void {
  if (typeof window !== "undefined") window.__APP_MESSAGES__ = { ...mergedMessages, ...catalog };
}

/**
 * Add keys to the browser catalog, for strings the page catalog leaves out.
 * `getActiveMessages()` adopts the new object on the next read.
 *
 * Args:
 *   extra: The keys to add.
 */
export function mergeClientMessages(extra: UiCatalog): void {
  if (typeof window === "undefined") return;
  mergedMessages = { ...mergedMessages, ...extra };
  window.__APP_MESSAGES__ = { ...window.__APP_MESSAGES__, ...extra };
}

/**
 * Inline `<script>` body that sets `window.__APP_MESSAGES__` before
 * hydration. Unlike the locale shim, the catalog carries arbitrary user-facing
 * copy, so `<` is escaped to `<` to keep a value from closing the
 * surrounding `<script>` (same guard the JSON-LD block uses).
 */
export function serializeMessages(catalog: UiCatalog): string {
  return `window.__APP_MESSAGES__=${JSON.stringify(catalog).replace(/</g, "\\u003c")};`;
}
