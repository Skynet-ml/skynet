import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { caseRank, caseShade } from "./case-shade.ts";

describe("caseRank", () => {
  it("ranks by order, not by value, so any scale reads the same", () => {
    const scores = [2, 2000, 40];
    assert.equal(caseRank(2, scores, false), 0);
    assert.equal(caseRank(40, scores, false), 0.5);
    assert.equal(caseRank(2000, scores, false), 1);
  });

  it("does not treat 0..1 scores as fractions", () => {
    const scores = [0.9, 0.95];
    assert.equal(caseRank(0.9, scores, false), 0);
    assert.equal(caseRank(0.95, scores, false), 1);
  });

  it("flips the order for a minimize run", () => {
    const scores = [120, 300, 800];
    assert.equal(caseRank(120, scores, true), 1);
    assert.equal(caseRank(800, scores, true), 0);
  });

  it("gives equal scores the same rank, and a single score the middle", () => {
    assert.equal(caseRank(3, [3, 3, 7], false), 0);
    assert.equal(caseRank(5, [5], false), 0.5);
    assert.equal(caseRank(5, [5, 5], true), 0.5);
  });
});

describe("caseShade", () => {
  it("shades the worst rust and the best olive", () => {
    assert.deepEqual(caseShade(1, [1, 9], false), { background: "rgb(168, 90, 59)", color: "#4a1c0a" });
    assert.deepEqual(caseShade(9, [1, 9], false), { background: "rgb(138, 154, 91)", color: "#2a3812" });
    assert.deepEqual(caseShade(1, [1, 9], true), { background: "rgb(138, 154, 91)", color: "#2a3812" });
  });
});
