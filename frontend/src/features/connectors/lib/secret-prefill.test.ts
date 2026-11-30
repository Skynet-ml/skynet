import assert from "node:assert/strict";
import { test } from "node:test";

import { cleanSecretHost, isSecretHost, secretNameFromSearch, withoutSecretParam } from "./secret-prefill.ts";

test("an approved host is an exact host or *.suffix, as the server requires (SKY-1024)", () => {
  assert.equal(cleanSecretHost(" Maps.GoogleAPIs.com. "), "maps.googleapis.com");
  assert.equal(cleanSecretHost("api.example.com.."), "api.example.com");
  for (const host of ["maps.googleapis.com", "*.example.com", "*.api.example.com", " *.Example.COM. "]) {
    assert.ok(isSecretHost(cleanSecretHost(host)), host);
  }
  const tooLong = `${"a".repeat(60)}.${"b".repeat(60)}.${"c".repeat(60)}.${"d".repeat(60)}.${"e".repeat(10)}`;
  for (const host of [
    "",
    "*",
    "*.com",
    "*.co",
    "localhost",
    "*.*.example.com",
    "api.*.example.com",
    ".example.com",
    "api\\d+\\.example\\.com",
    "api.example.(com|org)",
    "https://api.example.com",
    "api.example.com/x",
    "api.example.com:443",
    "a b.com",
    tooLong,
  ]) {
    assert.equal(isSecretHost(cleanSecretHost(host)), false, host);
  }
});

test("a request_secret link fills in a valid name only", () => {
  assert.equal(secretNameFromSearch("?settings=secrets&secret=MAPS_KEY"), "MAPS_KEY");
  for (const search of ["", "?secret=", "?secret=maps-key", "?secret=1KEY", "?secret=%3Cb%3E"]) {
    assert.equal(secretNameFromSearch(search), null, search);
  }
});

test("the secret parameter leaves the URL and the rest stays", () => {
  assert.equal(withoutSecretParam("https://app.example.test/runs?secret=MAPS_KEY&x=1#top"), "/runs?x=1#top");
});
