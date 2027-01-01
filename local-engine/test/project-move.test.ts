/** A chat moves to another project or into its own worktree; its next turn runs in the new folder. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync, realpathSync, statSync } from "node:fs";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { createProjectMove } from "../src/chat-folder.ts";
import { T3Connection } from "../src/connection.ts";
import { createNativeWork } from "../src/family.ts";
import { openLocalChat, type Sidecar } from "../src/index.ts";
import { Shell } from "../src/shell.ts";
import { createThreads } from "../src/threads.ts";
import { FAKE_ACCOUNT, startTestSidecar } from "./harness.ts";

let sidecar: Sidecar;
let connection: T3Connection;
let shell: Shell;
let one: string;
let two: string;

before(async () => {
  const started = await startTestSidecar();
  sidecar = started.sidecar;
  one = join(started.baseDir, "one");
  two = join(started.baseDir, "הפרויקט השני");
  mkdirSync(one);
  mkdirSync(two);
  const chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  await chat.threads.create({ id: "mover", folder: one, title: "Mover", model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required" });
  await chat.threads.fork({ chatId: "mover", newChatId: "side", title: "Side", sideChat: true });
  // One client at a time.
  await chat.close();
  connection = await T3Connection.connect({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  shell = new Shell(connection);
});
after(async () => {
  await connection?.close();
  await sidecar?.stop();
});

test("a chat moves to a folder that has no project yet, and back", async () => {
  const { moveToProject } = createProjectMove({ connection, shell });
  assert.equal(await moveToProject("mover", two), two);
  assert.equal(shell.folderPath(shell.thread("mover").projectId), two);
  assert.equal(await moveToProject("mover", one), one);
  assert.equal(shell.folderPath(shell.thread("mover").projectId), one);
});

test("a chat works in any folder and stays in its project", async () => {
  const { moveToFolder, moveToProject } = createProjectMove({ connection, shell });
  assert.equal(await moveToFolder("mover", two), realpathSync(two));
  const { projectId, worktreePath } = shell.thread("mover");
  assert.deepEqual([shell.folderPath(projectId), worktreePath], [one, realpathSync(two)]);
  assert.equal(await moveToFolder("side", two), realpathSync(two), "a side chat may do this too");
  await assert.rejects(moveToFolder("mover", join(two, "missing")), { code: "refused" });
  await assert.rejects(moveToFolder("nobody", two), { code: "not_found" });
  await moveToProject("mover", one);
  assert.equal(shell.thread("mover").worktreePath, null);
});

test("a chat leaves its project for a folder of its own", async () => {
  const { leaveProject, moveToProject } = createProjectMove({ connection, shell });
  const own = await leaveProject("mover");
  assert.ok(statSync(own).isDirectory());
  assert.notEqual(shell.folderPath(shell.thread("mover").projectId), one);
  assert.equal(shell.thread("mover").worktreePath, own);
  const noProject = () => shell.summaries().find(({ id }) => id === "mover")?.noProject;
  assert.equal(await shell.until(() => noProject()), true);
  assert.equal(await leaveProject("mover"), own, "a second time keeps the folder");
  await assert.rejects(leaveProject("side"), { code: "refused" });
  await assert.rejects(leaveProject("nobody"), { code: "not_found" });
  await moveToProject("mover", one);
  assert.equal(noProject(), undefined, "a chat in a project");
});

test("a side chat stays with its chat, and an unknown chat is not found", async () => {
  const { moveToProject } = createProjectMove({ connection, shell });
  await assert.rejects(moveToProject("side", two), { code: "refused" });
  assert.equal(shell.folderPath(shell.thread("side").projectId), one);
  await assert.rejects(moveToProject("nobody", two), { code: "not_found" });
});

test("a chat that no provider started by itself has no hidden subagents", async () => {
  assert.deepEqual(await createNativeWork({ connection }).nativeWork("mover"), []);
});

test("the log of a hidden subagent keeps its steps and tool calls", async () => {
  const calls: unknown[] = [];
  const step = { index: 4, type: "tool", status: "done", text: "Reads", toolCalls: [{ name: "read", input: "a.ts" }] };
  const answer = { children: [
    { conversationId: "c1", role: "Research", prompt: "Look", truncated: true, steps: [step] },
    { conversationId: "c2", role: "Test", prompt: "Run", truncated: false, steps: null },
  ] };
  const fake = { call: async (...sent: unknown[]) => { calls.push(sent); return answer; } } as unknown as T3Connection;
  assert.deepEqual(await createNativeWork({ connection: fake }).nativeWork("child"), answer.children);
  assert.deepEqual(calls, [["orchestration.getNativeChildWork", { threadId: "child" }]]);
});

test("a chat in a new worktree asks T3 for the repositories that the user kept, and for all when the user changed none", async () => {
  const git = (...args: string[]) => execFileSync("git", ["-c", "user.name=t", "-c", "user.email=t@example.invalid", ...args], { cwd: one });
  git("init", "-q", "-b", "main");
  git("commit", "-q", "--allow-empty", "-m", "base");
  const asked: Array<Record<string, unknown>> = [];
  // The launch stops here: only what the adapter asks of T3 matters.
  const recording = new Proxy(connection, {
    get: (target, name) => {
      if (name !== "call") return typeof target[name as never] === "function" ? (target[name as never] as () => void).bind(target) : target[name as never];
      return (method: string, input: { workspaceStrategy?: Record<string, unknown> }) => {
        if (!input.workspaceStrategy) return target.call(method as never, input as never);
        asked.push(input.workspaceStrategy);
        return Promise.reject(new Error("stop"));
      };
    },
  });
  const { create } = createThreads({ connection: recording, shell }, { unregister: async () => {} } as never);
  const start = (id: string, repositories?: string[]) =>
    create({ id, folder: one, title: id, model: { account: FAKE_ACCOUNT, model: "default" }, permissionMode: "approval-required", workspace: { type: "new-worktree", baseRef: "main", ...(repositories ? { repositories } : {}) } });
  await assert.rejects(start("kept", [two]), /stop/);
  await assert.rejects(start("none", []), /stop/);
  await assert.rejects(start("all"), /stop/);
  assert.deepEqual(asked.map(({ repositories }) => repositories), [[{ path: two }], [], undefined]);
});
