import assert from "node:assert/strict";
import { test } from "node:test";

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { commandAccess } from "./command-access.ts";

test("a plain command asks for nothing", () => {
  for (const args of [undefined, {}, { cmd: "ls" }, { unsandboxed: false, allowed_domains: [] }, { unsandboxed: null, allowed_domains: null }])
    assert.deepEqual(commandAccess(args), { unsandboxed: false, hosts: "" });
});

test("an unsandboxed run shows for each value that the backend can take as true", () => {
  for (const unsandboxed of [true, "true", 1, "yes"]) assert.equal(commandAccess({ unsandboxed }).unsandboxed, true);
});

test("the named hosts show as one list", () => {
  assert.equal(commandAccess({ allowed_domains: ["github.com", "*.npmjs.org"] }).hosts, "github.com, *.npmjs.org");
  assert.equal(commandAccess({ allowed_domains: "github.com" }).hosts, "github.com");
});
