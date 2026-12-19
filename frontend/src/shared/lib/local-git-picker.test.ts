import assert from "node:assert/strict";
import { test } from "node:test";

import { gitPickerPath } from "./local-git-picker.ts";

test("gitPickerPath keeps the connector routes on the web", () => {
  assert.equal(gitPickerPath("repos", "github", false), "/connectors/github/repos");
  assert.equal(gitPickerPath("branches", "github", false), "/connectors/github/branches");
});

test("gitPickerPath sends GitHub lists to the Mac's git in the Mac app", () => {
  assert.equal(gitPickerPath("repos", "github", true), "/local/git-access/repos");
  assert.equal(gitPickerPath("branches", "github", true), "/local/git-access/branches");
});

test("gitPickerPath keeps other hosts on their connector routes", () => {
  assert.equal(gitPickerPath("repos", "gitlab", true), "/connectors/gitlab/repos");
  assert.equal(gitPickerPath("branches", "bitbucket", true), "/connectors/bitbucket/branches");
});
