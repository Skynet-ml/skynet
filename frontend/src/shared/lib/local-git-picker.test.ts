import assert from "node:assert/strict";
import { test } from "node:test";

import { gitPickerPath, rememberGitMethod, savedGitMethod } from "./local-git-picker.ts";

test("gitPickerPath keeps the connector routes when no git method is saved", () => {
  assert.equal(gitPickerPath("repos", "github", null), "/connectors/github/repos");
  assert.equal(gitPickerPath("branches", "github", null), "/connectors/github/branches");
});

test("gitPickerPath sends GitHub lists to the Mac's git when a method is saved", () => {
  assert.equal(gitPickerPath("repos", "github", "gh"), "/local/git-access/repos");
  assert.equal(gitPickerPath("branches", "github", "ssh"), "/local/git-access/branches");
});

test("gitPickerPath keeps other hosts on their connector routes", () => {
  assert.equal(gitPickerPath("repos", "gitlab", "gh"), "/connectors/gitlab/repos");
  assert.equal(gitPickerPath("branches", "bitbucket", "ssh"), "/connectors/bitbucket/branches");
});

test("savedGitMethod reads once, forgets a failed read and keeps a new pick", async () => {
  let calls = 0;
  const failing = async () => {
    calls += 1;
    throw new Error("offline");
  };
  assert.equal(await savedGitMethod(failing), null);
  const loadSsh = async () => {
    calls += 1;
    return "ssh" as const;
  };
  assert.equal(await savedGitMethod(loadSsh), "ssh");
  assert.equal(await savedGitMethod(loadSsh), "ssh");
  assert.equal(calls, 2);

  rememberGitMethod(null);
  assert.equal(await savedGitMethod(loadSsh), null);
  assert.equal(calls, 2);
});
