import assert from "node:assert/strict";
import { test } from "node:test";

import type { RepositoryStatus } from "../types.ts";
import { onlyChoice, stepsOf } from "./steps.ts";

const clean: RepositoryStatus = { path: "", branch: "main", hasRemote: true, ahead: 0, files: [] };
const files = [{ path: "a.ts", added: 1, removed: 0 }];

test("the steps follow the files, the branch and the remote", () => {
  assert.deepEqual(stepsOf(clean), []);
  assert.deepEqual(stepsOf({ ...clean, ahead: 2 }), ["push"]);
  assert.deepEqual(stepsOf({ ...clean, files }), ["commit_push", "commit"]);
  assert.deepEqual(stepsOf({ ...clean, files, hasRemote: false }), ["commit"]);
  assert.deepEqual(stepsOf({ ...clean, files, branch: null }), ["commit"]);
  assert.deepEqual(stepsOf({ ...clean, ahead: 2, branch: null }), []);
});

test("a repository is chosen for the user only when it is the only one", () => {
  const nested = { ...clean, path: "packages/kit", files };
  assert.equal(onlyChoice([clean, nested]), "packages/kit");
  assert.equal(onlyChoice([{ ...clean, files }, nested]), null);
  assert.equal(onlyChoice([clean]), null);
});
