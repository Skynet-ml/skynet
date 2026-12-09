import assert from "node:assert/strict";
import { test } from "node:test";

import { cleanSecretHost, isSecretHost, parseSecretHosts, secretHostMatches } from "./secret-hosts.ts";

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

test("a re: entry keeps its case and passes the same rules as the server", () => {
  assert.equal(cleanSecretHost(" re:api-\\D\\.example\\.com "), "re:api-\\D\\.example\\.com");
  for (const entry of ["re:(eu|us)-api\\.example\\.com", "re:[a-z]+\\.googleapis\\.com", "re:api\\d{1,3}\\.example\\.com"]) {
    assert.ok(isSecretHost(entry), entry);
  }
  for (const entry of [
    "re:",
    "re:.*",
    "re:.+",
    "re:.*\\.com",
    "re:.*.example.com",
    "re:(api\\.example\\.com)",
    "re:api[\\.example\\.com",
    "re:(a+)+\\.example\\.com",
    "re:(?=x)a\\.example\\.com",
    "re:a*b*c*d*\\.example\\.com",
    `re:${"a".repeat(200)}\\.example\\.com`,
  ]) {
    assert.equal(isSecretHost(entry), false, entry);
  }
});

test("an entry covers a host: exact, below a suffix, or a whole-host regex match", () => {
  const cases: Array<[string, string, boolean]> = [
    ["api.example.com", "api.example.com", true],
    ["eu.api.example.com", "*.example.com", true],
    ["example.com", "*.example.com", false],
    ["eu-api.example.com", "re:(eu|us)-api\\.example\\.com", true],
    ["us-api.example.com", "re:(eu|us)-api\\.example\\.com", true],
    ["xeu-api.example.com", "re:(eu|us)-api\\.example\\.com", false],
    ["eu-api.example.com.evil.test", "re:(eu|us)-api\\.example\\.com", false],
    ["evil.test", "re:evil\\.test|api\\.example\\.com", false],
    ["maps.googleapis.com", "re:[a-z]+\\.googleapis\\.com", true],
    ["maps.googleapis.com", "re:.*", false],
  ];
  for (const [host, entry, expected] of cases) {
    assert.equal(secretHostMatches(host, entry), expected, `${host} ~ ${entry}`);
  }
});

test("several hosts split on commas and spaces, and a regex keeps its commas", () => {
  assert.deepEqual(parseSecretHosts("api.example.com.., *.Example.COM. api.example.com"), [
    "api.example.com",
    "*.example.com",
  ]);
  assert.deepEqual(parseSecretHosts("re:api\\d{1,3}\\.example\\.com, Maps.GoogleAPIs.com"), [
    "re:api\\d{1,3}\\.example\\.com",
    "maps.googleapis.com",
  ]);
  assert.deepEqual(parseSecretHosts("  "), []);
});
