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

const BREADCRUMB_URL_KEYS = ["from", "to", "url"] as const;

/**
 * Remove URL queries and fragments from breadcrumb data. A navigation
 * breadcrumb records the address before and after a ``history.replaceState``,
 * so it can carry a one-time sign-in handle from the ``#handle=`` fragment.
 */
export function scrubSentryBreadcrumb<T extends SanitizableBreadcrumb>(breadcrumb: T): T {
  const data = breadcrumb.data;
  if (data) {
    for (const key of BREADCRUMB_URL_KEYS) {
      const value = data[key];
      if (typeof value === "string") data[key] = value.split(/[?#]/, 1)[0];
    }
  }
  return breadcrumb;
}

/** Parse an environment sample rate and clamp invalid values to five percent. */
export function sentryTraceSampleRate(raw: string | undefined): number {
  const parsed = Number(raw ?? "0.05");
  return Number.isFinite(parsed) && parsed >= 0 && parsed <= 1 ? parsed : 0.05;
}
