/** Privacy filters and bounded sampling shared by every Sentry runtime. */

interface SanitizableEvent {
  user?: unknown;
  request?: {
    url?: string;
    headers?: unknown;
    cookies?: unknown;
    data?: unknown;
  };
}

/** Remove user identity, request bodies, cookies, headers, and URL queries. */
export function scrubSentryEvent<T extends SanitizableEvent>(event: T): T {
  event.user = undefined;
  if (event.request) {
    event.request.headers = undefined;
    event.request.cookies = undefined;
    event.request.data = undefined;
    if (event.request.url) {
      try {
        const url = new URL(event.request.url);
        event.request.url = `${url.origin}${url.pathname}`;
      } catch {
        event.request.url = event.request.url.split(/[?#]/, 1)[0];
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
  transaction?: string;
  spans?: SanitizableSpan[];
  breadcrumbs?: SanitizableBreadcrumb[];
  contexts?: { trace?: { data?: Record<string, unknown> } };
}

// Data keys that hold a URL or a path that can carry a query or fragment.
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

/** Return the text before the first ``?`` or ``#``. */
function withoutQuery(value: string): string {
  return value.split(/[?#]/, 1)[0] ?? "";
}

/** Remove queries and fragments from the URL fields of a breadcrumb or span. */
function scrubUrlData(data: Record<string, unknown> | undefined): void {
  if (!data) return;
  for (const key of URL_DATA_KEYS) {
    const value = data[key];
    if (typeof value === "string") data[key] = withoutQuery(value);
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
 * Apply the event scrub to a transaction, and remove URL queries and fragments
 * from its name, spans, breadcrumbs and trace data.
 */
export function scrubSentryTransaction<T extends SanitizableTransaction>(event: T): T {
  scrubSentryEvent(event);
  if (event.transaction) event.transaction = withoutQuery(event.transaction);
  for (const span of event.spans ?? []) {
    // An HTTP span description is "GET https://host/path?query".
    if (span.description) span.description = withoutQuery(span.description);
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
 * cannot change the events of its DOM recorder; see ``replayAllowedForUrl``.
 */
export function scrubReplayRecordingEvent<T extends SanitizableRecordingEvent>(event: T): T {
  const data = event.data as { tag?: unknown; payload?: unknown } | undefined;
  const payload = data?.payload as SanitizableSpan | undefined;
  if (!payload || typeof payload !== "object") return event;
  if (data?.tag === "performanceSpan") {
    if (typeof payload.description === "string") {
      payload.description = withoutQuery(payload.description);
    }
    scrubUrlData(payload.data);
  } else if (data?.tag === "breadcrumb") {
    scrubUrlData(payload.data);
  }
  return event;
}

/**
 * Say whether Session Replay may record this page load. Its DOM recorder
 * stores ``location.href`` as it is. A fragment with ``key=value`` parameters
 * can carry a secret (an MCP ``handle``, or ``oauth_code`` and ``oauth_state``),
 * so such a page load must not record at all.
 */
export function replayAllowedForUrl(hash: string): boolean {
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
    event.urls = event.urls.map((url: unknown) =>
      typeof url === "string" ? withoutQuery(url) : url,
    );
  }
  return event;
}

/** Parse an environment sample rate and clamp invalid values to five percent. */
export function sentryTraceSampleRate(raw: string | undefined): number {
  const parsed = Number(raw ?? "0.05");
  return Number.isFinite(parsed) && parsed >= 0 && parsed <= 1 ? parsed : 0.05;
}
