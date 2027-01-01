import assert from "node:assert/strict";
import test from "node:test";

import { createJiti } from "jiti";

const jiti = createJiti(import.meta.url, { alias: { "@/": `${process.cwd()}/src/` } });
const { SCOPE_OPTIONS, presetScopes, toggleScope } = await jiti.import<typeof import("./scopes")>("./scopes.ts");

test("the choice of permissions follows T3", () => {
  assert.deepEqual(toggleScope(["orchestration:read"], "terminal:operate"), [
    "orchestration:read",
    "terminal:operate",
    "terminal:read",
  ]);
  assert.deepEqual(toggleScope(["terminal:read", "terminal:operate", "relay:read"], "terminal:read"), ["relay:read"]);
  assert.deepEqual(toggleScope(["terminal:read"], "filesystem:read"), ["terminal:read", "filesystem:read"]);
  assert.deepEqual(toggleScope(["terminal:read", "terminal:operate"], "terminal:operate"), ["terminal:read"]);
});

test("a preset gives only what the person has", () => {
  const some = SCOPE_OPTIONS.filter(({ scope }) => ["terminal:read", "access:write", "relay:configure"].includes(scope));
  assert.deepEqual(presetScopes("read-only", some), ["terminal:read"]);
  assert.deepEqual(presetScopes("standard", some), ["terminal:read", "access:write"]);
});
