import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const read = (path: string) => readFileSync(new URL(path, import.meta.url), "utf8");

for (const name of ["types.ts", "chat-stream.ts"]) {
  void test(`${name} is the same here and in the adapter`, () => {
    // Node runs the adapter's sources as they are, so its imports name the file with `.ts`.
    const adapter = read(`../../../../../local-engine/src/${name}`).replace(/(from "\.\/[\w-]+)\.ts"/g, '$1"');
    assert.equal(read(`../${name}`), adapter, `Copy local-engine/src/${name} here, and keep the import path.`);
  });
}
