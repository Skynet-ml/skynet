/** Privacy filters and bounded sampling shared by every Sentry runtime. */

interface SanitizableEvent {
  user?: unknown;
  transaction?: string;
  request?: {
    url?: string;
    headers?: unknown;
    cookies?: unknown;
    data?: unknown;
  };
}

// A share link carries its secret token in the path: /share/<token>, also
// under /chat, /datasets and /artifacts (SKY-1243).
const SHARE_TOKEN_PATTERN = /\/share\/[^/?#\s]+/g;

/** Replace the token segment of every ``/share/<token>`` path with ``[token]``. */
function withoutShareToken(value: string): string {
  return value.replace(SHARE_TOKEN_PATTERN, "/share/[token]");
}

/** Return the text before the first ``?`` or ``#``, with share tokens replaced. */
function scrubUrl(value: string): string {
  return withoutShareToken(value.split(/[?#]/, 1)[0] ?? "");
}

/**
 * Remove user identity, request bodies, cookies, headers, URL queries, and
 * share tokens from the request URL and the transaction name.
 */
export function scrubSentryEvent<T extends SanitizableEvent>(event: T): T {
  event.user = undefined;
  if (event.transaction) event.transaction = scrubUrl(event.transaction);
  if (event.request) {
    event.request.headers = undefined;
    event.request.cookies = undefined;
    event.request.data = undefined;
    if (event.request.url) {
      try {
        const url = new URL(event.request.url);
        event.request.url = withoutShareToken(`${url.origin}${url.pathname}`);
      } catch {
        event.request.url = scrubUrl(event.request.url);
      }
    }
  }
  return event;
}

interface SanitizableBreadcrumb {
  data?: Record<string, unknown>;
}

interface SanitizableSpan {
  description?: string;
  data?: Record<string, unknown>;
}

interface SanitizableTransaction extends SanitizableEvent {
  spans?: SanitizableSpan[];
  breadcrumbs?: SanitizableBreadcrumb[];
  contexts?: { trace?: { data?: Record<string, unknown> } };
}

// Data keys that hold a URL or a path that can carry a query, a fragment or a
// share token.
const URL_DATA_KEYS = [
  "from",
  "to",
  "previous",
  "url",
  "http.url",
  "url.full",
  "http.target",
] as const;
// Data keys that hold only a query or a fragment.
const QUERY_DATA_KEYS = ["http.query", "url.query", "http.fragment", "url.fragment"] as const;

/** Remove queries, fragments and share tokens from the URL fields of a breadcrumb or span. */
function scrubUrlData(data: Record<string, unknown> | undefined): void {
  if (!data) return;
  for (const key of URL_DATA_KEYS) {
    const value = data[key];
    if (typeof value === "string") data[key] = scrubUrl(value);
  }
  for (const key of QUERY_DATA_KEYS) delete data[key];
}

/**
 * Remove URL queries and fragments from breadcrumb data. A navigation
 * breadcrumb records the address before and after a ``history.replaceState``,
 * so it can carry a one-time sign-in handle from the ``#handle=`` fragment.
 */
export function scrubSentryBreadcrumb<T extends SanitizableBreadcrumb>(breadcrumb: T): T {
  scrubUrlData(breadcrumb.data);
  return breadcrumb;
}

/**
 * Apply the event scrub to a transaction (it also scrubs the name), and remove
 * URL queries, fragments and share tokens from its spans, breadcrumbs and
 * trace data.
 */
export function scrubSentryTransaction<T extends SanitizableTransaction>(event: T): T {
  scrubSentryEvent(event);
  for (const span of event.spans ?? []) {
    // An HTTP span description is "GET https://host/path?query".
    if (span.description) span.description = scrubUrl(span.description);
    scrubUrlData(span.data);
  }
  for (const breadcrumb of event.breadcrumbs ?? []) scrubSentryBreadcrumb(breadcrumb);
  scrubUrlData(event.contexts?.trace?.data);
  return event;
}

interface SanitizableRecordingEvent {
  data?: unknown;
}

/**
 * Remove URL queries and fragments from a Session Replay custom event: a
 * performance span (its description is the URL) or a breadcrumb. Replay
 * cannot change the events of its DOM recorder; see ``replayAllowedForPage``.
 */
export function scrubReplayRecordingEvent<T extends SanitizableRecordingEvent>(event: T): T {
  const data = event.data as { tag?: unknown; payload?: unknown } | undefined;
  const payload = data?.payload as SanitizableSpan | undefined;
  if (!payload || typeof payload !== "object") return event;
  if (data?.tag === "performanceSpan") {
    if (typeof payload.description === "string") {
      payload.description = scrubUrl(payload.description);
    }
    scrubUrlData(payload.data);
  } else if (data?.tag === "breadcrumb") {
    scrubUrlData(payload.data);
  }
  return event;
}

/**
 * Say whether Session Replay may record this page load. Its DOM recorder
 * stores ``location.href`` as it is. A share page carries its token in the
 * path, and a fragment with ``key=value`` parameters can carry a secret (an
 * MCP ``handle``, or ``oauth_code`` and ``oauth_state``), so such a page load
 * must not record at all.
 */
export function replayAllowedForPage(pathname: string, hash: string): boolean {
  if (/\/share\//.test(pathname)) return false;
  return !hash
    .replace(/^#/, "")
    .split("&")
    .some((part) => part.includes("="));
}

interface SanitizableReplayEvent extends SanitizableEvent {
  type?: string;
  urls?: unknown;
}

/**
 * Remove URL queries and fragments from a Session Replay event (the envelope
 * item that lists the replay's URLs). It does not change other events.
 */
export function scrubReplayEvent<T extends SanitizableReplayEvent>(event: T): T {
  if (event.type !== "replay_event") return event;
  scrubSentryEvent(event);
  if (Array.isArray(event.urls)) {
    event.urls = event.urls.map((url: unknown) => (typeof url === "string" ? scrubUrl(url) : url));
  }
  return event;
}

/** Parse an environment sample rate and clamp invalid values to five percent. */
export function sentryTraceSampleRate(raw: string | undefined): number {
  const parsed = Number(raw ?? "0.05");
  return Number.isFinite(parsed) && parsed >= 0 && parsed <= 1 ? parsed : 0.05;
}
