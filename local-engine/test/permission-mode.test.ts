/** Which chats a change of the permission mode reaches. The connection is a fake, so no T3 server runs. */
import assert from "node:assert/strict";
import { test } from "node:test";
import { createTurns } from "../src/turns.ts";

const side = { id: "side", archivedAt: null, lineage: { sideChat: true, parentThreadId: "main" } };

test("a mode for one turn stays away from the side chats", async () => {
  const changed: string[] = [];
  const turns = createTurns({
    shell: { ready: async () => {}, threads: () => [side], thread: () => ({ runtimeMode: "full-access" }), until: async (test: () => unknown) => test() },
    connection: { command: async (command: { threadId: string }) => void changed.push(command.threadId) },
  } as never);
  await turns.setPermissionMode("main", "full-access", true);
  assert.deepEqual(changed, ["main"]);
  await turns.setPermissionMode("main", "full-access");
  assert.deepEqual(changed, ["main", "main", "side"]);
});

test("the change ends when the list of the chats shows the new mode", async () => {
  const main = { runtimeMode: "approval-required" };
  const shown = Promise.withResolvers<void>();
  const until = async (find: () => unknown) => {
    assert.equal(find(), undefined);
    await shown.promise;
    return find();
  };
  const turns = createTurns({ shell: { thread: () => main, until }, connection: { command: async () => {} } } as never);
  let done = false;
  const change = turns.setPermissionMode("main", "full-access", true).then(() => { done = true; });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(done, false);
  main.runtimeMode = "full-access";
  shown.resolve();
  await change;
});
