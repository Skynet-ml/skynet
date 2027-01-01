import assert from "node:assert/strict";
import { test } from "node:test";
import { adapterDir, protectedHome, workspaceDir } from "./harness.ts";

test("a folder outside the user's home is refused, also when HOME names it", () => {
  const home = protectedHome([adapterDir, workspaceDir]);
  const before = process.env["HOME"];
  process.env["HOME"] = "/private/tmp/other";
  try {
    assert.equal(protectedHome([adapterDir]), home);
    assert.throws(() => protectedHome([adapterDir, "/private/tmp/other/engine"]), /not in the home folder/);
  } finally {
    if (before === undefined) delete process.env["HOME"];
    else process.env["HOME"] = before;
  }
});
