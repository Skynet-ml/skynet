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
// stay. A separator is "/", a JSON-escaped "\/", or "%2F" encoded once or
// twice. This pattern has no nested or open-ended lookbehind, so it runs in
// linear time; shareTokenStartsPath checks the text before each match.
const SHARE_PATH_PATTERN = /(?:\\?\/|%(?:25)?2F)share(?:\\?\/|%(?:25)?2F)([A-Za-z0-9_-]+)/gi;
// The share page sends a clone to /submit?shareToken=<token>; a sign-in
// redirect can carry that link encoded once or twice.
const SHARE_TOKEN_PARAM_PATTERN =
  /((?:[?&]|%(?:25)?(?:3F|26))shareToken(?:=|%(?:25)?3D))[A-Za-z0-9_-]+/gi;
const SHARE_APP_PREFIX_AT_END =
  /(?:\/api(?:\/v\d+)?)?(?:\/(?:agent|artifact-library|artifacts|chat|datasets))?$/i;
// The checks look only this far back, so each match costs a fixed amount.
const SHARE_LOOKBACK = 96;
// Longer text is cut before the scrub, so one huge console message cannot
// stall the page.
const MAX_SCRUB_LENGTH = 100_000;

/**
 * Say whether a share path that follows ``before`` starts a path. It does at
 * the start of the text, after a character that cannot be in a path, or after
 * a URL authority (``https://host``) or a bare host (``host.com`` or
 * ``host:3000``), with an optional
 * app prefix such as ``/chat`` or ``/api/v1``. So an OS path such as
 * ``/usr/share/zoneinfo`` or ``src/app/(public)/share`` is not a share link.
 *
 * Args:
 *   before: The text before the match.
 *
 * Returns:
 *   True when the match is a share link.
 */
function shareTokenStartsPath(before: string): boolean {
  const rest = before
    .slice(-SHARE_LOOKBACK)
    .replace(/\\\//g, "/")
    .replace(/%(?:25)?2F/gi, "/")
    .replace(/%(?:25)?3A/gi, ":")
    .replace(SHARE_APP_PREFIX_AT_END, "")
    .replace(/\/+$/, "");
  if (rest === "" || !/[\w.~%)\\-]$/.test(rest)) return true;
  // Any URL authority, such as http://[::1]:3000 or http://my_host. The look
  // back is short, so this check stays cheap.
  if (/[A-Za-z][\w+.-]*:\/\/[^/\s?#]*$/.test(rest)) return true;
  const host = /[A-Za-z0-9.-]+(?::\d+)?$/.exec(rest);
  if (!host) return false;
  const lead = rest.slice(0, host.index);
  if (lead.endsWith("//")) return true;
  const leadIsBoundary = lead === "" || !/[\w.~%)\\/-]$/.test(lead);
  return leadIsBoundary && /[.:]/.test(host[0]);
}

/**
 * Replace the token of every share link, plain or encoded, and every
 * ``shareToken`` query value with ``[token]``.
 */
function withoutShareToken(value: string): string {
  const text = value.length > MAX_SCRUB_LENGTH ? value.slice(0, MAX_SCRUB_LENGTH) : value;
  return text
    .replace(SHARE_PATH_PATTERN, (match: string, token: string, offset: number) =>
      shareTokenStartsPath(text.slice(Math.max(0, offset - SHARE_LOOKBACK), offset))
        ? `${match.slice(0, match.length - token.length)}[token]`
        : match,
    )
    .replace(SHARE_TOKEN_PARAM_PATTERN, "$1[token]");
}

/** Return the text before the first ``?`` or ``#``, with share tokens replaced. */
function scrubUrl(value: string): string {
  return withoutShareToken(value.split(/[?#]/, 1)[0] ?? "");
}

// Replay normalizes console arguments to depth 7 inside two wrapper levels,
// so the scrub must reach deeper than that.
const MAX_SCRUB_DEPTH = 10;

/**
 * Say whether the scrub must leave an object as it is: a built-in type that
 * Sentry shows in another way, or a DOM node with its large React graph.
 */
function isOpaqueObject(value: object): boolean {
  return (
    value instanceof Date ||
    value instanceof Error ||
    value instanceof RegExp ||
    value instanceof Map ||
    value instanceof Set ||
    value instanceof WeakMap ||
    value instanceof WeakSet ||
    value instanceof Promise ||
    value instanceof ArrayBuffer ||
    ArrayBuffer.isView(value) ||
    (typeof Node !== "undefined" && value instanceof Node) ||
    (typeof window !== "undefined" && value === window)
  );
}

/**
 * Return ``value`` with share tokens replaced in every string, to a fixed
 * depth. It never changes its input: console breadcrumbs hold the caller's
 * own objects, which can be frozen. It copies only the objects on the path
 * to a changed string. A class instance becomes a plain object of its own
 * enumerable properties, and a ``URL`` becomes its scrubbed string. Built-in
 * types that Sentry shows in another way, and DOM nodes, stay as they are.
 *
 * Args:
 *   value: Any value.
 *   depth: The number of levels still to visit.
 *   ancestors: The objects above this one, to stop on a cycle.
 *
 * Returns:
 *   The same value when nothing changed, otherwise a scrubbed copy.
 */
function withoutShareTokensDeep<V>(
  value: V,
  depth = MAX_SCRUB_DEPTH,
  ancestors = new Set<object>(),
): V {
  if (typeof value === "string") return withoutShareToken(value) as V;
  if (depth <= 0 || !value || typeof value !== "object") return value;
  if (value instanceof URL) {
    const href = withoutShareToken(value.href);
    return (href === value.href ? value : href) as V;
  }
  if (isOpaqueObject(value)) return value;
  const isArray = Array.isArray(value);
  if (ancestors.has(value)) return "[Circular ~]" as V;
  ancestors.add(value);
  const source = value as Record<string, unknown>;
  let copy: Record<string, unknown> | undefined;
  for (const key of Object.keys(source)) {
    const next = withoutShareTokensDeep(source[key], depth - 1, ancestors);
    if (next === source[key]) continue;
    copy ??= isArray
      ? ([...(value as unknown[])] as unknown as Record<string, unknown>)
      : { ...source };
    copy[key] = next;
  }
  ancestors.delete(value);
  return (copy ?? value) as V;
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
  for (const key of ["logentry", "tags", "contexts", "extra"] as const) {
    if (event[key] !== undefined) event[key] = withoutShareTokensDeep(event[key]);
  }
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
 * Return a copy of breadcrumb or span data without queries and fragments in
 * its URL fields, and with share tokens replaced under every key.
 */
function scrubUrlData(data: Record<string, unknown>): Record<string, unknown> {
  const copy = { ...data };
  for (const key of URL_DATA_KEYS) {
    const value = copy[key];
    if (typeof value === "string") copy[key] = scrubUrl(value);
  }
  for (const key of QUERY_DATA_KEYS) delete copy[key];
  return withoutShareTokensDeep(copy);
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
  if (breadcrumb.data) breadcrumb.data = scrubUrlData(breadcrumb.data);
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
    if (span.data) span.data = scrubUrlData(span.data);
  }
  const trace = event.contexts?.trace;
  if (trace?.data) {
    event.contexts = { ...event.contexts, trace: { ...trace, data: scrubUrlData(trace.data) } };
  }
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
    if (payload.data) payload.data = scrubUrlData(payload.data);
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
  // The URL parser drops tabs and new lines and reads "\" as "/", so the
  // checks must see the text in the same way.
  const cleaned = href.replace(/[\t\r\n]/g, "");
  let url: URL;
  try {
    url = new URL(cleaned, "http://localhost");
  } catch {
    return false;
  }
  for (const text of [cleaned, url.pathname + url.search + url.hash]) {
    const decoded = decodeForCheck(text);
    if (decoded === null) return false;
    if (decoded.includes("/share/") || /[?&]sharetoken=/i.test(decoded)) return false;
  }
  for (const key of url.searchParams.keys()) {
    if (key.replace(/[\t\r\n]/g, "").toLowerCase() === "sharetoken") return false;
  }
  return !url.hash
    .replace(/^#/, "")
    .split("&")
    .some((part) => part.includes("="));
}

/**
 * Decode URL text up to 3 times, because a sign-in redirect can carry a
 * share link encoded once or twice. Then drop tabs and new lines and turn
 * backslashes into slashes.
 *
 * Args:
 *   text: The URL text.
 *
 * Returns:
 *   The normalized text, or null when the text does not decode.
 */
function decodeForCheck(text: string): string | null {
  let decoded = text;
  try {
    for (let round = 0; round < 3; round += 1) {
      const next = decodeURIComponent(decoded);
      if (next === decoded) break;
      decoded = next;
    }
  } catch {
    return null;
  }
  return decoded
    .replace(/[\t\r\n]/g, "")
    .replace(/\\\//g, "/")
    .replace(/\\/g, "/");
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

interface RouterTransitionSentry {
  getReplay: () => { stop: () => Promise<void> } | undefined;
  captureRouterTransitionStart: (href: string, navigationType: string) => void;
}

/**
 * Stop Replay before a route change into a URL it must not record, then
 * trace the route change. Next calls this for push, replace and back or
 * forward (``traverse``) navigation.
 *
 * Args:
 *   href: The target URL of the route change.
 *   navigationType: The Next navigation type.
 *   sentry: The Sentry functions to call.
 */
export function handleRouterTransitionStart(
  href: string,
  navigationType: string,
  sentry: RouterTransitionSentry,
): void {
  stopReplayForUrl(href, sentry.getReplay());
  sentry.captureRouterTransitionStart(href, navigationType);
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
