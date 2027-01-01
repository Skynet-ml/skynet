// The local desktop build signs in its single user with no credentials, so a
// web page that rebinds its own hostname to 127.0.0.1 could sign in and read
// the backend token. The rebound request still names that page in Host, so
// local mode serves only the loopback names it binds. The desktop app opens
// 127.0.0.1, and Next.js builds callback URLs with "localhost".
const LOOPBACK_NAMES = new Set(["127.0.0.1", "localhost"]);

/**
 * Whether local mode must refuse a request with this Host header.
 *
 * Hosted builds never set APP_LOCAL_MODE and refuse nothing. In local mode the
 * host must be a loopback name or the AUTH_URL host, on the AUTH_URL port.
 */
export function isRefusedLocalHost(
  host: string | null,
  env: Record<string, string | undefined> = process.env,
): boolean {
  if (env.APP_LOCAL_MODE !== "1") return false;
  let actual: URL;
  try {
    actual = new URL(`http://${host ?? ""}`);
  } catch {
    return true;
  }
  if (actual.username || actual.password || actual.pathname !== "/") return true;
  const authUrl = env.AUTH_URL ?? env.NEXTAUTH_URL;
  if (!authUrl) return !LOOPBACK_NAMES.has(actual.hostname);
  const expected = new URL(authUrl);
  if (actual.port !== expected.port) return true;
  return !LOOPBACK_NAMES.has(actual.hostname) && actual.hostname !== expected.hostname;
}

// Every app surface requires login — including ``/share/<token>``. A
// recipient must authenticate so the backend resolves them to the role the
// link grants (e.g. editor); a logged-out visitor bounces to /login and
// returns via callbackUrl. ``api/auth`` (NextAuth), ``api/email-signin``
// (emailed sign-in codes) and ``api/webauthn`` (passkey sign-in options) are
// excluded: all are hit by logged-out visitors, so
// guarding them would bounce the POSTs to /login and the flow would never
// complete. Terms and Privacy are public legal disclosures and must remain
// readable before someone creates an account. ``download`` is the public app
// installation page. ``docs`` (the public docs, their
// ``.md`` twins, ``docs-md`` and ``docs-search``) and ``llms.txt`` /
// ``llms-full.txt`` are public so readers, crawlers and language models can
// read them signed-out. ``optimizations`` is excluded
// because a public (Explore-corpus) run must be openable signed-out — the
// detail gate probes the anonymous public composite itself and bounces to
// /login only when the run turns out not to be public. ``api/version`` is
// read by the external uptime monitor, which never signs in.
// ``oauth/client.json`` is the OAuth client document that MCP authorization
// servers fetch with no session (SKY-1229); ``oauth/web/client.json`` is the
// hosted app's own copy. ``oauth/<callback id>/client.json``
// is the per-server copy that local MCP sign-in uses, as Codex does; the id is
// 12 base64url characters (SKY-1255). Every
// ``public/`` entry (``fonts``, ``brand``, ``licenses``, the notices and licenses files) is excluded
// too: signed-out pages load the bundled fonts, and a gated font request
// gets the /login HTML back instead of the woff2. ``sw.js`` (the web push
// service worker) is fetched by the browser itself on registration and
// update checks, and a /login redirect would fail its registration. The bare
// ``/`` (the leading ``$``) is public too: a signed-out visitor gets the
// landing page there and a signed-in one the dashboard (SKY-922).
// ``/new`` is public: it gives a prompt link to the desktop app.
export const AUTH_GATED_PATTERN =
  "/((?!$|download/?$|new/?$|login|terms|privacy|docs|blog|llms(?:-full)?\\.txt|optimizations|api/auth|api/email-signin|api/webauthn|api/version|oauth/(?:web/)?client\\.json$|oauth/[A-Za-z0-9_-]{12}/client\\.json$|_next/static|_next/image|fonts/|brand/|licenses/|THIRD_PARTY_NOTICES\\.txt|THIRD_PARTY_LICENSES\\.txt|favicon\\.png|favicon-dark\\.png|apple-icon\\.png|notification-icon\\.png|sw\\.js|robots\\.txt|sitemap\\.xml).*)";
const authGated = new RegExp(`^${AUTH_GATED_PATTERN}$`);

// Added by ads, social sites and newsletters; the app never reads them.
const TRACKING_PARAM = /^(?:utm_\w+|fbclid|gclid|msclkid|ref)$/;

/** Whether a search string has any parameter that is not campaign tracking. */
function hasAppQuery(search: string): boolean {
  return [...new URLSearchParams(search).keys()].some((key) => !TRACKING_PARAM.test(key));
}

/**
 * What the proxy does with a request: refuse it, pass it through, or run the
 * login gate. The local-mode Host check comes first, so it also covers the
 * routes that skip the login gate, such as ``/api/auth/*`` and ``/login``.
 */
export function proxyRoute(
  host: string | null,
  pathname: string,
  env: Record<string, string | undefined> = process.env,
  search = "",
): "refuse" | "pass" | "auth" {
  if (isRefusedLocalHost(host, env)) return "refuse";
  // The hosted "/" is the landing page. App and email links such as
  // "/?settings=…" need the login bounce to keep their callbackUrl; campaign
  // tracking parameters do not. The desktop app signs its one local user in on /login.
  if (pathname === "/" && (hasAppQuery(search) || env.APP_LOCAL_MODE === "1")) return "auth";
  return authGated.test(pathname) ? "auth" : "pass";
}

/** The header that the chat engine's gateway puts on each page request of a paired browser. */
export const PAIRED_HEADER = "x-skynet-paired";
/** The T3 scopes of its pairing. They only decide what the page shows. */
export const PAIRED_SCOPES_HEADER = "x-skynet-paired-scopes";

/**
 * Whether a request comes from a browser that used a pairing link.
 *
 * The header only takes rights away: a paired browser gets no login and no
 * backend token. So a local program that forges it gains nothing.
 */
export function isPairedRequest(
  headers: Pick<Headers, "has">,
  env: Record<string, string | undefined> = process.env,
): boolean {
  return env.APP_LOCAL_MODE === "1" && headers.has(PAIRED_HEADER);
}

// Pages of runs, datasets and the web account. A paired browser may not read their data.
const NOT_FOR_PAIRED = new Set([
  "", "explore", "submit", "datasets", "optimizations", "storage", "download", "desktop", "mcp", "share",
]);

/**
 * What the proxy does with the request of a paired browser. The gateway checked its session.
 *
 * Args:
 *   pathname: The path of the page.
 *
 * Returns:
 *   "home" (the chats) for the login page, which would give the browser the login of the local window, and
 *   for each page whose data it may not read; "refuse" for every route handler but the session; else "pass".
 */
export function pairedRoute(pathname: string): "refuse" | "pass" | "home" {
  const path = pathname.toLowerCase().replace(/\/+$/, "");
  // The UI strings are under /login, and every page loads them.
  if (path === "/login" || NOT_FOR_PAIRED.has(path.split("/")[1] ?? "")) return "home";
  if (path === "/api" || path.startsWith("/api/")) return path === "/api/auth/session" ? "pass" : "refuse";
  return "pass";
}
