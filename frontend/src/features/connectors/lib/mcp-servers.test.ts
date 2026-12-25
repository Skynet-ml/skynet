import assert from "node:assert/strict";
import { test } from "node:test";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { nameFromUrl } from "./mcp-servers.ts";

void test("a pasted URL gives a free name from its host", () => {
  const none = new Set<string>();
  assert.equal(nameFromUrl("https://mcp.linear.app/mcp", none), "linear");
  assert.equal(nameFromUrl("https://example.com/mcp", none), "example");
  assert.equal(
    nameFromUrl("https://mcp.linear.app/mcp", new Set(["linear", "linear-2"])),
    "linear-3",
  );
  assert.equal(nameFromUrl("https://10.0.0.1/mcp", none), "");
  assert.equal(nameFromUrl("not a url", none), "");
});
