import assert from "node:assert/strict";
import test from "node:test";

import {
  approvedCallbackUrl,
  callbackUrl,
  errorMessageKey,
  isAppCallback,
  appSignInProvider,
  appSignInProviderOfPath,
  appSignInReturnPath,
  appSignInParams,
  needsApproval,
  parseLinkRequest,
  providerSignInStart,
} from "./consent.ts";

const CALLBACK = "skynet://link/callback";
const STAGING_CALLBACK = "skynet-staging://link/callback";
const CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM";
const STATE = "gAAAAABn_state+with/odd=chars==";

// The query the Mac app builds with Python's urlencode (spaces become "+").
function macQuery(overrides: Record<string, string | null> = {}): URLSearchParams {
  const values: Record<string, string | null> = {
    response_type: "code",
    client_id: "skynet-desktop",
    redirect_uri: CALLBACK,
    code_challenge: CHALLENGE,
    code_challenge_method: "S256",
    state: STATE,
    scope: "identity balance:read sync models connectors web",
    device_name: "Gilad's MacBook Pro",
    ...overrides,
  };
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(values)) if (value !== null) query.set(key, value);
  return new URLSearchParams(query.toString());
}

test("app callback accepts only the exact skynet:// and skynet-staging:// link callbacks", () => {
  assert.ok(isAppCallback(CALLBACK));
  assert.ok(isAppCallback(STAGING_CALLBACK));
  for (const uri of [
    "skynet-staging://link/callback/",
    "skynet-staging://link/other",
    "skynet-dev://link/callback",
    "skynet://link/callback/",
    "skynet://link/callback?x=1",
    "skynet://link/other",
    "skynet://evil/callback",
    "skynet:link/callback",
    "SKYNET://link/callback",
    "skynet-evil://link/callback",
    "https://evil.com/cb",
    "http://127.0.0.1:51234/local/hosted-link/callback",
    "",
  ]) {
    assert.equal(isAppCallback(uri), false, uri);
  }
});

test("a valid Mac request parses, with scopes in backend order", () => {
  const parsed = parseLinkRequest(macQuery({ scope: "web identity" }));
  assert.deepEqual(parsed, {
    ok: true,
    request: {
      redirectUri: CALLBACK,
      state: STATE,
      codeChallenge: CHALLENGE,
      scopes: ["identity", "web"],
      deviceName: "Gilad's MacBook Pro",
    },
  });
});

test("the full scope set from the Mac app parses", () => {
  const parsed = parseLinkRequest(macQuery());
  assert.ok(parsed.ok);
  assert.deepEqual(parsed.request.scopes, [
    "identity",
    "balance:read",
    "sync",
    "models",
    "connectors",
    "web",
  ]);
});

test("only a request for phone control needs an approval", () => {
  const remote = parseLinkRequest(macQuery({ scope: "identity sync remote" }));
  assert.ok(remote.ok);
  assert.deepEqual(remote.request.scopes, ["identity", "sync", "remote"]);
  assert.equal(needsApproval(remote.request), true);
  const plain = parseLinkRequest(macQuery());
  assert.ok(plain.ok);
  assert.equal(needsApproval(plain.request), false);
});

test("a foreign redirect is refused before any other check", () => {
  assert.deepEqual(parseLinkRequest(macQuery({ redirect_uri: "https://evil.com/cb", state: null })), {
    ok: false,
    problem: "invalid_redirect",
  });
  assert.deepEqual(parseLinkRequest(macQuery({ redirect_uri: null })), {
    ok: false,
    problem: "invalid_redirect",
  });
});

test("incomplete or wrong requests are refused", () => {
  for (const overrides of [
    { response_type: "token" },
    { client_id: "other" },
    { code_challenge_method: "plain" },
    { code_challenge: "short" },
    { code_challenge: null },
    { state: null },
    { device_name: "   " },
    { device_name: "x".repeat(129) },
    { device_hash: "" },
    { device_hash: "abc" },
    { device_hash: "A".repeat(64) },
    { device_hash: "0".repeat(65) },
  ]) {
    assert.deepEqual(
      parseLinkRequest(macQuery(overrides)),
      { ok: false, problem: "invalid_request" },
      JSON.stringify(overrides),
    );
  }
});

test("the Mac's device hash is read from the URL, and is optional", () => {
  const hash = "0123456789abcdef".repeat(4);
  const parsed = parseLinkRequest(macQuery({ device_hash: hash }));
  assert.ok(parsed.ok);
  assert.equal(parsed.request.deviceHash, hash);
  const old = parseLinkRequest(macQuery());
  assert.ok(old.ok);
  assert.equal("deviceHash" in old.request, false);
});

test("unknown, empty or badly spaced scopes are refused", () => {
  for (const scope of ["identity admin", "", "identity  web", " identity"]) {
    assert.deepEqual(parseLinkRequest(macQuery({ scope })), { ok: false, problem: "invalid_scope" }, scope);
  }
});

test("approve sends the code and the state back to the Mac, URL-encoded", () => {
  const parsed = parseLinkRequest(macQuery());
  assert.ok(parsed.ok);
  const url = approvedCallbackUrl(parsed.request, "abc_-123");
  assert.ok(url);
  assert.ok(url.startsWith(`${CALLBACK}?`));
  const back = new URL(url);
  assert.equal(url.split("?")[0], CALLBACK);
  assert.equal(back.searchParams.get("code"), "abc_-123");
  assert.equal(back.searchParams.get("state"), STATE);
  assert.equal(back.searchParams.get("error"), null);
  assert.ok(!url.includes("+with/"), "state must be encoded");
});

test("approve sends the staging app's link back through its own scheme", () => {
  const parsed = parseLinkRequest(macQuery({ redirect_uri: STAGING_CALLBACK }));
  assert.ok(parsed.ok);
  const url = approvedCallbackUrl(parsed.request, "abc");
  assert.ok(url?.startsWith(`${STAGING_CALLBACK}?`));
});

test("a link request with another scheme is refused", () => {
  assert.deepEqual(parseLinkRequest(macQuery({ redirect_uri: "skynet-dev://link/callback" })), {
    ok: false,
    problem: "invalid_redirect",
  });
  assert.equal(callbackUrl("skynet-dev://link/callback", { code: "x" }), null);
});

test("no callback URL is built for a foreign redirect", () => {
  assert.equal(callbackUrl("https://evil.com/local/hosted-link/callback", { code: "x" }), null);
  const forged = {
    redirectUri: "https://evil.com/cb",
    state: "s",
    codeChallenge: CHALLENGE,
    scopes: [],
    deviceName: "Mac",
  };
  assert.equal(approvedCallbackUrl(forged, "code"), null);
});

test("error codes map to message keys", () => {
  assert.equal(errorMessageKey("desktop.too_many_links", 409), "desktop_link.error.generic");
  assert.equal(errorMessageKey("desktop.invalid_redirect", 400), "desktop_link.error.invalid_redirect");
  assert.equal(errorMessageKey("invalid_redirect"), "desktop_link.error.invalid_redirect");
  assert.equal(errorMessageKey("desktop.invalid_scope", 400), "desktop_link.error.invalid_scope");
  assert.equal(errorMessageKey("desktop.invalid_device_name", 400), "desktop_link.error.invalid_request");
  assert.equal(errorMessageKey("rate_limit.exceeded", 429), "desktop_link.error.rate_limit");
  assert.equal(errorMessageKey(undefined, 429), "desktop_link.error.rate_limit");
  assert.equal(errorMessageKey(undefined, 500), "desktop_link.error.generic");
  assert.equal(errorMessageKey("desktop.session_required", 403), "desktop_link.error.generic");
});

test("the staging app's callback also starts the provider sign-in", () => {
  const staging = "redirect_uri=skynet-staging%3A%2F%2Flink%2Fcallback";
  assert.equal(appSignInProvider(new URLSearchParams(`provider=google&${staging}`)), "google");
  assert.equal(appSignInProvider(new URLSearchParams("provider=google&redirect_uri=skynet-dev%3A%2F%2Flink%2Fcallback")), null);
});

test("only a Google or GitHub request with the skynet:// callback starts the provider sign-in", () => {
  const app = "redirect_uri=skynet%3A%2F%2Flink%2Fcallback";
  assert.equal(appSignInProvider(new URLSearchParams(`provider=google&${app}`)), "google");
  assert.equal(appSignInProvider(new URLSearchParams(`provider=github&${app}`)), "github");
  assert.equal(appSignInProvider(new URLSearchParams(app)), null);
  assert.equal(appSignInProvider(new URLSearchParams(`provider=apple&${app}`)), null);
  assert.equal(
    appSignInProvider(new URLSearchParams("provider=google&redirect_uri=http%3A%2F%2F127.0.0.1%3A8110%2Flocal%2Fhosted-link%2Fcallback")),
    null,
  );
  assert.equal(appSignInProviderOfPath(`/desktop/link?provider=github&${app}`), "github");
  assert.equal(appSignInProviderOfPath(`/settings?provider=github&${app}`), null);
});

test("the return from the provider does not start it again", () => {
  const app = "redirect_uri=skynet%3A%2F%2Flink%2Fcallback";
  const back = appSignInReturnPath(`/desktop/link?provider=google&${app}`);
  assert.equal(new URL(back, "http://x").pathname, "/desktop/link");
  assert.equal(new URL(back, "http://x").searchParams.get("provider_done"), "1");
  assert.equal(appSignInProviderOfPath(back), null);
  assert.equal(appSignInProvider(new URLSearchParams(`provider=google&provider_done=1&${app}`)), null);
});

test("google shows the account picker and github has none", () => {
  assert.deepEqual(appSignInParams("google"), { prompt: "select_account" });
  assert.equal(appSignInParams("github"), undefined);
});

test("a valid provider-button request starts that provider's sign-in, returning to the hand-off page", () => {
  const start = providerSignInStart(macQuery({ provider: "google" }));
  assert.ok(start);
  assert.equal(start.provider, "google");
  assert.deepEqual(start.authorizationParams, { prompt: "select_account" });
  const back = new URL(start.redirectTo, "http://x");
  assert.equal(back.pathname, "/desktop/link");
  assert.equal(back.searchParams.get("provider_done"), "1");
  // The Mac's PKCE challenge and encrypted state come back unchanged for the code issue.
  const parsed = parseLinkRequest(back.searchParams);
  assert.ok(parsed.ok);
  assert.equal(parsed.request.codeChallenge, CHALLENGE);
  assert.equal(parsed.request.state, STATE);
  assert.equal(appSignInProvider(back.searchParams), null);
  assert.equal(providerSignInStart(macQuery({ provider: "github" }))?.authorizationParams, undefined);
});

test("no provider sign-in starts for a request without a provider or with a bad request", () => {
  assert.equal(providerSignInStart(macQuery()), null);
  assert.equal(providerSignInStart(macQuery({ provider: "apple" })), null);
  assert.equal(providerSignInStart(macQuery({ provider: "google", provider_done: "1" })), null);
  assert.equal(providerSignInStart(macQuery({ provider: "google", redirect_uri: "https://evil.example/cb" })), null);
  assert.equal(providerSignInStart(macQuery({ provider: "google", code_challenge: "short" })), null);
  assert.equal(providerSignInStart(macQuery({ provider: "google", state: null })), null);
});
