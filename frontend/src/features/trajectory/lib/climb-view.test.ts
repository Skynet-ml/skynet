import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  clampClimbView,
  fullClimbView,
  revealInClimb,
  startClimbView,
  wholeOnCanvas,
  zoomClimbView,
} from "./climb-view.ts";

const PHONE = { w: 281, h: 420 };
const LONG = { w: 836, h: 420 };
// Room around a version for its ring and labels.
const MARGIN = 52;
// A focus ring with half of its line.
const RING = 32;

describe("the climb's start view", () => {
  it("keeps the whole climb in view when it is readable", () => {
    const layout = { w: 1026, h: 420 };
    const plot = { w: 1021, h: 420 };
    assert.deepEqual(startClimbView(plot, layout, { x: 900, y: 100 }, MARGIN), fullClimbView(plot, layout));
  });

  it("starts at the natural size with the last version in view when the climb is too long", () => {
    const view = startClimbView(PHONE, LONG, { x: 784, y: 150 }, MARGIN);
    assert.deepEqual(view, { k: 1, tx: PHONE.w - LONG.w, ty: 0 });
  });

  it("centers a best version in the middle of the climb", () => {
    const view = startClimbView(PHONE, LONG, { x: 400, y: 150 }, MARGIN);
    assert.equal(view.tx + 400, PHONE.w / 2);
  });

  it("starts at the score axis when centering version 2 would cut the axis labels", () => {
    for (const versions of [4, 5, 6]) {
      const layout = { w: 44 + versions * 88, h: 420 };
      assert.equal(startClimbView(PHONE, layout, { x: 168, y: 150 }, MARGIN).tx, 0);
    }
  });

  it("keeps the last version whole when the climb is only a little too long", () => {
    const layout = { w: 314, h: 420 };
    assert.equal(startClimbView(PHONE, layout, { x: 262, y: 150 }, MARGIN).tx, PHONE.w - layout.w);
  });
});

describe("zoom and pan of the climb", () => {
  it("zooms out from the start view to the full view, and no further", () => {
    let view = startClimbView(PHONE, LONG, { x: 784, y: 150 }, MARGIN);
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
    const view = startClimbView(PHONE, LONG, { x: 784, y: 150 }, MARGIN);
    assert.equal(revealInClimb(view, { x: 168, y: 200 }, RING, 44, PHONE, LONG).tx, -124);
    // Version 1 brings the score axis with it.
    assert.equal(revealInClimb(view, { x: 80, y: 200 }, RING, MARGIN, PHONE, LONG).tx, 0);
    assert.deepEqual(revealInClimb(view, { x: 700, y: 200 }, RING, 44, PHONE, LONG), view);
  });

  it("moves a version only when its ring is cut, not when it only lacks the margin", () => {
    const view = { k: 1, tx: -555, ty: 0 };
    assert.equal(revealInClimb(view, { x: 555 + RING, y: 200 }, RING, MARGIN, PHONE, LONG), view);
    assert.equal(revealInClimb(view, { x: 700, y: PHONE.h - RING }, RING, MARGIN, PHONE, LONG), view);
    assert.equal(revealInClimb(view, { x: 554 + RING, y: 200 }, RING, MARGIN, PHONE, LONG).tx, -534);
  });
});

describe("the axis labels at the canvas edge", () => {
  const label = { x: 8, y: 190, w: 24, h: 12 };

  it("a label is whole or absent, never cut", () => {
    assert.ok(wholeOnCanvas({ k: 1, tx: 0, ty: 0 }, label, PHONE));
    assert.ok(wholeOnCanvas({ k: 1, tx: -8, ty: 0 }, label, PHONE));
    assert.ok(!wholeOnCanvas({ k: 1, tx: -9, ty: 0 }, label, PHONE));
    assert.ok(!wholeOnCanvas({ k: 1, tx: 0, ty: -195 }, label, PHONE));
    assert.ok(!wholeOnCanvas({ k: 6, tx: 0, ty: -900 }, { ...label, w: 60 }, PHONE));
  });
});
