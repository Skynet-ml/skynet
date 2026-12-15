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
// redirect can carry that link encoded once or twice. A query alone, such as
// an OpenTelemetry url.query value, starts with the parameter.
const SHARE_TOKEN_PARAM_PATTERN =
  /((?:^|[?&]|%(?:25)?(?:3F|26))shareToken(?:=|%(?:25)?3D))[A-Za-z0-9_-]+/gi;
const SHARE_APP_PREFIX_AT_END =
  /(?:\/api(?:\/v\d+)?)?(?:\/(?:agent|artifact-library|artifacts|chat|datasets))?$/i;
// The checks look only this far back, so each match costs a fixed amount.
const SHARE_LOOKBACK = 96;
// Longer text that can hold a share link is cut before the scrub, so one
// huge console message cannot stall the page.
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
  // Every share path and shareToken form contains "share", so other text
  // cannot change and passes through whole.
  if (!/share/i.test(value)) return value;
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

/**
 * Scrub a span description. An HTTP span description is a URL or a path,
 * with an optional method ("GET https://host/path?query"), so it loses its
 * query and fragment. Other text, such as a SQL query, keeps its ``?``.
 */
function scrubSpanDescription(value: string): string {
  return /^(?:[A-Z]+ )?(?:[A-Za-z][\w+.-]*:\/\/|\/)/.test(value)
    ? scrubUrl(value)
    : withoutShareToken(value);
}

// Replay normalizes console arguments to depth 7 inside two wrapper levels,
// so the scrub must reach deeper than that.
const MAX_SCRUB_DEPTH = 10;
// Only this many keys or items of one object are kept, as Sentry does.
const MAX_SCRUB_BREADTH = 1000;
const CIRCULAR = "[Circular ~]";
const TRUNCATED = "[Truncated ~]";
const UNREADABLE = "[Unreadable ~]";

type ScrubMemo = WeakMap<object, { depth: number; result: unknown }>;

/**
 * Say whether the scrub must leave an object as it is: a built-in type that
 * Sentry shows in another way, or a DOM node with its large React graph.
 */
function isOpaqueObject(value: object): boolean {
  return (
    value instanceof Date ||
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
 * enumerable properties, an ``Error`` becomes ``{name, message, stack}`` and
 * its own properties, a ``CustomEvent`` becomes ``{type, detail}``, and a
 * ``URL`` becomes its scrubbed string. Built-in types that Sentry shows in
 * another way, and DOM nodes, stay as they are. A property that throws on
 * read becomes ``[Unreadable ~]``.
 *
 * Args:
 *   value: Any value.
 *   depth: The number of levels still to visit.
 *   ancestors: The objects above this one, to stop on a cycle.
 *   memo: The result for each object seen, so a shared object is scrubbed
 *     once.
 *
 * Returns:
 *   The same value when nothing changed, otherwise a scrubbed copy.
 */
function withoutShareTokensDeep<V>(
  value: V,
  depth = MAX_SCRUB_DEPTH,
  ancestors = new Set<object>(),
  memo: ScrubMemo = new WeakMap(),
): V {
  if (typeof value === "string") return withoutShareToken(value) as V;
  if (depth <= 0 || !value || typeof value !== "object") return value;
  // A result from a shallower visit reached at least as deep, so it is safe.
  const cached = memo.get(value);
  if (cached && cached.depth >= depth) return cached.result as V;
  if (ancestors.has(value)) return CIRCULAR as V;
  ancestors.add(value);
  let result: unknown;
  try {
    result = scrubObject(value, depth, ancestors, memo);
  } catch {
    // A revoked Proxy throws on every type check.
    result = UNREADABLE;
  } finally {
    ancestors.delete(value);
  }
  memo.set(value, { depth, result });
  return result as V;
}

/**
 * Scrub one object for ``withoutShareTokensDeep``.
 *
 * Args:
 *   value: The object.
 *   depth: The number of levels still to visit, this one included.
 *   ancestors: The objects above this one, and this one.
 *   memo: The result for each object seen.
 *
 * Returns:
 *   The same object when nothing changed, otherwise a scrubbed copy.
 */
function scrubObject(
  value: object,
  depth: number,
  ancestors: Set<object>,
  memo: ScrubMemo,
): unknown {
  if (value instanceof URL) {
    const href = withoutShareToken(value.href);
    return href === value.href ? value : href;
  }
  if (value instanceof Error) {
    const keys = [...new Set(["name", "message", "stack", ...Object.keys(value)])];
    const { entries, changed } = scrubEntries(value, keys, depth, ancestors, memo);
    return changed ? Object.fromEntries(entries) : value;
  }
  if (typeof CustomEvent !== "undefined" && value instanceof CustomEvent) {
    const { entries, changed } = scrubEntries(value, ["detail"], depth, ancestors, memo);
    return changed ? { type: value.type, detail: entries[0]?.[1] } : value;
  }
  if (isOpaqueObject(value)) return value;
  const keys = Object.keys(value);
  const truncated = keys.length > MAX_SCRUB_BREADTH;
  const kept = truncated ? keys.slice(0, MAX_SCRUB_BREADTH) : keys;
  const { entries, changed } = scrubEntries(value, kept, depth, ancestors, memo);
  if (!changed && !truncated) return value;
  if (!Array.isArray(value)) {
    const copy = Object.fromEntries(entries);
    if (truncated) copy[TRUNCATED] = TRUNCATED;
    return copy;
  }
  const copy: unknown[] = [];
  for (const [key, next] of entries) (copy as unknown as Record<string, unknown>)[key] = next;
  if (truncated) copy.push(TRUNCATED);
  return copy;
}

/**
 * Read and scrub the given properties of an object. A property name with a
 * share token gets the scrubbed name; a name that is already in use gets a
 * ``~2``, ``~3`` suffix, so no value is lost.
 *
 * Args:
 *   source: The object.
 *   keys: The property names to read.
 *   depth: The number of levels still to visit, the object included.
 *   ancestors: The objects above the properties.
 *   memo: The result for each object seen.
 *
 * Returns:
 *   The scrubbed key and value pairs, and whether any key or value changed.
 */
function scrubEntries(
  source: object,
  keys: string[],
  depth: number,
  ancestors: Set<object>,
  memo: ScrubMemo,
): { entries: Array<[string, unknown]>; changed: boolean } {
  const entries: Array<[string, unknown]> = [];
  const names = new Set<string>();
  let changed = false;
  for (const key of keys) {
    const base = withoutShareToken(key);
    let name = base;
    for (let suffix = 2; names.has(name); suffix += 1) name = `${base}~${suffix}`;
    names.add(name);
    if (name !== key) changed = true;
    let original: unknown;
    try {
      original = (source as Record<string, unknown>)[key];
    } catch {
      entries.push([name, UNREADABLE]);
      changed = true;
      continue;
    }
    const next = withoutShareTokensDeep(original, depth - 1, ancestors, memo);
    if (next !== original) changed = true;
    entries.push([name, next]);
  }
  return { entries, changed };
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
  // The deep scrub runs first: it replaces a property that throws on read, so
  // the copy below cannot throw.
  const scrubbed: unknown = withoutShareTokensDeep(data);
  if (!scrubbed || typeof scrubbed !== "object") return {};
  const copy = { ...(scrubbed as Record<string, unknown>) };
  for (const key of URL_DATA_KEYS) {
    const value = copy[key];
    if (typeof value === "string") copy[key] = scrubUrl(value);
  }
  for (const key of QUERY_DATA_KEYS) delete copy[key];
  return copy;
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
 * Remove URL queries, fragments and share tokens from a span. A standalone
 * web vital span (INP, CLS, LCP) does not pass through
 * ``beforeSendTransaction``, and it names the route in ``data.transaction``.
 */
export function scrubSentrySpan<T extends SanitizableSpan>(span: T): T {
  const target: SanitizableSpan = span;
  if (target.description) target.description = scrubSpanDescription(target.description);
  if (target.data) {
    target.data = scrubUrlData(target.data);
    if (typeof target.data.transaction === "string") {
      target.data.transaction = scrubUrl(target.data.transaction);
    }
  }
  return span;
}

/**
 * Apply the event scrub to a transaction (it also scrubs the name), and remove
 * URL queries, fragments and share tokens from its spans, breadcrumbs and
 * trace data.
 */
export function scrubSentryTransaction<T extends SanitizableTransaction>(event: T): T {
  scrubSentryEvent(event);
  for (const span of event.spans ?? []) scrubSentrySpan(span);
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
      payload.description = scrubSpanDescription(payload.description);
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
    if (/\/share\//i.test(decoded) || /[?&]sharetoken=/i.test(decoded)) return false;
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
 * backslashes into slashes. A stray ``%`` or a bad UTF-8 sequence stays as
 * it is, so a URL such as ``/search?q=100%`` can still record.
 *
 * Args:
 *   text: The URL text.
 *
 * Returns:
 *   The normalized text.
 */
function decodeForCheck(text: string): string {
  let decoded = text;
  for (let round = 0; round < 3; round += 1) {
    const next = decoded.replace(/(?:%[0-9A-Fa-f]{2})+/g, (sequence) => {
      try {
        return decodeURIComponent(sequence);
      } catch {
        // Decode the ASCII bytes alone, so "%E0%2F" still shows its "/".
        return sequence.replace(/%([0-7][0-9A-Fa-f])/g, (_, hex: string) =>
          String.fromCharCode(Number.parseInt(hex, 16)),
        );
      }
    });
    if (next === decoded) break;
    decoded = next;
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
