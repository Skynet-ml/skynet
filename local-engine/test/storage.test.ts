/** The size of T3's database, on a real server and with a fake stream. */
import assert from "node:assert/strict";
import { existsSync, mkdirSync, statSync, utimesSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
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
  assert.deepEqual(await createStorage(context).database(), { bytes: 10, freeBytes: 4, shrink: null });
  assert.equal(state.stopped, 1);
});

test("the database can shrink from 1 GiB of free space, when the engine can start again by itself", async () => {
  const GIB = 1024 ** 3;
  const offer = async (status: object) =>
    (await createStorage(fake([{ databaseBytes: 6 * GIB, reclaimableBytes: GIB, incrementalVacuumEnabled: true, canReclaim: true, canReclaimIncremental: true, ...status }]).context).database())?.shrink;
  assert.deepEqual(await offer({}), { minutes: 3, failed: false });
  assert.deepEqual(await offer({ reclaimFailure: "No space left" }), { minutes: 3, failed: true });
  assert.equal(await offer({ reclaimableBytes: GIB - 1 }), null);
  assert.equal(await offer({ canReclaimIncremental: false }), null);
  assert.equal(await offer({ incrementalVacuumEnabled: false, canReclaim: undefined }), null);
});

test("T3 shrinks a temporary database, keeps its data, and starts again", async () => {
  const baseDir = makeBaseDir();
  const file = join(baseDir, "userdata/statev2.sqlite");
  let sidecar = await startSidecar(sidecarOptions(baseDir));
  await sidecar.stop();
  // An old database has no shrinking of its own. Only there T3 also takes less than 1 GiB.
  const database = new DatabaseSync(file);
  database.exec("PRAGMA journal_mode = DELETE; PRAGMA auto_vacuum = 0; VACUUM; CREATE TABLE filler (data BLOB); INSERT INTO filler VALUES (zeroblob(20000000)); DELETE FROM filler; CREATE TABLE kept (word TEXT); INSERT INTO kept VALUES ('stays');");
  database.close();
  const before = statSync(file).size;
  assert.ok(before > 20_000_000);

  sidecar = await startSidecar(sidecarOptions(baseDir));
  const chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
  try {
    await chat.storage.shrinkDatabase();
    await sidecar.exited;
    sidecar = await startSidecar({ ...sidecarOptions(baseDir), port: sidecar.port });
    assert.ok(statSync(file).size < before - 15_000_000, `${statSync(file).size} of ${before}`);
    // The open chat connects again by itself.
    const size = await chat.storage.database();
    assert.ok(size && size.bytes < before);
  } finally {
    await chat.close();
    await sidecar.stop();
  }
  const after = new DatabaseSync(file);
  assert.equal(after.prepare("SELECT word FROM kept").get()?.word, "stays");
  after.close();
});

test("no size in time is null, not an endless wait", async () => {
  const { context, state } = fake([null]);
  assert.equal(await createStorage(context, 20).database(), null);
  assert.equal(state.stopped, 1);
});

test("every clean-up rule is off, one change keeps the others, and only an own click deletes", async () => {
  const baseDir = makeBaseDir();
  const sidecar = await startSidecar(sidecarOptions(baseDir));
  try {
    const chat = await openLocalChat({ httpBaseUrl: sidecar.httpBaseUrl, credential: sidecar.bootstrapToken });
    try {
      const { storage } = chat;
      const off = {
        keepWhen: "uncommitted-changes",
        worktreeAfterDays: null,
        worktreeSettledAfterDays: null,
        worktreeOnMerge: false,
        worktreeOnDelete: false,
        worktreeUnchanged: false,
        browserFilesAfterDays: null,
        logsAfterDays: null,
        oldToolCalls: false,
      };
      assert.deepEqual(await storage.cleanup(), off);
      // T3 looks once at its start. With no rule on it finds nothing to do.
      assert.equal((await storage.lastCleanup())?.removed ?? 0, 0);

      const logs = join(baseDir, "userdata/logs");
      mkdirSync(logs, { recursive: true });
      const old = join(logs, "server.log.1");
      const makeOld = () => {
        writeFileSync(old, "old\n");
        utimesSync(old, new Date(0), new Date(0));
      };
      makeOld();

      assert.equal((await storage.runCleanup()).removed, 0);
      assert.ok(existsSync(old), "no rule is on, so nothing goes");

      assert.deepEqual(await storage.changeCleanup({ logsAfterDays: 30 }), { ...off, logsAfterDays: 30 });
      assert.deepEqual(await storage.changeCleanup({ keepWhen: "any-local-files" }), { ...off, keepWhen: "any-local-files", logsAfterDays: 30 });
      assert.equal((await storage.changeCleanup({ oldToolCalls: true })).oldToolCalls, true);
      assert.deepEqual(await storage.changeCleanup({ oldToolCalls: false }), { ...off, keepWhen: "any-local-files", logsAfterDays: 30 });
      // T3 also cleans by itself after a change of the rules.
      const deadline = Date.now() + 10_000;
      while (existsSync(old) && Date.now() < deadline) await new Promise((resolve) => setTimeout(resolve, 50));
      assert.equal(existsSync(old), false);

      // The own run of T3 for the second change can take the file first.
      let report;
      do {
        makeOld();
        report = await storage.runCleanup();
      } while (report.removed === 0 && Date.now() < deadline);
      assert.equal(existsSync(old), false, JSON.stringify(report));
      assert.equal(report.removed, 1);
      assert.equal(report.automatic, false);
      assert.deepEqual([report.entries[0]?.kind, report.entries[0]?.outcome], ["logs", "removed"]);
      assert.equal("reason" in report.entries[0]!, false);
      assert.deepEqual(await storage.lastCleanup(), report);
      await assert.rejects(storage.changeCleanup({ logsAfterDays: 0 }));
    } finally {
      await chat.close();
    }
  } finally {
    await sidecar.stop();
  }
});
