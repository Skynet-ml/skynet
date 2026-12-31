import assert from "node:assert/strict";
import { test } from "node:test";

import { offerUndo, takeUndo } from "./undo-action.ts";

test("only the last change can be undone, one time, for five seconds", (t) => {
  t.mock.timers.enable({ apis: ["Date"] });
  const did: string[] = [];
  assert.equal(takeUndo(), null);
  offerUndo(() => did.push("first"));
  offerUndo(() => did.push("second"));
  t.mock.timers.tick(4_999);
  takeUndo()!();
  assert.deepEqual(did, ["second"]);
  assert.equal(takeUndo(), null);
  offerUndo(() => did.push("late"));
  t.mock.timers.tick(5_000);
  assert.equal(takeUndo(), null);
});
