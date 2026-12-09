/*
 * The chat page builds the repository source before any view reads its tree.
 * A host 404 (for example a deleted repository) must not become an unhandled
 * rejection, which Next.js shows as a runtime error overlay.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

const source = readFileSync(new URL("./MetricStep.tsx", import.meta.url), "utf8");

test("the repository source handles a failed tree before any reader takes it", () => {
  const body = source.slice(source.indexOf("function repoSource("), source.indexOf("function hostRepoSource("));
  assert.match(body, /const index = tree\.then\(/);
  assert.match(body, /index\.catch\(\(\) => undefined\);/);
  assert.match(body, /tree: index,/);
});

test("a handled tree promise still rejects for its readers", async () => {
  const tree = Promise.reject(new Error("not found"));
  const index = tree.then((listing) => listing);
  index.catch(() => undefined);
  await assert.rejects(index, /not found/);
});
