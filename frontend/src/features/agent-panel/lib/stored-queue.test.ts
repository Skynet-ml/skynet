import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { test } from "node:test";

registerHooks({
  resolve(specifier, context, nextResolve) {
    const url = specifier.startsWith("@/")
      ? new URL(`../../../${specifier.slice(2)}`, import.meta.url)
      : specifier.startsWith("./") && context.parentURL?.includes("/shared/")
        ? new URL(specifier, context.parentURL)
        : null;
    if (url && !/\.[a-z]+$/.test(url.pathname))
      return { shortCircuit: true, url: `${url.href}.ts` };
    return nextResolve(specifier, context);
  },
});

const { clearStoredDrafts } = await import("../../../shared/lib/composer-draft-storage.ts");
const { clearOtherOwners } = await import("./composer-drafts.ts");
const { queueRecord } = await import("./stored-queue.ts");

function memory() {
  const map = new Map<string, string>();
  return {
    map,
    get length() {
      return map.size;
    },
    key: (i: number) => [...map.keys()][i] ?? null,
    getItem: (key: string) => map.get(key) ?? null,
    setItem: (key: string, value: string) => void map.set(key, value),
    removeItem: (key: string) => void map.delete(key),
  };
}

test("a chat's queue comes back with its files and mode, and bad items stay out", () => {
  const storage = memory();
  const record = queueRecord("me", "c1", storage);
  const extra = { media: [{ id: "m1", name: "a.png", kind: "image" as const, url: "blob:x" }] };
  record.write([{ id: "1", text: "look", extra, mode: "plan" }]);
  assert.deepEqual(queueRecord("me", "c1", storage).read(), [
    { text: "look", modelParts: [], extra, mode: "plan" },
  ]);
  assert.deepEqual(queueRecord("me", "c2", storage).read(), []);
  storage.setItem(record.key, '[{"text":1},null,{"text":"ok"}]');
  assert.deepEqual(record.read(), [{ text: "ok", modelParts: [] }]);
  // The window closed while the message was on its way to the engine, so only the user may send it again.
  record.write([{ id: "1", text: "moving", serverId: "m9", pulling: true }]);
  assert.deepEqual(record.read(), [{ text: "moving", modelParts: [], uncertain: true }]);
  storage.setItem(record.key, "not json");
  assert.deepEqual(record.read(), []);
  record.write([]);
  assert.equal(storage.map.size, 0);
});

test("a deleted chat and another account take the queue away with the drafts", () => {
  const storage = memory();
  queueRecord("me", "c1", storage).write([{ id: "1", text: "a" }]);
  queueRecord("other", "c2", storage).write([{ id: "1", text: "b" }]);
  clearOtherOwners("me", storage);
  assert.equal(storage.map.size, 1);
  clearStoredDrafts((key: string) => key.endsWith(":c:c1"), storage);
  assert.equal(storage.map.size, 0);
});
