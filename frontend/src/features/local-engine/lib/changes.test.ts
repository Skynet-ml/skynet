import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { beforeEach, test } from "node:test";
import type { ChatSummary } from "../types";

const stub = (code: string) => `data:text/javascript,${encodeURIComponent(code)}`;
const stubs: Record<string, string> = {
  "./client": stub("export const engineCall = (...args) => globalThis.answer(...args);"),
  "./chats": stub(
    "export const knownEngineChats = () => globalThis.chats; export const knownEngineChat = (id) => globalThis.chats.find((each) => each.id === id); export const noteEngineChat = (chat) => globalThis.noted = chat;",
  ),
  "./patch": new URL("./patch.ts", import.meta.url).href,
};
registerHooks({
  resolve: (specifier, context, nextResolve) =>
    stubs[specifier] ? { shortCircuit: true, url: stubs[specifier] } : nextResolve(specifier, context),
});

// @ts-expect-error TS5097: node --experimental-strip-types needs the .ts extension to load this file in tests.
const { engineBranches, engineChanges, engineCommits, moveEngineChat, switchEngineBranch, WHOLE_CHAT } = await import("./changes.ts");
// @ts-expect-error TS5097: see above.
const { readPatch, MAX_FILE_LINES } = await import("./patch.ts");

const shared = globalThis as unknown as {
  answer: (group: string, method: string, ...args: unknown[]) => Promise<unknown>;
  chats: Partial<ChatSummary>[];
};
let calls: unknown[][] = [];
const serve = (answers: Record<string, unknown>) => {
  shared.answer = async (group, method, ...args) => {
    calls.push([`${group}.${method}`, ...args]);
    return answers[`${group}.${method}`];
  };
};
beforeEach(() => {
  calls = [];
  shared.chats = [
    { id: "a", title: "A", folder: "/work/shop", worktreePath: "/trees/shop-1", branch: "dev", status: "idle" },
    { id: "b", title: "B", folder: "/trees/shop-1", worktreePath: null, status: "running" },
    { id: "c", title: "C", folder: "/work/shop", worktreePath: null, status: "running" },
  ];
});

const EDIT = [
  "diff --git a/src/app.py b/src/app.py",
  "index 111..222 100644",
  "--- a/src/app.py",
  "+++ b/src/app.py",
  "@@ -1,2 +1,2 @@",
  " keep",
  "--- old",
  "+++ new",
  "\\ No newline at end of file",
  "",
].join("\n");

test("reads edits, new, removed, renamed, binary, linked and mode-only files", () => {
  const patch =
    EDIT +
    [
      "diff --git a/new file.txt b/new file.txt",
      "new file mode 100644",
      "index 000..111",
      "--- /dev/null",
      "+++ b/new file.txt\t",
      "@@ -0,0 +1 @@",
      "+hello\r",
      'diff --git "a/\\327\\251.txt" "b/\\327\\251.txt"',
      "deleted file mode 100644",
      '--- "a/\\327\\251.txt"',
      "+++ /dev/null",
      "@@ -1 +0,0 @@",
      "-x",
      "diff --git a/one.txt b/two.txt",
      "similarity index 100%",
      "rename from one.txt",
      "rename to two.txt",
      "diff --git a/pic.png b/pic.png",
      "index 1..2 100644",
      "Binary files a/pic.png and b/pic.png differ",
      "diff --git a/run.sh b/run.sh",
      "old mode 100644",
      "new mode 100755",
      "diff --git a/link b/link",
      "new file mode 120000",
      "--- /dev/null",
      "+++ b/link",
      "@@ -0,0 +1 @@",
      "+target",
      "",
    ].join("\n");
  const files = readPatch(patch);
  assert.deepEqual(
    files.map((each) => [each.path, each.change, each.added, each.removed, each.note]),
    [
      ["src/app.py", "edited", 1, 1, null],
      ["new file.txt", "added", 1, 0, null],
      ["ש.txt", "removed", 0, 1, null],
      ["two.txt", "renamed", 0, 0, null],
      ["pic.png", "edited", null, null, "binary"],
      ["run.sh", "edited", 0, 0, "mode"],
      ["link", "added", 1, 0, "link"],
    ],
  );
  assert.deepEqual(files[0]?.hunks, [
    { old_start: 1, new_start: 1, lines: [" keep", "--- old", "+++ new"] },
  ]);
  assert.deepEqual(files[1]?.hunks[0]?.lines, ["+hello"]);
  assert.equal(files[3]?.old_path, "one.txt");
});

test("cuts a long file and hides the lines of an environment file", () => {
  const long = `diff --git a/big b/big\n--- a/big\n+++ b/big\n@@ -0,0 +1,900 @@\n${"+x\n".repeat(900)}`;
  const env = "diff --git a/.env.local b/.env.local\n--- a/.env.local\n+++ b/.env.local\n@@ -1 +1 @@\n-A=1\n+A=2\n";
  const [big, secret] = readPatch(long + env);
  assert.equal(big?.added, 900);
  assert.equal(big?.hunks[0]?.lines.length, MAX_FILE_LINES);
  assert.equal(big?.cut, true);
  assert.equal(secret?.note, "private");
  assert.deepEqual(secret?.hunks, []);
  assert.equal(readPatch(EDIT, true)[0]?.cut, true);
});

const CHECKPOINTS = [
  { turnNumber: 0, ready: true, files: [] },
  { turnNumber: 1, ready: true, files: [{}] },
  { turnNumber: 2, ready: true, files: [] },
  { turnNumber: 3, ready: true, files: [{}] },
  { turnNumber: 4, ready: false, files: [{}] },
];

test("shows the folder, a branch, one turn and the whole chat", async () => {
  serve({
    "checkpoints.list": CHECKPOINTS,
    "changes.preview": { patch: EDIT, truncated: false, baseRef: null, headRef: "dev", commit: "abc" },
    "changes.turns": [{ folder: "", patch: EDIT }, { folder: "lib", patch: EDIT }],
    "changes.repositories": ["lib"],
  });
  const start = await engineChanges("a", { against: "", turn: null, commit: null, ignoreSpace: false });
  assert.equal(start.repository, "shop-1");
  assert.equal(start.commit, "abc");
  assert.deepEqual(start.turns, [1, 3]);
  // A nested repository has its own changes, named from the chat's folder.
  assert.deepEqual(calls.at(-1), [
    "changes.preview",
    "a",
    { source: "working-tree", repository: "lib", ignoreWhitespace: false },
  ]);
  assert.deepEqual(start.files.map((file) => file.path), ["src/app.py", "lib/src/app.py"]);
  await engineChanges("a", { against: "main", turn: null, commit: null, ignoreSpace: true });
  assert.deepEqual(calls.at(-1), ["changes.preview", "a", { source: "branch", baseRef: "main", ignoreWhitespace: true }]);
  await engineChanges("a", { against: "", turn: 3, commit: null, ignoreSpace: false });
  assert.deepEqual(calls.at(-1), ["changes.turns", "a", { from: 2, to: 3, ignoreWhitespace: false }]);
  const all = await engineChanges("a", { against: "", turn: WHOLE_CHAT, commit: null, ignoreSpace: false });
  assert.deepEqual(calls.at(-1), ["changes.turns", "a", { from: 0, to: 3, ignoreWhitespace: false }]);
  assert.deepEqual(all.files.map((file) => file.path), ["src/app.py", "lib/src/app.py"]);
  assert.equal(all.added, 2);
});

test("lists the commits of each repository and shows one", async () => {
  serve({
    "changes.repositories": ["lib"],
    "changes.commits": { commits: [{ sha: "c1", subject: "Fix", committedAt: "" }], truncated: false },
    "checkpoints.list": [],
    "changes.preview": { patch: EDIT, truncated: false, baseRef: null, headRef: null, commit: null },
  });
  const commits = await engineCommits("a");
  assert.deepEqual(commits, [
    { sha: "c1", subject: "Fix", repository: "" },
    { sha: "c1", subject: "Fix", repository: "lib" },
  ]);
  assert.deepEqual(calls.at(-1), ["changes.commits", "a", "", "lib"]);
  const shown = await engineChanges("a", { against: "", turn: null, commit: commits[1]!, ignoreSpace: false });
  assert.deepEqual(calls.at(-1), [
    "changes.preview",
    "a",
    { source: "commit", commitSha: "c1", repository: "lib", ignoreWhitespace: false },
  ]);
  assert.equal(shown.commit, "c1");
  assert.equal(shown.files[0]?.path, "lib/src/app.py");
});

test("moves a chat to another worktree and reads the branches there", async () => {
  serve({
    "threads.get": { chat: { id: "a", folder: "/work/shop", worktreePath: "/trees/other" } },
    "worktrees.listRefs": [
      { name: "other", isRemote: false, current: false, isDefault: false, worktreePath: "/trees/other" },
    ],
  });
  const found = await moveEngineChat("a", "/trees/other");
  assert.deepEqual(calls[0], ["worktrees.move", "a", "/trees/other"]);
  assert.equal(found.current, "other");
});

test("reads and switches branches of the worktree, and names other busy chats there", async () => {
  serve({
    "worktrees.listRefs": [
      { name: "dev", isRemote: false, current: false, isDefault: false, worktreePath: "/trees/shop-1" },
      { name: "main", isRemote: false, current: true, isDefault: true, worktreePath: null },
    ],
  });
  const found = await switchEngineBranch("a", "topic", true);
  assert.deepEqual(calls, [
    ["git.createBranch", "a", "topic"],
    ["worktrees.listRefs", "/work/shop"],
  ]);
  assert.deepEqual([found.git, found.current, found.base, found.busy_chats], [true, "dev", "main", ["B"]]);
  // Git refuses a branch that is open in another folder, so the picker must know it.
  assert.equal(found.branches.find((each) => each.name === "main")?.worktree_path, "/work/shop");
  serve({ "worktrees.listRefs": [] });
  assert.equal((await engineBranches("a")).git, false);
});
