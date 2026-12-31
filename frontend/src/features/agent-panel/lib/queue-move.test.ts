import assert from "node:assert/strict";
import { test } from "node:test";

import { queueMove } from "./queue-move.ts";

void test("a drag gives the engine the moved message and the one after it", () => {
  const from = ["a", "b", "c", "d"];
  assert.deepEqual(queueMove(from, ["c", "a", "b", "d"]), { id: "c", before: "a" });
  assert.deepEqual(queueMove(from, ["b", "c", "d", "a"]), { id: "a", before: null });
  assert.equal(queueMove(from, from), null);
  assert.equal(queueMove(from, ["a", "b", "c"]), null, "a message left the queue during the drag");
});
