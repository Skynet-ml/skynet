import assert from "node:assert/strict";
import { test } from "node:test";

import { queueLogo } from "./logo-queue.ts";

const settle = () => new Promise((done) => setTimeout(done, 0));

void test("three logos load at once, and the next ones wait for their turn", async () => {
  const started: number[] = [];
  const ends: Array<() => void> = [];
  const loads = [0, 1, 2, 3, 4].map((id) =>
    queueLogo(() => {
      started.push(id);
      return new Promise<number>((resolve) => {
        ends[id] = () => resolve(id);
      });
    }),
  );
  await settle();
  assert.deepEqual(started, [0, 1, 2]);

  ends[1]!();
  assert.equal(await loads[1], 1);
  await settle();
  assert.deepEqual(started, [0, 1, 2, 3]);

  for (const id of [0, 2, 3]) ends[id]!();
  await settle();
  ends[4]!();
  assert.deepEqual(await Promise.all(loads), [0, 1, 2, 3, 4]);
});

void test("a logo that fails gives its place to the next one", async () => {
  const failed = Array.from({ length: 6 }, () =>
    queueLogo(() => Promise.reject(new Error("no logo"))),
  );
  const results = await Promise.allSettled(failed);
  assert.ok(results.every(({ status }) => status === "rejected"));
  assert.equal(await queueLogo(() => Promise.resolve("next")), "next");
});
