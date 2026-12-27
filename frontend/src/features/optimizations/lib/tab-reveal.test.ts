import assert from "node:assert/strict";
import { it } from "node:test";

import { tabRevealDelta } from "./tab-reveal.ts";

const row = { left: 60, right: 360 };

void it("a tab in view does not scroll the row", () => {
  assert.equal(tabRevealDelta(row, { left: 60, right: 360 }), 0);
});

void it("a tab past either edge comes fully into view", () => {
  assert.equal(tabRevealDelta(row, { left: 300, right: 400 }), 40);
  assert.equal(tabRevealDelta(row, { left: -40, right: 50 }), -100);
});

void it("a tab wider than the row shows its left edge", () => {
  assert.equal(tabRevealDelta(row, { left: 100, right: 500 }), 40);
});
