/** Which chats a change of the permission mode reaches. The connection is a fake, so no T3 server runs. */
import assert from "node:assert/strict";
import { test } from "node:test";
import { createTurns } from "../src/turns.ts";

const side = { id: "side", archivedAt: null, lineage: { sideChat: true, parentThreadId: "main" } };

test("a mode for one turn stays away from the side chats", async () => {
  const changed: string[] = [];
  const turns = createTurns({
    shell: { ready: async () => {}, threads: () => [side] },
    connection: { command: async (command: { threadId: string }) => void changed.push(command.threadId) },
  } as never);
  await turns.setPermissionMode("main", "full-access", true);
  assert.deepEqual(changed, ["main"]);
  await turns.setPermissionMode("main", "full-access");
  assert.deepEqual(changed, ["main", "main", "side"]);
});
