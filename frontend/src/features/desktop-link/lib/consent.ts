/**
 * Request checks and the callback URL for the Mac app's browser sign-in hand-off.
 *
 * The Mac app opens ``/desktop/link`` with an OAuth 2.0 PKCE request (RFC 8252)
 * and waits on its ``skynet://`` URL (``skynet-staging://`` in the staging app). These
 * rules mirror ``backend/core/api/routers/desktop_link.py``, so the page refuses
 * a bad request before it calls the backend, and never sends the browser to a
 * URL that is not the Mac app's own callback.
 *
 * Kept import-free so the Node unit test can load it directly.
 */

const DESKTOP_CLIENT_ID = "skynet-desktop";

// Same order as DESKTOP_SCOPES in backend/core/api/desktop_auth.py.
const DESKTOP_SCOPES = ["identity", "balance:read", "sync", "models", "connectors", "web", "remote"] as const;
export type DesktopScope = (typeof DESKTOP_SCOPES)[number];

// Same values as APP_REDIRECTS in the backend router; the browser asks to open the
// Mac app. The staging app has its own scheme, so the link goes back to the app
// that asked for it (SKY-1303).
const APP_CALLBACKS: readonly string[] = ["skynet://link/callback", "skynet-staging://link/callback"];
const CODE_CHALLENGE = /^[A-Za-z0-9_-]{43}$/;
const MAX_DEVICE_NAME = 128;
// SHA-256 hex of the Mac's hardware id, as the backend checks it (SKY-1302).
const DEVICE_HASH = /^[0-9a-f]{64}$/;

export type LinkRequest = {
  redirectUri: string;
  state: string;
  codeChallenge: string;
  /** Requested scopes, in backend order. */
  scopes: DesktopScope[];
  deviceName: string;
  /** Hashed hardware id of the Mac; absent for old Mac apps. */
  deviceHash?: string;
};

type LinkRequestProblem = "invalid_redirect" | "invalid_request" | "invalid_scope";

export type ParsedLinkRequest =
  | { ok: true; request: LinkRequest }
  | { ok: false; problem: LinkRequestProblem };

function isDesktopScope(value: string): value is DesktopScope {
  return (DESKTOP_SCOPES as readonly string[]).includes(value);
}

/**
 * Whether the person must press "Allow" first. Every other link goes on by
 * itself, but phone control lets a phone run code on the computer (SKY-1736).
 */
export function needsApproval(request: LinkRequest): boolean {
  return request.scopes.includes("remote");
}

/** Whether ``uri`` is a Mac app's link callback (``skynet://`` or ``skynet-staging://``). */
export function isAppCallback(uri: string): boolean {
  return APP_CALLBACKS.includes(uri);
}

export type AppSignInProvider = "google" | "github";

// Set on the return from the provider, so the hand-off page does not send the
// browser to the provider a second time.
const PROVIDER_DONE = "provider_done";

/**
 * The provider of a ``/desktop/link`` query from the Mac app's "Continue with
 * Google" or "Continue with GitHub" button, or null. That sign-in still has to
 * run: the login page and the hand-off page start it by themselves, also when
 * the browser is signed in already. Only a Mac app callback qualifies.
 */
export function appSignInProvider(params: URLSearchParams): AppSignInProvider | null {
  const provider = params.get("provider");
  if (!isAppCallback(params.get("redirect_uri") ?? "") || params.get(PROVIDER_DONE) === "1") return null;
  return provider === "google" || provider === "github" ? provider : null;
}

/** The ``/desktop/link`` path to return to after the provider sign-in. */
export function appSignInReturnPath(path: string): string {
  const url = new URL(path, "http://x");
  url.searchParams.set(PROVIDER_DONE, "1");
  return `${url.pathname}${url.search}`;
}

/** Provider options that show the account picker, as the Claude Mac app does. */
export function appSignInParams(provider: AppSignInProvider): Record<string, string> | undefined {
  // GitHub has no account picker; it signs in with the browser's GitHub account.
  return provider === "google" ? { prompt: "select_account" } : undefined;
}

/** Where the provider sign-in of a Mac provider-button request starts and returns to. */
export type ProviderSignInStart = {
  provider: AppSignInProvider;
  /** The ``/desktop/link`` path the provider callback returns to. */
  redirectTo: string;
  authorizationParams: Record<string, string> | undefined;
};

/**
 * The provider sign-in that ``/api/auth/desktop-link`` starts for the Mac app's
 * query, or null when the query is not a valid provider-button request.
 */
export function providerSignInStart(params: URLSearchParams): ProviderSignInStart | null {
  const provider = appSignInProvider(params);
  if (!provider || !parseLinkRequest(params).ok) return null;
  return {
    provider,
    redirectTo: appSignInReturnPath(`/desktop/link?${params.toString()}`),
    authorizationParams: appSignInParams(provider),
  };
}

/** The provider of a post-login path that is a Mac provider-button link request, or null. */
export function appSignInProviderOfPath(path: string): AppSignInProvider | null {
  const url = new URL(path, "http://x");
  return url.pathname === "/desktop/link" ? appSignInProvider(url.searchParams) : null;
}

/** Check the query of a ``/desktop/link`` request and return the link request. */
export function parseLinkRequest(params: URLSearchParams): ParsedLinkRequest {
  const redirectUri = params.get("redirect_uri") ?? "";
  if (!isAppCallback(redirectUri)) return { ok: false, problem: "invalid_redirect" };
  const state = params.get("state") ?? "";
  const codeChallenge = params.get("code_challenge") ?? "";
  const deviceName = (params.get("device_name") ?? "").trim();
  const deviceHash = params.get("device_hash") ?? undefined;
  if (
    params.get("response_type") !== "code" ||
    params.get("client_id") !== DESKTOP_CLIENT_ID ||
    params.get("code_challenge_method") !== "S256" ||
    !CODE_CHALLENGE.test(codeChallenge) ||
    !state ||
    !deviceName ||
    deviceName.length > MAX_DEVICE_NAME ||
    (deviceHash !== undefined && !DEVICE_HASH.test(deviceHash))
  ) {
    return { ok: false, problem: "invalid_request" };
  }
  const requested = (params.get("scope") ?? "").split(" ");
  if (requested.some((scope) => !isDesktopScope(scope))) {
    return { ok: false, problem: "invalid_scope" };
  }
  const scopes = DESKTOP_SCOPES.filter((scope) => requested.includes(scope));
  const request: LinkRequest = { redirectUri, state, codeChallenge, scopes, deviceName };
  if (deviceHash !== undefined) request.deviceHash = deviceHash;
  return { ok: true, request };
}

/**
 * Build the callback URL that hands ``params`` back to the Mac app, or null
 * when ``redirectUri`` is not its callback.
 */
export function callbackUrl(redirectUri: string, params: Record<string, string>): string | null {
  if (!isAppCallback(redirectUri)) return null;
  return `${redirectUri}?${new URLSearchParams(params).toString()}`;
}

/** Callback URL for an approved link: the single-use code and the Mac's state. */
export function approvedCallbackUrl(request: LinkRequest, code: string): string | null {
  return callbackUrl(request.redirectUri, { code, state: request.state });
}

/** Message key for a request problem or a failed authorize call. */
export function errorMessageKey(code: string | undefined, status?: number): string {
  switch (code) {
    case "invalid_redirect":
    case "desktop.invalid_redirect":
      return "desktop_link.error.invalid_redirect";
    case "invalid_scope":
    case "desktop.invalid_scope":
      return "desktop_link.error.invalid_scope";
    case "invalid_request":
    case "desktop.invalid_device_name":
      return "desktop_link.error.invalid_request";
  }
  if (code === "rate_limit.exceeded" || status === 429) return "desktop_link.error.rate_limit";
  return "desktop_link.error.generic";
}
