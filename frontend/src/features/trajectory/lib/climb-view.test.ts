import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  clampClimbView,
  fullClimbView,
  revealInClimb,
  startClimbView,
  zoomClimbView,
} from "./climb-view.ts";

const PHONE = { w: 281, h: 420 };
const LONG = { w: 836, h: 420 };

describe("the climb's start view", () => {
  it("keeps the whole climb in view when it is readable", () => {
    const layout = { w: 1026, h: 420 };
    const plot = { w: 1021, h: 420 };
    assert.deepEqual(startClimbView(plot, layout, { x: 900, y: 100 }), fullClimbView(plot, layout));
  });

  it("starts at the natural size with the last version in view when the climb is too long", () => {
    const view = startClimbView(PHONE, LONG, { x: 784, y: 150 });
    assert.deepEqual(view, { k: 1, tx: PHONE.w - LONG.w, ty: 0 });
  });

  it("centers a best version in the middle of the climb", () => {
    const view = startClimbView(PHONE, LONG, { x: 400, y: 150 });
    assert.equal(view.tx + 400, PHONE.w / 2);
  });
});

describe("zoom and pan of the climb", () => {
  it("zooms out from the start view to the full view, and no further", () => {
    let view = startClimbView(PHONE, LONG, { x: 784, y: 150 });
    for (let i = 0; i < 12; i += 1) {
      view = zoomClimbView(view, { x: 140, y: 200 }, 0.8, PHONE, LONG);
    }
    assert.deepEqual(view, fullClimbView(PHONE, LONG));
    assert.ok(LONG.w * view.k <= PHONE.w + 1e-9);
  });

  it("does not move a panned view when the climb gets a new version", () => {
    const panned = clampClimbView({ k: 1, tx: -120, ty: 0 }, PHONE, LONG);
    assert.deepEqual(clampClimbView(panned, PHONE, { ...LONG, w: LONG.w + 88 }), panned);
  });

  it("brings a focused version into view and leaves a visible one alone", () => {
    const view = startClimbView(PHONE, LONG, { x: 784, y: 150 });
    assert.equal(revealInClimb(view, { x: 80, y: 200 }, 44, PHONE, LONG).tx, -36);
    assert.deepEqual(revealInClimb(view, { x: 700, y: 200 }, 44, PHONE, LONG), view);
  });
});
