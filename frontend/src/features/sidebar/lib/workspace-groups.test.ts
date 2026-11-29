import assert from "node:assert/strict";
import { test } from "node:test";

import { workspaceKey, type ChatWorkspace } from "../../agent-panel/lib/chat-workspace.ts";
import { groupByWorkspace } from "./workspace-groups.ts";

interface Row {
  id: string;
  time: number;
  workspace: ChatWorkspace | null;
}

const repo = (repository: string): ChatWorkspace => ({ provider: "github", repository, path: null });
const folder = (path: string): ChatWorkspace => ({ provider: "local", repository: null, path });
const row = (id: string, time: number, workspace: ChatWorkspace | null = null): Row => ({
  id,
  time,
  workspace,
});
const group = (rows: Row[]) =>
  groupByWorkspace(
    rows,
    (r) => (r.workspace ? workspaceKey(r.workspace) : null),
    (r) => r.time,
  ).map((g) => [g.key, g.items.map((r) => r.id)]);

test("rows of one workspace form one group and keep their order", () => {
  const rows = [row("a", 3, repo("o/x")), row("b", 2, folder("/w/app")), row("c", 1, repo("o/x"))];
  assert.deepEqual(group(rows), [
    ["github:o/x", ["a", "c"]],
    ["local:/w/app", ["b"]],
  ]);
});

test("the group with the newest row comes first", () => {
  const rows = [row("a", 1, repo("o/x")), row("b", 5, repo("o/y")), row("c", 2, repo("o/x"))];
  assert.deepEqual(group(rows), [
    ["github:o/y", ["b"]],
    ["github:o/x", ["a", "c"]],
  ]);
});

test("rows with no workspace form the last group, even when newest", () => {
  const rows = [row("n", 9), row("a", 1, repo("o/x"))];
  assert.deepEqual(group(rows), [
    ["github:o/x", ["a"]],
    [null, ["n"]],
  ]);
});

test("owner/name matches without case; a folder path keeps its case and drops a last slash", () => {
  const rows = [
    row("a", 4, repo("Owner/Repo")),
    row("b", 3, repo("owner/repo")),
    row("c", 2, folder("/w/App/")),
    row("d", 1, folder("/w/app")),
  ];
  assert.deepEqual(group(rows), [
    ["github:owner/repo", ["a", "b"]],
    ["local:/w/App", ["c"]],
    ["local:/w/app", ["d"]],
  ]);
});

test("the same owner/name on two providers is two groups", () => {
  const gitlab: ChatWorkspace = { provider: "gitlab", repository: "o/x", path: null };
  assert.deepEqual(group([row("a", 2, repo("o/x")), row("b", 1, gitlab)]), [
    ["github:o/x", ["a"]],
    ["gitlab:o/x", ["b"]],
  ]);
});
