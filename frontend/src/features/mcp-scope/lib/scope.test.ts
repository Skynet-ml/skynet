import assert from "node:assert/strict";
import { test } from "node:test";

import { differing, inherited, withSwitch } from "./scope.ts";

const files = { name: "files", on: true };
const search = { name: "search", on: false };

test("the folder wins over the settings", () => {
  assert.equal(inherited(files), true);
  assert.equal(inherited(files, { files: false }), false);
});

test("a switch back to the level above removes the override", () => {
  assert.deepEqual(withSwitch({}, files, false), { files: false });
  assert.deepEqual(withSwitch({ files: false, search: true }, files, true), { search: true });
  assert.deepEqual(withSwitch({}, files, true, { files: false }), { files: true });
});

test("an override equal to the level above is no difference", () => {
  assert.deepEqual(differing([files, search], { files: true, search: true }), [search]);
  assert.deepEqual(differing([files], { files: true }, { files: false }), [files]);
});
