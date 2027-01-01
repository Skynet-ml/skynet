import { test } from "node:test";
import assert from "node:assert/strict";
import { isPairedRequest, isRefusedLocalHost, PAIRED_HEADER, pairedRoute, proxyRoute } from "./proxy-route.ts";

const desktop = { APP_LOCAL_MODE: "1", AUTH_URL: "http://127.0.0.1:48120" };

test("downloads open signed-out without exposing similarly named app routes", () => {
  assert.equal(proxyRoute("staging.skynetml.com", "/download", {}), "pass");
  assert.equal(proxyRoute("staging.skynetml.com", "/download/", {}), "pass");
  assert.equal(proxyRoute("staging.skynetml.com", "/download-private", {}), "auth");
  assert.equal(proxyRoute("staging.skynetml.com", "/download/history", {}), "auth");
  assert.equal(proxyRoute("evil.example:48120", "/download", desktop), "refuse");
});

test("hosted builds refuse no host", () => {
  assert.equal(isRefusedLocalHost("evil.example", {}), false);
  assert.equal(isRefusedLocalHost(null, { AUTH_URL: "https://staging.skynetml.com" }), false);
});

test("local mode serves the AUTH_URL host and the loopback names on its port", () => {
  for (const host of ["127.0.0.1:48120", "localhost:48120", "LOCALHOST:48120"]) {
    assert.equal(isRefusedLocalHost(host, desktop), false, host);
  }
});

test("local mode refuses a rebound or foreign host", () => {
  for (const host of [
    "evil.example:48120",
    "evil.example",
    "127.0.0.1.evil.example:48120",
    "127.0.0.1:48121",
    "127.0.0.1",
    "user@127.0.0.1:48120",
    "127.0.0.1:48120/x",
    "[::1]:48120",
    "",
    null,
  ]) {
    assert.equal(isRefusedLocalHost(host, desktop), true, String(host));
  }
});

test("local dev without AUTH_URL serves the loopback names on any port", () => {
  const dev = { APP_LOCAL_MODE: "1" };
  assert.equal(isRefusedLocalHost("localhost:3000", dev), false);
  assert.equal(isRefusedLocalHost("127.0.0.1:3002", dev), false);
  assert.equal(isRefusedLocalHost("evil.example:3000", dev), true);
});

test("local mode refuses a foreign host before the login gate decides", () => {
  for (const path of ["/api/auth/session", "/api/auth/callback/local", "/login", "/datasets"]) {
    assert.equal(proxyRoute("evil.example:48120", path, desktop), "refuse", path);
  }
});

test("local mode keeps the normal routing for its own host", () => {
  assert.equal(proxyRoute("127.0.0.1:48120", "/api/auth/session", desktop), "pass");
  assert.equal(proxyRoute("localhost:48120", "/login", desktop), "pass");
  assert.equal(proxyRoute("127.0.0.1:48120", "/datasets", desktop), "auth");
});

test("hosted builds route by path only", () => {
  assert.equal(proxyRoute("staging.skynetml.com", "/api/auth/session", {}), "pass");
  assert.equal(proxyRoute("staging.skynetml.com", "/datasets", {}), "auth");
});

test("signed-out pages load the brand icons and artwork", () => {
  for (const path of ["/favicon.png", "/favicon-dark.png", "/apple-icon.png", "/brand/hoatzin-light-256.webp"]) {
    assert.equal(proxyRoute("staging.skynetml.com", path, {}), "pass", path);
  }
});

test("authorization servers read the OAuth client document signed-out", () => {
  assert.equal(proxyRoute("staging.skynetml.com", "/oauth/client.json", {}), "pass");
  assert.equal(proxyRoute("staging.skynetml.com", "/oauth/web/client.json", {}), "pass");
  assert.equal(proxyRoute("staging.skynetml.com", "/oauth/client.jsonx", {}), "auth");
  assert.equal(proxyRoute("staging.skynetml.com", "/oauth/other", {}), "auth");
});

test("authorization servers read the per-callback OAuth client document signed-out", () => {
  assert.equal(proxyRoute("staging.skynetml.com", "/oauth/Ab-_12cdEF34/client.json", {}), "pass");
  assert.equal(proxyRoute("staging.skynetml.com", "/oauth/short/client.json", {}), "auth");
  assert.equal(proxyRoute("staging.skynetml.com", "/oauth/Ab-_12cdEF345/client.json", {}), "auth");
  assert.equal(proxyRoute("staging.skynetml.com", "/oauth/Ab-_12cdEF34/client.jsonx", {}), "auth");
  assert.equal(proxyRoute("staging.skynetml.com", "/oauth/Ab-_12cd.F34/client.json", {}), "auth");
});

test("a prompt link opens without a login on the hosted site", () => {
  assert.equal(proxyRoute("staging.skynetml.com", "/new", {}), "pass");
  assert.equal(proxyRoute("staging.skynetml.com", "/newer", {}), "auth");
  assert.equal(proxyRoute("staging.skynetml.com", "/new/x", {}), "auth");
});

test("an optimization share link stays gated", () => {
  assert.equal(proxyRoute("staging.skynetml.com", "/share/abc123", {}), "auth");
});

test("only the plain hosted root is public; links with a query and the desktop root log in", () => {
  assert.equal(proxyRoute("staging.skynetml.com", "/", {}), "pass");
  assert.equal(proxyRoute("staging.skynetml.com", "/", {}, ""), "pass");
  assert.equal(proxyRoute("staging.skynetml.com", "/", {}, "?settings=notifications"), "auth");
  assert.equal(proxyRoute("staging.skynetml.com", "/", {}, "?utm_source=x&utm_campaign=y"), "pass");
  assert.equal(proxyRoute("staging.skynetml.com", "/", {}, "?fbclid=a&gclid=b&ref=c"), "pass");
  assert.equal(proxyRoute("staging.skynetml.com", "/", {}, "?utm_source=x&settings=security"), "auth");
  assert.equal(proxyRoute("127.0.0.1:48120", "/", desktop), "auth");
  assert.equal(proxyRoute("127.0.0.1:48120", "/blog", desktop), "pass");
});

test("only the local build knows the header of a paired browser", () => {
  const paired = new Headers({ [PAIRED_HEADER]: "1" });
  assert.equal(isPairedRequest(paired, desktop), true);
  assert.equal(isPairedRequest(paired, {}), false);
  assert.equal(isPairedRequest(new Headers(), desktop), false);
});

test("a paired browser lands on the chats in place of a page whose data it may not read", () => {
  for (const path of ["/", "/explore", "/optimizations/abc", "/submit", "/datasets", "/storage/"])
    assert.equal(pairedRoute(path), "home", path);
});

test("a paired browser never gets to the login of the local window", () => {
  for (const path of ["/login", "/login/", "/LOGIN"]) assert.equal(pairedRoute(path), "home", path);
  for (const path of [
    "/api/auth/csrf",
    "/api/auth/callback/local",
    "/api/auth/providers",
    "/API/auth/signin",
    "/api/account-link",
    "/api/email-signin/start",
    "/api",
  ])
    assert.equal(pairedRoute(path), "refuse", path);
  for (const path of ["/api/auth/session", "/chat", "/workflows", "/brand/logo.svg", "/login/messages/en/abc", "/apiary"])
    assert.equal(pairedRoute(path), "pass", path);
});
