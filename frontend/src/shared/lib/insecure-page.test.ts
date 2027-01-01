import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { test } from "node:test";

import { randomUuid, sha1, sha256 } from "./insecure-page.ts";

test("each hash is the one of Node for each length around a block", () => {
  for (const length of [0, 1, 54, 55, 56, 57, 63, 64, 65, 119, 120, 128, 5000]) {
    const data = new Uint8Array(length).map((_, i) => (i * 31) & 255);
    for (const [name, hash] of [["sha1", sha1], ["sha256", sha256]] as const) {
      const expected = createHash(name).update(data).digest("hex");
      assert.equal(Buffer.from(hash(data)).toString("hex"), expected, `${name} ${length}`);
    }
  }
});

test("an id is a version 4 UUID, and no two are the same", () => {
  const ids = Array.from({ length: 50 }, randomUuid);
  for (const id of ids)
    assert.match(id, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  assert.equal(new Set(ids).size, ids.length);
});
