import assert from "node:assert/strict";
import { test } from "node:test";

import type { RepositoryChoice } from "../types.ts";
import { onlyChoice } from "./only-choice.ts";

const main: RepositoryChoice = { path: "", name: "app", submodule: false, changed: 0, ahead: 0, open: false };
const nested: RepositoryChoice = { ...main, path: "packages/kit", name: "kit", changed: 1, open: true };

test("a repository is chosen for the user only when it is the only one with work", () => {
  assert.equal(onlyChoice([main, nested]), "packages/kit");
  assert.equal(onlyChoice([{ ...main, open: true }, nested]), null);
  assert.equal(onlyChoice([main, { ...nested, open: false }]), "");
});
