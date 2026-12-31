import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

const engineStub = `data:text/javascript,${encodeURIComponent("export const engineCall = (...args) => globalThis.engineCall(...args);")}`;
registerHooks({
  resolve(specifier, context, nextResolve) {
    if (specifier === "@/features/local-engine") return { shortCircuit: true, url: engineStub };
    return nextResolve(specifier, context);
  },
});
const { importProject, projectClis, projectsToOffer, splitProjectPath, startsPicked } = await import(
  "./project-import.ts"
);

const NOW = Date.parse("2026-06-30T12:00:00Z");
const entry = (folder: string, more: object = {}) => ({
  id: `folder:${folder}`,
  driver: "claudeAgent, codex",
  title: folder,
  folder,
  updatedAt: "2026-06-20T12:00:00.000Z",
  chats: 3,
  git: true,
  known: false,
  ...more,
});

test("recent repositories with a few chats start ticked, the others do not", () => {
  assert.ok(startsPicked(entry("/a"), NOW));
  assert.ok(!startsPicked(entry("/a", { git: false }), NOW));
  assert.ok(!startsPicked(entry("/a", { chats: 2 }), NOW));
  assert.ok(!startsPicked(entry("/a", { updatedAt: "" }), NOW));
  assert.ok(!startsPicked(entry("/a", { updatedAt: "2026-05-01T00:00:00.000Z" }), NOW));
  assert.ok(!startsPicked(entry("/a", { updatedAt: "2026-07-01T00:00:00.000Z" }), NOW));
});

test("the list has only new folders, repositories first and the newest on top", () => {
  const offered = projectsToOffer([
    entry("/plain", { git: false, updatedAt: "2026-06-29T00:00:00.000Z" }),
    entry("/old", { updatedAt: "2026-01-01T00:00:00.000Z" }),
    entry("/known", { known: true }),
    entry("/new"),
    entry("/one-chat", { chats: undefined }),
    entry("/broken", { chats: undefined, error: "raw" }),
  ]);
  assert.deepEqual(offered.map((project) => project.folder), ["/new", "/old", "/plain"]);
});

test("a path splits into the folder's name and the path above it", () => {
  assert.deepEqual(splitProjectPath("/work/my app/"), { name: "my app", parent: "/work/" });
  assert.deepEqual(splitProjectPath("C:\\work\\app"), { name: "app", parent: "C:\\work\\" });
  assert.deepEqual(splitProjectPath("/"), { name: "/", parent: "" });
});

test("only the CLIs that the app knows get a logo", () => {
  assert.deepEqual(projectClis("claudeAgent, codex, pi, other"), ["claude-code", "codex-cli", "pi"]);
});

test("an import counts the chats that came in, not the refused ones", async () => {
  const calls: unknown[] = [];
  Object.assign(globalThis, {
    engineCall: async (...args: unknown[]) => {
      calls.push(args);
      return [
        { sessionId: "folder:/a", chatId: "one", error: null },
        { sessionId: "folder:/a", chatId: null, error: "raw" },
      ];
    },
  });
  assert.equal(await importProject("folder:/a"), 1);
  assert.deepEqual(calls, [["import", "import", ["folder:/a"]]]);
});
