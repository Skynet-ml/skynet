import assert from "node:assert/strict";
import { test } from "node:test";

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { parseWorkspace, projectOf, rawWorkspace, workspaceFolder, type ChatWorkspace } from "./chat-workspace.ts";
// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
import { inWorktree, isWorktreeError, previousWorktree, withWorktreeDefaults, type WorktreeSetup } from "./worktrees.ts";

const PROJECT: ChatWorkspace = { provider: "local", repository: null, path: "/p/app" };

function setup(patch: Partial<WorktreeSetup> = {}): WorktreeSetup {
  return {
    options: { git: true, current_branch: "main", default_base: "main", branches: [] },
    settings: { default_env_mode: "worktree", start_from_origin: true, worktrees_directory: "" },
    project: { default_env_mode: null, setup_command: null },
    ...patch,
  };
}

void test("a new chat takes the general default, and sends what the server needs", () => {
  const workspace = withWorktreeDefaults(PROJECT, setup())!;
  assert.deepEqual(rawWorkspace(workspace), {
    repo_provider: "local",
    repository: null,
    repo_path: "/p/app",
    repo_branch: null,
    env_mode: "worktree",
    worktree_base: "main",
    worktree_from_origin: true,
  });
});

void test("the project's default wins over the general one, and the user's choice over both", () => {
  const local = setup({ project: { default_env_mode: "local", setup_command: null } });
  assert.equal(withWorktreeDefaults(PROJECT, local)?.envMode, "local");
  const chosen: ChatWorkspace = { ...PROJECT, envMode: "local" };
  assert.equal(withWorktreeDefaults(chosen, setup()), chosen);
});

void test("a chat without worktree support does not change", () => {
  const noGit = setup({ options: { ...setup().options, git: false } });
  const github: ChatWorkspace = { provider: "github", repository: "acme/app" };
  assert.equal(withWorktreeDefaults(PROJECT, null), PROJECT);
  assert.equal(withWorktreeDefaults(PROJECT, noGit), PROJECT);
  assert.equal(withWorktreeDefaults(github, setup()), github);
  assert.equal(withWorktreeDefaults(null, setup()), null);
});

void test("a previous worktree goes out with its path and without its branch", () => {
  const raw = rawWorkspace(inWorktree(PROJECT, { path: "/w/app/fix", branch: "fix" })) as Record<string, unknown>;
  assert.equal(raw.env_mode, "worktree");
  assert.equal(raw.worktree_path, "/w/app/fix");
  assert.equal(raw.worktree_branch, undefined);
});

void test("the previous worktree is the newest one of another chat in the project", () => {
  const row = (id: string, updatedAt: string, path: string, project = "/p/app") => ({
    id,
    updatedAt,
    workspace: { ...PROJECT, path: project, envMode: "worktree" as const, worktreePath: path },
  });
  const chats = [
    row("old", "2026-01-01T00:00:00Z", "/w/old"),
    row("new", "2026-01-03T00:00:00Z", "/w/new"),
    row("mine", "2026-01-04T00:00:00Z", "/w/mine"),
    row("other", "2026-01-05T00:00:00Z", "/w/other", "/p/other"),
  ];
  assert.equal(previousWorktree(chats, PROJECT, "mine")?.path, "/w/new");
  assert.equal(previousWorktree([], PROJECT), null);
  // The worktree that the new chat already uses is no other choice.
  const inNew = inWorktree(PROJECT, { path: "/w/new", branch: null });
  assert.equal(previousWorktree(chats, inNew, "mine")?.path, "/w/old");
});

void test("a worktree chat works in its worktree, and its project stays the folder", () => {
  const chat = parseWorkspace({
    repo_provider: "local",
    repo_path: "/p/app",
    env_mode: "worktree",
    worktree_path: "/w/app/fix",
    worktree_branch: "fix",
  })!;
  assert.equal(workspaceFolder(chat), "/w/app/fix");
  assert.equal(projectOf(chat).path, "/p/app");
  assert.equal(projectOf(chat).worktreePath, undefined);
});

void test("only worktree codes are worktree errors", () => {
  assert.equal(isWorktreeError("agent.worktree.missing"), true);
  assert.equal(isWorktreeError("agent.workspace.locked"), false);
  assert.equal(isWorktreeError(null), false);
});
