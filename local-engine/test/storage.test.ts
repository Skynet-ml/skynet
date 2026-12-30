/** The size of T3's database, on a real server and with a fake stream. */
import assert from "node:assert/strict";
import { statSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import type { Context } from "../src/context.ts";
import { openLocalChat, startSidecar } from "../src/index.ts";
import { createStorage } from "../src/storage.ts";
import { makeBaseDir, sidecarOptions } from "./harness.ts";

test("T3 reports the size of its database file", async () => {
  const baseDir = makeBaseDir();
  const sidecar = await startSidecar(sidecarOptions(baseDir));
  try {
    const chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
    try {
      const size = await chat.storage.database();
      assert.ok(size && size.bytes > 0, JSON.stringify(size));
      assert.ok(size.freeBytes >= 0 && size.freeBytes <= size.bytes);
      assert.ok(statSync(join(baseDir, "userdata/statev2.sqlite")).size > 0);
    } finally {
      await chat.close();
    }
  } finally {
    await sidecar.stop();
  }
});

/** A connection whose stream gives these items, and that counts the closed streams. */
const fake = (items: ReadonlyArray<unknown>) => {
  const state = { stopped: 0 };
  const subscribe = (_tag: string, _input: unknown, onItem: (item: unknown) => void) => {
    queueMicrotask(() => items.forEach(onItem));
    return () => void state.stopped++;
  };
  return { state, context: { connection: { subscribe } } as unknown as Context };
};

test("an empty first item is not a size, and the stream closes after the answer", async () => {
  const { context, state } = fake([null, { databaseBytes: 10, reclaimableBytes: 4 }]);
  assert.deepEqual(await createStorage(context).database(), { bytes: 10, freeBytes: 4 });
  assert.equal(state.stopped, 1);
});

test("no size in time is null, not an endless wait", async () => {
  const { context, state } = fake([null]);
  assert.equal(await createStorage(context, 20).database(), null);
  assert.equal(state.stopped, 1);
});
