import assert from "node:assert/strict";
import { test } from "node:test";

import { clientAddress } from "./client-address.ts";

test("the last hop wins, so a browser-sent first hop cannot pick the bucket", () => {
  assert.equal(clientAddress("6.6.6.6, 203.0.113.7"), "203.0.113.7");
});

test("a single hop is the address", () => {
  assert.equal(clientAddress(" 198.51.100.9 "), "198.51.100.9");
});

test("a missing or empty header falls back to unknown", () => {
  assert.equal(clientAddress(null), "unknown");
  assert.equal(clientAddress(" , "), "unknown");
});
