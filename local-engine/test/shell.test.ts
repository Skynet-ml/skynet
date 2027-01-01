/** The chat list: an archived chat stays in it, also after a new connection and a reconnect. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";

import { openLocalChat, startSidecar, type LocalChat, type Sidecar } from "../src/index.ts";
import { FAKE_ACCOUNT, makeBaseDir, sidecarOptions } from "./harness.ts";
import { T3Connection } from "../src/connection.ts";
import { createMcp } from "../src/mcp.ts";
import { pullAt } from "../src/pull-reviews.ts";
import { Shell } from "../src/shell.ts";
import { DateTime, ORCHESTRATION, WS_METHODS } from "../src/t3.ts";
import { createThreads } from "../src/threads.ts";

const model = { account: FAKE_ACCOUNT, model: "default" };
const connect = (sidecar: Sidecar) => openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
const until = async (check: () => boolean, what: string) => {
  for (let tries = 0; !check(); tries++) {
    assert.ok(tries < 400, `No ${what}`);
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
};

test("archive keeps the chat in the list; restore, rename, restart and delete show the right state", async () => {
  const baseDir = makeBaseDir();
  const folder = join(baseDir, "project");
  mkdirSync(folder);
  let sidecar = await startSidecar(sidecarOptions(baseDir));
  const chat = await connect(sidecar);
  let next: LocalChat | undefined;
  const entry = async (from = chat) => (await from.threads.list()).find((item) => item.id === "kept");
  try {
    await chat.threads.create({ id: "kept", folder, title: "Kept", model, permissionMode: "approval-required" });
    await chat.threads.setArchived("kept", true);
    assert.equal((await entry())?.archived, true);

    // Restore works at once, and the thread update clears the local archive time.
    await chat.threads.setArchived("kept", false);
    assert.equal((await entry())?.archived, false);
    await chat.threads.setArchived("kept", true);

    // The same connection after a restart of T3.
    const { port } = sidecar;
    await sidecar.stop();
    sidecar = await startSidecar({ ...sidecarOptions(baseDir), port });
    await until(() => chat.connectionState === "connected", "reconnect");
    assert.equal((await entry())?.archived, true);

    // A restart of the engine with T3 still alive: a second sign-in with the same token.
    next = await connect(sidecar);
    assert.equal((await entry(next))?.archived, true);
    await until(() => chat.connectionState === "closed", "end of the older client");
    await assert.rejects(chat.turns.stop("kept"), { code: "refused", message: /Another client/ });

    await next.threads.setArchived("kept", false);
    assert.equal((await entry(next))?.archived, false);
    await next.threads.setArchived("kept", true);
    await next.threads.delete("kept");
    assert.equal(await entry(next), undefined);
  } finally {
    await next?.close();
    await chat.close();
    await sidecar.stop();
  }
});

test("the git identity of a folder does not empty the list", async () => {
  const baseDir = makeBaseDir();
  const plain = join(baseDir, "plain");
  const git = join(baseDir, "git");
  mkdirSync(plain);
  mkdirSync(git);
  for (const args of [["init", "-q"], ["remote", "add", "origin", "https://example.invalid/owner/repo.git"]])
    execFileSync("/usr/bin/git", args, { cwd: git, env: sidecarOptions(baseDir).env });
  const sidecar = await startSidecar(sidecarOptions(baseDir));
  const raw = await T3Connection.connect({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  const shell = new Shell(raw);
  try {
    let identity: () => void = () => {};
    const arrived = new Promise<void>((resolve) => (identity = resolve));
    raw.subscribe(ORCHESTRATION.subscribeShell, () => ({}), (item) => {
      if (item.kind === "snapshot" && item.resolvedRepositoryIdentityRoots?.includes(git)) identity();
    }, assert.fail);
    const threads = createThreads({ connection: raw, shell }, createMcp({ connection: raw, shell }));
    await threads.create({ id: "in-plain", folder: plain, title: "Plain", model, permissionMode: "approval-required" });
    await threads.create({ id: "in-git", folder: git, title: "Git", model, permissionMode: "approval-required" });
    await arrived;
    await new Promise((resolve) => setTimeout(resolve, 300));
    assert.deepEqual((await threads.list()).map((entry) => [entry.id, entry.folder]).sort(), [["in-git", git], ["in-plain", plain]]);
  } finally {
    shell.close();
    await raw.close();
    await sidecar.stop();
  }
});

test("a folder with a slash at its end and a host with a port find their project", async () => {
  const project = (id: string, workspaceRoot: string, canonicalKey: string) => ({ id, workspaceRoot, repositoryIdentity: { canonicalKey } });
  const projects = [
    project("ssh", "/work/ssh", "git.example.com/acme/demo"),
    project("https", "/work/https", "git.example.com:8443/acme/web"),
    project("root", "/", "git.example.com/acme/root"),
  ];
  const feeds = new Map<string, (item: unknown) => void>();
  const shell = new Shell({
    call: async () => ({ threads: [] }),
    subscribe: (method: string, _input: unknown, listener: (item: unknown) => void) => (feeds.set(method, listener), () => {}),
  } as unknown as T3Connection);
  feeds.get(ORCHESTRATION.subscribeShell)!({ kind: "snapshot", snapshot: { projects, threads: [] } });
  await shell.ready();
  assert.deepEqual(["/work/ssh", "/work/ssh/", "/", "/work"].map((folder) => shell.projectIdForFolder(folder)), ["ssh", "ssh", "root", undefined]);
  const of = (url: string) => {
    const { host, repository } = pullAt(url)!;
    return shell.projectIdForRepository(host, repository);
  };
  assert.equal(pullAt("https://Git.example.com:8443/acme/web/pull/7")?.host, "git.example.com:8443");
  assert.equal(of("https://git.example.com:8443/acme/web/pull/7"), "https");
  // An SSH remote does not say the port of the web address.
  assert.equal(of("https://git.example.com:8443/acme/demo/pull/7"), "ssh");
  assert.equal(of("https://git.example.com/acme/web/pull/7"), undefined);
  shell.close();
});

test("a chat says its linked issues and how many of its terminals run a program", async () => {
  const feeds = new Map<string, (item: unknown) => void>();
  let open = 0;
  const shell = new Shell({
    call: async () => ({ threads: [] }),
    subscribe: (method: string, _input: unknown, listener: (item: unknown) => void) => {
      open += 1;
      feeds.set(method, listener);
      return () => void (open -= 1);
    },
  } as unknown as T3Connection);
  const now = DateTime.nowUnsafe();
  const thread = (id: string, more = {}) => ({
    id, projectId: "p1", title: id, status: "idle", modelSelection: { instanceId: "codex", model: "m" }, runtimeMode: "approval-required",
    interactionMode: "default", branch: null, worktreePath: null, archivedAt: null, pendingRuntimeRequest: null, lineage: { parentThreadId: null },
    latestRunId: null, latestUserMessageAt: null, settledAt: null, deletedAt: null, createdAt: now, updatedAt: now, ...more,
  });
  const issues = [{ displayKey: "ENG-7", title: "Slow start", url: "https://example.invalid/ENG-7" }];
  feeds.get(ORCHESTRATION.subscribeShell)!({ kind: "snapshot", snapshot: { projects: [], threads: [thread("a", { issues }), thread("b", { issues: [] })] } });
  await shell.ready();
  let changes = 0;
  shell.onChange(() => (changes += 1), assert.fail);
  const facts = () => shell.summaries().map(({ id, issues, runningTerminals }) => [id, issues, runningTerminals]);
  const linked = [{ key: "ENG-7", title: "Slow start" }];
  assert.deepEqual(facts(), [["a", linked, undefined], ["b", undefined, undefined]]);

  const terminal = (threadId: string, terminalId: string, hasRunningSubprocess: boolean) => ({ threadId, terminalId, hasRunningSubprocess });
  const list = feeds.get(WS_METHODS.subscribeTerminalMetadata)!;
  list({ type: "snapshot", terminals: [terminal("a", "t1", true), terminal("a", "t2", false)] });
  assert.deepEqual([facts()[0], changes], [["a", linked, 1], 1]);
  list({ type: "upsert", terminal: terminal("a", "t1", true) });
  assert.equal(changes, 1, "the same number sends nothing");
  list({ type: "upsert", terminal: terminal("a", "t2", true) });
  list({ type: "remove", threadId: "a", terminalId: "t1" });
  list({ type: "upsert", terminal: terminal("b", "t1", true) });
  assert.deepEqual([facts(), changes], [[["a", linked, 1], ["b", undefined, 1]], 4]);
  // The whole list comes again after a lost connection.
  list({ type: "snapshot", terminals: [] });
  assert.deepEqual(facts(), [["a", linked, undefined], ["b", undefined, undefined]]);
  shell.close();
  assert.equal(open, 0);
});

test("a chat says how many of its subagents run and the last two accounts that it used before", async () => {
  let feed!: (item: unknown) => void;
  const shell = new Shell({
    call: async () => ({ threads: [] }),
    subscribe: (method: string, _input: unknown, listener: (item: unknown) => void) => {
      if (method === ORCHESTRATION.subscribeShell) feed = listener;
      return () => {};
    },
  } as unknown as T3Connection);
  const now = DateTime.nowUnsafe();
  const thread = (id: string, more = {}) => ({
    id, projectId: "p1", title: id, status: "idle", modelSelection: { instanceId: "codex", model: "m" }, runtimeMode: "approval-required",
    interactionMode: "default", branch: null, worktreePath: null, archivedAt: null, pendingRuntimeRequest: null, lineage: { parentThreadId: null },
    latestRunId: null, latestUserMessageAt: null, settledAt: null, deletedAt: null, createdAt: now, updatedAt: now, ...more,
  });
  feed({ kind: "snapshot", snapshot: { projects: [], threads: [
    thread("a", { runningSubagentCount: 2, providerInstanceHistory: ["pi", "opencode", "codex", "claudeAgent"] }),
    thread("b", { runningSubagentCount: 0, providerInstanceHistory: ["codex"] }),
    thread("old"),
    // The user picked Codex again, and the last run was on Claude.
    thread("back", { providerInstanceHistory: ["codex", "claudeAgent"], runtime: { providerInstanceId: "claudeAgent" } }),
  ] } });
  await shell.ready();
  const facts = shell.summaries().map((chat) => [chat.id, chat.runningSubagents, chat.earlierAccounts]);
  assert.deepEqual(facts, [
    ["a", 2, ["opencode", "claudeAgent"]], ["b", undefined, undefined], ["old", undefined, undefined], ["back", undefined, ["claudeAgent"]],
  ]);
  assert.ok(!("runningSubagents" in shell.summaries()[1]!));
  shell.close();
});

test("the one list of T3 has the older settled chats too", async () => {
  let feed!: (item: unknown) => void;
  let asked: unknown;
  const shell = new Shell({
    call: async () => ({ threads: [] }),
    subscribe: (method: string, input: () => unknown, listener: (item: unknown) => void) => {
      if (method === ORCHESTRATION.subscribeShell) [feed, asked] = [listener, input()];
      return () => {};
    },
  } as unknown as T3Connection);
  assert.deepEqual(asked, {}, "T3 leaves out older settled chats only when omitOlderSettled asks for it");
  const old = DateTime.makeUnsafe("2020-01-01T00:00:00Z");
  feed({ kind: "snapshot", snapshot: { projects: [], threads: [{
    id: "old", projectId: "p1", title: "Old", status: "idle", modelSelection: { instanceId: "codex", model: "m" }, runtimeMode: "approval-required",
    interactionMode: "default", branch: null, worktreePath: null, archivedAt: null, pendingRuntimeRequest: null, lineage: { parentThreadId: null },
    latestRunId: null, latestUserMessageAt: null, settledOverride: "settled", settledAt: old, deletedAt: null, createdAt: old, updatedAt: old,
  }] } });
  await shell.ready();
  assert.deepEqual(shell.summaries().map(({ id }) => id), ["old"]);
  shell.close();
});

test("a chat names the pull request of its branch only while no link is current", async () => {
  let feed!: (item: unknown) => void;
  const shell = new Shell({
    call: async () => ({ threads: [] }),
    subscribe: (method: string, _input: unknown, listener: (item: unknown) => void) => {
      if (method === ORCHESTRATION.subscribeShell) feed = listener;
      return () => {};
    },
  } as unknown as T3Connection);
  const now = DateTime.nowUnsafe();
  const url = "https://example.invalid/o/r/pull/7";
  const branchPullRequest = { projectId: "p1", repository: "o/r", number: 7, url };
  const link = { host: "example.invalid", repository: "o/r", number: 8, url: "https://example.invalid/o/r/pull/8", source: "manual", linkedAt: "2026-12-01T00:00:00Z", snapshot: null, stack: null };
  const thread = (id: string, more = {}) => ({
    id, projectId: "p1", title: id, status: "idle", modelSelection: { instanceId: "codex", model: "m" }, runtimeMode: "approval-required",
    interactionMode: "default", branch: "feature", worktreePath: null, archivedAt: null, pendingRuntimeRequest: null, lineage: { parentThreadId: null },
    latestRunId: null, latestUserMessageAt: null, settledAt: null, deletedAt: null, createdAt: now, updatedAt: now, ...more,
  });
  feed({ kind: "snapshot", snapshot: { projects: [], threads: [
    thread("branch", { branchPullRequest }), thread("linked", { branchPullRequest, pullRequests: [link] }), thread("none", { branchPullRequest: null }), thread("old"),
  ] } });
  await shell.ready();
  assert.deepEqual(shell.summaries().map((chat) => [chat.id, chat.branchPull]), [["branch", url], ["linked", undefined], ["none", undefined], ["old", undefined]]);
  shell.close();
});
