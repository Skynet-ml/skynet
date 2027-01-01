import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";
import type { GitStatus } from "./files-types";

const stub = (code: string) => `data:text/javascript,${encodeURIComponent(code)}`;
registerHooks({
  resolve: (specifier, context, nextResolve) =>
    specifier === "./client"
      ? { shortCircuit: true, url: stub("export const keepEngineWatch = () => () => {};") }
      : nextResolve(specifier, context),
});
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
const { gitSteps, hasWork, makesCommit } = await import("./git-actions.ts");
// @ts-expect-error TS5097: see above.
const { toEngineWorkspace } = await import("./workspace.ts");

const REMOTE = { hasUpstream: true, ahead: 0, behind: 0, aheadOfDefault: 0, pullRequest: null };
const PULL = { number: 4, title: "t", url: "u", state: "open" as const, isDraft: false };
const status = (part: Partial<GitStatus>): GitStatus => ({
  isRepository: true,
  hasRemote: true,
  branch: "topic",
  isDefaultBranch: false,
  files: [],
  remote: REMOTE,
  ...part,
});
const files = [{ path: "a", added: 1, removed: 0 }];

test("offers only the Git actions that can work", () => {
  const cases: Array<[Partial<GitStatus>, string[]]> = [
    [{ isRepository: false }, ["init"]],
    [{ files }, ["commit_push_pr", "commit_push", "commit"]],
    [{ files, remote: { ...REMOTE, pullRequest: PULL } }, ["commit_push", "commit"]],
    [{ files, hasRemote: false, remote: null }, ["commit", "publish"]],
    [{ hasRemote: false, remote: null }, ["publish"]],
    [{ hasRemote: false, remote: null, branch: null }, []],
    [{ files, branch: null }, ["commit"]],
    [{ files, isDefaultBranch: true, branch: "main" }, ["commit_push", "commit_push_pr", "commit"]],
    [{ files, remote: { ...REMOTE, behind: 1 } }, ["commit", "commit_push_pr", "commit_push"]],
    [{}, []],
    [{ remote: { ...REMOTE, ahead: 2, aheadOfDefault: 2 } }, ["create_pr", "push"]],
    [{ remote: { ...REMOTE, ahead: 2, aheadOfDefault: 2, pullRequest: PULL } }, ["push"]],
    [{ remote: { ...REMOTE, behind: 1 } }, ["pull"]],
    [{ remote: { ...REMOTE, ahead: 1, behind: 1 } }, []],
    [{ isDefaultBranch: true, branch: "main", remote: { ...REMOTE, ahead: 1 } }, ["push"]],
  ];
  for (const [part, expected] of cases)
    assert.deepEqual(gitSteps(status(part)), expected, JSON.stringify(part));
  assert.deepEqual(["commit_push", "push", "pull"].map((each) => makesCommit(each as "push")), [true, false, false]);
  assert.deepEqual(
    [{ files }, { remote: { ...REMOTE, ahead: 1 } }, { remote: { ...REMOTE, behind: 1 } }, { hasRemote: false }].map(
      (part) => hasWork(status(part)),
    ),
    [true, true, false, false],
  );
});

test("gives the engine the folder that the user chose", () => {
  assert.deepEqual(toEngineWorkspace({}), { type: "folder" });
  assert.deepEqual(toEngineWorkspace({ envMode: "local", worktreePath: "/t" }), { type: "folder" });
  assert.deepEqual(toEngineWorkspace({ envMode: "worktree", worktreePath: "/t", worktreeBranch: "b" }), {
    type: "existing-worktree",
    path: "/t",
    branch: "b",
  });
  assert.deepEqual(toEngineWorkspace({ envMode: "worktree", worktreeBase: "main", worktreeFromOrigin: true }), {
    type: "new-worktree",
    baseRef: "main",
    fromOrigin: true,
  });
  assert.deepEqual(toEngineWorkspace({ envMode: "worktree", worktreeBase: "main", worktreeRepositories: [] }), {
    type: "new-worktree",
    baseRef: "main",
    repositories: [],
  });
});
