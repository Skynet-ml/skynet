import assert from "node:assert/strict";
import test from "node:test";

import { idleCompactAt } from "./idle-compact.ts";

const HOUR = 60 * 60_000;

test("a large chat compacts 70 minutes after its latest activity", () => {
  assert.equal(idleCompactAt(200_000, [HOUR, undefined, 3 * HOUR, null]), 3 * HOUR + 70 * 60_000);
});

test("a small chat, or one with no known size or time, does not", () => {
  assert.equal(idleCompactAt(199_999, [HOUR]), null);
  assert.equal(idleCompactAt(null, [HOUR]), null);
  assert.equal(idleCompactAt(300_000, [undefined, Number.NaN]), null);
});
