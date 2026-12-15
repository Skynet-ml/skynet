/** Privacy filters and bounded sampling shared by every Sentry runtime. */

interface SanitizableStackFrame {
  filename?: string;
  abs_path?: string;
}

interface SanitizableEvent {
  user?: unknown;
  message?: unknown;
  logentry?: unknown;
  transaction?: string;
  tags?: unknown;
  contexts?: unknown;
  extra?: unknown;
  exception?: {
    values?: Array<{ value?: string; stacktrace?: { frames?: SanitizableStackFrame[] } }>;
  };
  breadcrumbs?: SanitizableBreadcrumb[];
  request?: {
    url?: string;
    query_string?: unknown;
    headers?: unknown;
    cookies?: unknown;
    data?: unknown;
  };
}

// A share link carries its secret token in the path: /share/<token>, also
// under /chat, /datasets, /artifacts and the API routes (SKY-1243). The
// backend makes tokens with secrets.token_urlsafe, so a token ends at the
// first character outside [A-Za-z0-9_-] and quotes or brackets around it
// stay. A separator is "/" or its percent-encoded form "%2F".
const SHARE_SEPARATOR = "(?:/|%2F)";
const SHARE_PATH_PREFIX =
  `(?:${SHARE_SEPARATOR}api(?:${SHARE_SEPARATOR}v\\d+)?)?` +
  `(?:${SHARE_SEPARATOR}(?:agent|artifact-library|artifacts|chat|datasets))?`;
// The share path must start a path: at the start of the text, after a
// character that cannot be part of a path, or right after a URL host. So an
// OS path such as /usr/share/zoneinfo/UTC stays as it is.
const SHARE_PATH_START = "(?<=^|[^\\w./%-]|[A-Za-z][\\w+.-]*://[^/\\s?#]+|%3A%2F%2F[^/%\\s?#]+)";
const SHARE_TOKEN_PATTERN = new RegExp(
  `${SHARE_PATH_START}(${SHARE_PATH_PREFIX}${SHARE_SEPARATOR}share${SHARE_SEPARATOR})[A-Za-z0-9_-]+`,
  "gi",
);
// The share page sends a clone to /submit?shareToken=<token>.
const SHARE_TOKEN_PARAM_PATTERN = /([?&]shareToken=)[A-Za-z0-9_%-]+/gi;

/**
 * Replace the token of every share path, plain or percent-encoded, and every
 * ``shareToken`` query value with ``[token]``.
 */
function withoutShareToken(value: string): string {
  return value
    .replace(SHARE_TOKEN_PATTERN, "$1[token]")
    .replace(SHARE_TOKEN_PARAM_PATTERN, "$1[token]");
}

/** Return the text before the first ``?`` or ``#``, with share tokens replaced. */
function scrubUrl(value: string): string {
  return withoutShareToken(value.split(/[?#]/, 1)[0] ?? "");
}

/**
 * Replace share tokens in every string inside ``value``, to a fixed depth.
 *
 * Args:
 *   value: A string, an array, or a plain object.
 *   depth: The number of levels still to visit.
 *
 * Returns:
 *   The value with its strings scrubbed. Objects and arrays change in place.
 */
function withoutShareTokensDeep(value: unknown, depth = 6): unknown {
  if (typeof value === "string") return withoutShareToken(value);
  if (depth <= 0 || !value || typeof value !== "object") return value;
  const record = value as Record<string, unknown>;
  for (const key of Object.keys(record)) {
    const next = withoutShareTokensDeep(record[key], depth - 1);
    // Write only a changed string, so a read-only value that holds no token
    // stays untouched.
    if (next !== record[key]) record[key] = next;
  }
  return value;
}

/**
 * Replace a share token in the web URL of a stack frame. A frame of an inline
 * script names the page URL. Only a changed URL loses its query, so the query
 * of a script chunk URL stays for source map lookup.
 */
function scrubStackFrame(frame: SanitizableStackFrame): void {
  for (const key of ["filename", "abs_path"] as const) {
    const value = frame[key];
    if (typeof value !== "string" || !/^https?:\/\//i.test(value)) continue;
    if (withoutShareToken(value) !== value) frame[key] = scrubUrl(value);
  }
}

/**
 * Remove user identity, request bodies, cookies, headers and URL queries, and
 * replace share tokens in the request URL, the transaction name, the message,
 * the log entry, tags, contexts, extra data, exceptions and breadcrumbs.
 */
export function scrubSentryEvent<T extends SanitizableEvent>(event: T): T {
  event.user = undefined;
  if (event.transaction) event.transaction = scrubUrl(event.transaction);
  if (typeof event.message === "string") event.message = withoutShareToken(event.message);
  withoutShareTokensDeep(event.logentry);
  withoutShareTokensDeep(event.tags);
  withoutShareTokensDeep(event.contexts);
  withoutShareTokensDeep(event.extra);
  for (const exception of event.exception?.values ?? []) {
    if (typeof exception.value === "string") {
      exception.value = withoutShareToken(exception.value);
    }
    for (const frame of exception.stacktrace?.frames ?? []) scrubStackFrame(frame);
  }
  for (const breadcrumb of event.breadcrumbs ?? []) scrubSentryBreadcrumb(breadcrumb);
  if (event.request) {
    // The server request data integration adds the raw query, which can hold
    // a sign-in redirect to a share path.
    event.request.query_string = undefined;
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
  message?: string;
  data?: Record<string, unknown>;
}

interface SanitizableSpan {
  description?: string;
  data?: Record<string, unknown>;
}

interface SanitizableTransaction extends SanitizableEvent {
  spans?: SanitizableSpan[];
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
  "url.path",
  "http.path",
  "http.target",
] as const;
// Data keys that hold only a query or a fragment.
const QUERY_DATA_KEYS = ["http.query", "url.query", "http.fragment", "url.fragment"] as const;

/**
 * Remove queries and fragments from the URL fields of a breadcrumb or span,
 * and replace share tokens in all of its data, whatever the key.
 */
function scrubUrlData(data: Record<string, unknown> | undefined): void {
  if (!data) return;
  for (const key of URL_DATA_KEYS) {
    const value = data[key];
    if (typeof value === "string") data[key] = scrubUrl(value);
  }
  for (const key of QUERY_DATA_KEYS) delete data[key];
  withoutShareTokensDeep(data);
}

/**
 * Remove URL queries and fragments from breadcrumb data. A navigation
 * breadcrumb records the address before and after a ``history.replaceState``,
 * so it can carry a one-time sign-in handle from the ``#handle=`` fragment.
 */
export function scrubSentryBreadcrumb<T extends SanitizableBreadcrumb>(breadcrumb: T): T {
  if (typeof breadcrumb.message === "string") {
    breadcrumb.message = withoutShareToken(breadcrumb.message);
  }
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
      payload.description = scrubUrl(payload.description);
    }
    scrubUrlData(payload.data);
  } else if (data?.tag === "breadcrumb") {
    scrubSentryBreadcrumb(payload as SanitizableBreadcrumb);
  }
  return event;
}

/**
 * Say whether Session Replay may record at this URL. Its DOM recorder stores
 * ``location.href`` as it is, and nothing can scrub it. So Replay must not
 * record a share page (its token is in the path), a URL whose query or
 * fragment holds a share path (a sign-in ``next`` redirect), a query with a
 * ``shareToken`` key (the clone link of a share page), or a fragment
 * with ``key=value`` parameters (an MCP ``handle``, or ``oauth_code`` and
 * ``oauth_state``).
 *
 * Args:
 *   href: An absolute URL, or a path relative to the site.
 *
 * Returns:
 *   False when Replay must not record at this URL.
 */
export function replayAllowedForUrl(href: string): boolean {
  let url: URL;
  let decoded: string;
  try {
    url = new URL(href, "http://localhost");
    decoded = decodeURIComponent(url.pathname + url.search + url.hash);
  } catch {
    return false;
  }
  if (decoded.includes("/share/")) return false;
  for (const key of url.searchParams.keys()) {
    if (key.toLowerCase() === "sharetoken") return false;
  }
  return !url.hash
    .replace(/^#/, "")
    .split("&")
    .some((part) => part.includes("="));
}

/**
 * Stop Session Replay before a route change into a URL it must not record.
 * A stopped Replay drops its buffer and stays off until the next page load.
 *
 * Args:
 *   href: The target URL of the route change.
 *   replay: The running Replay integration, if any.
 */
export function stopReplayForUrl(
  href: string,
  replay: { stop: () => Promise<void> } | undefined,
): void {
  if (replay && !replayAllowedForUrl(href)) void replay.stop();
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
