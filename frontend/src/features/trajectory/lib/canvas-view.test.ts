import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  fitTree,
  hitScale,
  labelSize,
  numberScale,
  smallestGap,
  type CanvasSize,
} from "./canvas-view.ts";
import { layoutTrajectory } from "./layout.ts";
import type { CandidateMetrics } from "./types.ts";

const DESKTOP: CanvasSize = { w: 1000, h: 560, top: 46, bottom: 60 };
const PHONE: CanvasSize = { w: 280, h: 560, top: 58, bottom: 129 };

function candidate(id: number, parent: number | null, score: number): CandidateMetrics {
  return {
    candidate_id: String(id),
    parent_id: parent === null ? null : String(parent),
    parents_extra: [],
    generation: 0,
    score,
    per_example: [],
    prompt: {},
    discovered_at_evals: 0,
    iteration: id,
    timestamp: "2026-01-01T00:00:00Z",
  };
}

/** Lay out a chain or a row of `count` candidates with the winner at `best`, and fit it. */
function fitted(count: number, shape: "chain" | "row", best: number, size: CanvasSize) {
  const layout = layoutTrajectory(
    Array.from({ length: count }, (_, i) =>
      candidate(i, i === 0 || shape === "row" ? null : i - 1, i === best ? 0.9 : 0.1),
    ),
  );
  const winner = layout.nodes.find((node) => node.isWinner)!;
  const view = fitTree(size, { ...layout, width: layout.width - 30 }, winner);
  return { view, x: view.tx + winner.x * view.k, y: view.ty + winner.y * view.k };
}

describe("fitTree", () => {
  it("keeps one candidate at its natural size, centered between the controls and the legend", () => {
    const { view, x } = fitted(1, "chain", 0, DESKTOP);
    assert.equal(view.k, 1);
    assert.equal(x, 500);
  });

  it("keeps the winner clear of the controls and the legend for every run size", () => {
    for (const size of [DESKTOP, PHONE]) {
      for (const count of [1, 2, 12, 60]) {
        for (const shape of ["chain", "row"] as const) {
          for (const best of [0, Math.floor(count / 2), count - 1]) {
            const { view, x, y } = fitted(count, shape, best, size);
            const r = 30 * view.k;
            const where = `${count} ${shape} ${best}: ${x},${y} at ${view.k}`;
            assert.ok(y - r >= size.top && y + r <= size.h - size.bottom, where);
            assert.ok(x - r >= 0 && x + r <= size.w, where);
          }
        }
      }
    }
  });

  it("waits at the natural size until the canvas is measured", () => {
    assert.deepEqual(
      fitTree({ w: 0, h: 0, top: 0, bottom: 0 }, { width: 100, height: 100 }, { x: 0, y: 0 }),
      { k: 1, tx: 0, ty: 0 },
    );
  });
});

describe("label sizes", () => {
  it("keeps a score at 9 to 10px on screen when zoomed out, and at its own size otherwise", () => {
    assert.equal(labelSize(1, 10.5, 5, 96).scale, 1);
    for (const k of [0.33, 0.4, 0.6, 0.9]) {
      const { scale, fits } = labelSize(k, 10.5, 5, 96);
      const px = 10.5 * k * scale;
      assert.ok(fits && px >= 9 && px <= 10.001, `${px} at ${k}`);
    }
  });

  it("reports when the columns are too close for a readable score", () => {
    assert.equal(labelSize(0.25, 10.5, 5, 96).fits, false);
  });

  it("never draws a number wider than its disc", () => {
    for (const digits of [1, 2, 3, 4]) {
      const scale = numberScale(0.25, 14, digits, 22);
      assert.ok(scale === 1 || digits * 0.6 * 14 * scale <= 44, `${digits} digits: ${scale}`);
    }
  });

  it("keeps the click area off the neighbor when the columns are closer than 24px", () => {
    assert.equal(22 * hitScale(0.1, 22, 88), 44);
  });

  it("finds the closest two nodes of one row, and none in a chain", () => {
    assert.equal(
      smallestGap([
        { x: 0, y: 0 },
        { x: 10, y: 1 },
        { x: 200, y: 1 },
        { x: 106, y: 1 },
      ]),
      94,
    );
    assert.equal(
      smallestGap([
        { x: 0, y: 0 },
        { x: 0, y: 1 },
      ]),
      Infinity,
    );
  });

  it("gives a node a click area of at least 24px", () => {
    assert.ok(Math.abs(30 * 0.25 * hitScale(0.25, 30, 96) - 12) < 1e-9);
    assert.equal(hitScale(1, 30, 96), 1);
  });
});
